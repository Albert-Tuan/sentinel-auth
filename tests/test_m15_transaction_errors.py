"""M15 final gate - the governance transaction error boundary.

The commit of every governance mutation is classified by the ACTUAL database
error (SQLSTATE), never by the exception class alone:

* an expected concurrency conflict -> 409;
* an unexpected database or infrastructure failure -> a safe 5xx that exposes
  no SQL, no credentials and no exception details;
* a failure after the supersede/activate writes but before the COMMIT leaves
  no false activation or supersession evidence.

These tests inject the failures at the real commit boundary of the production
functions; they do not re-implement the lifecycle.
"""
from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError

from tests import owned_postgres


@pytest.fixture(scope="module")
def owned():
    """One owned, disposable Detection database for the whole module."""
    from pathlib import Path

    from sqlalchemy import create_engine

    database = owned_postgres.create_owned_database("the M15 transaction error boundary")
    schema = (
        Path(__file__).resolve().parent.parent
        / "infra/postgres/schema-detection-v3.4.sql"
    ).read_text()
    engine = create_engine(database.url, pool_size=10, max_overflow=10, pool_pre_ping=True)
    with engine.begin() as conn:
        conn.execute(text(schema))
    try:
        yield database, engine
    finally:
        engine.dispose()
        owned_postgres.drop_owned_database(database)


@pytest.fixture()
def engine(owned):
    return owned[1]


@pytest.fixture()
def maker(engine):
    from sqlalchemy.orm import sessionmaker

    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


@pytest.fixture(autouse=True)
def _clean(engine):
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM policy_governance_events"))
        conn.execute(text("DELETE FROM policy_reviews"))
        conn.execute(text("DELETE FROM policy_revisions"))
        conn.execute(text("DELETE FROM policies"))
    yield


RULE = {"name": "unusual_hour", "field": "hour_of_day", "operator": "not_between",
        "value": [7, 22], "weight": 0.3, "score": 0.8, "enabled": True}


def _admin():
    from app.authz import AuthContext
    from app.models import User

    actor = User(id=uuid.uuid4(), username=f"a{uuid.uuid4().hex[:8]}",
                 password_hash="x", status="active")
    return AuthContext(request=None, session=None, user=actor,
                       roles=frozenset({"SECURITY_ADMIN"}))


def _manager():
    from app.authz import AuthContext
    from app.models import User

    actor = User(id=uuid.uuid4(), username=f"m{uuid.uuid4().hex[:8]}",
                 password_hash="x", status="active")
    return AuthContext(request=None, session=None, user=actor,
                       roles=frozenset({"SECURITY_MANAGER"}))


def _seed(maker, ctx, active=False):
    from app.models import Policy

    session = maker()
    try:
        policy = Policy(
            version=f"v{uuid.uuid4().int % 10 ** 12}", name="error boundary",
            rules=[dict(RULE)], config={}, is_active=active,
            status="active" if active else "draft", status_source="lifecycle",
            created_by=ctx.user.id,
        )
        session.add(policy)
        session.commit()
        return str(policy.id)
    finally:
        session.close()


def _approved(maker, admin):
    """A governed policy in the 'approved' state, through the production paths."""
    from app.policy_governance import _review_policy, submit_policy
    from app.schemas import PolicyReviewRequest, PolicySubmitRequest
    from app.models import Policy

    policy_id = _seed(maker, admin)
    session = maker()
    try:
        policy = session.query(Policy).filter_by(id=uuid.UUID(policy_id)).first()
        result = asyncio.run(submit_policy(
            uuid.UUID(policy_id),
            body=PolicySubmitRequest(change_reason="error boundary",
                                     expected_updated_at=policy.updated_at),
            ctx=admin, db=session, core_db=None,
        ))
        revision_id = result["current_revision"]["id"]
    finally:
        session.close()
    session = maker()
    try:
        _review_policy(
            policy_id=uuid.UUID(policy_id),
            body=PolicyReviewRequest(expected_revision_id=uuid.UUID(revision_id)),
            ctx=_manager(), db=session, core_db=None, decision="approved",
        )
    finally:
        session.close()
    return policy_id, revision_id


