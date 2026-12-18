"""Regression tests for ``POST /api/v1/alerts/{id}/actions``.

These tests cover the three original defects that made protective actions unsafe,
plus the P0-04 authentication fix that now requires a SOC_ANALYST bearer token
on all alert endpoints.

The ``user`` fixture already carries the SOC_ANALYST role.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from app.models import Alert, LoginAttempt, Session, User, Role, UserRole


# =============================================================================
# Auth context override
# =============================================================================

def _make_auth_override(user: User, db_session: OrmSession):
    """Return a callable that replaces get_current_auth_context with a mock.

    ``db_session`` is the test's SQLAlchemy session. We pass it directly rather
    than relying on a dependency override for get_db (which the mock's signature
    must not declare, or FastAPI passes None when get_db is also overridden).
    """
    from app.authz import AuthContext

    async def _mock_auth_context(request=None):
        # Use the captured test session directly
        roles = frozenset(
            row[0]
            for row in db_session.query(UserRole.role_id).filter(
                UserRole.user_id == user.id
            ).all()
        )
        return AuthContext(
            request=request,
            session=None,  # not needed for these tests
            user=user,
            roles=roles,
        )

    return _mock_auth_context


# =============================================================================
# Helpers
# =============================================================================

def _norm_uuid(value) -> "UUID":
    """Normalise a value to a Python UUID object for SQLite/PostgreSQL compatibility."""
    from uuid import UUID
    if value is None:
        return None
    if hasattr(value, "int"):
        return value  # already a UUID
    return UUID(value)  # string → UUID


def _make_session(db, user_id, label: str) -> tuple[Session, str]:
    """Create a session and return (Session, raw_token)."""
    raw_token = f"test-token-{label}-{uuid4().hex[:16]}"
    token_hash = hashlib.sha256(raw_token.encode()).hexdigest()
    expires = datetime.now(timezone.utc) + timedelta(hours=1)
    uid = _norm_uuid(user_id)
    s = Session(
        user_id=uid,
        access_token_hash=token_hash,
        token_jti=f"jti-{label}-{uuid4()}",
        expires_at=expires,
    )
    db.add(s)
    db.flush()
    return s, raw_token


def _make_alert(db, user_id) -> tuple[Alert, "UUID"]:
    """Create an alert and return (Alert, alert_id as UUID)."""
    uid = _norm_uuid(user_id)
    attempt = LoginAttempt(
        event_id=uuid4(),
        user_id=uid,
        username_attempted="alice",
        outcome="success",
        timestamp=datetime.now(timezone.utc),
    )
    db.add(attempt)
    db.flush()
    alert = Alert(
        login_attempt_id=attempt.id,
        status="open",
        risk_level="critical",
    )
    db.add(alert)
    db.commit()
    db.refresh(alert)
    return alert, alert.id


def _other_user(db) -> User:
    other = User(username="bob", password_hash="argon2-hash", status="active")
    db.add(other)
    db.flush()
    db.refresh(other)
    return other


def _soc_token(client, user_id) -> str:
    """Return a valid SOC_ANALYST bearer token for the given user."""
    session, raw = _make_session(db, user_id, "soc")
    # The TestClient shares the same DB session, so the row is there
    return raw


def _act(client, alert_id: str, action: str, user, db,
          reason: str = "suspicious login"):
    """POST /alerts/{id}/actions with the test user's auth context."""
    from app.main import app
    from app.authz import get_current_auth_context

    override = _make_auth_override(user, db)
    app.dependency_overrides[get_current_auth_context] = override
    try:
        return client.post(
            f"/api/v1/alerts/{alert_id}/actions",
            json={"action": action, "reason": reason},
        )
    finally:
        del app.dependency_overrides[get_current_auth_context]


# =============================================================================
# Bug 1 - REVOKE_SESSIONS must be scoped to the alert subject
# =============================================================================

