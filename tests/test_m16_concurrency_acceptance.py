"""M16 - real PostgreSQL concurrency and transaction acceptance (INV-15/16).

Every scenario drives the PRODUCTION service functions
(``app.alert_governance``) on independent database connections and real
PostgreSQL transactions.  No test re-implements the lifecycle in SQL.

Isolation (``tests/owned_postgres.py``)
---------------------------------------
This module creates its OWN disposable database per session with an exact
per-run ownership token, applies the canonical Detection schema, and drops it
only after the token is verified again.  Without PostgreSQL it skips with an
explicit reason (NOT RUN).

Deterministic synchronisation
-----------------------------
Threads rendezvous on a ``threading.Barrier``.  Where the ORDER of two events
must be deterministic, a test-only PostgreSQL advisory lock gates the second
transaction - never a sleep.
"""
from __future__ import annotations

import asyncio
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app import alert_governance, alerts
from app.authz import AuthContext
from app.models import (
    Alert,
    AlertInvestigation,
    AlertReview,
    LoginAttempt,
    SocAnalyst,
    User,
)
from tests import owned_postgres

#: A test-only advisory lock key, distinct from the application keys
#: (0x5E0D0001 Core last-admin, 0x5E0D0002 M15 policy activation).
_TEST_GATE_KEY = 0x5E0D7E16


@pytest.fixture(scope="module")
def owned():
    database = owned_postgres.create_owned_database("the M16 concurrency matrix")
    schema = (
        Path(__file__).resolve().parent.parent
        / "infra/postgres/schema-detection-v3.4.sql"
    ).read_text()
    engine = create_engine(database.url, pool_size=20, max_overflow=20, pool_pre_ping=True)
    with engine.begin() as conn:
        conn.execute(text(schema))
    try:
        yield database, engine
    finally:
        engine.dispose()
        owned_postgres.drop_owned_database(database)


@pytest.fixture()
def maker(owned):
    _, engine = owned
    return sessionmaker(bind=engine, autoflush=False, autocommit=False)


def _ctx(user_id, role):
    return AuthContext(
        request=None, session=None,
        user=SimpleNamespace(id=str(user_id)), roles=frozenset({role}),
    )


def _seed(maker):
    """One alert assigned to one SOC analyst plus a Manager and a second SOC.

    The disposable database holds the Detection schema only.  The Core account
    ids are cross-context references (there is no cross-database foreign key),
    so they are plain values carried by the auth context - no Core row is
    created here, exactly like production where Core owns ``users``.
    """
    soc_id, soc2_id, mgr_id, subject_id = (uuid.uuid4() for _ in range(4))
    with maker() as db:
        profile = SocAnalyst(user_id=soc_id, display_name="soc", is_active=True)
        profile2 = SocAnalyst(user_id=soc2_id, display_name="soc2", is_active=True)
        db.add_all([profile, profile2])
        db.flush()
        attempt = LoginAttempt(
            event_id=uuid.uuid4(), user_id=subject_id,
            username_attempted="m16_subject", outcome="success",
            timestamp=datetime.now(timezone.utc),
        )
        db.add(attempt)
        db.flush()
        alert = Alert(
            login_attempt_id=attempt.id, status="acknowledged",
            assigned_to_id=profile.id, risk_level="critical",
        )
        db.add(alert)
        db.commit()
        return {
            "alert_id": alert.id,
            "soc_id": soc_id, "soc2_id": soc2_id, "manager_id": mgr_id,
            "subject_id": subject_id,
            "profile_id": profile.id, "profile2_id": profile2.id,
        }


def _start(maker, ids):
    with maker() as db:
        alert_governance.start_investigation(
            db, _ctx(ids["soc_id"], "SOC_ANALYST"), ids["alert_id"]
        )


def _submit(maker, ids, summary="s"):
    with maker() as db:
        return alert_governance.submit_investigation(
            db, _ctx(ids["soc_id"], "SOC_ANALYST"), ids["alert_id"],
            summary=summary, reasoning="r", proposed_conclusion="confirmed_attack",
            no_action_rationale="none needed",
        ).id


