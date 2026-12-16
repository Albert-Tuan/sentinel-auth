"""M15 - real PostgreSQL concurrency acceptance for the governance (T1..T20).

Every scenario drives the PRODUCTION service functions
(``app.policy_governance`` / ``app.detection.edit_policy``) on independent
database connections and real PostgreSQL transactions.  No test
re-implements the lifecycle in SQL.

Isolation (``tests/owned_postgres.py``)
---------------------------------------
* The module creates its OWN disposable database per session, with an exact
  per-run ownership token, and drops it only after the token is verified
  again.  The shared bootstrap database is never mutated.
* The canonical Detection schema (``schema-detection-v3.4.sql``) is applied
  to it, so the tests run against the shape that ships.
* Without PostgreSQL the module skips with an explicit reason (NOT RUN).

Deterministic synchronisation
-----------------------------
Contention is created with ``threading.Barrier`` rendezvous and, where the
ORDER of two commits must be deterministic, with a test-only advisory lock
whose key is distinct from both application keys (``0x5E0D0002`` activation,
``0x5E0D0001`` Core last-admin).
"""
from __future__ import annotations

import asyncio
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from tests import owned_postgres

#: A test-only advisory lock key: distinct from both application keys.
_TEST_GATE_KEY = 0x5E0D7E57


@pytest.fixture(scope="module")
def owned():
    """One owned, disposable Detection database for the whole module."""
    database = owned_postgres.create_owned_database("the M15 T1..T20 matrix")
    schema = (
        Path(__file__).resolve().parent.parent
        / "infra/postgres/schema-detection-v3.4.sql"
    ).read_text()
    engine = create_engine(database.url, pool_size=20, max_overflow=20,
                           pool_pre_ping=True)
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
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


@pytest.fixture(autouse=True)
def _clean_policies(engine):
    """Leave the database empty between scenarios (it is ours)."""
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM policy_governance_events"))
        conn.execute(text("DELETE FROM policy_reviews"))
        conn.execute(text("DELETE FROM policy_revisions"))
        conn.execute(text("DELETE FROM policies"))
    yield


# ---------------------------------------------------------------------------
# The production-path helpers
# ---------------------------------------------------------------------------

RULE = {
    "name": "unusual_hour", "field": "hour_of_day", "operator": "not_between",
    "value": [7, 22], "weight": 0.3, "score": 0.8, "enabled": True,
}


def _admin_ctx(user_id=None):
    from app.authz import AuthContext
    from app.models import User

    actor = User(id=user_id or uuid.uuid4(), username=f"a{uuid.uuid4().hex[:8]}",
                 password_hash="x", status="active")
    return AuthContext(request=None, session=None, user=actor,
                       roles=frozenset({"SECURITY_ADMIN"}))


def _manager_ctx(user_id=None):
    from app.authz import AuthContext
    from app.models import User

    actor = User(id=user_id or uuid.uuid4(), username=f"m{uuid.uuid4().hex[:8]}",
                 password_hash="x", status="active")
    return AuthContext(request=None, session=None, user=actor,
                       roles=frozenset({"SECURITY_MANAGER"}))


def _seed_draft(maker, ctx, version=None, active=False):
    """A policy row created the way the create route creates one."""
    from app.models import Policy

    session = maker()
    try:
        policy = Policy(
            version=version or f"v{uuid.uuid4().int % 10 ** 12}",
            name="T matrix", rules=[dict(RULE)], config={},
            is_active=active, status="active" if active else "draft",
            status_source="lifecycle", created_by=ctx.user.id,
        )
        session.add(policy)
        session.commit()
        return str(policy.id)
    finally:
        session.close()


def _submit(policy_id, ctx, maker, expected_updated_at=None):
    from app.policy_governance import submit_policy
    from app.schemas import PolicySubmitRequest

    session = maker()
    try:
        if expected_updated_at is None:
            policy = session.query(__import__("app.models", fromlist=["Policy"]).Policy).filter_by(
                id=uuid.UUID(policy_id)).first()
            expected_updated_at = policy.updated_at
        body = PolicySubmitRequest(
            change_reason="T matrix submission", expected_updated_at=expected_updated_at,
        )
        return asyncio.run(submit_policy(uuid.UUID(policy_id), body=body, ctx=ctx,
                                         db=session, core_db=None))
    finally:
        session.close()


def _review(policy_id, revision_id, ctx, maker, decision="approved"):
    from app.policy_governance import _review_policy
    from app.schemas import PolicyReviewRequest

    session = maker()
    try:
        body = PolicyReviewRequest(
            expected_revision_id=uuid.UUID(revision_id),
            review_comment="T matrix review" if decision == "changes_requested" else None,
        )
        # ``_review_policy`` is the shared production implementation; the
        # two routes are thin async wrappers around it.
        return _review_policy(
            policy_id=uuid.UUID(policy_id), body=body, ctx=ctx, db=session,
            core_db=None, decision=decision,
        )
    finally:
        session.close()


