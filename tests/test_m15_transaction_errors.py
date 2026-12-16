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


def _unique_conflict() -> IntegrityError:
    """An IntegrityError carrying a REAL unique_violation SQLSTATE (23505)."""
    return IntegrityError("INSERT ...", {}, _FakePgError("23505"))


class _FakePgError(Exception):
    def __init__(self, sqlstate):
        super().__init__("duplicate key value violates unique constraint")
        self.sqlstate = sqlstate
        self.pgcode = sqlstate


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