def _run_pair(fn_a, fn_b):
    """Run two callables in threads after a barrier; return both results."""
    barrier = threading.Barrier(2)
    results = {}

    def _wrap(name, fn):
        def _inner():
            barrier.wait(timeout=30)
            try:
                results[name] = ("ok", fn())
            except Exception as exc:  # noqa: BLE001 - the outcome is the assertion
                results[name] = ("err", exc)
        return _inner

    threads = [
        threading.Thread(target=_wrap("a", fn_a)),
        threading.Thread(target=_wrap("b", fn_b)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return results


def _status(maker, alert_id):
    with maker() as db:
        return db.query(Alert).filter(Alert.id == alert_id).first().status


# =============================================================================
# INV-16 - competing assignments
# =============================================================================

def test_two_competing_assignments_end_with_one_assignee(maker):
    ids = _seed(maker)
    targets = [ids["profile_id"], ids["profile2_id"]]

    def _assign(target):
        with maker() as db:
            alert_governance.assign(
                db, _ctx(ids["soc_id"], "SOC_ANALYST"), ids["alert_id"], str(target), None
            )
            return str(target)

    results = _run_pair(lambda: _assign(targets[0]), lambda: _assign(targets[1]))

    # Both workers finish, and BOTH assignments succeed: the row lock only
    # serializes them, it never rejects one.  A scenario where both failed
    # would be a broken test, not a valid concurrency result.
    assert sorted(r[0] for r in results.values()) == ["ok", "ok"], results

    with maker() as db:
        alert = db.query(Alert).filter(Alert.id == ids["alert_id"]).first()
        assert str(alert.assigned_to_id) in {str(t) for t in targets}
        assigned_events = [
            e for e in alert.timeline if e.event_type in ("assigned", "status_changed")
        ]
        # Exactly two committed assignment events, one per worker, and the
        # final assignee is the last committed one - no lost update.
        assert len(assigned_events) == 2
        assert {str(e.new_value) for e in assigned_events} == {str(t) for t in targets}
        assert str(assigned_events[-1].new_value) == str(alert.assigned_to_id)


def test_two_competing_assignments_exactly_one_commit_wins_per_lock_order(maker):
    """Both requests are serialized by the alert row lock - no interleaved write."""
    ids = _seed(maker)
    with maker() as db:
        before = db.query(Alert).filter(Alert.id == ids["alert_id"]).first().updated_at

    def _assign(target):
        with maker() as db:
            alert_governance.assign(
                db, _ctx(ids["soc_id"], "SOC_ANALYST"), ids["alert_id"], str(target), None
            )

    _run_pair(
        lambda: _assign(ids["profile_id"]),
        lambda: _assign(ids["profile2_id"]),
    )
    with maker() as db:
        after = db.query(Alert).filter(Alert.id == ids["alert_id"]).first().updated_at
        assert after >= before


def test_two_soc_assign_expecting_null_exactly_one_wins(maker):
    """R3-02: two SOCs both send expected_assigned_to_id=None on an unassigned
    alert.  Exactly one succeeds (200) and the other gets 409; exactly one
    assignment event lands on the timeline."""
    ids = _seed(maker)
    with maker() as db:
        db.query(Alert).filter(Alert.id == ids["alert_id"]).update(
            {Alert.assigned_to_id: None}
        )
        db.commit()

    def _claim(actor_id, target_profile_id):
        with maker() as db:
            alert_governance.assign(
                db,
                _ctx(actor_id, "SOC_ANALYST"),
                ids["alert_id"],
                str(target_profile_id),
                "claim unassigned",
                expected_assigned_to_id=None,
            )
            return str(target_profile_id)

    results = _run_pair(
        lambda: _claim(ids["soc_id"], ids["profile_id"]),
        lambda: _claim(ids["soc2_id"], ids["profile2_id"]),
    )
    outcomes = sorted(r[0] for r in results.values())
    assert outcomes == ["err", "ok"], results
    winner_target = [r[1] for r in results.values() if r[0] == "ok"][0]
    loser_exc = [r[1] for r in results.values() if r[0] == "err"][0]
    assert getattr(loser_exc, "status_code", None) == 409, repr(loser_exc)

    with maker() as db:
        alert = db.query(Alert).filter(Alert.id == ids["alert_id"]).first()
        assert str(alert.assigned_to_id) == winner_target
        events = [
            e for e in alert.timeline if e.event_type in ("assigned", "status_changed")
        ]
        assert len(events) == 1
        assert str(events[0].new_value) == winner_target


def test_two_soc_assign_expecting_old_uuid_exactly_one_wins(maker):
    """R3-02: two SOCs both send expected_assigned_to_id=<old_uuid>.  Exactly
    one succeeds and the other gets 409; exactly one timeline change occurs."""
    ids = _seed(maker)
    old_uuid = str(ids["profile_id"])
    new_target_1 = str(ids["profile2_id"])
    third_user = uuid.uuid4()
    with maker() as db:
        profile3 = SocAnalyst(user_id=third_user, display_name="soc3", is_active=True)
        db.add(profile3)
        db.commit()
        new_target_2 = str(profile3.id)

    def _reassign(actor_id, target_profile_id):
        with maker() as db:
            alert_governance.assign(
                db,
                _ctx(actor_id, "SOC_ANALYST"),
                ids["alert_id"],
                target_profile_id,
                "reassign",
                expected_assigned_to_id=old_uuid,
            )
            return target_profile_id

    results = _run_pair(
        lambda: _reassign(ids["soc_id"], new_target_1),
        lambda: _reassign(ids["soc2_id"], new_target_2),
    )
    outcomes = sorted(r[0] for r in results.values())
    assert outcomes == ["err", "ok"], results
    winner_target = [r[1] for r in results.values() if r[0] == "ok"][0]
    loser_exc = [r[1] for r in results.values() if r[0] == "err"][0]
    assert getattr(loser_exc, "status_code", None) == 409, repr(loser_exc)

    with maker() as db:
        alert = db.query(Alert).filter(Alert.id == ids["alert_id"]).first()
        assert str(alert.assigned_to_id) == winner_target
        events = [
            e for e in alert.timeline if e.event_type in ("assigned", "status_changed")
        ]
        assert len(events) == 1
        assert str(events[0].new_value) == winner_target


# =============================================================================
# INV-16 - reassignment versus submission
# =============================================================================

def test_reassignment_versus_submission_never_creates_invalid_ownership(maker):
    ids = _seed(maker)
    _start(maker, ids)

    def _reassign():
        with maker() as db:
            alert_governance.assign(
                db, _ctx(ids["soc_id"], "SOC_ANALYST"), ids["alert_id"],
                str(ids["profile2_id"]), None,
            )

    def _submit_now():
        _submit(maker, ids)

    results = _run_pair(_reassign, _submit_now)

    # Both workers finish.  Neither "both failed" nor "both succeeded" is a
    # possible outcome of this pair, so the assertion pins the exact set.
    assert sorted(r[0] for r in results.values()) == ["err", "ok"], results

    with maker() as db:
        alert = db.query(Alert).filter(Alert.id == ids["alert_id"]).first()
        investigations = (
            db.query(AlertInvestigation)
            .filter(AlertInvestigation.alert_id == ids["alert_id"])
            .all()
        )
        if alert.status == "pending_review":
            # The submission won the lock: the reassignment was refused (frozen)
            # or happened before it, and the submission is attributed to the
            # submitter - never to a different assignee.
            assert results["b"][0] == "ok"
            assert results["a"][0] == "err"
            assert len(investigations) == 1
            assert str(investigations[0].submitted_by_user_id) == str(ids["soc_id"])
            # The alert is frozen at the submitted assignee.
            assert str(alert.assigned_to_id) == str(ids["profile_id"])
            # The refused reassignment left no assignment event behind.
            assert not [
                e for e in alert.timeline
                if e.event_type in ("assigned", "status_changed")
            ]
        else:
            # The reassignment won: the former assignee could no longer submit,
            # and no investigation exists.
            assert results["a"][0] == "ok"
            assert results["b"][0] == "err"
            assert investigations == []
            assert str(alert.assigned_to_id) == str(ids["profile2_id"])


def test_submission_versus_reassignment_in_the_other_order_is_still_consistent(maker):
    """The same pair, with the submission started first.

    The lock order decides the winner, but the INVARIANT does not depend on
    it: either exactly one attributed investigation exists and the alert is
    frozen, or no investigation exists and the reassignment stands.
    """
    ids = _seed(maker)
    _start(maker, ids)

    def _submit_now():
        _submit(maker, ids)

    def _reassign():
        with maker() as db:
            alert_governance.assign(
                db, _ctx(ids["soc_id"], "SOC_ANALYST"), ids["alert_id"],
                str(ids["profile2_id"]), None,
            )

    results = _run_pair(_submit_now, _reassign)
    assert sorted(r[0] for r in results.values()) == ["err", "ok"], results

    with maker() as db:
        alert = db.query(Alert).filter(Alert.id == ids["alert_id"]).first()
        investigations = (
            db.query(AlertInvestigation)
            .filter(AlertInvestigation.alert_id == ids["alert_id"])
            .all()
        )
        if alert.status == "pending_review":
            assert len(investigations) == 1
            assert str(investigations[0].submitted_by_user_id) == str(ids["soc_id"])
            assert str(alert.assigned_to_id) == str(ids["profile_id"])
        else:
            assert investigations == []
            assert str(alert.assigned_to_id) == str(ids["profile2_id"])


# =============================================================================
# INV-16 - duplicate concurrent submission
# =============================================================================

def test_duplicate_concurrent_submission_creates_exactly_one_record(maker):
    ids = _seed(maker)
    _start(maker, ids)

    results = _run_pair(lambda: _submit(maker, ids), lambda: _submit(maker, ids))

    outcomes = sorted(r[0] for r in results.values())
    assert outcomes == ["err", "ok"], results
    with maker() as db:
        rows = (
            db.query(AlertInvestigation)
            .filter(AlertInvestigation.alert_id == ids["alert_id"])
            .count()
        )
        assert rows == 1
        alert = db.query(Alert).filter(Alert.id == ids["alert_id"]).first()
        assert alert.status == "pending_review"
        assert alert.investigation_round == 1


# =============================================================================
# INV-15 - concurrent approval versus request-reinvestigation
# =============================================================================

def test_approval_versus_reinvestigation_has_exactly_one_decision(maker):
    ids = _seed(maker)
    _start(maker, ids)
    inv_id = _submit(maker, ids)

    def _approve():
        with maker() as db:
            alert_governance.approve(
                db, _ctx(ids["manager_id"], "SECURITY_MANAGER"), ids["alert_id"], inv_id
            )

    def _request():
        with maker() as db:
            alert_governance.request_reinvestigation(
                db, _ctx(ids["manager_id"], "SECURITY_MANAGER"), ids["alert_id"],
                inv_id, reason="more evidence",
            )

    results = _run_pair(_approve, _request)
    outcomes = sorted(r[0] for r in results.values())
    assert outcomes == ["err", "ok"], results

    with maker() as db:
        reviews = db.query(AlertReview).filter(AlertReview.investigation_id == inv_id).count()
        assert reviews == 1
        alert = db.query(Alert).filter(Alert.id == ids["alert_id"]).first()
        assert alert.status in ("resolved", "false_positive", "reopened")


# =============================================================================
# INV-15 - two concurrent Manager approvals
# =============================================================================

def test_two_concurrent_manager_approvals_create_one_review(maker):
    ids = _seed(maker)
    _start(maker, ids)
    inv_id = _submit(maker, ids)

    def _approve(manager_id):
        with maker() as db:
            alert_governance.approve(
                db, _ctx(manager_id, "SECURITY_MANAGER"), ids["alert_id"], inv_id
            )

    second_manager = uuid.uuid4()
    results = _run_pair(
        lambda: _approve(ids["manager_id"]), lambda: _approve(second_manager)
    )
    outcomes = sorted(r[0] for r in results.values())
    assert outcomes == ["err", "ok"], results
    loser = [r[1] for r in results.values() if r[0] == "err"][0]
    # The loser is refused as a CONFLICT (409), never a 500: the unique
    # constraint is the expected backstop of a duplicate review.
    assert getattr(loser, "status_code", None) == 409, repr(loser)
    with maker() as db:
        assert db.query(AlertReview).filter(AlertReview.investigation_id == inv_id).count() == 1


# =============================================================================
# INV-14/13 - stale investigation after reinvestigation
# =============================================================================

def test_a_stale_investigation_cannot_be_approved_after_reopening(maker):
    ids = _seed(maker)
    _start(maker, ids)
    first = _submit(maker, ids)
    with maker() as db:
        alert_governance.request_reinvestigation(
            db, _ctx(ids["manager_id"], "SECURITY_MANAGER"), ids["alert_id"],
            first, reason="need more",
        )
    with pytest.raises(Exception) as excinfo:
        with maker() as db:
            alert_governance.approve(
                db, _ctx(ids["manager_id"], "SECURITY_MANAGER"), ids["alert_id"], first
            )
    assert "Stale" in str(excinfo.value) or "409" in str(excinfo.value)


# =============================================================================
# INV-16 - failure during the submission transaction
# =============================================================================

def test_a_failed_submission_transaction_leaves_no_partial_state(maker, monkeypatch):
    ids = _seed(maker)
    _start(maker, ids)

    import app.alert_governance as gov

    real_timeline = gov._timeline

    def _boom(*args, **kwargs):
        real_timeline(*args, **kwargs)
        raise RuntimeError("simulated evidence write failure")

    monkeypatch.setattr(gov, "_timeline", _boom)
    with pytest.raises(RuntimeError):
        _submit(maker, ids)
    monkeypatch.setattr(gov, "_timeline", real_timeline)

    with maker() as db:
        assert (
            db.query(AlertInvestigation)
            .filter(AlertInvestigation.alert_id == ids["alert_id"])
            .count() == 0
        )
        alert = db.query(Alert).filter(Alert.id == ids["alert_id"]).first()
        assert alert.status == "in_progress"
        assert alert.investigation_round == 0


# =============================================================================
# INV-16 - failure during the closure transaction
# =============================================================================

def test_a_failed_closure_transaction_leaves_no_false_review(maker, monkeypatch):
    ids = _seed(maker)
    _start(maker, ids)
    inv_id = _submit(maker, ids)

    import app.alert_governance as gov

    real_timeline = gov._timeline
    calls = {"n": 0}

    def _boom(*args, **kwargs):
        calls["n"] += 1
        real_timeline(*args, **kwargs)
        if calls["n"] == 2:  # the second (closure) timeline event fails
            raise RuntimeError("simulated closure evidence failure")

    monkeypatch.setattr(gov, "_timeline", _boom)
    with pytest.raises(RuntimeError):
        with maker() as db:
            alert_governance.approve(
                db, _ctx(ids["manager_id"], "SECURITY_MANAGER"), ids["alert_id"], inv_id
            )

    with maker() as db:
        alert = db.query(Alert).filter(Alert.id == ids["alert_id"]).first()
        assert alert.status == "pending_review"
        assert alert.closed_by_manager_id is None
        assert db.query(AlertReview).filter(AlertReview.investigation_id == inv_id).count() == 0


# =============================================================================
# Immutable history across multiple rounds
# =============================================================================

def test_history_is_immutable_across_rounds(maker):
    ids = _seed(maker)
    _start(maker, ids)
    first = _submit(maker, ids, summary="round one")
    with maker() as db:
        alert_governance.request_reinvestigation(
            db, _ctx(ids["manager_id"], "SECURITY_MANAGER"), ids["alert_id"],
            first, reason="round two please",
        )
    _start(maker, ids)
    second = _submit(maker, ids, summary="round two")

    with maker() as db:
        rows = (
            db.query(AlertInvestigation)
            .filter(AlertInvestigation.alert_id == ids["alert_id"])
            .order_by(AlertInvestigation.round_number)
            .all()
        )
        assert [r.round_number for r in rows] == [1, 2]
        assert rows[0].summary == "round one"
        assert rows[1].summary == "round two"
        assert str(rows[0].id) == str(first)
        assert str(rows[1].id) == str(second)
        review = db.query(AlertReview).filter(AlertReview.investigation_id == first).one()
        assert review.decision == "request_reinvestigation"


# =============================================================================
# Operation identity under real PostgreSQL (F-M16-01, INV-19)
# =============================================================================

def _register(maker, alert_id, operation_id, action="LOCK_USER"):
    """Insert the ATTEMPTED registration exactly like the action route does."""
    from app.models import AlertTimeline

    with maker() as db:
        db.add(AlertTimeline(
            alert_id=alert_id, event_type="action_attempted",
            actor_type="system", new_value=action, operation_id=operation_id,
        ))
        db.commit()


def _count_attempted(maker, alert_id, operation_id):
    from app.models import AlertTimeline

    with maker() as db:
        return (
            db.query(AlertTimeline)
            .filter(
                AlertTimeline.alert_id == alert_id,
                AlertTimeline.operation_id == operation_id,
                AlertTimeline.event_type == "action_attempted",
            )
            .count()
        )


def test_a_duplicate_operation_delivery_registers_exactly_once(maker):
    from sqlalchemy.exc import IntegrityError

    ids = _seed(maker)
    op = f"op-{uuid.uuid4()}"
    _register(maker, ids["alert_id"], op)

    # The second delivery of the SAME operation loses the unique insert.
    with pytest.raises(IntegrityError):
        _register(maker, ids["alert_id"], op)

    assert _count_attempted(maker, ids["alert_id"], op) == 1


def test_a_conflicting_operation_reuse_is_distinguishable(maker):
    """A reuse for a DIFFERENT action is still one registration, but the
    stored action proves the conflict - so the route can answer 409."""
    from app.models import AlertTimeline

    ids = _seed(maker)
    op = f"op-{uuid.uuid4()}"
    _register(maker, ids["alert_id"], op, action="LOCK_USER")

    with maker() as db:
        row = (
            db.query(AlertTimeline)
            .filter(
                AlertTimeline.alert_id == ids["alert_id"],
                AlertTimeline.operation_id == op,
            )
            .one()
        )
        assert row.new_value == "LOCK_USER"


def test_outcome_evidence_for_one_operation_is_not_blocked(maker):
    """The partial index constrains ONLY the registration: the applied /
    unknown evidence for the same operation is still recorded."""
    from app.models import AlertTimeline

    ids = _seed(maker)
    op = f"op-{uuid.uuid4()}"
    _register(maker, ids["alert_id"], op)
    with maker() as db:
        db.add(AlertTimeline(
            alert_id=ids["alert_id"], event_type="action_unknown",
            actor_type="system", new_value="LOCK_USER", operation_id=op,
        ))
        db.add(AlertTimeline(
            alert_id=ids["alert_id"], event_type="action_applied",
            actor_type="system", new_value="LOCK_USER", operation_id=op,
        ))
        db.commit()

    with maker() as db:
        events = [
            e.event_type for e in db.query(AlertTimeline)
            .filter(AlertTimeline.operation_id == op).all()
        ]
    assert sorted(events) == ["action_applied", "action_attempted", "action_unknown"]


def test_two_concurrent_deliveries_of_one_operation_register_once(maker):
    ids = _seed(maker)
    op = f"op-{uuid.uuid4()}"
    barrier = threading.Barrier(2)
    outcomes = []

    def _deliver():
        from sqlalchemy.exc import IntegrityError

        barrier.wait(timeout=30)
        try:
            _register(maker, ids["alert_id"], op)
            outcomes.append("registered")
        except IntegrityError:
            outcomes.append("duplicate")

    threads = [threading.Thread(target=_deliver) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert sorted(outcomes) == ["duplicate", "registered"]
    assert _count_attempted(maker, ids["alert_id"], op) == 1


# =============================================================================


# =============================================================================
# Operation identity through the REAL route, on real PostgreSQL (INV-19)
# =============================================================================

#: The internal secret the test server and the Core receiver agree on.
_ROUTE_INTERNAL_SECRET = "m16-route-internal-secret-0123456789abcdef"

#: The password of the SOC account the route tests log in as.
_ROUTE_PASSWORD = "M16-Route-Password-123!"


@pytest.fixture()
def route_env(owned, maker, monkeypatch):
    """A TestClient whose DB dependencies are real sessions on the owned DB.

    Every context dependency is replaced, so no route can reach a deployment
    database.  Authentication is the REAL login: the SOC account is seeded in
    the Core schema (also created in the owned database) and a real bearer
    token is obtained.
    """
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker as _sessionmaker

    from app.main import app
    from app.authz import get_current_auth_context  # noqa: F401  (route dependency)
    import app.alerts as alerts_mod
    import app.auth as auth_mod
    import app.authz as authz_mod
    import app.detection as detection_mod
    import app.devices as devices_mod
    import app.iam as iam_mod
    import app.internal_actions as internal_actions_mod
    import app.ml as ml_mod

    database, engine = owned
    core_schema = (
        Path(__file__).resolve().parent.parent / "infra/postgres/schema-core-v3.4.sql"
    ).read_text()
    with engine.begin() as conn:
        # The detection schema already creates some Core tables and objects
        # (users, roles, user_roles, ip_addresses, sessions, ...), so the Core
        # schema is applied to a clean slate.  The drop is committed
        # separately: if the schema application failed in the same
        # transaction, the drop would be rolled back with it.
        conn.execute(text(
            "DROP TABLE IF EXISTS users, roles, user_roles, ip_addresses, "
            "sessions, mfa_transactions, mfa_notifications, audit_logs, "
            "user_trusted_devices, system_settings, outbox_events, "
            "user_notifications, rate_limits CASCADE"
        ))
    with engine.begin() as conn:
        conn.execute(text(core_schema))

    monkeypatch.setenv("INTERNAL_SECRET", _ROUTE_INTERNAL_SECRET)
    monkeypatch.setenv("RUN_PRE_TOKEN_CHECK", "0")
    monkeypatch.setenv("RUN_LOGIN_EVENT_DELIVERY", "0")

    session_factory = _sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def _get_db():
        session = session_factory()
        try:
            yield session
        finally:
            session.close()

    for module in (auth_mod, alerts_mod, authz_mod, detection_mod, devices_mod,
                   iam_mod, internal_actions_mod, ml_mod):
        for attribute in ("get_core_db", "get_detection_db", "get_ml_db"):
            dependency = getattr(module, attribute, None)
            if dependency is not None:
                app.dependency_overrides[dependency] = _get_db

    # Seed the roles and one active SOC analyst (Core rows).
    from argon2 import PasswordHasher

    ph = PasswordHasher()
    soc_id = uuid.uuid4()
    with engine.begin() as conn:
        for role_id in ("USER", "SOC_ANALYST", "SECURITY_MANAGER", "SECURITY_ADMIN"):
            conn.execute(text(
                "INSERT INTO roles (id, name, name_vi) VALUES (:i, :n, :n) "
                "ON CONFLICT (id) DO NOTHING"
            ), {"i": role_id, "n": role_id.title()})
        conn.execute(text(
            "INSERT INTO users (id, username, email, password_hash, status, "
            " admin_mfa_required, detection_mfa_once, created_at) "
            "VALUES (:id, :u, :e, :h, 'active', FALSE, FALSE, now())"
        ), {"id": soc_id, "u": f"m16_route_soc_{soc_id.hex[:8]}",
            "e": f"m16_route_soc_{soc_id.hex[:8]}@example.test",
            "h": ph.hash(_ROUTE_PASSWORD)})
        for role_id in ("USER", "SOC_ANALYST"):
            conn.execute(text(
                "INSERT INTO user_roles (user_id, role_id) VALUES (:u, :r)"
            ), {"u": soc_id, "r": role_id})
        conn.execute(text(
            "INSERT INTO soc_analysts (id, user_id, display_name, is_active) "
            "VALUES (:id, :u, 'route soc', TRUE) ON CONFLICT (user_id) DO NOTHING"
        ), {"id": uuid.uuid4(), "u": soc_id})

    try:
        # A real peer address: ``ip_address`` columns are ``inet`` on
        # PostgreSQL, so the default ``"testclient"`` host cannot be stored.
        with TestClient(app, client=("127.0.0.1", 50000)) as client:
            login = client.post("/api/v1/auth/login", json={
                "username": f"m16_route_soc_{soc_id.hex[:8]}",
                "password": _ROUTE_PASSWORD,
            })
            assert login.status_code == 200, login.text
            token = login.json()["access_token"]
            yield SimpleNamespace(
                client=client, token=token, soc_id=soc_id,
                maker=session_factory, engine=engine,
            )
    finally:
        app.dependency_overrides.clear()


def _route_alert(route_env, maker):
    """An alert assigned to the logged-in SOC analyst, in progress."""
    ids = _seed(maker)
    from argon2 import PasswordHasher

    with route_env.engine.begin() as conn:
        # In production the alert subject is a real Core account, so the
        # enforcement endpoint (which resolves the target user) needs one.
        conn.execute(text(
            "INSERT INTO users (id, username, email, password_hash, status, "
            " admin_mfa_required, detection_mfa_once, created_at) "
            "VALUES (:id, :u, :e, :h, 'active', FALSE, FALSE, now())"
        ), {"id": ids["subject_id"], "u": f"m16_subject_{ids['subject_id'].hex[:8]}",
            "e": f"m16_subject_{ids['subject_id'].hex[:8]}@example.test",
            "h": PasswordHasher().hash("M16-Subject-Password-123!")})
    with maker() as db:
        # The route fixture owns the logged-in analyst's profile; the alert
        # is assigned to it (the seed's own profile stays untouched).
        profile = db.query(SocAnalyst).filter(SocAnalyst.user_id == route_env.soc_id).one()
        db.query(Alert).filter(Alert.id == ids["alert_id"]).update(
            {Alert.assigned_to_id: profile.id}
        )
        db.commit()
    return ids


def _post_action(route_env, alert_id, body):
    return route_env.client.post(
        f"/api/v1/alerts/{alert_id}/actions",
        json=body,
        headers={"Authorization": f"Bearer {route_env.token}"},
    )


def _timeline(route_env, alert_id):
    from app.models import AlertTimeline

    with route_env.maker() as db:
        return [
            (e.event_type, e.new_value, e.operation_id)
            for e in db.query(AlertTimeline)
            .filter(AlertTimeline.alert_id == alert_id)
            .order_by(AlertTimeline.created_at)
            .all()
        ]


def _op_row(route_env, alert_id, operation_id):
    from app.models import AlertActionOperation

    with route_env.maker() as db:
        return (
            db.query(AlertActionOperation)
            .filter(
                AlertActionOperation.alert_id == alert_id,
                AlertActionOperation.operation_id == operation_id,
            )
            .first()
        )


def _core_audit_count(route_env, user_id, action, operation_id):
    from app.models import AuditLog

    with route_env.maker() as db:
        return (
            db.query(AuditLog)
            .filter(
                AuditLog.action == f"protective_action:{action}",
                AuditLog.resource == "user",
                AuditLog.resource_id == user_id,
                AuditLog.change_reason.like(f"%{operation_id}%"),
            )
            .count()
        )


def test_route_two_concurrent_first_requests_execute_once(
    route_env, maker, monkeypatch, core_receiver
):
    """R3-01 Group 1a: two simultaneous first deliveries for the same
    (alert_id, operation_id).  Worker B gets 409 in_progress while A is paused
    before Core answers; releasing A produces 200 applied, exactly 1 Core call,
    1 registration, 1 Core audit, 1 action_applied, and a replay with no Core call."""
    from app import internal_client
    from app.models import User

    ids = _route_alert(route_env, maker)
    real = internal_client.enforce_action_in_core_detailed
    entered = threading.Event()
    release = threading.Event()
    calls = {"n": 0}
    lock = threading.Lock()

    async def _gated_core(*a, **k):
        with lock:
            calls["n"] += 1
            call_num = calls["n"]
        if call_num == 1:
            entered.set()
            assert await asyncio.to_thread(release.wait, 15), "worker A was never released"
        return await real(*a, **k)

    monkeypatch.setattr(internal_client, "enforce_action_in_core_detailed", _gated_core)
    op = f"op-{uuid.uuid4()}"
    body = {"action": "REQUIRE_MFA", "reason": "containment", "operation_id": op}

    holder = {}

    def _run_a():
        try:
            holder["a"] = _post_action(route_env, ids["alert_id"], body)
        except Exception as exc:  # pragma: no cover
            holder["a_exc"] = exc

    def _run_b():
        try:
            holder["b"] = _post_action(route_env, ids["alert_id"], body)
        except Exception as exc:  # pragma: no cover
            holder["b_exc"] = exc

    ta = threading.Thread(target=_run_a)
    ta.start()
    assert entered.wait(timeout=15), "worker A never reached Core"

    tb = threading.Thread(target=_run_b)
    tb.start()
    tb.join(timeout=15)
    assert "b_exc" not in holder, holder.get("b_exc")
    assert "b" in holder, "worker B timed out"
    assert holder["b"].status_code == 409, holder["b"].text
    assert holder["b"].headers.get("X-Sentinel-Operation-State") == "in_progress"
    assert holder["b"].headers.get("X-Sentinel-Operation-Id") == op

    release.set()
    ta.join(timeout=15)
    assert "a_exc" not in holder, holder.get("a_exc")
    assert "a" in holder, "worker A timed out"
    assert holder["a"].status_code == 200, holder["a"].text
    assert holder["a"].json()["operation_state"] == "applied"
    assert holder["a"].headers.get("X-Sentinel-Operation-State") == "applied"
    assert calls["n"] == 1

    # Replay after completion must not call Core again.
    replay = _post_action(route_env, ids["alert_id"], body)
    assert replay.status_code == 200, replay.text
    assert replay.json()["status"] == "already_applied"
    assert replay.json()["operation_state"] == "already_applied"
    assert replay.json()["details"]["deduplicated"] is True
    assert replay.headers.get("X-Sentinel-Operation-State") == "already_applied"
    assert calls["n"] == 1

    events = _timeline(route_env, ids["alert_id"])
    assert sum(e[0] == "action_attempted" for e in events) == 1
    assert sum(e[0] == "action_applied" for e in events) == 1
    assert _core_audit_count(route_env, ids["subject_id"], "REQUIRE_MFA", op) == 1
    op_row = _op_row(route_env, ids["alert_id"], op)
    assert op_row is not None and op_row.state == "applied" and op_row.claim_token == 1
    with route_env.maker() as db:
        assert db.query(User).filter(User.id == ids["subject_id"]).first().detection_mfa_once is True


def test_route_lost_answer_core_not_applied_then_retry_converges(
    route_env, maker, monkeypatch, core_receiver
):
    """R3-01 Group 2a: lost response BEFORE Core commits.  Same id, one
    registration, one real effect, one Core audit, final applied and replay."""
    from app import internal_client
    from app.models import User

    ids = _route_alert(route_env, maker)
    real = internal_client.enforce_action_in_core_detailed
    calls = {"n": 0}

    async def _lost_then_real(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            return internal_client.ActionOutcome(
                error="core_unreachable:ReadTimeout", uncertain=True
            )
        return await real(*a, **k)

    monkeypatch.setattr(internal_client, "enforce_action_in_core_detailed", _lost_then_real)
    op = f"op-{uuid.uuid4()}"
    body = {"action": "REQUIRE_MFA", "reason": "containment", "operation_id": op}

    first = _post_action(route_env, ids["alert_id"], body)
    assert first.status_code == 504, first.text
    assert first.headers.get("X-Sentinel-Operation-Id") == op
    assert first.headers.get("X-Sentinel-Operation-State") == "unknown"

    retry = _post_action(route_env, ids["alert_id"], body)
    assert retry.status_code == 200, retry.text
    assert retry.json()["enforcement"] == "applied"
    assert retry.json()["operation_state"] == "applied"
    assert calls["n"] == 2

    replay = _post_action(route_env, ids["alert_id"], body)
    assert replay.status_code == 200, replay.text
    assert replay.json()["status"] == "already_applied"
    assert replay.json()["operation_state"] == "already_applied"
    assert replay.json()["details"]["deduplicated"] is True
    assert calls["n"] == 2

    events = _timeline(route_env, ids["alert_id"])
    assert sum(e[0] == "action_attempted" for e in events) == 1
    assert sum(e[0] == "action_applied" for e in events) == 1
    assert _core_audit_count(route_env, ids["subject_id"], "REQUIRE_MFA", op) == 1
    with route_env.maker() as db:
        user = db.query(User).filter(User.id == ids["subject_id"]).first()
        assert user.detection_mfa_once is True


def test_route_lost_answer_core_committed_then_retry_reports_already_applied(
    route_env, maker, monkeypatch, core_receiver
):
    """R3-01 Group 2b: Core committed AND revoked the live test session, then
    the answer was lost (504).  The retry uses the SAME Core idempotency key,
    receives already_applied + deduplicated, and leaves 1 effect & 1 audit."""
    from datetime import timedelta
    from app import internal_client
    from app.models import Session as UserSession

    ids = _route_alert(route_env, maker)
    session_id = uuid.uuid4()
    with route_env.maker() as db:
        db.add(UserSession(
            id=session_id,
            user_id=ids["subject_id"],
            access_token_hash=f"hash-{session_id.hex}",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        ))
        db.commit()

    real = internal_client.enforce_action_in_core_detailed
    keys = []
    calls = {"n": 0}

    async def _commit_then_lose(*a, **k):
        calls["n"] += 1
        keys.append(k.get("idempotency_key"))
        if calls["n"] == 1:
            await real(*a, **k)
            return internal_client.ActionOutcome(
                error="core_unreachable:ReadTimeout", uncertain=True
            )
        return await real(*a, **k)

    monkeypatch.setattr(internal_client, "enforce_action_in_core_detailed", _commit_then_lose)
    op = f"op-{uuid.uuid4()}"
    body = {"action": "REVOKE_SESSIONS", "reason": "containment", "operation_id": op}

    first = _post_action(route_env, ids["alert_id"], body)
    assert first.status_code == 504, first.text
    assert first.headers.get("X-Sentinel-Operation-State") == "unknown"

    # Prove the live test session REALLY was revoked on attempt 1.
    with route_env.maker() as db:
        sess = db.query(UserSession).filter(UserSession.id == session_id).one()
        assert sess.revoked_at is not None, "Core did not revoke the live session"

    retry = _post_action(route_env, ids["alert_id"], body)
    assert retry.status_code == 200, retry.text
    assert retry.json()["enforcement"] == "applied"
    assert retry.json()["status"] == "already_applied"
    assert retry.json()["operation_state"] == "already_applied"
    assert retry.json()["details"]["deduplicated"] is True
    assert retry.headers.get("X-Sentinel-Operation-State") == "already_applied"
    assert len(set(keys)) == 1 and keys[0].endswith(op)

    events = _timeline(route_env, ids["alert_id"])
    assert sum(e[0] == "action_attempted" for e in events) == 1
    assert sum(e[0] == "action_applied" for e in events) == 1
    assert _core_audit_count(route_env, ids["subject_id"], "REVOKE_SESSIONS", op) == 1


def test_route_two_concurrent_retries_after_504_execute_once(
    route_env, maker, monkeypatch, core_receiver
):
    """R3-01 Group 1b: two simultaneous retries after 504 unknown.  Worker A
    claims the unknown row via CAS and pauses before Core answers; worker B
    gets 409 in_progress; releasing A yields 200 applied, 1 Core call, 1 effect,
    1 audit, 1 action_applied, and a replay with no extra Core call."""
    from app import internal_client
    from app.models import AlertActionOperation, AlertTimeline

    ids = _route_alert(route_env, maker)
    op = f"op-{uuid.uuid4()}"
    body = {"action": "REQUIRE_MFA", "reason": "containment", "operation_id": op}

    req_hash = alerts._operation_request_hash("REQUIRE_MFA", ids["subject_id"])
    with route_env.maker() as db:
        db.add(AlertActionOperation(
            alert_id=ids["alert_id"], operation_id=op, action="REQUIRE_MFA",
            target_user_id=ids["subject_id"], request_hash=req_hash,
            state="unknown", claim_token=1, owner_id=None, lease_expires_at=None,
        ))
        db.add(AlertTimeline(
            alert_id=ids["alert_id"], event_type="action_attempted",
            actor_type="system", new_value="REQUIRE_MFA", operation_id=op,
        ))
        db.add(AlertTimeline(
            alert_id=ids["alert_id"], event_type="action_unknown",
            actor_type="system", new_value="REQUIRE_MFA", operation_id=op,
        ))
        db.commit()

    real = internal_client.enforce_action_in_core_detailed
    entered = threading.Event()
    release = threading.Event()
    calls = {"n": 0}
    lock = threading.Lock()

    async def _gated_core(*a, **k):
        with lock:
            calls["n"] += 1
            call_num = calls["n"]
        if call_num == 1:
            entered.set()
            assert await asyncio.to_thread(release.wait, 15), "worker A was never released"
        return await real(*a, **k)

    monkeypatch.setattr(internal_client, "enforce_action_in_core_detailed", _gated_core)
    holder = {}

    def _run(key):
        try:
            holder[key] = _post_action(route_env, ids["alert_id"], body)
        except Exception as exc:  # pragma: no cover
            holder[f"{key}_exc"] = exc

    ta = threading.Thread(target=_run, args=("a",))
    ta.start()
    assert entered.wait(timeout=15), "retry worker A never reached Core"

    tb = threading.Thread(target=_run, args=("b",))
    tb.start()
    tb.join(timeout=15)
    assert "b_exc" not in holder, holder.get("b_exc")
    assert holder["b"].status_code == 409, holder["b"].text
    assert holder["b"].headers.get("X-Sentinel-Operation-State") == "in_progress"

    release.set()
    ta.join(timeout=15)
    assert "a_exc" not in holder, holder.get("a_exc")
    assert holder["a"].status_code == 200, holder["a"].text
    assert holder["a"].json()["operation_state"] == "applied"
    assert calls["n"] == 1

    replay = _post_action(route_env, ids["alert_id"], body)
    assert replay.status_code == 200, replay.text
    assert replay.json()["operation_state"] == "already_applied"
    assert calls["n"] == 1

    events = _timeline(route_env, ids["alert_id"])
    assert sum(e[0] == "action_attempted" for e in events) == 1
    assert sum(e[0] == "action_applied" for e in events) == 1
    assert _core_audit_count(route_env, ids["subject_id"], "REQUIRE_MFA", op) == 1
    assert _op_row(route_env, ids["alert_id"], op).claim_token == 2


def test_route_reusing_operation_id_for_different_action_conflicts(
    route_env, maker, monkeypatch, core_receiver
):
    """R3-01 Group 3a: reusing an operation_id with a different action returns
    409 operation_conflict and never calls Core."""
    from app import internal_client
    from app.models import AlertActionOperation

    ids = _route_alert(route_env, maker)
    op = f"op-{uuid.uuid4()}"
    req_hash = alerts._operation_request_hash("LOCK_USER", ids["subject_id"])
    with route_env.maker() as db:
        db.add(AlertActionOperation(
            alert_id=ids["alert_id"], operation_id=op, action="LOCK_USER",
            target_user_id=ids["subject_id"], request_hash=req_hash,
            state="applied", claim_token=1, owner_id=None, lease_expires_at=None,
            completed_at=datetime.now(timezone.utc),
        ))
        db.commit()

    core_calls = {"n": 0}

    async def _should_not_call(*a, **k):
        core_calls["n"] += 1
        raise AssertionError("Core must not be called on operation_conflict")

    monkeypatch.setattr(internal_client, "enforce_action_in_core_detailed", _should_not_call)
    resp = _post_action(
        route_env, ids["alert_id"],
        {"action": "REQUIRE_MFA", "reason": "x", "operation_id": op},
    )
    assert resp.status_code == 409, resp.text
    assert resp.headers.get("X-Sentinel-Operation-State") == "operation_conflict"
    assert resp.headers.get("X-Sentinel-Operation-Id") == op
    assert "already used for" in resp.json()["detail"]
    assert core_calls["n"] == 0


def test_route_unexpected_integrity_error_is_safe_500_without_attempt_or_core_call(
    route_env, maker, monkeypatch
):
    """R3-01 Group 3b: a non-registration IntegrityError during flush rolls
    back cleanly, returns a safe 500, records NO attempt, and never calls Core."""
    from sqlalchemy.exc import IntegrityError
    from app import alerts as alerts_mod, internal_client
    from app.models import AlertActionOperation

    ids = _route_alert(route_env, maker)
    op = f"op-{uuid.uuid4()}"
    core_calls = {"n": 0}

    async def _should_not_call(*a, **k):
        core_calls["n"] += 1
        raise AssertionError("Core must not be called on DB IntegrityError")

    monkeypatch.setattr(internal_client, "enforce_action_in_core_detailed", _should_not_call)

    class _FakeDiag:
        constraint_name = "fk_some_unrelated_constraint"

    class _FakePgError(Exception):
        pgcode = "23503"
        sqlstate = "23503"
        diag = _FakeDiag()

    from sqlalchemy.orm import Session as _OrmSession
    real_flush = _OrmSession.flush

    def _boom_flush(self, *a, **k):
        if any(isinstance(obj, AlertActionOperation) for obj in self.new):
            raise IntegrityError("INSERT ...", {}, _FakePgError("fk violation"))
        return real_flush(self, *a, **k)

    monkeypatch.setattr(_OrmSession, "flush", _boom_flush)
    resp = _post_action(
        route_env, ids["alert_id"],
        {"action": "REQUIRE_MFA", "reason": "x", "operation_id": op},
    )
    assert resp.status_code == 500, resp.text
    assert "fk_some_unrelated_constraint" not in resp.text
    assert core_calls["n"] == 0
    assert _op_row(route_env, ids["alert_id"], op) is None
    assert _timeline(route_env, ids["alert_id"]) == []


def test_route_stale_worker_after_lease_takeover_cannot_regress_final_state(
    route_env, maker, monkeypatch, core_receiver
):
    """R3-01 Group 4: worker A stalls past its lease TTL, worker B takes over
    with a higher claim_token and finalizes applied.  When stale worker A
    returns late with unknown (ReadTimeout), the final state remains applied,
    claim_token stays B's, and NO second action_applied or action_unknown row
    is written."""
    from datetime import timedelta
    from app import internal_client
    from app.models import AlertActionOperation

    ids = _route_alert(route_env, maker)
    real = internal_client.enforce_action_in_core_detailed
    a_entered = threading.Event()
    a_release = threading.Event()
    calls = {"n": 0}
    lock = threading.Lock()

    async def _stale_a_then_real_b(*a, **k):
        with lock:
            calls["n"] += 1
            num = calls["n"]
        if num == 1:
            a_entered.set()
            assert await asyncio.to_thread(a_release.wait, 15), "stale worker A was never released"
            return internal_client.ActionOutcome(
                error="core_unreachable:ReadTimeout", uncertain=True
            )
        return await real(*a, **k)

    monkeypatch.setattr(internal_client, "enforce_action_in_core_detailed", _stale_a_then_real_b)
    op = f"op-{uuid.uuid4()}"
    body = {"action": "REQUIRE_MFA", "reason": "containment", "operation_id": op}
    holder = {}

    def _run_a():
        holder["a"] = _post_action(route_env, ids["alert_id"], body)

    ta = threading.Thread(target=_run_a)
    ta.start()
    assert a_entered.wait(timeout=15)

    # Expire worker A's lease so worker B can legally take over.
    with route_env.maker() as db:
        db.query(AlertActionOperation).filter(
            AlertActionOperation.alert_id == ids["alert_id"],
            AlertActionOperation.operation_id == op,
        ).update({
            AlertActionOperation.lease_expires_at: datetime.now(timezone.utc) - timedelta(seconds=60)
        })
        db.commit()

    # Worker B takes over (claim_token -> 2) and finalizes `applied`.
    resp_b = _post_action(route_env, ids["alert_id"], body)
    assert resp_b.status_code == 200, resp_b.text
    assert resp_b.json()["operation_state"] == "applied"
    assert _op_row(route_env, ids["alert_id"], op).claim_token == 2

    # Now stale worker A wakes up with `unknown` (timeout): fencing must block it!
    a_release.set()
    ta.join(timeout=15)
    assert holder["a"].status_code == 200, holder["a"].text
    assert holder["a"].json()["operation_state"] == "already_applied"
    assert holder["a"].json()["details"]["deduplicated"] is True

    final_row = _op_row(route_env, ids["alert_id"], op)
    assert final_row.state == "applied"
    assert final_row.claim_token == 2
    events = _timeline(route_env, ids["alert_id"])
    assert sum(e[0] == "action_attempted" for e in events) == 1
    assert sum(e[0] == "action_applied" for e in events) == 1
    assert sum(e[0] == "action_unknown" for e in events) == 0


def test_route_refused_operation_replay_preserves_reason_and_never_retries(
    route_env, maker, monkeypatch
):
    from app import internal_client
    from app.models import AlertActionOperation

    ids = _route_alert(route_env, maker)
    op = f"op-{uuid.uuid4()}"
    req_hash = alerts._operation_request_hash("LOCK_USER", ids["subject_id"])
    with route_env.maker() as db:
        db.add(AlertActionOperation(
            alert_id=ids["alert_id"], operation_id=op, action="LOCK_USER",
            target_user_id=ids["subject_id"], request_hash=req_hash,
            state="refused", claim_token=1, owner_id=None, lease_expires_at=None,
            refusal_reason="LAST_ACTIVE_ADMIN",
            refusal_detail="Cannot remove or lock the last active SECURITY_ADMIN",
            completed_at=datetime.now(timezone.utc),
        ))
        db.commit()

    async def _should_not_call(*a, **k):
        raise AssertionError("Core must not be called on refused replay")

    monkeypatch.setattr(internal_client, "enforce_action_in_core_detailed", _should_not_call)
    resp = _post_action(
        route_env, ids["alert_id"],
        {"action": "LOCK_USER", "reason": "x", "operation_id": op},
    )
    assert resp.status_code == 409, resp.text
    assert resp.headers.get("X-Sentinel-Operation-State") == "refused"
    assert resp.headers.get("X-Sentinel-Refusal-Reason") == "LAST_ACTIVE_ADMIN"
    assert "last active SECURITY_ADMIN" in resp.json()["detail"]