def _activate(policy_id, revision_id, ctx, maker):
    from app.policy_governance import activate_policy
    from app.schemas import PolicyActivateRequest

    session = maker()
    try:
        return asyncio.run(activate_policy(
            uuid.UUID(policy_id),
            body=PolicyActivateRequest(expected_revision_id=uuid.UUID(revision_id)),
            ctx=ctx, db=session, core_db=None,
        ))
    finally:
        session.close()


def _unique_conflict(constraint: str = "uq_policy_revisions_number") -> IntegrityError:
    """An IntegrityError carrying a REAL unique_violation SQLSTATE (23505)."""
    return IntegrityError("INSERT ...", {}, _FakePgError("23505", constraint))


def _check_violation(constraint: str = "chk_policies_status") -> IntegrityError:
    """A REAL check_violation SQLSTATE (23514): never a concurrency conflict."""
    return IntegrityError("UPDATE ...", {}, _FakePgError("23514", constraint))


class _FakePgError(Exception):
    def __init__(self, sqlstate, constraint=None):
        super().__init__("the database rejected the statement")
        self.sqlstate = sqlstate
        self.pgcode = sqlstate
        self.constraint_name = constraint

        class _Diag:
            def __init__(self, name, code):
                self.constraint_name = name
                self.pgcode = code

        self.diag = _Diag(constraint, sqlstate)


class _FakeOperational(Exception):
    def __init__(self):
        super().__init__("connection to server was lost")


def _broken_commit(monkeypatch, governance, exc):
    def _failing_commit(self):
        raise exc

    monkeypatch.setattr(governance.OrmSession, "commit", _failing_commit)


# ---------------------------------------------------------------------------
# 1. An expected unique conflict -> 409
# ---------------------------------------------------------------------------

def test_an_expected_unique_conflict_is_a_409(maker, engine, monkeypatch):
    from fastapi import HTTPException
    import app.policy_governance as governance

    admin = _admin()
    policy_id = _seed(maker, admin)
    _broken_commit(monkeypatch, governance, _unique_conflict())

    from app.schemas import PolicySubmitRequest
    from app.models import Policy

    session = maker()
    try:
        policy = session.query(Policy).filter_by(id=uuid.UUID(policy_id)).first()
        with pytest.raises(HTTPException) as exc:
            asyncio.run(governance.submit_policy(
                uuid.UUID(policy_id),
                body=PolicySubmitRequest(change_reason="conflict",
                                         expected_updated_at=policy.updated_at),
                ctx=admin, db=session, core_db=None,
            ))
    finally:
        session.close()
    assert exc.value.status_code == 409
    # Nothing durable was written: the transaction rolled back.
    assert engine.connect().execute(text("SELECT count(*) FROM policy_revisions")).scalar() == 0
    assert engine.connect().execute(
        text("SELECT status FROM policies WHERE id = :p"), {"p": uuid.UUID(policy_id)}).scalar() == "draft"


# ---------------------------------------------------------------------------
# 2. An unexpected database failure -> a safe 5xx
# ---------------------------------------------------------------------------

def test_an_unexpected_database_failure_is_a_safe_5xx(maker, engine, monkeypatch):
    from fastapi import HTTPException
    import app.policy_governance as governance

    admin = _admin()
    policy_id = _seed(maker, admin)
    _broken_commit(monkeypatch, governance,
                   OperationalError("COMMIT", {}, _FakeOperational()))

    from app.schemas import PolicySubmitRequest
    from app.models import Policy

    session = maker()
    try:
        policy = session.query(Policy).filter_by(id=uuid.UUID(policy_id)).first()
        with pytest.raises(HTTPException) as exc:
            asyncio.run(governance.submit_policy(
                uuid.UUID(policy_id),
                body=PolicySubmitRequest(change_reason="infrastructure",
                                         expected_updated_at=policy.updated_at),
                ctx=admin, db=session, core_db=None,
            ))
    finally:
        session.close()
    assert exc.value.status_code == 500
    assert exc.value.status_code >= 500
    body = str(exc.value.detail)
    # No SQL, no credentials, no exception details.
    for leak in ("SELECT", "INSERT", "COMMIT", "password", "connection to server",
                 "OperationalError"):
        assert leak not in body, (leak, body)


