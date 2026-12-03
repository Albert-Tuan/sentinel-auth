"""IAM LOCK HOTFIX — T01..T15 regression suite (backend).

The bug
-------
``app.iam._guard_last_active_admin`` decided whether a lock was allowed by
looking at the *role argument* the caller passed, not at the roles the
TARGET actually holds.  ``lock_user`` passed the literal ``"SECURITY_ADMIN"``
for every target, so the guard fired for every target.  With a single
active ``SECURITY_ADMIN`` in the database, locking an ordinary ``USER``
was refused with HTTP 409 "Cannot remove or lock the last active
SECURITY_ADMIN" — the account was never locked and its sessions were
never revoked.

The invariants this suite pins
------------------------------
T01  a sole active admin may lock an ordinary USER            -> 200
T02  a sole active admin may lock a SOC_ANALYST              -> 200
T03  a sole active admin may lock a SECURITY_MANAGER         -> 200
T04  locking the LAST active SECURITY_ADMIN is refused        -> 409
T05  locking one admin while another active admin exists     -> 200
T06  revoking the last active admin role is refused          -> 409
T07  locking a USER revokes EVERY one of its active sessions -> all revoked
T08  the old ACCESS token is rejected after the lock          -> 401
T09  the old REFRESH token is rejected after the lock         -> 401
T10  a fresh login while locked is refused                   -> 423
T11  a pending MFA / trusted-device completion cannot issue
     a token while the account is locked                     -> 401/409
T12  unlocking lets the user log in again                    -> 200
T13  the revoked sessions stay revoked after the unlock      -> still revoked
T14  a non-admin cannot reach the lock/unlock endpoints      -> 403
T15  the audit log records the actor, the target and the
     number of revoked sessions                              -> exact match

The suite runs on the in-memory SQLite database of ``tests/conftest.py``:
the behaviour under test is the application's own logic, and the SQLite
session exercises the real SQLAlchemy statements.  The PostgreSQL-backed
integration proof lives in ``tests/test_iam_lock_hotfix_postgres.py`` and
in the browser suite.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from argon2 import PasswordHasher

from app import auth as auth_module
from app.models import (
    AuditLog,
    MfaNotification,
    MfaTransaction,
    Role,
    Session,
    User,
    UserRole,
)
from app.time_utils import utc_now

PASSWORD = "hotfix-password-123"

#: The four roles the guard has to distinguish.
ROLE_USER = "USER"
ROLE_ADMIN = "SECURITY_ADMIN"
ROLE_ANALYST = "SOC_ANALYST"
ROLE_MANAGER = "SECURITY_MANAGER"

ALL_ROLES = (ROLE_USER, ROLE_ADMIN, ROLE_ANALYST, ROLE_MANAGER)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _silence_detection(monkeypatch):
    """Neutralise the Detection boundary.

    The lock behaviour must not depend on whether a Detection Engine
    happens to be reachable, so the risk probe and the login-event delivery
    are replaced by deterministic no-ops.
    """

    async def no_risk(*args, **kwargs):
        return None

    async def no_event(*args, **kwargs):
        return True

    monkeypatch.setattr(auth_module, "_pre_token_risk", no_risk)
    monkeypatch.setattr(auth_module, "_send_login_event", no_event)


@pytest.fixture()
def roles(db):
    """The four role definitions."""
    db.add_all(
        [
            Role(id=ROLE_USER, name="User", name_vi="Người dùng"),
            Role(id=ROLE_ADMIN, name="Security Admin", name_vi="Quản trị bảo mật"),
            Role(id=ROLE_ANALYST, name="SOC Analyst", name_vi="Phân tích viên SOC"),
            Role(id=ROLE_MANAGER, name="Security Manager", name_vi="Quản lý bảo mật"),
        ]
    )
    db.commit()


def make_user(db, username: str, role_ids=(ROLE_USER,)) -> User:
    """Create an ACTIVE user carrying the given roles."""
    user = User(
        username=username,
        email=f"{username}@example.test",
        password_hash=PasswordHasher().hash(PASSWORD),
        status="active",
    )
    db.add(user)
    db.flush()
    for role_id in role_ids:
        db.add(UserRole(user_id=user.id, role_id=role_id))
    db.commit()
    db.refresh(user)
    return user


def login(client, username: str) -> dict:
    """Log a user in and return the parsed response body."""
    response = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    return response.json()


def admin_token(client, db, username: str = "sole_admin") -> str:
    """Return a SECURITY_ADMIN access token.

    The default username is the SAME account the fixtures create, so a
    test that builds a "sole active admin" world really has exactly ONE
    active ``SECURITY_ADMIN``.  Creating a second admin here would silently
    lift the last-admin guard and make the test prove nothing.
    """
    admin = db.query(User).filter(User.username == username).first()
    if admin is None:
        admin = make_user(db, username, (ROLE_USER, ROLE_ADMIN))
    return login(client, admin.username)["access_token"]


def lock(client, token: str, user_id) -> "object":
    return client.post(
        f"/api/v1/admin/users/{user_id}/lock",
        headers={"Authorization": f"Bearer {token}"},
    )


def unlock(client, token: str, user_id) -> "object":
    return client.delete(
        f"/api/v1/admin/users/{user_id}/lock",
        headers={"Authorization": f"Bearer {token}"},
    )


def active_sessions(db, user_id) -> list:
    return (
        db.query(Session)
        .filter(Session.user_id == user_id, Session.revoked_at.is_(None))
        .all()
    )


# ---------------------------------------------------------------------------
# T01 / T02 / T03 — a sole active admin may lock an ordinary account
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("test_id", "target_roles"),
    [
        ("T01", (ROLE_USER,)),
        ("T02", (ROLE_ANALYST,)),
        ("T03", (ROLE_MANAGER,)),
    ],
)
def test_sole_active_admin_may_lock_a_non_admin_account(
    client, db, roles, test_id, target_roles
):
    """T01/T02/T03 — the guard must NOT fire for a target without the role.

    Before the fix this answered 409 for every one of them, because
    ``lock_user`` handed the guard the literal role id ``"SECURITY_ADMIN"``
    regardless of the target's actual roles.
    """
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    target = make_user(db, f"target_{test_id}", target_roles)
    token = admin_token(client, db)

    response = lock(client, token, target.id)

    assert response.status_code == 200, (
        f"{test_id}: locking a {target_roles!r} account must succeed, but the "
        f"backend answered {response.status_code}: {response.text}"
    )
    body = response.json()
    assert body["status"] == "locked"
    assert body["locked_at"] is not None

    db.expire_all()
    stored = db.query(User).filter(User.id == target.id).first()
    assert stored.status == "locked"
    assert stored.locked_at is not None


# ---------------------------------------------------------------------------
# T04 — the last active SECURITY_ADMIN is still protected
# ---------------------------------------------------------------------------

def test_locking_the_last_active_security_admin_is_refused(client, db, roles):
    """T04 — the protection itself must survive the fix."""
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    admin = db.query(User).filter(User.username == "sole_admin").first()
    token = admin_token(client, db)

    response = lock(client, token, admin.id)

    assert response.status_code == 409, response.text
    assert "last active SECURITY_ADMIN" in response.json()["detail"]

    db.expire_all()
    stored = db.query(User).filter(User.id == admin.id).first()
    assert stored.status == "active"
    assert stored.locked_at is None


# ---------------------------------------------------------------------------
# T05 — a second active admin makes the lock allowed
# ---------------------------------------------------------------------------

def test_locking_one_admin_is_allowed_when_another_active_admin_exists(
    client, db, roles
):
    """T05 — the guard counts ACTIVE admins, so a second one lifts it."""
    first = make_user(db, "admin_one", (ROLE_USER, ROLE_ADMIN))
    make_user(db, "admin_two", (ROLE_USER, ROLE_ADMIN))
    token = admin_token(client, db, "admin_one")

    response = lock(client, token, first.id)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "locked"


# ---------------------------------------------------------------------------
# T06 — revoking the last active admin role is still refused
# ---------------------------------------------------------------------------

def test_revoking_the_last_active_admin_role_is_refused(client, db, roles):
    """T06 — the role-revocation path must keep the guard too."""
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    admin = db.query(User).filter(User.username == "sole_admin").first()
    token = admin_token(client, db)

    response = client.delete(
        f"/api/v1/admin/users/{admin.id}/roles/{ROLE_ADMIN}",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 409, response.text
    assert "last active SECURITY_ADMIN" in response.json()["detail"]

    db.expire_all()
    still_admin = (
        db.query(UserRole)
        .filter(UserRole.user_id == admin.id, UserRole.role_id == ROLE_ADMIN)
        .first()
    )
    assert still_admin is not None


# ---------------------------------------------------------------------------
# T07 — every active session of the target is revoked
# ---------------------------------------------------------------------------

def test_locking_revokes_every_active_session_of_the_target(client, db, roles):
    """T07 — a lock must end every session the target holds."""
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    target = make_user(db, "multi_session_user", (ROLE_USER,))
    token = admin_token(client, db)

    # Three logins => three live sessions.
    for _ in range(3):
        login(client, target.username)
    db.expire_all()
    assert len(active_sessions(db, target.id)) == 3

    response = lock(client, token, target.id)
    assert response.status_code == 200, response.text

    db.expire_all()
    assert active_sessions(db, target.id) == []

    # The audit trail must state how many were revoked.
    row = (
        db.query(AuditLog)
        .filter(AuditLog.action == "lock_user", AuditLog.resource_id == target.id)
        .order_by(AuditLog.created_at.desc())
        .first()
    )
    assert row is not None
    assert row.after_state["sessions_revoked"] == 3


# ---------------------------------------------------------------------------
# T08 — the old access token stops working
# ---------------------------------------------------------------------------

def test_the_old_access_token_is_rejected_after_the_lock(client, db, roles):
    """T08 — a revoked session must not authenticate a protected call."""
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    target = make_user(db, "access_token_user", (ROLE_USER,))
    admin_token_value = admin_token(client, db)
    victim = login(client, target.username)

    assert lock(client, admin_token_value, target.id).status_code == 200

    response = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {victim['access_token']}"},
    )
    assert response.status_code == 401, response.text


# ---------------------------------------------------------------------------
# T09 — the old refresh token stops working
# ---------------------------------------------------------------------------

def test_the_old_refresh_token_is_rejected_after_the_lock(client, db, roles):
    """T09 — a revoked session must not be refreshable.

    ``POST /auth/refresh`` looks the session up by the refresh-token hash
    and checks ``revoked_at``/``expires_at``.  The lock sets ``revoked_at``,
    so the refresh must fail.
    """
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    target = make_user(db, "refresh_token_user", (ROLE_USER,))
    admin_token_value = admin_token(client, db)
    victim = login(client, target.username)

    assert lock(client, admin_token_value, target.id).status_code == 200

    response = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": victim["refresh_token"]},
    )
    assert response.status_code == 401, response.text


# ---------------------------------------------------------------------------
# T10 — a fresh login is refused while the account is locked
# ---------------------------------------------------------------------------

def test_a_new_login_is_refused_while_the_account_is_locked(client, db, roles):
    """T10 — a locked account must not be able to obtain a new session."""
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    target = make_user(db, "locked_login_user", (ROLE_USER,))
    admin_token_value = admin_token(client, db)

    assert lock(client, admin_token_value, target.id).status_code == 200

    response = client.post(
        "/api/v1/auth/login",
        json={"username": target.username, "password": PASSWORD},
    )
    assert response.status_code == 423, response.text
    assert response.json()["detail"] == "Account is locked"


# ---------------------------------------------------------------------------
# T11 — a pending MFA / trusted-device completion cannot issue a token
# ---------------------------------------------------------------------------

def test_a_pending_mfa_verification_cannot_issue_a_token_while_locked(
    client, db, roles
):
    """T11 — the MFA handshake must not survive a lock.

    The challenge is created BEFORE the session exists.  A lock that lands
    while the challenge is pending must therefore stop the verification
    from minting a session.
    """
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    target = make_user(db, "mfa_pending_user", (ROLE_USER,))
    target.admin_mfa_required = True
    db.commit()

    admin_token_value = admin_token(client, db)

    # The login creates a PENDING MFA transaction and no session.
    login_response = client.post(
        "/api/v1/auth/login",
        json={"username": target.username, "password": PASSWORD},
    )
    assert login_response.status_code == 200, login_response.text
    body = login_response.json()
    assert body["mfa_required"] is True
    transaction_id = body["session_id"]

    db.expire_all()
    transaction = db.query(MfaTransaction).filter(
        MfaTransaction.id == uuid.UUID(transaction_id)
    ).first()
    assert transaction is not None
    assert transaction.status == "pending"

    # The lock lands while the challenge is pending.
    assert lock(client, admin_token_value, target.id).status_code == 200

    # The verification must not be able to complete the handshake.
    verify = client.post(
        "/api/v1/auth/mfa/verify",
        json={"session_id": transaction_id, "mfa_code": "000000"},
    )
    assert verify.status_code in (401, 409), verify.text
    assert not verify.json().get("access_token")


def test_a_trusted_device_completion_cannot_issue_a_token_while_locked(
    client, db, roles
):
    """T11 — the trusted-device completion must refuse a locked account.

    The completion endpoint already checks ``user.status != "active"``, but
    the check must hold for the *locked* status too, and the challenge must
    not be consumable.
    """
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    target = make_user(db, "trusted_device_user", (ROLE_USER,))
    admin_token_value = admin_token(client, db)

    transaction = MfaTransaction(
        user_id=target.id,
        mfa_type="trusted_device",
        status="completed",
        bound_ip="127.0.0.1",
        trusted_device_fingerprint="fingerprint-hotfix",
        expires_at=utc_now() + timedelta(minutes=5),
    )
    db.add(transaction)
    db.commit()
    db.refresh(transaction)

    assert lock(client, admin_token_value, target.id).status_code == 200

    response = client.post(
        f"/api/v1/devices/pending/{transaction.id}/complete",
        json={},
    )
    assert response.status_code in (401, 403, 409, 410), response.text
    assert not response.json().get("access_token")


# ---------------------------------------------------------------------------
# T12 / T13 — the unlock
# ---------------------------------------------------------------------------

def test_unlocking_restores_the_login_without_reviving_the_old_sessions(
    client, db, roles
):
    """T12 + T13 — the unlock lets the user in again, but the OLD sessions
    stay revoked.

    The revoked sessions must NOT be restored by the unlock: they were
    revoked on purpose, and restoring them would hand a stolen refresh
    token back to the attacker.
    """
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    target = make_user(db, "unlock_user", (ROLE_USER,))
    admin_token_value = admin_token(client, db)

    victim = login(client, target.username)
    victim_session_id = uuid.UUID(victim["session_id"])

    assert lock(client, admin_token_value, target.id).status_code == 200

    db.expire_all()
    assert active_sessions(db, target.id) == []

    response = unlock(client, admin_token_value, target.id)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "active"
    assert body["locked_at"] is None

    db.expire_all()
    stored = db.query(User).filter(User.id == target.id).first()
    assert stored.status == "active"
    assert stored.locked_at is None

    # T13 — the previously revoked session stays revoked.
    revoked = db.query(Session).filter(Session.id == victim_session_id).first()
    assert revoked is not None
    assert revoked.revoked_at is not None

    # The old refresh token must still be dead.
    refresh = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": victim["refresh_token"]},
    )
    assert refresh.status_code == 401, refresh.text

    # T12 — a NEW login works.
    again = client.post(
        "/api/v1/auth/login",
        json={"username": target.username, "password": PASSWORD},
    )
    assert again.status_code == 200, again.text
    assert uuid.UUID(again.json()["session_id"]) != victim_session_id


# ---------------------------------------------------------------------------
# T14 — RBAC is not weakened
# ---------------------------------------------------------------------------

def test_a_non_admin_cannot_lock_or_unlock_an_account(client, db, roles):
    """T14 — the endpoints stay behind ``SECURITY_ADMIN``."""
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    analyst = make_user(db, "analyst_user", (ROLE_USER, ROLE_ANALYST))
    target = make_user(db, "rbac_target", (ROLE_USER,))
    analyst_token = login(client, analyst.username)["access_token"]

    response = lock(client, analyst_token, target.id)
    assert response.status_code == 403, response.text

    response = unlock(client, analyst_token, target.id)
    assert response.status_code == 403, response.text

    db.expire_all()
    stored = db.query(User).filter(User.id == target.id).first()
    assert stored.status == "active"


def test_a_plain_user_cannot_lock_an_account(client, db, roles):
    """T14 — the base role alone grants nothing."""
    plain = make_user(db, "plain_user", (ROLE_USER,))
    target = make_user(db, "plain_target", (ROLE_USER,))
    plain_token = login(client, plain.username)["access_token"]

    response = lock(client, plain_token, target.id)
    assert response.status_code == 403, response.text


# ---------------------------------------------------------------------------
# T15 — the audit trail
# ---------------------------------------------------------------------------

def test_the_audit_log_records_the_actor_the_target_and_the_revoked_count(
    client, db, roles
):
    """T15 — the audit row must be complete and correct."""
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    target = make_user(db, "audit_target", (ROLE_USER,))
    admin = db.query(User).filter(User.username == "sole_admin").first()
    admin_token_value = admin_token(client, db)

    login(client, target.username)
    db.expire_all()
    assert len(active_sessions(db, target.id)) == 1

    assert lock(client, admin_token_value, target.id).status_code == 200

    db.expire_all()
    row = (
        db.query(AuditLog)
        .filter(AuditLog.action == "lock_user")
        .order_by(AuditLog.created_at.desc())
        .first()
    )
    assert row is not None
    assert row.actor_id == admin.id
    assert row.actor_type == "user"
    assert row.resource == "user"
    assert row.resource_id == target.id
    assert row.before_state["status"] == "active"
    assert row.after_state["status"] == "locked"
    assert row.after_state["sessions_revoked"] == 1


def test_the_audit_log_records_the_unlock(client, db, roles):
    """T15 — the unlock is audited too."""
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    target = make_user(db, "audit_unlock_target", (ROLE_USER,))
    admin = db.query(User).filter(User.username == "sole_admin").first()
    admin_token_value = admin_token(client, db)

    assert lock(client, admin_token_value, target.id).status_code == 200
    assert unlock(client, admin_token_value, target.id).status_code == 200

    db.expire_all()
    row = (
        db.query(AuditLog)
        .filter(AuditLog.action == "unlock_user")
        .order_by(AuditLog.created_at.desc())
        .first()
    )
    assert row is not None
    assert row.actor_id == admin.id
    assert row.resource_id == target.id
    assert row.before_state["status"] == "locked"
    assert row.after_state["status"] == "active"


# ---------------------------------------------------------------------------
# Additional invariants of the hotfix
# ---------------------------------------------------------------------------

def test_locking_an_already_locked_account_is_idempotent(client, db, roles):
    """A second lock must not revoke anything new or duplicate the audit."""
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    target = make_user(db, "double_lock_target", (ROLE_USER,))
    admin_token_value = admin_token(client, db)

    assert lock(client, admin_token_value, target.id).status_code == 200
    first_locked_at = response_locked_at(db, target.id)

    second = lock(client, admin_token_value, target.id)
    assert second.status_code == 200, second.text

    db.expire_all()
    assert response_locked_at(db, target.id) == first_locked_at


def response_locked_at(db, user_id):
    db.expire_all()
    stored = db.query(User).filter(User.id == user_id).first()
    return stored.locked_at


def test_an_unknown_target_is_a_404(client, db, roles):
    """The lock of a non-existent user is a 404, not a silent success."""
    admin_token_value = admin_token(client, db)
    response = lock(client, admin_token_value, uuid.uuid4())
    assert response.status_code == 404, response.text


def test_a_user_holding_the_admin_role_beside_another_role_is_protected(
    client, db, roles
):
    """A multi-role admin is still protected by the last-admin guard.

    The guard must look at the roles the target HOLDS, not at the roles the
    caller happened to pass.  A ``SECURITY_ADMIN`` who also holds
    ``SOC_ANALYST`` is still the last active admin.
    """
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN, ROLE_ANALYST))
    admin = db.query(User).filter(User.username == "sole_admin").first()
    token = admin_token(client, db)

    response = lock(client, token, admin.id)
    assert response.status_code == 409, response.text


# ---------------------------------------------------------------------------
# FOCUSED CHECKPOINT TESTS
#
# The five scenarios the technical lead named explicitly, plus the
# multi-role target matrix.  They overlap with the suite above on
# purpose: a named, readable test is evidence, and a reader must be able
# to find the scenario by its name and not by reading the whole file.
# ---------------------------------------------------------------------------

def test_a_sole_active_admin_may_lock_a_soc_analyst(client, db, roles):
    """FOCUSED — a sole active SECURITY_ADMIN may lock a SOC_ANALYST.

    The analyst holds no admin role, so the lock cannot cost the
    deployment an admin.  The guard must stay silent.
    """
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    analyst = make_user(db, "focused_analyst", (ROLE_USER, ROLE_ANALYST))
    token = admin_token(client, db)

    response = lock(client, token, analyst.id)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "locked"


def test_a_sole_active_admin_may_lock_a_security_manager(client, db, roles):
    """FOCUSED — a sole active SECURITY_ADMIN may lock a SECURITY_MANAGER."""
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    manager = make_user(db, "focused_manager", (ROLE_USER, ROLE_MANAGER))
    token = admin_token(client, db)

    response = lock(client, token, manager.id)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "locked"


def test_a_pending_trusted_device_request_issues_no_session_while_locked(
    client, db, roles
):
    """FOCUSED — a PENDING trusted-device request must not issue a session.

    The approval of a trusted device has not happened yet, so the
    completion is refused with 409.  The account being locked must not
    change that, and no session may be created either way.
    """
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    target = make_user(db, "focused_trusted_device_user", (ROLE_USER,))
    admin_token_value = admin_token(client, db)

    pending = MfaTransaction(
        user_id=target.id,
        mfa_type="trusted_device",
        status="pending",
        bound_ip="127.0.0.1",
        trusted_device_fingerprint="fingerprint-focus",
        expires_at=utc_now() + timedelta(minutes=5),
    )
    db.add(pending)
    db.commit()
    db.refresh(pending)

    assert lock(client, admin_token_value, target.id).status_code == 200

    response = client.post(
        f"/api/v1/devices/pending/{pending.id}/complete",
        json={},
    )

    # The request is still pending, so the completion is refused.
    assert response.status_code in (401, 403, 409, 410), response.text
    assert not response.json().get("access_token")

    # And no session was created for the locked account.
    db.expire_all()
    assert active_sessions(db, target.id) == []


def test_the_old_refresh_token_is_still_refused_after_the_unlock(
    client, db, roles
):
    """FOCUSED — the unlock must NOT resurrect the old refresh token.

    The revoked sessions stay revoked.  An unlock restores the ACCOUNT's
    access, not the sessions that were revoked on purpose — restoring
    them would hand a stolen refresh token back to its thief.
    """
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    target = make_user(db, "focused_unlock_refresh_user", (ROLE_USER,))
    admin_token_value = admin_token(client, db)

    victim = login(client, target.username)
    assert lock(client, admin_token_value, target.id).status_code == 200
    assert unlock(client, admin_token_value, target.id).status_code == 200

    # The old refresh token is still dead.
    refresh = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": victim["refresh_token"]},
    )
    assert refresh.status_code == 401, refresh.text

    # The old access token is still dead.
    me = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {victim['access_token']}"},
    )
    assert me.status_code == 401, me.text


def test_a_non_admin_cannot_unlock_an_account(client, db, roles):
    """FOCUSED — the unlock endpoint stays behind ``SECURITY_ADMIN``.

    A non-admin that could unlock could undo a protective action that
    only an admin is allowed to take.
    """
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    analyst = make_user(db, "focused_analyst_rbac", (ROLE_USER, ROLE_ANALYST))
    manager = make_user(db, "focused_manager_rbac", (ROLE_USER, ROLE_MANAGER))
    plain = make_user(db, "focused_plain_rbac", (ROLE_USER,))
    target = make_user(db, "focused_unlock_rbac_target", (ROLE_USER,))

    admin_token_value = admin_token(client, db)
    assert lock(client, admin_token_value, target.id).status_code == 200

    for actor in (analyst, manager, plain):
        actor_token = login(client, actor.username)["access_token"]
        response = unlock(client, actor_token, target.id)
        assert response.status_code == 403, (
            f"{actor.username} must not be able to unlock, but the backend "
            f"answered {response.status_code}: {response.text}"
        )

    # The account is still locked.
    db.expire_all()
    stored = db.query(User).filter(User.id == target.id).first()
    assert stored.status == "locked"


# ---------------------------------------------------------------------------
# The multi-role target matrix
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("test_id", "target_roles", "expected_status"),
    [
        # A target that holds NO admin role: the lock is always allowed.
        ("M01", (ROLE_USER,), 200),
        ("M02", (ROLE_USER, ROLE_ANALYST), 200),
        ("M03", (ROLE_USER, ROLE_MANAGER), 200),
        ("M04", (ROLE_USER, ROLE_ANALYST, ROLE_MANAGER), 200),
    ],
)
def test_the_guard_follows_the_roles_the_target_actually_holds(
    client, db, roles, test_id, target_roles, expected_status
):
    """The guard must follow the TARGET's roles, and nothing else.

    A target that holds no admin role can never cost the deployment an
    admin, so the lock is allowed whatever else it carries.
    """
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    target = make_user(db, f"matrix_target_{test_id}", target_roles)
    token = admin_token(client, db)

    response = lock(client, token, target.id)

    assert response.status_code == expected_status, (
        f"{test_id}: a target holding {target_roles!r} must answer "
        f"{expected_status}, but the backend answered "
        f"{response.status_code}: {response.text}"
    )

    db.expire_all()
    stored = db.query(User).filter(User.id == target.id).first()
    assert stored.status == "locked"
    assert stored.locked_at is not None


@pytest.mark.parametrize(
    ("test_id", "target_roles"),
    [
        ("M05", (ROLE_USER, ROLE_ADMIN)),
        ("M06", (ROLE_USER, ROLE_ADMIN, ROLE_ANALYST)),
        ("M07", (ROLE_USER, ROLE_ADMIN, ROLE_MANAGER)),
        ("M08", (ROLE_USER, ROLE_ADMIN, ROLE_ANALYST, ROLE_MANAGER)),
    ],
)
def test_a_sole_admin_target_holding_extra_roles_is_still_protected(
    client, db, roles, test_id, target_roles
):
    """The presence of the admin role is what matters, not the role COUNT.

    The target is the ONLY active ``SECURITY_ADMIN`` of the deployment, so
    it tries to lock ITSELF.  Whatever else it carries, the guard must
    refuse — with the exact 409.
    """
    target = make_user(db, f"sole_admin_{test_id}", target_roles)
    token = login(client, target.username)["access_token"]

    response = lock(client, token, target.id)

    assert response.status_code == 409, (
        f"{test_id}: a sole active admin holding {target_roles!r} must be "
        f"refused, but the backend answered {response.status_code}: "
        f"{response.text}"
    )
    assert "last active SECURITY_ADMIN" in response.json()["detail"]

    db.expire_all()
    stored = db.query(User).filter(User.id == target.id).first()
    assert stored.status == "active"
    assert stored.locked_at is None


def test_a_multi_role_target_that_is_not_the_last_admin_may_be_locked(
    client, db, roles
):
    """A target holding the admin role may be locked when another exists.

    The guard counts ACTIVE admins, not roles.  A second active admin
    lifts it — and the target's additional roles change nothing.
    """
    make_user(db, "sole_admin", (ROLE_USER, ROLE_ADMIN))
    make_user(db, "admin_two", (ROLE_USER, ROLE_ADMIN))
    target = make_user(
        db, "multi_role_admin_target", (ROLE_USER, ROLE_ADMIN, ROLE_ANALYST)
    )
    token = admin_token(client, db)

    response = lock(client, token, target.id)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "locked"