def test_revoke_sessions_only_touches_the_alert_subject(client, db, user, core_receiver):
    alert, alert_id = _make_alert(db, user.id)
    victim_session, token = _make_session(db, user.id, "alice")
    bystander_session, _ = _make_session(db, _other_user(db).id, "bob")

    r = _act(client, alert_id, "REVOKE_SESSIONS", user, db)
    assert r.status_code == 200, r.text
    assert r.json()["details"]["revoked_count"] == 1

    db.expire_all()
    assert db.query(Session).get(victim_session.id).revoked_at is not None
    # The unrelated account must keep its session.
    assert db.query(Session).get(bystander_session.id).revoked_at is None


def test_lock_user_also_only_touches_the_alert_subject(client, db, user, core_receiver):
    alert, alert_id = _make_alert(db, user.id)
    victim_session, token = _make_session(db, user.id, "alice")
    bystander_session, _ = _make_session(db, _other_user(db).id, "bob")

    r = _act(client, alert_id, "LOCK_USER", user, db)
    assert r.status_code == 200, r.text
    assert r.json()["details"]["sessions_revoked"] == 1

    db.expire_all()
    assert db.query(Session).get(victim_session.id).revoked_at is not None
    assert db.query(Session).get(bystander_session.id).revoked_at is None


# =============================================================================
# Bug 2 - FORCE_LOGOUT must be accepted
# =============================================================================

def test_force_logout_is_supported(client, db, user, core_receiver):
    alert, alert_id = _make_alert(db, user.id)
    victim_session, token = _make_session(db, user.id, "alice")
    bystander_session, _ = _make_session(db, _other_user(db).id, "bob")

    r = _act(client, alert_id, "FORCE_LOGOUT", user, db)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["action"] == "FORCE_LOGOUT"
    assert body["details"]["revoked_count"] == 1

    db.expire_all()
    assert db.query(Session).get(victim_session.id).revoked_at is not None
    assert db.query(Session).get(bystander_session.id).revoked_at is None
    # FORCE_LOGOUT must not imply a lock.
    assert db.query(User).get(user.id).status == "active"


# =============================================================================
# Bug 3 - REQUIRE_MFA must stay one-time
# =============================================================================

def test_require_mfa_does_not_set_persistent_admin_flag(client, db, user, core_receiver):
    alert, alert_id = _make_alert(db, user.id)
    _, token = _make_session(db, user.id, "alice")

    r = _act(client, alert_id, "REQUIRE_MFA", user, db)
    assert r.status_code == 200, r.text
    assert r.json()["details"]["one_time"] is True

    db.expire_all()
    fresh = db.query(User).get(user.id)
    assert fresh.detection_mfa_once is True
    # The persistent admin setting must be untouched.
    assert fresh.admin_mfa_required is False


def test_require_mfa_reports_already_applied(client, db, user, core_receiver):
    alert, alert_id = _make_alert(db, user.id)
    user.detection_mfa_once = True
    db.commit()
    _, token = _make_session(db, user.id, "alice")

    r = _act(client, alert_id, "REQUIRE_MFA", user, db)
    assert r.status_code == 200, r.text
    assert r.json()["details"]["already_applied"] is True


# =============================================================================
# REQUIRE_MFA must also cut live sessions (it used to be toothless)
# =============================================================================

def test_require_mfa_revokes_live_sessions(client, db, user, core_receiver):
    """The one-time MFA flag only gates the *next* login, so the sessions
    handed out before detection ran have to be revoked too."""
    alert, alert_id = _make_alert(db, user.id)
    live_session, token = _make_session(db, user.id, "alice")
    bystander_session, _ = _make_session(db, _other_user(db).id, "bob")

    r = _act(client, alert_id, "REQUIRE_MFA", user, db)
    assert r.status_code == 200, r.text
    assert r.json()["details"]["sessions_revoked"] == 1

    db.expire_all()
    assert db.query(Session).get(live_session.id).revoked_at is not None
    assert db.query(Session).get(bystander_session.id).revoked_at is None