# ---------------------------------------------------------------------------
# 3. A failure AFTER superseding the previous policy but BEFORE the commit
# 4. No false activation or supersession evidence after the rollback
# ---------------------------------------------------------------------------

def test_a_failure_after_the_supersede_writes_leaves_no_false_evidence(
    maker, engine, monkeypatch,
):
    from fastapi import HTTPException
    import app.policy_governance as governance

    admin = _admin()
    previous_policy, previous_revision = _approved(maker, admin)
    _activate(previous_policy, previous_revision, admin, maker)
    policy_id, revision_id = _approved(maker, admin)

    before = {
        "superseded": engine.connect().execute(text(
            "SELECT count(*) FROM policy_governance_events "
            "WHERE event_type = 'policy.superseded'")).scalar(),
        "activated": engine.connect().execute(text(
            "SELECT count(*) FROM policy_governance_events "
            "WHERE event_type = 'policy.activated'")).scalar(),
    }
    assert before == {"superseded": 0, "activated": 1}, before

    # Fail at the COMMIT -- after the supersede + activate writes were flushed.
    _broken_commit(monkeypatch, governance,
                   OperationalError("COMMIT", {}, _FakeOperational()))

    with pytest.raises(HTTPException) as exc:
        _activate(policy_id, revision_id, admin, maker)
    assert exc.value.status_code == 500

    # The previous policy is still the only active one.
    active = engine.connect().execute(text("SELECT id FROM policies WHERE is_active")).fetchall()
    assert len(active) == 1 and str(active[0][0]) == previous_policy
    # ... the target did not become active ...
    row = engine.connect().execute(
        text("SELECT status, is_active FROM policies WHERE id = :p"),
        {"p": uuid.UUID(policy_id)}).fetchone()
    assert row == ("approved", False)
    # ... and no supersession/activation event was added by the failed attempt.
    after = {
        "superseded": engine.connect().execute(text(
            "SELECT count(*) FROM policy_governance_events "
            "WHERE event_type = 'policy.superseded'")).scalar(),
        "activated": engine.connect().execute(text(
            "SELECT count(*) FROM policy_governance_events "
            "WHERE event_type = 'policy.activated'")).scalar(),
    }
    assert after == before
    # The previous policy's superseded_at was not persisted either.
    assert engine.connect().execute(
        text("SELECT superseded_at FROM policies WHERE id = :p"),
        {"p": uuid.UUID(previous_policy)}).scalar() is None


# ---------------------------------------------------------------------------
# Task 1 (residual): the create flush, the edit failure, the misclassification
# ---------------------------------------------------------------------------

def test_a_duplicate_version_at_create_flush_is_a_409(maker, engine, monkeypatch):
    from fastapi import HTTPException
    import app.detection as detection
    from app.schemas import PolicyCreateRequest

    admin = _admin()
    session = maker()
    try:
        # The pre-check SELECT passes; the flush hits the unique constraint.
        monkeypatch.setattr(session, "flush",
                            lambda *a, **k: (_ for _ in ()).throw(_unique_conflict("policies_version_key")))
        with pytest.raises(HTTPException) as exc:
            asyncio.run(detection.create_policy(
                body=PolicyCreateRequest(version=f"v{uuid.uuid4().int % 10 ** 12}",
                                         name="flush race", rules=[dict(RULE)]),
                ctx=admin, db=session, core_db=None,
            ))
    finally:
        session.close()
    assert exc.value.status_code == 409
    assert engine.connect().execute(text("SELECT count(*) FROM policies")).scalar() == 0
    assert engine.connect().execute(
        text("SELECT count(*) FROM policy_governance_events")).scalar() == 0


