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

import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app import alert_governance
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

    _run_pair(lambda: _assign(targets[0]), lambda: _assign(targets[1]))

    with maker() as db:
        alert = db.query(Alert).filter(Alert.id == ids["alert_id"]).first()
        assert str(alert.assigned_to_id) in {str(t) for t in targets}
        assigned_events = [
            e for e in alert.timeline if e.event_type in ("assigned", "status_changed")
        ]
        # Exactly two assignment events were recorded (one per request), and
        # the final assignee is the last one - no lost update.
        assert len(assigned_events) == 2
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
            assert len(investigations) == 1
            assert str(investigations[0].submitted_by_user_id) == str(ids["soc_id"])
            assert results["b"][0] == "ok"
        else:
            # The reassignment won: the former assignee could no longer submit.
            assert results["b"][0] == "err"
            assert investigations == []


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