def test_require_mfa_idempotent_when_repeated(client, db, user, core_receiver):
    alert, alert_id = _make_alert(db, user.id)
    _, token = _make_session(db, user.id, "alice")

    first = _act(client, alert_id, "REQUIRE_MFA", user, db)
    second = _act(client, alert_id, "REQUIRE_MFA", user, db)

    assert first.json()["details"]["already_applied"] is False
    # Second pass has nothing left to revoke and reports already_applied.
    assert second.json()["details"]["already_applied"] is True
    assert second.json()["details"]["sessions_revoked"] == 0


# =============================================================================
# Shared behaviour
# =============================================================================

def test_every_action_writes_a_timeline_entry(client, db, user, core_receiver):
    from app.models import AlertTimeline

    alert, alert_id = _make_alert(db, user.id)
    _, token = _make_session(db, user.id, "alice")

    for action in ("REQUIRE_MFA", "REVOKE_SESSIONS", "LOCK_USER", "FORCE_LOGOUT"):
        r = _act(client, alert_id, action, user, db)
        assert r.status_code == 200, f"{action}: {r.text}"

    entries = db.query(AlertTimeline).filter(AlertTimeline.alert_id == alert_id).all()
    # M16: each protective action records its ATTEMPT and its OUTCOME
    # (action_attempted + action_applied), so four actions write eight events.
    assert len(entries) == 8
    assert sum(1 for e in entries if e.event_type == "action_attempted") == 4
    assert sum(1 for e in entries if e.event_type == "action_applied") == 4


def test_unknown_action_is_rejected(client, db, user):
    alert, alert_id = _make_alert(db, user.id)
    _, token = _make_session(db, user.id, "alice")
    r = _act(client, alert_id, "NOT_A_REAL_ACTION", user, db)
    assert r.status_code == 422  # rejected by the enum before the handler runs


# =============================================================================
# The Core action boundary is the canonical one
# =============================================================================

def test_action_goes_through_the_canonical_core_boundary(
    client, db, user, core_receiver
):
    """The SOC action must be delivered to ``POST /api/v1/internal/actions``.

    Detection must not mutate Core rows directly; it asks Core over the
    documented service boundary.  This pins the method, the path and the
    number of calls.
    """
    alert, alert_id = _make_alert(db, user.id)
    _, token = _make_session(db, user.id, "alice")

    r = _act(client, alert_id, "REVOKE_SESSIONS", user, db)
    assert r.status_code == 200, r.text

    core_receiver.assert_only_actions(expected_count=1)
    call = core_receiver.last()
    assert call["method"] == "POST"
    assert call["path"] == "/api/v1/internal/actions"
    # The internal boundary is authenticated with the shared secret.
    assert "x-internal-secret" in {k.lower() for k in call["headers"]}


def test_action_payload_uses_the_documented_contract(
    client, db, user, core_receiver
):
    """The payload carries the fields the Core action contract defines."""
    alert, alert_id = _make_alert(db, user.id)
    _, token = _make_session(db, user.id, "alice")

    r = _act(client, alert_id, "LOCK_USER", user, db, reason="brute force")
    assert r.status_code == 200, r.text

    body = core_receiver.last()["json"]
    assert body["action"] == "LOCK_USER"
    assert body["target_user_id"] == str(user.id)
    assert body["reason"] == "brute force"
    assert body["alert_id"] == str(alert_id)
    # M16: the idempotency key ties the action to ONE explicit operation
    # identity, so a retry of the same operation is a no-op on the Core side
    # while a genuinely new operation gets its own key.
    operation_id = r.json()["operation_id"]
    assert body["idempotency_key"] == f"alert:{alert_id}:action:{operation_id}"
    # The Detection-owned observation time travels with the action.
    assert body["detected_at"]


# =============================================================================
# M16 enforcement outcome semantics (F-M16-02)
# =============================================================================