def test_an_unexpected_edit_database_failure_is_a_safe_5xx(maker, engine, monkeypatch):
    from fastapi import HTTPException
    import app.detection as detection
    from app.schemas import PolicyUpdateRequest
    from app.models import Policy

    admin = _admin()
    policy_id = _seed(maker, admin)
    session = maker()
    try:
        policy = session.query(Policy).filter_by(id=uuid.UUID(policy_id)).first()
        token = policy.updated_at
        monkeypatch.setattr(session, "commit",
                            lambda *a, **k: (_ for _ in ()).throw(_check_violation()))
        with pytest.raises(HTTPException) as exc:
            asyncio.run(detection.edit_policy(
                uuid.UUID(policy_id),
                body=PolicyUpdateRequest(expected_updated_at=token, name="unexpected"),
                ctx=admin, db=session, core_db=None,
            ))
    finally:
        session.close()
    assert exc.value.status_code == 500
    body = str(exc.value.detail)
    for leak in ("UPDATE", "INSERT", "chk_policies_status", "IntegrityError"):
        assert leak not in body, (leak, body)
    # The edit was rolled back: nothing durable changed.
    assert engine.connect().execute(
        text("SELECT name FROM policies WHERE id = :p"), {"p": uuid.UUID(policy_id)}).scalar() != "unexpected"


def test_an_unexpected_constraint_violation_is_not_a_concurrency_conflict(
    maker, engine, monkeypatch,
):
    """A CHECK violation with a 23514 SQLSTATE is a 5xx, not a 409."""
    from fastapi import HTTPException
    import app.policy_governance as governance
    from app.schemas import PolicySubmitRequest
    from app.models import Policy

    admin = _admin()
    policy_id = _seed(maker, admin)
    _broken_commit(monkeypatch, governance, _check_violation())
    session = maker()
    try:
        policy = session.query(Policy).filter_by(id=uuid.UUID(policy_id)).first()
        with pytest.raises(HTTPException) as exc:
            asyncio.run(governance.submit_policy(
                uuid.UUID(policy_id),
                body=PolicySubmitRequest(change_reason="check",
                                         expected_updated_at=policy.updated_at),
                ctx=admin, db=session, core_db=None,
            ))
    finally:
        session.close()
    assert exc.value.status_code == 500
    # And a unique violation of a constraint this operation does NOT expect
    # is not a concurrency conflict either.
    from app.policy_governance import _is_expected_conflict

    assert _is_expected_conflict(_unique_conflict("some_other_unique_key"),
                                 ["uq_policy_revisions_number"]) is False
    assert _is_expected_conflict(_unique_conflict("uq_policy_revisions_number"),
                                 ["uq_policy_revisions_number"]) is True
    assert _is_expected_conflict(_unique_conflict("policies_version_key")) is False


def test_a_submit_flush_failure_rolls_back_without_false_evidence(maker, engine, monkeypatch):
    from fastapi import HTTPException
    import app.policy_governance as governance
    from app.schemas import PolicySubmitRequest
    from app.models import Policy

    admin = _admin()
    policy_id = _seed(maker, admin)
    session = maker()
    try:
        policy = session.query(Policy).filter_by(id=uuid.UUID(policy_id)).first()
        original_flush = session.flush

        def _failing_flush(*args, **kwargs):
            raise _unique_conflict("uq_policy_revisions_number")

        monkeypatch.setattr(session, "flush", _failing_flush)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(governance.submit_policy(
                uuid.UUID(policy_id),
                body=PolicySubmitRequest(change_reason="flush", expected_updated_at=policy.updated_at),
                ctx=admin, db=session, core_db=None,
            ))
        monkeypatch.setattr(session, "flush", original_flush)
    finally:
        session.close()
    assert exc.value.status_code == 409
    # No revision, no submitted event, the policy is still a draft.
    assert engine.connect().execute(text("SELECT count(*) FROM policy_revisions")).scalar() == 0
    assert engine.connect().execute(text(
        "SELECT count(*) FROM policy_governance_events WHERE event_type = 'policy.submitted'"
    )).scalar() == 0
    assert engine.connect().execute(
        text("SELECT status FROM policies WHERE id = :p"), {"p": uuid.UUID(policy_id)}).scalar() == "draft"