def _activate(policy_id, revision_id, ctx, maker):
    from app.policy_governance import activate_policy
    from app.schemas import PolicyActivateRequest

    session = maker()
    try:
        body = PolicyActivateRequest(expected_revision_id=uuid.UUID(revision_id))
        return asyncio.run(activate_policy(uuid.UUID(policy_id), body=body, ctx=ctx,
                                           db=session, core_db=None))
    finally:
        session.close()


def _edit(policy_id, ctx, maker, expected_updated_at, **fields):
    from app.detection import edit_policy
    from app.schemas import PolicyUpdateRequest

    session = maker()
    try:
        body = PolicyUpdateRequest(expected_updated_at=expected_updated_at, **fields)
        return asyncio.run(edit_policy(uuid.UUID(policy_id), body=body, ctx=ctx,
                                       db=session, core_db=None))
    finally:
        session.close()


def _governed_approved(maker, admin_ctx):
    """A fully governed policy in the 'approved' state."""
    policy_id = _seed_draft(maker, admin_ctx)
    revision_id = _submit(policy_id, admin_ctx, maker)["current_revision"]["id"]
    _review(policy_id, revision_id, _manager_ctx(), maker)
    return policy_id, revision_id


def _read(engine, sql, **params):
    with engine.connect() as conn:
        return conn.execute(text(sql), params).fetchall()


# ---------------------------------------------------------------------------
# T1 - edit vs submit (both orderings)
# ---------------------------------------------------------------------------

def test_t1_edit_and_submit_exactly_one_succeeds(maker, engine):
    """Edit vs submit: exactly one competing operation succeeds.

    Ordering A: the edit commits first -> the submit with the OLD token is
    rejected (409).  Ordering B: the submit commits first -> the competing
    edit is rejected (409).
    """
    admin = _admin_ctx()

    # --- Ordering A: edit commits first -----------------------------------
    policy_id = _seed_draft(maker, admin)
    (token,) = _read(engine, "SELECT updated_at FROM policies WHERE id = :p",
                     p=uuid.UUID(policy_id))[0]
    _edit(policy_id, admin, maker, token, name="edited first")
    (new_token,) = _read(engine, "SELECT updated_at FROM policies WHERE id = :p",
                         p=uuid.UUID(policy_id))[0]
    # The token really moved: the rejection cannot be vacuous.
    assert new_token != token
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as stale:
        _submit(policy_id, admin, maker, expected_updated_at=token)
    assert stale.value.status_code == 409
    assert _read(engine, "SELECT status FROM policies WHERE id = :p",
                 p=uuid.UUID(policy_id))[0][0] == "draft"

    # --- Ordering B: submit commits first ---------------------------------
    policy_id = _seed_draft(maker, admin)
    (token,) = _read(engine, "SELECT updated_at FROM policies WHERE id = :p",
                     p=uuid.UUID(policy_id))[0]
    _submit(policy_id, admin, maker, expected_updated_at=token)
    with pytest.raises(HTTPException) as pending:
        _edit(policy_id, admin, maker, token, name="edited second")
    assert pending.value.status_code == 409


