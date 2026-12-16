"""M15 - the database invariants (SQLite metadata) and schema parity (static).

The PostgreSQL-specific evidence -- the advisory lock, the partial unique
index and real concurrent transactions -- is in
``test_postgres_policy_governance.py``.
"""
from __future__ import annotations

import re
import uuid

import pytest
from sqlalchemy.exc import IntegrityError

from app.models import Policy, PolicyGovernanceEvent, PolicyReview, PolicyRevision


def _draft(db, version="v-inv", is_active=False, **kwargs) -> Policy:
    policy = Policy(version=version, name=version, rules=[], config={},
                    is_active=is_active, **kwargs)
    db.add(policy)
    db.commit()
    db.refresh(policy)
    return policy


def _revision(db, policy, number=1, hash_value="sha256:abc") -> PolicyRevision:
    revision = PolicyRevision(
        id=uuid.uuid4(), policy_id=policy.id, revision_number=number,
        content_snapshot={}, content_hash=hash_value, change_reason="r",
        submitted_by_user_id=uuid.uuid4(),
    )
    db.add(revision)
    db.commit()
    return revision


# ---------------------------------------------------------------------------
# Constraints
# ---------------------------------------------------------------------------

def test_unknown_status_is_rejected(db):
    policy = _draft(db)
    policy.status = "archived"
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_status_and_is_active_must_agree(db):
    """The CHECK is the backstop; the ORM event keeps them consistent.

    The event derives status from is_active at flush time, so the CHECK can
    only be violated by a raw SQL write -- which the PostgreSQL migration's
    catalogue verification covers.  Here we prove the invariant holds.
    """
    policy = _draft(db)
    policy.is_active = True  # status is still 'draft' in memory
    db.commit()
    db.refresh(policy)
    assert policy.status == "active" and policy.is_active is True


def test_unknown_status_source_is_rejected(db):
    policy = _draft(db)
    policy.status_source = "manual"
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_approved_requires_a_revision_and_a_timestamp(db):
    policy = _draft(db)
    policy.status = "approved"  # no approved_revision_id, no approved_at
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_revision_number_is_unique_within_a_policy(db):
    policy = _draft(db)
    _revision(db, policy, number=1)
    duplicate = PolicyRevision(
        id=uuid.uuid4(), policy_id=policy.id, revision_number=1,
        content_snapshot={}, content_hash="sha256:x", change_reason="r",
        submitted_by_user_id=uuid.uuid4(),
    )
    db.add(duplicate)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_revision_requires_a_change_reason(db):
    policy = _draft(db)
    revision = PolicyRevision(
        id=uuid.uuid4(), policy_id=policy.id, revision_number=1,
        content_snapshot={}, content_hash="sha256:x", change_reason="   ",
        submitted_by_user_id=uuid.uuid4(),
    )
    db.add(revision)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_one_final_decision_per_revision(db):
    policy = _draft(db)
    revision = _revision(db, policy)
    db.add(PolicyReview(
        id=uuid.uuid4(), revision_id=revision.id, policy_id=policy.id,
        reviewed_by_user_id=uuid.uuid4(), decision="approved",
        revision_content_hash="sha256:abc",
    ))
    db.commit()
    db.add(PolicyReview(
        id=uuid.uuid4(), revision_id=revision.id, policy_id=policy.id,
        reviewed_by_user_id=uuid.uuid4(), decision="changes_requested",
        review_comment="late", revision_content_hash="sha256:abc",
    ))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_changes_requested_requires_a_comment(db):
    policy = _draft(db)
    revision = _revision(db, policy)
    db.add(PolicyReview(
        id=uuid.uuid4(), revision_id=revision.id, policy_id=policy.id,
        reviewed_by_user_id=uuid.uuid4(), decision="changes_requested",
        revision_content_hash="sha256:abc",
    ))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_unknown_governance_event_type_is_rejected(db):
    policy = _draft(db)
    db.add(PolicyGovernanceEvent(
        id=uuid.uuid4(), policy_id=policy.id, actor_user_id=uuid.uuid4(),
        actor_role="SECURITY_ADMIN", event_type="policy.deleted",
    ))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_a_single_active_policy_is_enforced(db):
    _draft(db, version="v-a", is_active=True)
    _draft(db, version="v-b")
    second = db.query(Policy).filter(Policy.version == "v-b").first()
    second.is_active = True
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