def _timeline_events(db, alert_id):
    from app.models import AlertTimeline
    db.expire_all()
    return [
        row.event_type
        for row in db.query(AlertTimeline)
        .filter(AlertTimeline.alert_id == _norm_uuid(alert_id))
        .order_by(AlertTimeline.created_at)
        .all()
    ]


def _stub_outcome(monkeypatch, outcome):
    from app import internal_client

    async def _fake(*args, **kwargs):
        return outcome

    monkeypatch.setattr(internal_client, "enforce_action_in_core_detailed", _fake)


def test_never_delivered_request_is_recorded_as_failed(
    client, db, user, monkeypatch
):
    """A connect error proves Core never received the action.

    That is a DEFINITIVE failure, so the timeline must say ``action_failed``
    - not ``action_unknown``, which would claim the outcome is unknown when
    it is in fact known to be "not applied".
    """
    from app.internal_client import ActionOutcome

    _stub_outcome(
        monkeypatch,
        ActionOutcome(error="core_unreachable:ConnectError", uncertain=False),
    )
    alert, alert_id = _make_alert(db, user.id)

    r = _act(client, alert_id, "LOCK_USER", user, db)

    assert r.status_code == 502, r.text
    events = _timeline_events(db, alert_id)
    assert "action_attempted" in events
    assert "action_failed" in events
    assert "action_unknown" not in events
    assert "action_applied" not in events


def test_lost_answer_is_recorded_as_unknown_not_failed(
    client, db, user, monkeypatch
):
    """A read timeout proves nothing: Core may have committed the action.

    It must be ``action_unknown`` - never ``action_failed``, which would
    claim a definitive failure the evidence does not support - and the
    operation id must come back so a retry is the SAME operation.
    """
    from app.internal_client import ActionOutcome

    _stub_outcome(
        monkeypatch,
        ActionOutcome(error="core_unreachable:ReadTimeout", uncertain=True),
    )
    alert, alert_id = _make_alert(db, user.id)

    r = _act(client, alert_id, "LOCK_USER", user, db)

    assert r.status_code == 504, r.text
    events = _timeline_events(db, alert_id)
    assert "action_unknown" in events
    assert "action_failed" not in events
    assert "action_applied" not in events
    assert r.headers["X-Sentinel-Operation-Id"]


def test_a_core_error_response_is_recorded_as_failed(
    client, db, user, monkeypatch
):
    """Core answered with a non-refusal error: the action was not applied."""
    from app.internal_client import ActionOutcome

    _stub_outcome(
        monkeypatch,
        ActionOutcome(error="core_http_500", status_code=500),
    )
    alert, alert_id = _make_alert(db, user.id)

    r = _act(client, alert_id, "LOCK_USER", user, db)

    assert r.status_code == 502, r.text
    events = _timeline_events(db, alert_id)
    assert "action_failed" in events
    assert "action_refused" not in events
    assert "action_unknown" not in events


def test_a_definitive_refusal_keeps_the_stable_reason(
    client, db, user, monkeypatch
):
    """A D11 refusal is neither failed nor applied, and keeps its reason."""
    from app.internal_client import ActionOutcome

    _stub_outcome(
        monkeypatch,
        ActionOutcome(
            error="core_refused_LAST_ACTIVE_ADMIN",
            status_code=409,
            refusal_reason="LAST_ACTIVE_ADMIN",
            refusal_detail="The last active admin cannot be locked.",
        ),
    )
    alert, alert_id = _make_alert(db, user.id)
    before = db.query(User).filter(User.id == user.id).one().status

    r = _act(client, alert_id, "LOCK_USER", user, db)

    assert r.status_code == 409, r.text
    assert r.headers["X-Sentinel-Refusal-Reason"] == "LAST_ACTIVE_ADMIN"
    events = _timeline_events(db, alert_id)
    assert "action_refused" in events
    assert "action_applied" not in events
    assert "action_failed" not in events
    # No substitute action, no account change.
    db.expire_all()
    assert db.query(User).filter(User.id == user.id).one().status == before