# ---------------------------------------------------------------------------
# Task 3 (residual): the event id in the audit log, after create and edit
# ---------------------------------------------------------------------------

class _BrokenCore:
    def __getattr__(self, name):
        raise RuntimeError("core is down")


def test_a_core_audit_failure_after_create_logs_the_event_id(maker, engine, caplog):
    import app.detection as detection
    from app.schemas import PolicyCreateRequest

    version = f"v{uuid.uuid4().int % 10 ** 12}"
    session = maker()
    try:
        with caplog.at_level("ERROR"):
            asyncio.run(detection.create_policy(
                body=PolicyCreateRequest(version=version, name="create audit",
                                         rules=[dict(RULE)]),
                ctx=_admin(), db=session, core_db=_BrokenCore(),
            ))
    finally:
        session.close()
    # The Detection mutation is committed.
    assert engine.connect().execute(
        text("SELECT count(*) FROM policies WHERE version = :v"), {"v": version}).scalar() == 1
    event_id, correlation = engine.connect().execute(text(
        "SELECT id, details->>'correlation_id' FROM policy_governance_events "
        "WHERE event_type = 'policy.created'"
    )).fetchone()
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "cross-context audit failed" in logged
    assert str(event_id) in logged
    assert correlation in logged
    assert "action=policy.create" in logged


def test_a_core_audit_failure_after_edit_logs_the_event_id(maker, engine, caplog):
    import app.detection as detection
    from app.schemas import PolicyUpdateRequest
    from app.models import Policy

    admin = _admin()
    policy_id = _seed(maker, admin)
    session = maker()
    try:
        policy = session.query(Policy).filter_by(id=uuid.UUID(policy_id)).first()
        with caplog.at_level("ERROR"):
            asyncio.run(detection.edit_policy(
                uuid.UUID(policy_id),
                body=PolicyUpdateRequest(expected_updated_at=policy.updated_at,
                                         name="edited with a broken audit"),
                ctx=admin, db=session, core_db=_BrokenCore(),
            ))
    finally:
        session.close()
    # The edit is committed.
    assert engine.connect().execute(
        text("SELECT name FROM policies WHERE id = :p"),
        {"p": uuid.UUID(policy_id)}).scalar() == "edited with a broken audit"
    event_id, correlation = engine.connect().execute(text(
        "SELECT id, details->>'correlation_id' FROM policy_governance_events "
        "WHERE event_type = 'policy.edited'"
    )).fetchone()
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "cross-context audit failed" in logged
    assert str(event_id) in logged
    assert correlation in logged
    assert "action=policy.edit" in logged


# ---------------------------------------------------------------------------
# Final alignment: the create flush and the edit retryable conflicts
# ---------------------------------------------------------------------------

class _FakeSerialization(Exception):
    """A serialization failure, as psycopg2 wraps it in an OperationalError."""

    def __init__(self, sqlstate="40001"):
        super().__init__("could not serialize access due to concurrent update")
        self.sqlstate = sqlstate
        self.pgcode = sqlstate

        class _Diag:
            def __init__(self, code):
                self.constraint_name = None
                self.pgcode = code

        self.diag = _Diag(sqlstate)