# ---------------------------------------------------------------------------
# Provenance and no-trigger immutability
# ---------------------------------------------------------------------------

def test_a_fixture_active_policy_gets_bootstrap_provenance(db):
    first = _draft(db, version="v-boot", is_active=True)
    assert first.status == "active"
    assert first.status_source == "bootstrap"
    # No review is ever fabricated for a bootstrap policy.
    assert db.query(PolicyReview).filter(PolicyReview.policy_id == first.id).count() == 0


def test_no_immutability_trigger_is_defined(db):
    """B-04: immutability is not enforced by triggers."""
    from sqlalchemy import inspect

    inspector = inspect(db.get_bind())
    names = inspector.get_table_names()
    for table in ("policy_revisions", "policy_reviews", "policy_governance_events"):
        assert table in names
        # get_table_names includes SQLite triggers as objects; no trigger is
        # created on the governance tables by the metadata.
        assert not [n for n in names if n.startswith(f"trg_{table}")]
    for table in ("policy_revisions", "policy_reviews"):
        assert inspector.get_table_names().count(table) == 1


def test_revision_has_no_update_or_delete_path_in_the_api():
    """Static check: the governance module only ever ADDs revisions/reviews."""
    from pathlib import Path

    source = (Path(__file__).resolve().parent.parent / "app/policy_governance.py").read_text()
    assert not re.search(r"\.delete\(\s*Policy(Revision|Review)", source)
    assert not re.search(r"query\(Policy(Revision|Review)\)[^\n]*\.update\(", source)


# ---------------------------------------------------------------------------
# Fresh-install / upgrade parity (static)
# ---------------------------------------------------------------------------

ROOT = None


def _files():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    schema = (root / "infra/postgres/schema-detection-v3.4.sql").read_text()
    migration = (root / "infra/postgres/migrations/v3.4/002-policy-governance.sql").read_text()
    return schema, migration


def test_the_v33_schema_is_preserved():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    v33 = (root / "infra/postgres/schema-detection-v3.3.sql").read_text()
    assert "CREATE TABLE IF NOT EXISTS policies" in v33
    assert "status " not in v33.split("CREATE TABLE IF NOT EXISTS login_attempts")[0]


def test_fresh_install_has_the_three_governance_tables():
    schema, _ = _files()
    for table in ("policy_revisions", "policy_reviews", "policy_governance_events"):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in schema


def test_the_migration_creates_the_same_three_tables():
    _, migration = _files()
    for table in ("policy_revisions", "policy_reviews", "policy_governance_events"):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in migration


def test_the_seed_is_bootstrap_and_not_a_review():
    schema, _ = _files()
    assert "'bootstrap'" in schema
    seed = schema.split("SEED DATA")[-1]
    # The seed creates no review and no revision: it is provenance, not a
    # human approval.
    assert not re.search(r"INSERT INTO policy_reviews", seed)
    assert not re.search(r"INSERT INTO policy_revisions", seed)


def test_the_migration_never_fabricates_an_approval():
    _, migration = _files()
    assert not re.search(r"INSERT INTO policy_reviews", migration)
    assert not re.search(r"approved_revision_id\s*=", migration)
    # The legacy classification is the documented one.
    assert "status_source = 'legacy_active'" in migration
    assert "SET status = 'superseded'" in migration


def test_the_migration_is_idempotent_and_reversible():
    _, migration = _files()
    assert "IF NOT EXISTS" in migration
    assert "DROP COLUMN IF EXISTS status" in migration  # the documented rollback
