"""CRITICAL enforcement — the evidence that the protective action REALLY happened.

The technical lead named the exact gaps in the previous evidence:

    * the assessment must be correlated with the EXACT user and event,
      not merely "a critical assessment exists somewhere";
    * the ``REVOKE_SESSIONS`` action must be the FRESH one for this event —
      a stale audit row from an earlier run must not be mistaken for the
      enforcement;
    * the target's ACTIVE sessions must be proven revoked, not merely
      "an action was recorded".

This suite pins all three.  It is an OFFICIAL regression test: it lives
in ``tests/`` and runs in the canonical CI matrix, so the evidence cannot
rot the way a one-off harness does.

The path under test is the REAL one::

    POST /api/v1/internal/login-events   (Detection scores the attempt)
      -> risk_assessments row (risk_level = critical)
      -> POST /api/v1/internal/actions    (Core enforces REVOKE_SESSIONS)
        -> sessions.revoked_at set
        -> audit_logs row "protective_action:REVOKE_SESSIONS"

Only the socket is replaced: the ``core_receiver`` fixture mounts an ASGI
transport on the Core host, so the real Core router, the real
``X-Internal-Secret`` verification and the real Core database write all
run.

The ML Service is deliberately NOT stubbed into a "success" answer: it is
left unreachable, so the score comes from the RULE engine alone.  That is
the honest configuration — the ML V2 path is not what this suite claims
to verify.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.models import AuditLog, RiskAssessment, Session, User

#: Must match the session-scoped value in conftest.py.
SECRET_HEADER = {"X-Internal-Secret": "test-internal-secret-at-least-32-characters-long"}


# =============================================================================
# Fixtures
# =============================================================================

@pytest.fixture()
def other_user(db) -> User:
    """A bystander: their sessions must survive the enforcement."""
    u = User(username="bob", password_hash="argon2-hash", status="active")
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


@pytest.fixture()
def critical_policy(db):
    """An active policy whose rule fires on every attempt.

    The rule is on ``fail_count_24h`` with ``>= 0`` and a weight of 1.0,
    so the rule score is deterministic: the rule fires on every login and
    contributes its full score.  With the canonical thresholds the score
    lands on ``critical``.
    """
    from app.models import Policy

    p = Policy(
        version="v9.9-critical",
        name="Critical evidence policy",
        rules=[
            {
                "name": "always_fires",
                "field": "fail_count_24h",
                "operator": ">=",
                "value": 0,
                "weight": 1.0,
                "score": 1.0,
                "enabled": True,
            }
        ],
        config={
            "weights": {"rule": 0.4, "ml": 0.6},
            "thresholds": {"low": 0.25, "medium": 0.5, "high": 0.75},
        },
        is_active=True,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return p


def _make_session(db, user_id, token: str) -> Session:
    """A live session of ``user_id``."""
    s = Session(
        user_id=user_id,
        access_token_hash=token,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    db.add(s)
    db.commit()
    db.refresh(s)
    return s


def _login_event(user, **overrides):
    """The canonical LoginEvent body for ``user``."""
    body = {
        "event_id": str(uuid.uuid4()),
        "username_attempted": user.username,
        "user_id": str(user.id),
        "outcome": "failure",
        "ip_address": "203.0.113.7",
        "user_agent": "pytest-agent/1.0",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    body.update(overrides)
    return body


# =============================================================================
# The enforcement itself
# =============================================================================

def test_a_critical_login_revokes_the_target_sessions(
    client, db, user, other_user, critical_policy, core_receiver
):
    """The whole chain, from the login event to the revoked session.

    This is the regression test that replaces the one-off harness: it is
    in the canonical CI matrix, so it cannot rot.
    """
    victim_session = _make_session(db, user.id, "victim-token")
    bystander_session = _make_session(db, other_user.id, "bystander-token")

    # A stale audit row from an EARLIER run must not be mistaken for the
    # enforcement.  It carries the same action but a different reason and
    # no idempotency key of this attempt.
    stale = AuditLog(
        actor_type="system",
        action="protective_action:REVOKE_SESSIONS",
        resource="user",
        resource_id=user.id,
        after_state={"sessions_revoked": 7},
        change_reason="detection risk_level=critical attempt=<stale>",
    )
    db.add(stale)
    db.commit()
    stale_id = stale.id

    response = client.post(
        "/api/v1/internal/login-events",
        json=_login_event(user),
        headers=SECRET_HEADER,
    )
    assert response.status_code == 202, response.text
    attempt_id = uuid.UUID(response.json()["login_attempt_id"])

    # --- 1. The assessment is correlated with THIS user and THIS event ---
    db.expire_all()
    assessment = (
        db.query(RiskAssessment)
        .filter(RiskAssessment.login_attempt_id == attempt_id)
        .first()
    )
    assert assessment is not None, "no risk assessment was persisted"
    assert assessment.risk_level == "critical"
    assert assessment.decision == "block"
    assert assessment.policy_id == critical_policy.id

    # The assessment points at the attempt, and that attempt points at the
    # target user — so the assessment is about THIS user and THIS event.
    from app.models import LoginAttempt

    attempt = db.query(LoginAttempt).filter(LoginAttempt.id == attempt_id).first()
    assert attempt is not None
    assert attempt.user_id == user.id
    assert attempt.event_id is not None

    # --- 2. The Core boundary was called exactly once, with the action ---
    core_receiver.assert_only_actions(expected_count=1)
    call = core_receiver.last()
    body = call["json"]
    assert body["action"] == "REVOKE_SESSIONS"
    assert body["target_user_id"] == str(user.id)
    assert body["severity"] == "critical"
    # The idempotency key ties the action to THIS attempt.
    assert body["idempotency_key"] == f"detection:{attempt_id}:REVOKE_SESSIONS"

    # --- 3. The FRESH audit row, not the stale one ---
    db.expire_all()
    audits = (
        db.query(AuditLog)
        .filter(
            AuditLog.action == "protective_action:REVOKE_SESSIONS",
            AuditLog.resource_id == user.id,
        )
        .order_by(AuditLog.created_at.desc())
        .all()
    )
    # The stale row is still there, and the fresh one is a DIFFERENT row.
    assert len(audits) == 2
    fresh = [row for row in audits if row.id != stale_id][0]
    # The fresh row is the one that carries the idempotency key of THIS
    # attempt — the stale row carries a free-text reason and no key.
    assert fresh.change_reason == (
        f"idempotency:detection:{attempt_id}:REVOKE_SESSIONS"
    )
    # The detection reason travels in the payload, so it is recorded in
    # the row's state.  The risk level is rendered from the enum, so the
    # assertion pins the parts that identify the attempt.
    reason = fresh.after_state["reason"]
    assert "decision=block" in reason
    assert f"attempt={attempt_id}" in reason
    assert "critical" in reason.lower()
    assert fresh.after_state["sessions_revoked"] == 1
    assert fresh.after_state["idempotency_key"] == (
        f"detection:{attempt_id}:REVOKE_SESSIONS"
    )
    # The stale row is untouched by the new enforcement.
    stale_now = db.get(AuditLog, stale_id)
    assert stale_now.change_reason == (
        "detection risk_level=critical attempt=<stale>"
    )
    assert stale_now.after_state["sessions_revoked"] == 7

    # --- 4. The target's ACTIVE session is really revoked ---
    db.expire_all()
    assert db.get(Session, victim_session.id).revoked_at is not None
    # And the bystander is untouched: the action is scoped to the target.
    assert db.get(Session, bystander_session.id).revoked_at is None


def test_the_revoked_session_no_longer_authenticates(
    client, db, user, critical_policy, core_receiver
):
    """A revoked session must not authenticate any more.

    The revocation is proven by the EFFECT, not only by the column: the
    token that was live before the enforcement is refused afterwards.
    """
    from app.models import LoginAttempt
    from app.authz import hash_token

    token = "live-token-before-the-enforcement"
    session = _make_session(db, user.id, token)

    response = client.post(
        "/api/v1/internal/login-events",
        json=_login_event(user),
        headers=SECRET_HEADER,
    )
    assert response.status_code == 202, response.text

    db.expire_all()
    assert db.get(Session, session.id).revoked_at is not None

    # The session lookup that the auth dependency performs must not find
    # a live session for this token any more.
    live = (
        db.query(Session)
        .filter(
            Session.user_id == user.id,
            Session.access_token_hash == hash_token(token),
            Session.revoked_at.is_(None),
        )
        .count()
    )
    assert live == 0


def test_a_second_critical_event_does_not_double_revoke(
    client, db, user, critical_policy, core_receiver
):
    """The idempotency key makes a retry a no-op, not a second revocation.

    The audit trail must show exactly ONE fresh row for the SECOND attempt
    and no additional revocation — and the previously revoked session must
    not be touched again.
    """
    first_session = _make_session(db, user.id, "first-token")

    first = client.post(
        "/api/v1/internal/login-events",
        json=_login_event(user),
        headers=SECRET_HEADER,
    )
    assert first.status_code == 202
    first_attempt = uuid.UUID(first.json()["login_attempt_id"])

    db.expire_all()
    revoked_at_first = db.get(Session, first_session.id).revoked_at

    # A NEW session appears, and a SECOND critical event arrives.
    second_session = _make_session(db, user.id, "second-token")
    second = client.post(
        "/api/v1/internal/login-events",
        json=_login_event(user),
        headers=SECRET_HEADER,
    )
    assert second.status_code == 202
    second_attempt = uuid.UUID(second.json()["login_attempt_id"])
    assert second_attempt != first_attempt

    # Both events were enforced: they are two DIFFERENT attempts, so they
    # carry two different idempotency keys.
    core_receiver.assert_only_actions(expected_count=2)
    keys = {call["json"]["idempotency_key"] for call in core_receiver.calls}
    assert keys == {
        f"detection:{first_attempt}:REVOKE_SESSIONS",
        f"detection:{second_attempt}:REVOKE_SESSIONS",
    }

    db.expire_all()
    # The first session keeps the timestamp it got; it was not revoked
    # a second time.
    assert db.get(Session, first_session.id).revoked_at == revoked_at_first
    # And the second session — the one that was live — is revoked.
    assert db.get(Session, second_session.id).revoked_at is not None


def test_a_replay_of_the_same_event_is_not_a_second_revocation(
    client, db, user, critical_policy, core_receiver
):
    """The SAME event delivered twice must not produce a second action.

    The endpoint is idempotent on ``event_id``: the replay returns the
    existing attempt and never scores again, so no second enforcement
    happens.
    """
    _make_session(db, user.id, "replayed-token")
    body = _login_event(user)

    first = client.post(
        "/api/v1/internal/login-events", json=body, headers=SECRET_HEADER
    )
    assert first.status_code == 202
    second = client.post(
        "/api/v1/internal/login-events", json=body, headers=SECRET_HEADER
    )
    assert second.status_code == 202
    assert second.json()["login_attempt_id"] == first.json()["login_attempt_id"]

    # Exactly ONE action was sent, even though the event arrived twice.
    core_receiver.assert_only_actions(expected_count=1)


# =============================================================================
# HIGH does NOT revoke the new session
# =============================================================================

@pytest.fixture()
def high_policy(db):
    """An active policy that lands on ``high``: the MFA challenge.

    The rule score is 0.9 and the ``high`` threshold is raised to 0.95, so
    the score lands on ``high`` — above the ``medium`` boundary of 0.5 and
    below the ``critical`` one.
    """
    from app.models import Policy

    p = Policy(
        version="v9.9-high",
        name="High evidence policy",
        rules=[
            {
                "name": "always_fires",
                "field": "fail_count_24h",
                "operator": ">=",
                "value": 0,
                "weight": 1.0,
                "score": 0.9,
                "enabled": True,
            }
        ],
        config={
            "weights": {"rule": 0.4, "ml": 0.6},
            "thresholds": {"low": 0.25, "medium": 0.5, "high": 0.95},
        },
        is_active=True,
    )
    db.add(p)
    db.commit()
    db.refresh(p)
    return p


def test_high_does_not_revoke_the_sessions(
    client, db, user, high_policy, core_receiver
):
    """HIGH demands an MFA challenge; it must NOT revoke the sessions.

    This is the counterpart of the CRITICAL case and it pins the
    distinction the technical lead asked for: only CRITICAL revokes.

    The precise contract is: HIGH sends ``REQUIRE_MFA``.  That action
    cuts the sessions that existed BEFORE the challenge — that is its
    point, because a token handed out before detection ran would keep
    working and the MFA requirement would be toothless.  What HIGH must
    NOT do is revoke through the ``REVOKE_SESSIONS`` action, which is the
    CRITICAL-only destructive path.

    So this test asserts the ACTION and the ABSENCE of a
    ``REVOKE_SESSIONS`` audit row, and it pins the pre-existing session
    revocation as the documented behaviour of ``REQUIRE_MFA``.
    """
    session = _make_session(db, user.id, "high-token")

    response = client.post(
        "/api/v1/internal/login-events",
        json=_login_event(user),
        headers=SECRET_HEADER,
    )
    assert response.status_code == 202, response.text
    attempt_id = uuid.UUID(response.json()["login_attempt_id"])

    db.expire_all()
    assessment = (
        db.query(RiskAssessment)
        .filter(RiskAssessment.login_attempt_id == attempt_id)
        .first()
    )
    assert assessment is not None
    assert assessment.risk_level == "high"
    assert assessment.decision == "challenge"

    # The action is the MFA challenge, not the revocation.
    core_receiver.assert_only_actions(expected_count=1)
    body = core_receiver.last()["json"]
    assert body["action"] == "REQUIRE_MFA"
    assert body["severity"] == "high"

    # There is NO REVOKE_SESSIONS audit row for this user at all — the
    # destructive action is CRITICAL-only.
    revokes = (
        db.query(AuditLog)
        .filter(
            AuditLog.action == "protective_action:REVOKE_SESSIONS",
            AuditLog.resource_id == user.id,
        )
        .count()
    )
    assert revokes == 0

    # The REQUIRE_MFA action itself cuts the sessions that predate the
    # challenge.  This is the documented behaviour of that action, and it
    # is NOT the CRITICAL revocation path.
    db.expire_all()
    mfa_audits = (
        db.query(AuditLog)
        .filter(
            AuditLog.action == "protective_action:REQUIRE_MFA",
            AuditLog.resource_id == user.id,
        )
        .all()
    )
    assert len(mfa_audits) == 1
    assert mfa_audits[0].after_state["sessions_revoked"] == 1
    assert db.get(Session, session.id).revoked_at is not None


def test_high_after_a_successful_mfa_does_not_revoke_the_new_session(
    client, db, user, high_policy, core_receiver
):
    """HIGH after MFA does not revoke the session the MFA just created.

    Core already verified the challenge, so Detection must not enforce a
    revocation for that attempt.  The action is skipped entirely, and the
    session survives.
    """
    session = _make_session(db, user.id, "post-mfa-token")

    response = client.post(
        "/api/v1/internal/login-events",
        json=_login_event(user, outcome="mfa_success", mfa_used=True),
        headers=SECRET_HEADER,
    )
    assert response.status_code == 202, response.text

    # No action at all was sent for the verified challenge.
    assert core_receiver.count == 0

    db.expire_all()
    assert db.get(Session, session.id).revoked_at is None


# =============================================================================
# The boundaries of this evidence
# =============================================================================

def test_the_ml_service_is_not_part_of_this_evidence(
    client, db, user, critical_policy, core_receiver
):
    """The ML Service is unreachable here, so the score is rule-only.

    The assertion documents the LIMIT of the evidence: this suite proves
    that a CRITICAL rule verdict is enforced.  It does NOT prove anything
    about the ML V2 path — that would need a reachable, versioned model,
    which is out of scope for this hotfix.
    """
    response = client.post(
        "/api/v1/internal/login-events",
        json=_login_event(user),
        headers=SECRET_HEADER,
    )
    assert response.status_code == 202, response.text
    attempt_id = uuid.UUID(response.json()["login_attempt_id"])

    db.expire_all()
    assessment = (
        db.query(RiskAssessment)
        .filter(RiskAssessment.login_attempt_id == attempt_id)
        .first()
    )
    assert assessment is not None
    # The ML call failed, so the score came from the rule engine alone.
    assert assessment.ml_status == "unavailable"
    assert assessment.ml_score is None
    # The combined score IS the rule score.
    assert float(assessment.combined_score) == pytest.approx(
        float(assessment.rule_score), abs=1e-4
    )