def test_an_unexpected_create_flush_failure_is_a_safe_5xx(maker, engine, monkeypatch):
    from fastapi import HTTPException
    import app.detection as detection
    from app.schemas import PolicyCreateRequest

    session = maker()
    try:
        monkeypatch.setattr(
            session, "flush",
            lambda *a, **k: (_ for _ in ()).throw(_check_violation("chk_policies_status")),
        )
        with pytest.raises(HTTPException) as exc:
            asyncio.run(detection.create_policy(
                body=PolicyCreateRequest(version=f"v{uuid.uuid4().int % 10 ** 12}",
                                         name="bad flush", rules=[dict(RULE)]),
                ctx=_admin(), db=session, core_db=None,
            ))
    finally:
        session.close()
    assert exc.value.status_code == 500
    assert "chk_policies_status" not in str(exc.value.detail)
    assert engine.connect().execute(text("SELECT count(*) FROM policies")).scalar() == 0
    assert engine.connect().execute(
        text("SELECT count(*) FROM policy_governance_events")).scalar() == 0


def test_an_unexpected_create_unique_constraint_is_a_safe_5xx(maker, engine, monkeypatch):
    from fastapi import HTTPException
    import app.detection as detection
    from app.schemas import PolicyCreateRequest

    session = maker()
    try:
        monkeypatch.setattr(
            session, "flush",
            lambda *a, **k: (_ for _ in ()).throw(_unique_conflict("some_other_unique_key")),
        )
        with pytest.raises(HTTPException) as exc:
            asyncio.run(detection.create_policy(
                body=PolicyCreateRequest(version=f"v{uuid.uuid4().int % 10 ** 12}",
                                         name="other unique", rules=[dict(RULE)]),
                ctx=_admin(), db=session, core_db=None,
            ))
    finally:
        session.close()
    assert exc.value.status_code == 500
    assert engine.connect().execute(
        text("SELECT count(*) FROM policy_governance_events")).scalar() == 0


def test_an_edit_serialization_failure_is_a_retryable_409(maker, engine, monkeypatch):
    from fastapi import HTTPException
    import app.detection as detection
    from app.schemas import PolicyUpdateRequest
    from app.models import Policy
    from sqlalchemy.exc import OperationalError

    admin = _admin()
    policy_id = _seed(maker, admin)
    session = maker()
    try:
        policy = session.query(Policy).filter_by(id=uuid.UUID(policy_id)).first()
        monkeypatch.setattr(session, "commit", lambda *a, **k: (_ for _ in ()).throw(
            OperationalError("COMMIT", {}, _FakeSerialization("40001"))))
        with pytest.raises(HTTPException) as exc:
            asyncio.run(detection.edit_policy(
                uuid.UUID(policy_id),
                body=PolicyUpdateRequest(expected_updated_at=policy.updated_at,
                                         name="serialization"),
                ctx=admin, db=session, core_db=None,
            ))
    finally:
        session.close()
    assert exc.value.status_code == 409
    assert "modified by someone else" in str(exc.value.detail).lower()
    assert engine.connect().execute(
        text("SELECT name FROM policies WHERE id = :p"), {"p": uuid.UUID(policy_id)}).scalar() != "serialization"


def test_an_edit_deadlock_failure_is_a_retryable_409(maker, engine, monkeypatch):
    from fastapi import HTTPException
    import app.detection as detection
    from app.schemas import PolicyUpdateRequest
    from app.models import Policy
    from sqlalchemy.exc import OperationalError

    admin = _admin()
    policy_id = _seed(maker, admin)
    session = maker()
    try:
        policy = session.query(Policy).filter_by(id=uuid.UUID(policy_id)).first()
        monkeypatch.setattr(session, "commit", lambda *a, **k: (_ for _ in ()).throw(
            OperationalError("COMMIT", {}, _FakeSerialization("40P01"))))
        with pytest.raises(HTTPException) as exc:
            asyncio.run(detection.edit_policy(
                uuid.UUID(policy_id),
                body=PolicyUpdateRequest(expected_updated_at=policy.updated_at,
                                         name="deadlock"),
                ctx=admin, db=session, core_db=None,
            ))
    finally:
        session.close()
    assert exc.value.status_code == 409