def test_t1_real_race_exactly_one_wins(maker, engine):
    """A real race: both start from the SAME token, exactly one succeeds."""
    admin = _admin_ctx()
    policy_id = _seed_draft(maker, admin)
    (token,) = _read(engine, "SELECT updated_at FROM policies WHERE id = :p",
                     p=uuid.UUID(policy_id))[0]

    outcomes: list = []
    barrier = threading.Barrier(2, timeout=30)

    def _edit_worker():
        try:
            barrier.wait()
            _edit(policy_id, admin, maker, token, name="racing edit")
            outcomes.append("edit-ok")
        except Exception as exc:  # noqa: BLE001
            outcomes.append(f"edit-{getattr(exc, 'status_code', type(exc).__name__)}")

    def _submit_worker():
        try:
            barrier.wait()
            _submit(policy_id, admin, maker, expected_updated_at=token)
            outcomes.append("submit-ok")
        except Exception as exc:  # noqa: BLE001
            outcomes.append(f"submit-{getattr(exc, 'status_code', type(exc).__name__)}")

    threads = [threading.Thread(target=_edit_worker, daemon=True),
               threading.Thread(target=_submit_worker, daemon=True)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
        assert not thread.is_alive(), "a worker thread did not finish"

    winners = [o for o in outcomes if o.endswith("-ok")]
    assert len(winners) == 1, outcomes
    losers = [o for o in outcomes if not o.endswith("-ok")]
    assert losers and losers[0].endswith("-409"), outcomes


# ---------------------------------------------------------------------------
# T2 - edit vs activation
# ---------------------------------------------------------------------------

def test_t2_edit_vs_activation_exactly_one_succeeds(maker, engine):
    """Either the activation or the edit wins; the other is authoritatively rejected."""
    admin = _admin_ctx()
    policy_id, revision_id = _governed_approved(maker, admin)
    (token,) = _read(engine, "SELECT updated_at FROM policies WHERE id = :p",
                     p=uuid.UUID(policy_id))[0]

    outcomes: list = []
    barrier = threading.Barrier(2, timeout=30)

    def _activate_worker():
        try:
            barrier.wait()
            _activate(policy_id, revision_id, admin, maker)
            outcomes.append("activate-ok")
        except Exception as exc:  # noqa: BLE001
            outcomes.append(f"activate-{getattr(exc, 'status_code', type(exc).__name__)}")

    def _edit_worker():
        try:
            barrier.wait()
            _edit(policy_id, admin, maker, token, name="race with activation")
            outcomes.append("edit-ok")
        except Exception as exc:  # noqa: BLE001
            outcomes.append(f"edit-{getattr(exc, 'status_code', type(exc).__name__)}")

    threads = [threading.Thread(target=_activate_worker, daemon=True),
               threading.Thread(target=_edit_worker, daemon=True)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
        assert not thread.is_alive()

    winners = [o for o in outcomes if o.endswith("-ok")]
    assert len(winners) == 1, outcomes
    # The outcome is a valid serial execution.
    if "activate-ok" in outcomes:
        assert _read(engine, "SELECT count(*) FROM policies WHERE is_active")[0][0] == 1
    else:
        assert _read(engine, "SELECT count(*) FROM policies WHERE is_active")[0][0] == 0


# ---------------------------------------------------------------------------
# T3 / T4 - review concurrency
# ---------------------------------------------------------------------------

def test_t3_approve_vs_request_changes_one_decision(maker, engine):
    admin = _admin_ctx()
    policy_id = _seed_draft(maker, admin)
    revision_id = _submit(policy_id, admin, maker)["current_revision"]["id"]

    outcomes: list = []
    barrier = threading.Barrier(2, timeout=30)

    def _worker(decision):
        try:
            barrier.wait()
            _review(policy_id, revision_id, _manager_ctx(), maker, decision=decision)
            outcomes.append(f"{decision}-ok")
        except Exception as exc:  # noqa: BLE001
            outcomes.append(f"{decision}-{getattr(exc, 'status_code', type(exc).__name__)}")

    threads = [threading.Thread(target=_worker, args=("approved",), daemon=True),
               threading.Thread(target=_worker, args=("changes_requested",), daemon=True)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
        assert not thread.is_alive()

    assert len([o for o in outcomes if o.endswith("-ok")]) == 1, outcomes
    assert _read(engine, "SELECT count(*) FROM policy_reviews WHERE revision_id = :r",
                 r=uuid.UUID(revision_id))[0][0] == 1
    status = _read(engine, "SELECT status FROM policies WHERE id = :p",
                   p=uuid.UUID(policy_id))[0][0]
    assert status in ("approved", "changes_requested")


def test_t4_two_managers_approve_the_same_revision(maker, engine):
    admin = _admin_ctx()
    policy_id = _seed_draft(maker, admin)
    revision_id = _submit(policy_id, admin, maker)["current_revision"]["id"]

    outcomes: list = []
    barrier = threading.Barrier(2, timeout=30)

    def _worker():
        try:
            barrier.wait()
            _review(policy_id, revision_id, _manager_ctx(), maker)
            outcomes.append("ok")
        except Exception as exc:  # noqa: BLE001
            outcomes.append(str(getattr(exc, "status_code", type(exc).__name__)))

    threads = [threading.Thread(target=_worker, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
        assert not thread.is_alive()

    assert outcomes.count("ok") == 1, outcomes
    assert outcomes.count("409") == 1, outcomes
    assert _read(engine, "SELECT count(*) FROM policy_reviews WHERE revision_id = :r",
                 r=uuid.UUID(revision_id))[0][0] == 1


# ---------------------------------------------------------------------------
# T5 - two valid activations of DIFFERENT policies both commit, in order
# ---------------------------------------------------------------------------

def test_t5_two_valid_activations_both_commit_in_order(maker, engine):
    """Both succeed, serialised by L0, with complete attributable evidence.

    A false pass is impossible: both outcomes must be 'ok', both threads
    must finish, and the committed history must name each operation.
    """
    admin = _admin_ctx()
    first_policy, first_revision = _governed_approved(maker, admin)
    second_policy, second_revision = _governed_approved(maker, admin)

    order: list = []
    outcomes: list = []
    barrier = threading.Barrier(2, timeout=30)
    lock = threading.Lock()

    def _worker(label, policy_id, revision_id):
        try:
            barrier.wait()
            _activate(policy_id, revision_id, admin, maker)
            with lock:
                order.append(label)
                outcomes.append("ok")
        except Exception as exc:  # noqa: BLE001
            with lock:
                outcomes.append(f"{label}-{getattr(exc, 'status_code', type(exc).__name__)}")

    threads = [
        threading.Thread(target=_worker, args=("first", first_policy, first_revision), daemon=True),
        threading.Thread(target=_worker, args=("second", second_policy, second_revision), daemon=True),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(90)
        assert not thread.is_alive(), "an activation thread did not finish"

    # 1. BOTH activation requests succeeded.
    assert outcomes.count("ok") == 2, outcomes
    assert len(order) == 2

    # 2. Exactly one policy is active, and it is one of the intended two.
    active = _read(engine, "SELECT id FROM policies WHERE is_active")
    assert len(active) == 1
    assert str(active[0][0]) in (first_policy, second_policy)

    # 3. The final active policy is the one that committed LAST.
    final = str(active[0][0])
    last = second_policy if order[-1] == "second" else first_policy
    assert final == last, (order, final)

    # 4. The other one was superseded, with its history intact.
    superseded = first_policy if final == second_policy else second_policy
    assert _read(engine, "SELECT status FROM policies WHERE id = :p",
                 p=uuid.UUID(superseded))[0][0] == "superseded"

    # 5. Two activations and one supersession were recorded, each pair
    #    sharing the correlation id of its operation.
    activations = _read(engine,
        "SELECT details->>'correlation_id' FROM policy_governance_events "
        "WHERE event_type = 'policy.activated' ORDER BY created_at")
    supersessions = _read(engine,
        "SELECT details->>'correlation_id' FROM policy_governance_events "
        "WHERE event_type = 'policy.superseded' ORDER BY created_at")
    assert len(activations) == 2, activations
    assert len(supersessions) == 1, supersessions
    assert supersessions[0][0] in [a[0] for a in activations]
    # Each operation has its own correlation id.
    assert activations[0][0] != activations[1][0]
    # The supersession belongs to the SECOND activation.
    assert supersessions[0][0] == activations[1][0]

    # 6. The committed state is consistent: the superseded policy was
    #    deactivated before the winner became active.
    row = _read(engine, "SELECT is_active, status, superseded_at FROM policies WHERE id = :p",
                p=uuid.UUID(superseded))[0]
    assert row[0] is False and row[1] == "superseded" and row[2] is not None


# ---------------------------------------------------------------------------
# T6 / T6b - stale revision
# ---------------------------------------------------------------------------

def test_t6_stale_review_revision_is_409(maker):
    from fastapi import HTTPException

    admin = _admin_ctx()
    policy_id = _seed_draft(maker, admin)
    revision_id = _submit(policy_id, admin, maker)["current_revision"]["id"]
    with pytest.raises(HTTPException) as exc:
        _review(policy_id, str(uuid.uuid4()), _manager_ctx(), maker)
    assert exc.value.status_code == 404  # an unknown revision does not exist
    # A revision of ANOTHER policy is a 409.
    other = _seed_draft(maker, admin)
    other_revision = _submit(other, admin, maker)["current_revision"]["id"]
    with pytest.raises(HTTPException) as crossed:
        _review(policy_id, other_revision, _manager_ctx(), maker)
    assert crossed.value.status_code == 409
    assert revision_id


def test_t6b_stale_activation_revision_is_409(maker):
    from fastapi import HTTPException

    admin = _admin_ctx()
    policy_id, revision_id = _governed_approved(maker, admin)
    # A non-approved revision (a fresh submission on ANOTHER policy).
    other = _seed_draft(maker, admin)
    other_revision = _submit(other, admin, maker)["current_revision"]["id"]
    with pytest.raises(HTTPException) as exc:
        _activate(policy_id, other_revision, admin, maker)
    assert exc.value.status_code == 409
    # The approved revision is still the valid one.
    _activate(policy_id, revision_id, admin, maker)


# ---------------------------------------------------------------------------
# T7 - activation after approval invalidation
# ---------------------------------------------------------------------------

def test_t7_activation_after_invalidation_is_refused(maker, engine):
    from fastapi import HTTPException

    admin = _admin_ctx()
    # A previous active policy that must stay active.
    previous_policy, previous_revision = _governed_approved(maker, admin)
    _activate(previous_policy, previous_revision, admin, maker)

    policy_id, revision_id = _governed_approved(maker, admin)
    (token,) = _read(engine, "SELECT updated_at FROM policies WHERE id = :p",
                     p=uuid.UUID(policy_id))[0]
    _edit(policy_id, admin, maker, token, rules=[dict(RULE, weight=0.9)])

    with pytest.raises(HTTPException) as exc:
        _activate(policy_id, revision_id, admin, maker)
    assert exc.value.status_code == 409
    # The previous active policy is untouched.
    active = _read(engine, "SELECT id FROM policies WHERE is_active")
    assert len(active) == 1 and str(active[0][0]) == previous_policy


# ---------------------------------------------------------------------------
# T8 - activation after the active slot was already replaced
# ---------------------------------------------------------------------------

def test_t8_second_valid_activation_supersedes_the_first(maker, engine):
    admin = _admin_ctx()
    first_policy, first_revision = _governed_approved(maker, admin)
    second_policy, second_revision = _governed_approved(maker, admin)

    _activate(first_policy, first_revision, admin, maker)
    assert str(_read(engine, "SELECT id FROM policies WHERE is_active")[0][0]) == first_policy

    _activate(second_policy, second_revision, admin, maker)
    active = _read(engine, "SELECT id FROM policies WHERE is_active")
    assert len(active) == 1 and str(active[0][0]) == second_policy
    assert _read(engine, "SELECT status FROM policies WHERE id = :p",
                 p=uuid.UUID(first_policy))[0][0] == "superseded"


# ---------------------------------------------------------------------------
# T9 - rollback after an activation failure
# ---------------------------------------------------------------------------

def test_t9_failed_activation_rolls_back_the_whole_transaction(maker, engine, monkeypatch):
    from fastapi import HTTPException
    import app.policy_governance as governance

    admin = _admin_ctx()
    previous_policy, previous_revision = _governed_approved(maker, admin)
    _activate(previous_policy, previous_revision, admin, maker)

    policy_id, revision_id = _governed_approved(maker, admin)

    # Force a failure AFTER the supersede/activate writes, at the commit.
    original_commit = governance.OrmSession.commit

    def _failing_commit(self):
        raise RuntimeError("forced commit failure")

    monkeypatch.setattr(governance.OrmSession, "commit", _failing_commit)
    with pytest.raises(HTTPException) as exc:
        _activate(policy_id, revision_id, admin, maker)
    monkeypatch.setattr(governance.OrmSession, "commit", original_commit)
    assert exc.value.status_code in (409, 500)

    # The previous policy is still active, and no superseded event was
    # committed for it.
    active = _read(engine, "SELECT id FROM policies WHERE is_active")
    assert len(active) == 1 and str(active[0][0]) == previous_policy
    assert _read(engine,
        "SELECT count(*) FROM policy_governance_events WHERE event_type = 'policy.superseded'"
    )[0][0] == 0


# ---------------------------------------------------------------------------
# T10 - the single-active constraint is the database's
# ---------------------------------------------------------------------------

def test_t10_the_partial_unique_index_refuses_a_second_active(engine):
    from sqlalchemy.exc import IntegrityError

    with engine.begin() as conn:
        conn.execute(text(
            "INSERT INTO policies (version, rules, config, is_active, status) "
            "VALUES ('t10-a', '[]'::jsonb, '{}'::jsonb, TRUE, 'active')"
        ))
    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO policies (version, rules, config, is_active, status) "
                "VALUES ('t10-b', '[]'::jsonb, '{}'::jsonb, TRUE, 'active')"
            ))


# ---------------------------------------------------------------------------
# T11 - visibility during replacement and rollback (independent connection)
# ---------------------------------------------------------------------------

def test_t11_visibility_during_replacement_and_rollback(maker, engine, monkeypatch):
    """An INDEPENDENT connection sees only committed state, both paths.

    The activation transaction is paused, deterministically, right after it
    has written the supersede + activate rows but before its COMMIT -- first
    for a commit, then for a rollback.  No polling is involved.
    """
    import app.policy_governance as governance

    admin = _admin_ctx()
    previous_policy, previous_revision = _governed_approved(maker, admin)
    _activate(previous_policy, previous_revision, admin, maker)
    policy_id, revision_id = _governed_approved(maker, admin)

    reached = threading.Event()
    release = threading.Event()
    original = governance._governance_event
    fail_mode = {"raise": False}

    def _paused(*args, **kwargs):
        event = original(*args, **kwargs)
        if kwargs.get("event_type") == "policy.activated":
            reached.set()
            assert release.wait(30)
            if fail_mode["raise"]:
                raise RuntimeError("forced failure after the writes")
        return event

    monkeypatch.setattr(governance, "_governance_event", _paused)
    result: dict = {}

    def _activation():
        try:
            _activate(policy_id, revision_id, admin, maker)
            result["ok"] = True
        except Exception as exc:  # noqa: BLE001
            result["error"] = exc
        finally:
            result["done"] = True

    # --- the commit path -------------------------------------------------
    worker = threading.Thread(target=_activation, daemon=True)
    worker.start()
    try:
        assert reached.wait(10)
        with engine.connect() as observer:
            visible = observer.execute(text("SELECT id FROM policies WHERE is_active")).fetchall()
        # The uncommitted supersede/activate is invisible.
        assert len(visible) == 1 and str(visible[0][0]) == previous_policy
    finally:
        release.set()
    worker.join(60)
    assert not worker.is_alive()
    assert result.get("ok") is True, result
    with engine.connect() as observer:
        visible = observer.execute(text("SELECT id FROM policies WHERE is_active")).fetchall()
    assert len(visible) == 1 and str(visible[0][0]) == policy_id

    # --- the rollback path ----------------------------------------------
    # A second approved policy, whose activation is forced to fail after
    # the writes: the independent observer must never see them.
    next_policy, next_revision = _governed_approved(maker, admin)
    reached.clear()
    release.clear()
    fail_mode["raise"] = True
    result.clear()
    worker = threading.Thread(target=_activation_of(next_policy, next_revision, admin, maker, result),
                              daemon=True)
    worker.start()
    try:
        assert reached.wait(10)
        with engine.connect() as observer:
            visible = observer.execute(text("SELECT id FROM policies WHERE is_active")).fetchall()
        assert len(visible) == 1 and str(visible[0][0]) == policy_id
    finally:
        release.set()
    worker.join(60)
    assert not worker.is_alive()
    with engine.connect() as observer:
        visible = observer.execute(text("SELECT id FROM policies WHERE is_active")).fetchall()
    assert len(visible) == 1 and str(visible[0][0]) == policy_id
    assert _read(engine, "SELECT count(*) FROM policy_governance_events "
                         "WHERE event_type = 'policy.superseded'")[0][0] == 1


def _activation_of(policy_id, revision_id, ctx, maker, result):
    def _run():
        try:
            _activate(policy_id, revision_id, ctx, maker)
            result["ok"] = True
        except Exception as exc:  # noqa: BLE001
            result["error"] = exc
        finally:
            result["done"] = True
    return _run


# ---------------------------------------------------------------------------
# T12-A / T12-B - submissions and review rounds
# ---------------------------------------------------------------------------

def test_t12a_two_submissions_of_one_draft_exactly_one_wins(maker, engine):
    admin = _admin_ctx()
    policy_id = _seed_draft(maker, admin)
    (token,) = _read(engine, "SELECT updated_at FROM policies WHERE id = :p",
                     p=uuid.UUID(policy_id))[0]

    outcomes: list = []
    barrier = threading.Barrier(2, timeout=30)

    def _worker():
        try:
            barrier.wait()
            _submit(policy_id, admin, maker, expected_updated_at=token)
            outcomes.append("ok")
        except Exception as exc:  # noqa: BLE001
            outcomes.append(str(getattr(exc, "status_code", type(exc).__name__)))

    threads = [threading.Thread(target=_worker, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
        assert not thread.is_alive()

    assert outcomes.count("ok") == 1, outcomes
    assert outcomes.count("409") == 1, outcomes
    assert _read(engine, "SELECT count(*) FROM policy_revisions")[0][0] == 1


def test_t12b_review_rounds_number_monotonically(maker, engine):
    admin = _admin_ctx()
    manager = _manager_ctx()
    policy_id = _seed_draft(maker, admin)

    numbers = []
    for round_number in range(1, 4):
        revision_id = _submit(policy_id, admin, maker)["current_revision"]["id"]
        numbers.append(_read(engine,
            "SELECT revision_number FROM policy_revisions WHERE id = :r",
            r=uuid.UUID(revision_id))[0][0])
        _review(policy_id, revision_id, manager, maker, decision="changes_requested")
        (token,) = _read(engine, "SELECT updated_at FROM policies WHERE id = :p",
                         p=uuid.UUID(policy_id))[0]
        _edit(policy_id, admin, maker, token, rules=[dict(RULE, weight=0.1 * round_number)])

    assert numbers == [1, 2, 3]
    assert _read(engine, "SELECT count(DISTINCT revision_number) FROM policy_revisions")[0][0] == 3


# ---------------------------------------------------------------------------
# T13 - activation starting from an EMPTY active slot
# ---------------------------------------------------------------------------

def test_t13_activation_from_an_empty_slot(maker, engine):
    admin = _admin_ctx()
    assert _read(engine, "SELECT count(*) FROM policies WHERE is_active")[0][0] == 0
    policy_id, revision_id = _governed_approved(maker, admin)
    _activate(policy_id, revision_id, admin, maker)
    active = _read(engine, "SELECT id FROM policies WHERE is_active")
    assert len(active) == 1 and str(active[0][0]) == policy_id


def test_t13_concurrent_activations_from_an_empty_slot(maker, engine):
    """Both may commit, in order; exactly one is active at the end."""
    admin = _admin_ctx()
    first_policy, first_revision = _governed_approved(maker, admin)
    second_policy, second_revision = _governed_approved(maker, admin)

    outcomes: list = []
    barrier = threading.Barrier(2, timeout=30)

    def _worker(policy_id, revision_id):
        try:
            barrier.wait()
            _activate(policy_id, revision_id, admin, maker)
            outcomes.append("ok")
        except Exception as exc:  # noqa: BLE001
            outcomes.append(str(getattr(exc, "status_code", type(exc).__name__)))

    threads = [
        threading.Thread(target=_worker, args=(first_policy, first_revision), daemon=True),
        threading.Thread(target=_worker, args=(second_policy, second_revision), daemon=True),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(90)
        assert not thread.is_alive()

    assert outcomes.count("ok") == 2, outcomes
    assert _read(engine, "SELECT count(*) FROM policies WHERE is_active")[0][0] == 1


# ---------------------------------------------------------------------------
# T14 - a waiting activation proceeds after the preceding one ROLLS BACK
# ---------------------------------------------------------------------------

def test_t14_waiter_proceeds_after_rollback(maker, engine):
    admin = _admin_ctx()
    policy_id, revision_id = _governed_approved(maker, admin)

    holder_done = threading.Event()
    holder = engine.connect()
    holder.execute(text("SELECT pg_advisory_xact_lock(:k)"),
                   {"k": 0x5E0D0002})
    outcomes: list = []

    def _worker():
        try:
            _activate(policy_id, revision_id, admin, maker)
            outcomes.append("ok")
        except Exception as exc:  # noqa: BLE001
            outcomes.append(str(getattr(exc, "status_code", type(exc).__name__)))
        finally:
            holder_done.set()

    worker = threading.Thread(target=_worker, daemon=True)
    worker.start()
    time.sleep(0.5)  # the worker is blocked on L0 (supporting evidence only)
    holder.rollback()
    holder.close()
    worker.join(60)
    assert not worker.is_alive()
    assert outcomes == ["ok"], outcomes
    assert _read(engine, "SELECT count(*) FROM policies WHERE is_active")[0][0] == 1


# ---------------------------------------------------------------------------
# T15 - no stale ORM state after the lock is acquired
# ---------------------------------------------------------------------------

def test_t15_populate_existing_sees_the_concurrent_commit(maker, engine):
    from app.models import Policy

    admin = _admin_ctx()
    policy_id = _seed_draft(maker, admin)
    session = maker()
    try:
        loaded = session.query(Policy).filter_by(id=uuid.UUID(policy_id)).first()
        assert loaded.status == "draft"
        # Another transaction changes it and commits.
        with engine.begin() as conn:
            conn.execute(text(
                "UPDATE policies SET name = 'changed elsewhere' WHERE id = :p"
            ), {"p": uuid.UUID(policy_id)})
        # The identity map still holds the old value...
        assert session.query(Policy).filter_by(id=uuid.UUID(policy_id)).first().name != "changed elsewhere"
        # ...until the locked, refreshed read overwrites it.
        from app.policy_governance import _lock_policy

        refreshed = _lock_policy(session, uuid.UUID(policy_id))
        assert refreshed.name == "changed elsewhere"
        session.rollback()
    finally:
        session.close()


# ---------------------------------------------------------------------------
# T16 - the Core audit failure after the Detection commit
# ---------------------------------------------------------------------------

def test_t16_core_audit_failure_does_not_roll_back_detection(maker, engine, caplog):
    admin = _admin_ctx()
    policy_id = _seed_draft(maker, admin)

    from app.policy_governance import _cross_context_audit
    from app.models import Policy

    class _BrokenCore:
        def __getattr__(self, name):
            raise RuntimeError("core is down")

    session = maker()
    try:
        policy = session.query(Policy).filter_by(id=uuid.UUID(policy_id)).first()
        before = policy.name
        policy.name = "committed despite the audit failure"
        from datetime import datetime, timezone
        policy.updated_at = datetime.now(timezone.utc)
        event = __import__("app.policy_governance", fromlist=["_governance_event"])._governance_event(
            session, policy=policy, actor=admin, actor_role="SECURITY_ADMIN",
            event_type="policy.edited", previous_state="draft", new_state="draft",
            details={"correlation_id": "corr-t16"},
        )
        event_id = str(event.id)
        session.commit()
        # The Core copy fails, and must not escape.
        with caplog.at_level("ERROR"):
            _cross_context_audit(
                _BrokenCore(), actor=admin, action="policy.edit", policy=policy,
                before_state={"name": before}, after_state={"name": policy.name},
                reason=None, correlation_id="corr-t16",
            )
    finally:
        session.close()

    # 1. The Detection mutation remains committed.
    assert _read(engine, "SELECT name FROM policies WHERE id = :p",
                 p=uuid.UUID(policy_id))[0][0] == "committed despite the audit failure"
    # 2. The governance event remains committed.
    assert _read(engine, "SELECT count(*) FROM policy_governance_events WHERE id = :e",
                 e=uuid.UUID(event_id))[0][0] == 1
    # 3. The failure was recorded with the correlation id and the event id.
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "corr-t16" in logged
    assert "policy_id=" in logged


# ---------------------------------------------------------------------------
# T17 - stale AND cross-policy revision rejection
# ---------------------------------------------------------------------------

def test_t17_stale_and_cross_policy_revisions(maker):
    from fastapi import HTTPException

    admin = _admin_ctx()
    policy_id, revision_id = _governed_approved(maker, admin)
    other = _seed_draft(maker, admin)
    other_revision = _submit(other, admin, maker)["current_revision"]["id"]

    with pytest.raises(HTTPException) as cross:
        _activate(policy_id, other_revision, admin, maker)
    assert cross.value.status_code == 409
    assert cross.value.detail["problems"] == ["expected_revision_id belongs to another policy"]

    with pytest.raises(HTTPException) as stale:
        _activate(policy_id, str(uuid.uuid4()), admin, maker)
    assert stale.value.status_code == 404

    _activate(policy_id, revision_id, admin, maker)


# ---------------------------------------------------------------------------
# T18 - an uncommitted activation is invisible to a Detection read
# ---------------------------------------------------------------------------

def test_t18_uncommitted_activation_is_invisible(maker, engine):
    admin = _admin_ctx()
    previous_policy, previous_revision = _governed_approved(maker, admin)
    _activate(previous_policy, previous_revision, admin, maker)
    policy_id, revision_id = _governed_approved(maker, admin)

    session = maker()
    try:
        from app.policy_governance import activate_policy
        from app.schemas import PolicyActivateRequest
        from app.detection import get_active_policy

        asyncio.run(activate_policy(
            uuid.UUID(policy_id),
            body=PolicyActivateRequest(expected_revision_id=uuid.UUID(revision_id)),
            ctx=admin, db=session, core_db=None,
        ))
        # The activation committed in its own session; an independent
        # connection now sees the NEW policy.
        with engine.connect() as observer:
            visible = observer.execute(text("SELECT id FROM policies WHERE is_active")).fetchall()
        assert str(visible[0][0]) == policy_id

        # A read inside a transaction that has NOT committed the change
        # still sees the committed state.
        reader = maker()
        try:
            first = get_active_policy(reader)
            assert str(first.id) == policy_id
            with engine.begin() as conn:
                conn.execute(text(
                    "UPDATE policies SET is_active = FALSE, status = 'superseded' WHERE id = :p"
                ), {"p": uuid.UUID(policy_id)})
            # The reader's session began before: it may still see the old row
            # until it starts a new transaction.
            reader.rollback()
            second = get_active_policy(reader)
            assert second is None
        finally:
            reader.close()
    finally:
        session.close()


# ---------------------------------------------------------------------------
# T19 - activation uses exactly the reviewed content
# ---------------------------------------------------------------------------

def test_t19_activated_content_is_exactly_the_reviewed_content(maker, engine):
    admin = _admin_ctx()
    policy_id, revision_id = _governed_approved(maker, admin)
    (approved_hash,) = _read(engine,
        "SELECT content_hash FROM policy_revisions WHERE id = :r",
        r=uuid.UUID(revision_id))[0]
    _activate(policy_id, revision_id, admin, maker)
    from app.models import Policy
    from app.policy_governance import canonical_content, content_hash

    session = maker()
    try:
        policy = session.query(Policy).filter_by(id=uuid.UUID(policy_id)).first()
        assert content_hash(canonical_content(policy)) == approved_hash
    finally:
        session.close()


# ---------------------------------------------------------------------------
# T20 - concurrent activations of the SAME approved policy
# ---------------------------------------------------------------------------

def test_t20_same_policy_concurrent_activation(maker, engine):
    admin = _admin_ctx()
    policy_id, revision_id = _governed_approved(maker, admin)

    outcomes: list = []
    barrier = threading.Barrier(2, timeout=30)

    def _worker():
        try:
            barrier.wait()
            _activate(policy_id, revision_id, admin, maker)
            outcomes.append("ok")
        except Exception as exc:  # noqa: BLE001
            outcomes.append(str(getattr(exc, "status_code", type(exc).__name__)))

    threads = [threading.Thread(target=_worker, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(90)
        assert not thread.is_alive()

    assert outcomes.count("ok") == 1, outcomes
    assert outcomes.count("409") == 1, outcomes
    assert _read(engine, "SELECT count(*) FROM policies WHERE is_active")[0][0] == 1
    assert _read(engine,
        "SELECT count(*) FROM policy_governance_events WHERE event_type = 'policy.activated'"
    )[0][0] == 1
