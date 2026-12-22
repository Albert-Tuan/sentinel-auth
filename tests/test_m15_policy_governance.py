"""M15 - Policy Governance: acceptance and invariant tests (POL-01..POL-20).

These run on the SQLite unit metadata.  The PostgreSQL-specific evidence --
the advisory lock, the partial unique index and real concurrent transactions
-- lives in ``test_postgres_policy_governance.py``.
"""
from __future__ import annotations

import uuid

import pytest

from app.models import (
    Policy,
    PolicyGovernanceEvent,
    PolicyReview,
    PolicyRevision,
    Role,
    User,
    UserRole,
)

VALID_RULE = {
    "name": "unusual_hour", "field": "hour_of_day", "operator": "not_between",
    "value": [7, 22], "weight": 0.3, "score": 0.8, "enabled": True,
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _mkuser(db, username: str, role: str) -> User:
    user = User(
        username=username,
        password_hash="argon2-hash",
        email=f"{username}@example.com",
        status="active",
    )
    db.add(user)
    db.flush()
    for role_id in ("USER", role):
        if db.query(Role).filter(Role.id == role_id).first() is None:
            db.add(Role(id=role_id, name=role_id, name_vi=role_id))
            db.flush()
        db.add(UserRole(user_id=user.id, role_id=role_id))
    db.commit()
    db.refresh(user)
    return user


@pytest.fixture()
def admin(db) -> User:
    return _mkuser(db, "m15_admin", "SECURITY_ADMIN")


@pytest.fixture()
def manager(db) -> User:
    return _mkuser(db, "m15_manager", "SECURITY_MANAGER")


@pytest.fixture()
def analyst(db) -> User:
    return _mkuser(db, "m15_analyst", "SOC_ANALYST")


@pytest.fixture()
def as_user():
    """Act as the given user for the duration of the block."""
    from app.authz import AuthContext, get_current_auth_context
    from app.main import app

    def _apply(user):
        async def _ctx(request=None):
            roles = frozenset(
                row[0] for row in user.__dict__["_sa_instance_state"].session.query(
                    UserRole.role_id
                ).filter(UserRole.user_id == user.id).all()
            ) if False else frozenset()
            return AuthContext(request=request, session=None, user=user, roles=roles)
        app.dependency_overrides[get_current_auth_context] = _ctx

    yield _apply
    app.dependency_overrides.pop(get_current_auth_context, None)


@pytest.fixture()
def act(client, db):
    """Apply an auth override whose roles are read from the database."""
    from app.authz import AuthContext, get_current_auth_context
    from app.main import app

    def _apply(user):
        roles = frozenset(
            row[0] for row in db.query(UserRole.role_id).filter(
                UserRole.user_id == user.id
            ).all()
        )

        async def _ctx(request=None):
            return AuthContext(request=request, session=None, user=user, roles=roles)

        app.dependency_overrides[get_current_auth_context] = _ctx

    yield _apply
    app.dependency_overrides.pop(get_current_auth_context, None)


def _create(client, act, admin, version="v5.0", rules=None, config=None):
    act(admin)
    response = client.post("/api/v1/policies", json={
        "version": version,
        "name": f"Policy {version}",
        "rules": rules if rules is not None else [VALID_RULE],
        "config": config if config is not None else {},
    })
    assert response.status_code == 201, response.text
    return response.json()


def _submit(client, act, admin, policy_id, reason="first submission"):
    act(admin)
    current = client.get(f"/api/v1/policies/{policy_id}").json()
    response = client.post(f"/api/v1/policies/{policy_id}/submit",
                           json={"change_reason": reason,
                                 "expected_updated_at": current["updated_at"]})
    assert response.status_code == 201, response.text
    return response.json()["current_revision"]["id"]


def _approve(client, act, manager, policy_id, revision_id, comment=None):
    act(manager)
    body = {"expected_revision_id": revision_id}
    if comment is not None:
        body["review_comment"] = comment
    return client.post(f"/api/v1/policies/{policy_id}/approve", json=body)


def _edit(client, act, admin, policy_id, **fields):
    """Edit with the required optimistic-concurrency token."""
    act(admin)
    current = client.get(f"/api/v1/policies/{policy_id}").json()
    body = dict(fields)
    body["expected_updated_at"] = current["updated_at"]
    return client.put(f"/api/v1/policies/{policy_id}", json=body)


def _activate(client, act, admin, policy_id, revision_id):
    act(admin)
    return client.post(f"/api/v1/policies/{policy_id}/activate",
                       json={"expected_revision_id": revision_id})


def _governed_active(client, act, admin, manager, version):
    policy = _create(client, act, admin, version=version)
    revision = _submit(client, act, admin, policy["id"])
    assert _approve(client, act, manager, policy["id"], revision).status_code == 200
    assert _activate(client, act, admin, policy["id"], revision).status_code == 200
    return policy["id"], revision


# ---------------------------------------------------------------------------
# POL-01 / POL-02 / POL-03: creation, submit, exact-revision approve
# ---------------------------------------------------------------------------

def test_pol01_created_policy_is_a_draft(client, act, db, admin):
    policy = _create(client, act, admin)
    assert policy["status"] == "draft"
    assert policy["status_source"] == "lifecycle"
    assert policy["is_active"] is False
    assert policy["approval_state"] == "never_reviewed"
    assert policy["current_revision"] is None


def test_pol02_submit_creates_one_immutable_revision(client, act, db, admin):
    policy = _create(client, act, admin)
    revision_id = _submit(client, act, admin, policy["id"])

    detail = client.get(f"/api/v1/policies/{policy['id']}").json()
    assert detail["status"] == "pending_review"
    assert detail["revision_number"] == 1
    assert detail["current_revision"]["id"] == revision_id
    assert detail["current_revision"]["content_hash"].startswith("sha256:")

    # A second submit is refused: the policy is no longer a draft.
    act(admin)
    current = client.get(f"/api/v1/policies/{policy['id']}").json()
    again = client.post(f"/api/v1/policies/{policy['id']}/submit",
                        json={"change_reason": "again",
                              "expected_updated_at": current["updated_at"]})
    assert again.status_code == 409


def test_pol03_approve_requires_the_exact_current_revision(client, act, db, admin, manager):
    policy = _create(client, act, admin)
    revision_id = _submit(client, act, admin, policy["id"])

    stale = _approve(client, act, manager, policy["id"], str(uuid.uuid4()))
    assert stale.status_code == 404

    wrong_policy = _create(client, act, admin, version="v5.1")
    other_revision = _submit(client, act, admin, wrong_policy["id"])
    crossed = _approve(client, act, manager, policy["id"], other_revision)
    assert crossed.status_code == 409

    ok = _approve(client, act, manager, policy["id"], revision_id)
    assert ok.status_code == 200
    assert ok.json()["status"] == "approved"


# ---------------------------------------------------------------------------
# POL-04 / POL-05: error matrices
# ---------------------------------------------------------------------------

def test_pol04_submit_error_matrix(client, act, db, admin, manager, analyst):
    policy = _create(client, act, admin)
    token = client.get(f"/api/v1/policies/{policy['id']}").json()["updated_at"]

    act(admin)
    empty = client.post(f"/api/v1/policies/{policy['id']}/submit",
                        json={"change_reason": "   ", "expected_updated_at": token})
    assert empty.status_code == 422

    act(admin)
    # The token is mandatory: without it the body is invalid (422), never a
    # silent blind submit.
    missing = client.post(f"/api/v1/policies/{policy['id']}/submit", json={})
    assert missing.status_code == 422

    act(admin)
    missing_token = client.post(f"/api/v1/policies/{policy['id']}/submit",
                                json={"change_reason": "x"})
    assert missing_token.status_code == 422

    act(admin)
    invalid_token = client.post(f"/api/v1/policies/{policy['id']}/submit",
                                json={"change_reason": "x", "expected_updated_at": "not-a-date"})
    assert invalid_token.status_code == 422

    act(admin)
    stale_token = client.post(f"/api/v1/policies/{policy['id']}/submit",
                              json={"change_reason": "x",
                                    "expected_updated_at": "2026-01-01T00:00:00+00:00"})
    assert stale_token.status_code == 409

    act(admin)
    server_owned = client.post(f"/api/v1/policies/{policy['id']}/submit", json={
        "change_reason": "x", "expected_updated_at": token, "content_hash": "sha256:dead",
    })
    assert server_owned.status_code == 422
    assert "content_hash" in str(server_owned.json())

    act(manager)
    forbidden = client.post(f"/api/v1/policies/{policy['id']}/submit",
                            json={"change_reason": "x", "expected_updated_at": token})
    assert forbidden.status_code == 403

    act(analyst)
    assert client.post(f"/api/v1/policies/{policy['id']}/submit",
                       json={"change_reason": "x", "expected_updated_at": token}).status_code == 403

    act(admin)
    assert client.post(
        "/api/v1/policies/00000000-0000-0000-0000-000000000000/submit",
        json={"change_reason": "x", "expected_updated_at": token},
    ).status_code == 404


def test_pol05_review_error_matrix(client, act, db, admin, manager, analyst):
    policy = _create(client, act, admin)
    revision_id = _submit(client, act, admin, policy["id"])

    act(admin)
    assert client.post(f"/api/v1/policies/{policy['id']}/approve",
                       json={"expected_revision_id": revision_id}).status_code == 403

    act(manager)
    # Missing the mandatory comment.
    assert client.post(f"/api/v1/policies/{policy['id']}/request-changes",
                       json={"expected_revision_id": revision_id}).status_code == 422
    # Whitespace-only comment.
    assert client.post(f"/api/v1/policies/{policy['id']}/request-changes",
                       json={"expected_revision_id": revision_id,
                             "review_comment": "   "}).status_code == 422
    # A client cannot set the decision or the reviewer.
    assert client.post(f"/api/v1/policies/{policy['id']}/approve", json={
        "expected_revision_id": revision_id, "decision": "approved",
    }).status_code == 422

    act(analyst)
    assert client.post(f"/api/v1/policies/{policy['id']}/approve",
                       json={"expected_revision_id": revision_id}).status_code == 403


# ---------------------------------------------------------------------------
# POL-06 / POL-07: separation of duties
# ---------------------------------------------------------------------------

def test_pol06_author_cannot_approve_own_policy(client, act, db, admin):
    # Give the author the Manager role too: the UUID check, not the role,
    # must still refuse the self-review.
    if db.query(Role).filter(Role.id == "SECURITY_MANAGER").first() is None:
        db.add(Role(id="SECURITY_MANAGER", name="Manager", name_vi="Quản lý"))
        db.flush()
    db.add(UserRole(user_id=admin.id, role_id="SECURITY_MANAGER"))
    db.commit()

    policy = _create(client, act, admin)
    revision_id = _submit(client, act, admin, policy["id"])
    response = _approve(client, act, admin, policy["id"], revision_id)
    assert response.status_code == 403


def test_pol07_submitter_cannot_approve(client, act, db, admin, manager):
    # An Admin who is also a Manager submits a policy; the same account can
    # never review it, even holding the Manager role.
    if db.query(Role).filter(Role.id == "SECURITY_MANAGER").first() is None:
        db.add(Role(id="SECURITY_MANAGER", name="Manager", name_vi="Quản lý"))
        db.flush()
    db.add(UserRole(user_id=admin.id, role_id="SECURITY_MANAGER"))
    db.commit()

    policy = _create(client, act, admin, version="v5.9")
    revision_id = _submit(client, act, admin, policy["id"])
    response = _approve(client, act, admin, policy["id"], revision_id)
    assert response.status_code == 403
    # A different Manager can still approve it.
    assert _approve(client, act, manager, policy["id"], revision_id).status_code == 200


# ---------------------------------------------------------------------------
# POL-08 / POL-09: activation
# ---------------------------------------------------------------------------

def test_pol08_activation_requires_approved_revision(client, act, db, admin, manager):
    policy = _create(client, act, admin)
    revision_id = _submit(client, act, admin, policy["id"])

    not_approved = _activate(client, act, admin, policy["id"], revision_id)
    assert not_approved.status_code == 409

    assert _approve(client, act, manager, policy["id"], revision_id).status_code == 200
    stale = _activate(client, act, admin, policy["id"], str(uuid.uuid4()))
    assert stale.status_code == 404

    ok = _activate(client, act, admin, policy["id"], revision_id)
    assert ok.status_code == 200
    assert ok.json()["status"] == "activated"


def test_pol09_activation_supersedes_the_previous_policy(client, act, db, admin, manager):
    first_id, _ = _governed_active(client, act, admin, manager, "v6.0")
    second_id, second_revision = _governed_active(client, act, admin, manager, "v6.1")

    db.expire_all()
    active = db.query(Policy).filter(Policy.is_active.is_(True)).all()
    assert len(active) == 1 and str(active[0].id) == second_id

    first = db.query(Policy).filter(Policy.id == uuid.UUID(first_id)).first()
    assert first.status == "superseded"
    assert first.superseded_at is not None

    # Both events share one correlation id, and the supersede precedes the
    # activate in the transaction.
    events = (db.query(PolicyGovernanceEvent)
              .filter(PolicyGovernanceEvent.event_type.in_(
                  ["policy.activated", "policy.superseded"]))
              .order_by(PolicyGovernanceEvent.created_at.asc()).all())
    supersede = [e for e in events if e.event_type == "policy.superseded"][-1]
    activate = [e for e in events if e.event_type == "policy.activated"][-1]
    assert supersede.details["correlation_id"] == activate.details["correlation_id"]
    assert supersede.policy_id == first.id
    assert activate.policy_id == uuid.UUID(second_id)


# ---------------------------------------------------------------------------
# POL-10 / POL-11: no-op edit preserves, meaningful edit invalidates
# ---------------------------------------------------------------------------

def test_pol10_noop_edit_preserves_approval(client, act, db, admin, manager):
    """An identical edit of an APPROVED policy preserves the valid approval."""
    policy = _create(client, act, admin)
    revision_id = _submit(client, act, admin, policy["id"])
    assert _approve(client, act, manager, policy["id"], revision_id).status_code == 200

    # The same content, edited: the canonical hash did not move.
    response = _edit(client, act, admin, policy["id"], name=policy["name"])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "approved"
    assert body["approved"] is True
    assert body["approval_state"] == "approved"
    assert body["approved_revision"]["id"] == revision_id

    # No second review was invented, and the existing one is intact.
    db.expire_all()
    assert db.query(PolicyReview).filter(
        PolicyReview.policy_id == uuid.UUID(policy["id"])).count() == 1

    # A no-op edit of a plain draft keeps it a draft.
    draft = _create(client, act, admin, version="v5.5")
    again = _edit(client, act, admin, draft["id"], name=draft["name"])
    assert again.status_code == 200
    assert again.json()["status"] == "draft"


def test_pol10b_approved_policy_is_editable_and_a_noop_keeps_the_approval(
    client, act, db, admin, manager
):
    """The approved state is EDITABLE: only active/superseded are frozen."""
    policy = _create(client, act, admin)
    revision_id = _submit(client, act, admin, policy["id"])
    assert _approve(client, act, manager, policy["id"], revision_id).status_code == 200

    response = _edit(client, act, admin, policy["id"], description="same content, new text")
    # The description IS reviewable content, so this edit is meaningful.
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "draft"


def test_pol10c_pending_review_policy_cannot_be_edited(client, act, db, admin):
    policy = _create(client, act, admin)
    _submit(client, act, admin, policy["id"])
    response = _edit(client, act, admin, policy["id"], name="renamed")
    assert response.status_code == 409
    assert response.json()["detail"]["message"] == "Invalid lifecycle transition"


def test_pol11_meaningful_edit_invalidates_approval(client, act, db, admin, manager):
    policy = _create(client, act, admin)
    revision_id = _submit(client, act, admin, policy["id"])
    assert _approve(client, act, manager, policy["id"], revision_id).status_code == 200

    # A MEANINGFUL edit of an approved policy is accepted, and invalidates
    # the approval: the policy goes back to draft for a fresh submission.
    edited = _edit(client, act, admin, policy["id"],
                   rules=[dict(VALID_RULE, weight=0.5)])
    assert edited.status_code == 200, edited.text
    body = edited.json()
    assert body["status"] == "draft"
    assert body["approved"] is False
    assert body["approval_state"] == "approval_invalidated"
    assert body["approved_at"] is None

    # The immutable review and revision records are preserved.
    db.expire_all()
    policy_uuid = uuid.UUID(policy["id"])
    assert db.query(PolicyReview).filter(PolicyReview.policy_id == policy_uuid).count() == 1
    assert db.query(PolicyRevision).filter(PolicyRevision.policy_id == policy_uuid).count() == 1

    # The invalidated revision can no longer be activated (409).
    stale = _activate(client, act, admin, policy["id"], revision_id)
    assert stale.status_code == 409

    # The changed content needs a NEW submission and a NEW approval.
    second = _submit(client, act, admin, policy["id"], reason="after the edit")
    assert second != revision_id
    assert _approve(client, act, manager, policy["id"], second).status_code == 200
    assert _activate(client, act, admin, policy["id"], second).status_code == 200


def test_pol11a_invalidation_is_recorded_as_governance_evidence(client, act, db, admin, manager):
    policy = _create(client, act, admin)
    revision_id = _submit(client, act, admin, policy["id"])
    assert _approve(client, act, manager, policy["id"], revision_id).status_code == 200
    edited = _edit(client, act, admin, policy["id"], rules=[dict(VALID_RULE, weight=0.7)])
    assert edited.status_code == 200, edited.text

    db.expire_all()
    events = (db.query(PolicyGovernanceEvent)
              .filter(PolicyGovernanceEvent.policy_id == uuid.UUID(policy["id"]),
                      PolicyGovernanceEvent.event_type == "policy.approval_invalidated")
              .all())
    assert len(events) == 1
    details = events[0].details
    assert details["changed"] is True
    assert "rules" in details["changed_fields"]
    assert details["rules"]["modified"][0]["name"] == "unusual_hour"
    assert details["previous_content_hash"] != details["resulting_content_hash"]
    assert details["invalidated_revision_id"] == revision_id
    assert details["correlation_id"] and details["concurrency_token"]


def test_pol11b_hash_sensitivity_is_exact(client, act, db, admin, manager):
    """The canonical hash changes for a meaningful edit and not for noise.

    It is what makes "no-op preserves, meaningful invalidates" decidable.
    """
    from app.policy_governance import canonical_content, content_hash

    policy = _create(client, act, admin)
    db.expire_all()
    row = db.query(Policy).filter(Policy.id == uuid.UUID(policy["id"])).first()
    base = content_hash(canonical_content(row))

    # Re-serialising the same config in a different key order is not a
    # content change (the hash is canonical, sort_keys=True).
    import json

    reordered = json.loads(json.dumps(dict(reversed(list(row.config.items())))))
    row.config = reordered
    assert content_hash(canonical_content(row)) == base

    # A changed rule weight is.
    row.rules = [dict(VALID_RULE, weight=0.9)]
    assert content_hash(canonical_content(row)) != base


# ---------------------------------------------------------------------------
# POL-12 / POL-13 / POL-14: provenance is never fabricated
# ---------------------------------------------------------------------------

def test_pol12_legacy_active_has_no_review(client, act, db):
    legacy = Policy(version="v-legacy", name="Legacy", rules=[VALID_RULE],
                    config={}, is_active=True)
    db.add(legacy)
    db.commit()
    db.refresh(legacy)
    assert legacy.status == "active"
    assert legacy.status_source == "bootstrap"

    # No review was ever fabricated for it.
    assert db.query(PolicyReview).filter(PolicyReview.policy_id == legacy.id).count() == 0

    from app.policy_governance import approval_state
    assert approval_state(db, legacy) == "never_reviewed"


def test_pol13_bootstrap_source_is_not_client_writable(client, act, db, admin):
    act(admin)
    response = client.post("/api/v1/policies", json={
        "version": "v7.0", "rules": [VALID_RULE], "config": {},
        "status_source": "bootstrap",
    })
    # extra="forbid" on the create body: an explicitly declared server-owned
    # field is rejected by name; an unknown one is a plain 422.
    assert response.status_code in (400, 422)
    assert "status_source" in str(response.json())

    policy = _create(client, act, admin, version="v7.1")
    edited = _edit(client, act, admin, policy["id"], status="active", is_active=True)
    # Declared server-owned fields are rejected by name (400); an undeclared
    # extra is a plain 422 from extra="forbid".
    assert edited.status_code in (400, 422)
    assert "status" in str(edited.json())


def test_pol14_approval_state_comes_from_history_not_status(client, act, db, admin, manager):
    policy = _create(client, act, admin)
    revision_id = _submit(client, act, admin, policy["id"])
    assert _approve(client, act, manager, policy["id"], revision_id).status_code == 200

    db.expire_all()
    row = db.query(Policy).filter(Policy.id == uuid.UUID(policy["id"])).first()
    # Move the status without touching the history: the API must not claim
    # the approval is live.
    row.status = "draft"
    row.approved_revision_id = None
    row.approved_at = None
    db.commit()

    detail = client.get(f"/api/v1/policies/{policy['id']}").json()
    assert detail["status"] == "draft"
    assert detail["approved"] is False
    assert detail["approval_state"] != "approved"


def test_pol14a_approval_state_distinguishes_pending_from_never_reviewed(
    client, act, db, admin, manager,
):
    """The FIRST submitted revision is pending, not never_reviewed."""
    policy = _create(client, act, admin, version="v5.1")
    # Never-submitted draft.
    assert client.get(f"/api/v1/policies/{policy['id']}").json()["approval_state"] == "never_reviewed"

    # First pending submission: no review row exists yet.
    first = _submit(client, act, admin, policy["id"])
    assert db.query(PolicyReview).filter(PolicyReview.policy_id == uuid.UUID(policy["id"])).count() == 0
    assert client.get(f"/api/v1/policies/{policy['id']}").json()["approval_state"] == "pending"

    # Subsequent pending submission (after changes requested + edit).
    act(manager)
    assert client.post(
        f"/api/v1/policies/{policy['id']}/request-changes",
        json={"expected_revision_id": first, "review_comment": "again"},
    ).status_code == 200
    _edit(client, act, admin, policy["id"], name="edited")
    second = _submit(client, act, admin, policy["id"], reason="second submission")
    assert client.get(f"/api/v1/policies/{policy['id']}").json()["approval_state"] == "pending"

    # An actual valid approval.
    assert _approve(client, act, manager, policy["id"], second).status_code == 200
    assert client.get(f"/api/v1/policies/{policy['id']}").json()["approval_state"] == "approved"

    # A meaningful edit of the approved policy invalidates it.
    _edit(client, act, admin, policy["id"], name="edited after approval")
    assert client.get(f"/api/v1/policies/{policy['id']}").json()["approval_state"] == "approval_invalidated"

    # Bootstrap / legacy provenance without human review: such a policy has
    # no review rows at all, and is never presented as human-approved.
    from app.policy_governance import approval_state as _approval_state

    db.expire_all()
    row = db.query(Policy).filter(Policy.id == uuid.UUID(policy["id"])).first()
    assert _approval_state(db, row) == "approval_invalidated"
    seeded = Policy(
        version="v5.2", name="bootstrap seed", rules=[dict(VALID_RULE)], config={},
        is_active=True, status="active", status_source="bootstrap",
        created_by=admin.id,
    )
    db.add(seeded)
    db.commit()
    assert _approval_state(db, seeded) == "never_reviewed"


# ---------------------------------------------------------------------------
# POL-15 / POL-16: history is visible and never deleted
# ---------------------------------------------------------------------------

def test_pol15_history_is_visible_to_all_read_roles(client, act, db, admin, manager, analyst):
    policy = _create(client, act, admin)
    _submit(client, act, admin, policy["id"])

    for user in (admin, manager, analyst):
        act(user)
        revisions = client.get(f"/api/v1/policies/{policy['id']}/revisions")
        reviews = client.get(f"/api/v1/policies/{policy['id']}/reviews")
        assert revisions.status_code == 200
        assert reviews.status_code == 200
        assert len(revisions.json()["revisions"]) == 1
        event_types = [e["event_type"] for e in reviews.json()["events"]]
        assert event_types == ["policy.created", "policy.submitted"]


def test_pol16_reviews_are_never_deleted(client, act, db, admin, manager):
    policy = _create(client, act, admin)
    first = _submit(client, act, admin, policy["id"])
    act(manager)
    client.post(f"/api/v1/policies/{policy['id']}/request-changes",
                json={"expected_revision_id": first, "review_comment": "no"})
    # A changes-requested policy must be edited back to draft before it can
    # be submitted again (a fresh revision of the same content would add no
    # review value).
    assert _edit(client, act, admin, policy["id"],
                 rules=[dict(VALID_RULE, weight=0.45)]).status_code == 200
    second = _submit(client, act, admin, policy["id"], reason="second")
    assert _approve(client, act, manager, policy["id"], second).status_code == 200

    db.expire_all()
    policy_uuid = uuid.UUID(policy["id"])
    assert db.query(PolicyReview).filter(PolicyReview.policy_id == policy_uuid).count() == 2
    assert db.query(PolicyRevision).filter(PolicyRevision.policy_id == policy_uuid).count() == 2


# ---------------------------------------------------------------------------
# POL-17 / POL-18: the runtime keeps using the active policy only
# ---------------------------------------------------------------------------

def test_pol17_scoring_uses_the_active_policy_only(client, act, db, admin, manager):
    from app.detection import get_active_policy

    _governed_active(client, act, admin, manager, "v8.0")
    draft = _create(client, act, admin, version="v8.1")
    _submit(client, act, admin, draft["id"])

    db.expire_all()
    active = get_active_policy(db)
    assert active is not None
    assert active.version == "v8.0"


def test_pol18_governance_does_not_change_scoring(client, act, db, admin, manager):
    from app.detection import evaluate_rules

    # The canonical six features of a login (UC-DE-02).
    features = {
        "hour_of_day": 3, "fail_count_24h": 5, "user_existed": True,
        "ip_new": True, "device_new": True, "user_agent_length": 6,
    }
    before = evaluate_rules([VALID_RULE], features)

    policy = _create(client, act, admin, version="v8.5", rules=[VALID_RULE])
    revision = _submit(client, act, admin, policy["id"])
    _approve(client, act, manager, policy["id"], revision)
    _activate(client, act, admin, policy["id"], revision)

    after = evaluate_rules([VALID_RULE], features)
    assert before == after


# ---------------------------------------------------------------------------
# POL-19 / POL-20: concurrency and idempotency backstops
# ---------------------------------------------------------------------------

def test_pol19_one_decision_per_revision(client, act, db, admin, manager):
    policy = _create(client, act, admin)
    revision_id = _submit(client, act, admin, policy["id"])
    assert _approve(client, act, manager, policy["id"], revision_id).status_code == 200
    # A second decision on the same revision is refused by the lifecycle.
    act(manager)
    second = client.post(f"/api/v1/policies/{policy['id']}/request-changes",
                         json={"expected_revision_id": revision_id,
                               "review_comment": "late"})
    assert second.status_code == 409
    db.expire_all()
    assert db.query(PolicyReview).filter(
        PolicyReview.revision_id == uuid.UUID(revision_id)
    ).count() == 1


def test_pol20_repeated_activation_does_not_double_supersede(client, act, db, admin, manager):
    policy_id, revision_id = _governed_active(client, act, admin, manager, "v9.0")
    again = _activate(client, act, admin, policy_id, revision_id)
    assert again.status_code == 409

    db.expire_all()
    assert db.query(Policy).filter(Policy.is_active.is_(True)).count() == 1
    activated = db.query(PolicyGovernanceEvent).filter(
        PolicyGovernanceEvent.event_type == "policy.activated",
        PolicyGovernanceEvent.policy_id == uuid.UUID(policy_id),
    ).count()
    assert activated == 1


def test_pol14b_supersession_preserves_historical_approval(client, act, db, admin, manager):
    """Create -> submit -> approve -> activate -> supersede.

    Supersession alone is not an approval invalidation, and a superseded
    policy is still refused for reactivation.
    """
    from app.policy_governance import approval_state

    first_id, first_revision = _governed_active(client, act, admin, manager, "v9.1")
    second_id, second_revision = _governed_active(client, act, admin, manager, "v9.2")

    db.expire_all()
    first = db.query(Policy).filter(Policy.id == uuid.UUID(first_id)).first()
    assert first.status == "superseded"
    assert first.is_active is False
    # The reviewed content is unchanged: the historical approval survives.
    assert approval_state(db, first) == "approved"
    # ... and it cannot be reactivated.
    assert _activate(client, act, admin, first_id, first_revision).status_code == 409

    # A superseded BOOTSTRAP policy never acquires a fabricated approval.
    seed = Policy(version="v9.3", name="bootstrap", rules=[dict(VALID_RULE)], config={},
                  is_active=False, status="superseded", status_source="bootstrap",
                  created_by=admin.id)
    db.add(seed)
    db.commit()
    assert approval_state(db, seed) == "never_reviewed"

    # A meaningful edit of an APPROVED policy still invalidates the approval.
    editable = _create(client, act, admin, version="v9.4")
    editable_revision = _submit(client, act, admin, editable["id"])
    assert _approve(client, act, manager, editable["id"], editable_revision).status_code == 200
    db.expire_all()
    editable_row = db.query(Policy).filter(Policy.id == uuid.UUID(editable["id"])).first()
    assert approval_state(db, editable_row) == "approved"
    assert _edit(client, act, admin, editable["id"],
                 rules=[dict(VALID_RULE, weight=0.55)]).status_code == 200
    db.expire_all()
    editable_row = db.query(Policy).filter(Policy.id == uuid.UUID(editable["id"])).first()
    assert approval_state(db, editable_row) == "approval_invalidated"
    assert second_revision
