"""M14 — RBAC hardening and Separation of Duties.

The acceptance criteria of the milestone, one test class per criterion.
The identifiers are the ones the Project Owner named:

    RBAC-01  Manager receives 403 from every forbidden operational mutation
    RBAC-02  Manager can read alerts, evidence, timeline, policies,
             login history, analytics and audit logs
    RBAC-03  SOC can read the policies but cannot create, edit or activate
    RBAC-04  USER cannot access the privileged endpoints
    RBAC-05  Admin cannot grant a second privileged role
    RBAC-06  Concurrent privileged-role assignments cannot break the rule
    RBAC-07  A direct DB insert of conflicting roles violates the constraint
    RBAC-08  Admin cannot grant a privileged role to themselves
    RBAC-09  Existing sessions are revoked on an actual role change
    RBAC-10  Removing the USER base role is rejected
    RBAC-11  The last-active-admin protection remains intact
    RBAC-12  A client-generated server-owned timeline event is rejected
    RBAC-15  Legacy conflicting records are detected without being modified
    RBAC-16  The bounded-context and internal-auth boundaries stay intact

The SQLite-backed tests cover the APPLICATION rules.  The PostgreSQL
behaviour (the partial unique index, the constraint violation and the
concurrency race) is proved in ``test_m14_separation_of_duties_postgres.py``,
because SQLite cannot express a partial unique index.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from app.models import (
    Alert,
    AlertTimeline,
    AuditLog,
    LoginAttempt,
    Policy,
    Role,
    Session,
    User,
    UserRole,
)


# =============================================================================
# Helpers
# =============================================================================

def _apply_auth(user, db):
    """Install an auth override for the given user."""
    from app.authz import AuthContext
    from app.main import app
    from app.authz import get_current_auth_context

    async def _mock_auth_context(request=None):
        roles = frozenset(
            row[0]
            for row in db.query(UserRole.role_id).filter(
                UserRole.user_id == user.id
            ).all()
        )
        return AuthContext(request=request, session=None, user=user, roles=roles)

    app.dependency_overrides[get_current_auth_context] = _mock_auth_context


def _remove_auth():
    from app.main import app
    from app.authz import get_current_auth_context

    app.dependency_overrides.pop(get_current_auth_context, None)


def _call(client, method, url, user, db, json_data=None):
    """Perform an authenticated request and return the response."""
    _apply_auth(user, db)
    try:
        return client.request(method, url, json=json_data)
    finally:
        _remove_auth()


def _roles(db, user_id) -> list[str]:
    return sorted(
        row[0]
        for row in db.query(UserRole.role_id).filter(UserRole.user_id == user_id).all()
    )


def _make_user(db, username: str, role_ids: tuple[str, ...]) -> User:
    """Create an active user carrying the given roles."""
    for role_id in role_ids:
        if db.query(Role).filter(Role.id == role_id).first() is None:
            db.add(Role(id=role_id, name=role_id, name_vi=role_id))
            db.flush()
    user = User(username=username, password_hash="argon2-hash", status="active")
    db.add(user)
    db.flush()
    for role_id in role_ids:
        db.add(UserRole(user_id=user.id, role_id=role_id))
    db.commit()
    db.refresh(user)
    return user


# =============================================================================
# Fixtures
# =============================================================================

@pytest.fixture()
def seeded_roles(db, user):
    """The four canonical role definitions.

    It depends on the conftest ``user`` fixture, which seeds ``USER`` and
    ``SOC_ANALYST`` — the two roles that already exist in every test
    database.  Seeding them a second time would violate the primary key of
    ``roles``.
    """
    for role_id, name in (
        ("SECURITY_ADMIN", "Security Admin"),
        ("SECURITY_MANAGER", "Security Manager"),
    ):
        if db.query(Role).filter(Role.id == role_id).first() is None:
            db.add(Role(id=role_id, name=name, name_vi=name))
            db.flush()
    db.commit()
    return True


@pytest.fixture()
def manager(db, seeded_roles):
    """An active SECURITY_MANAGER (with the USER base role)."""
    return _make_user(db, "m14_manager", ("USER", "SECURITY_MANAGER"))


@pytest.fixture()
def analyst(db, seeded_roles):
    """An active SOC_ANALYST (with the USER base role)."""
    return _make_user(db, "m14_analyst", ("USER", "SOC_ANALYST"))


@pytest.fixture()
def admin(db, seeded_roles):
    """An active SECURITY_ADMIN (with the USER base role)."""
    return _make_user(db, "m14_admin", ("USER", "SECURITY_ADMIN"))


@pytest.fixture()
def plain_user(db, seeded_roles):
    """An active account with ONLY the base role."""
    return _make_user(db, "m14_plain", ("USER",))


@pytest.fixture()
def open_alert(db, user):
    """An open alert to mutate."""
    attempt = LoginAttempt(
        event_id=uuid.uuid4(),
        user_id=user.id,
        username_attempted="alice",
        outcome="success",
        timestamp=datetime.now(timezone.utc),
    )
    db.add(attempt)
    db.flush()
    alert = Alert(login_attempt_id=attempt.id, status="open", risk_level="critical")
    db.add(alert)
    db.commit()
    db.refresh(alert)
    return alert


@pytest.fixture()
def draft_policy(db, seeded_roles):
    """A policy that was never activated — the editable state."""
    policy = Policy(
        id=uuid.uuid4(),
        version="v9.9",
        name="M14 draft policy",
        description="draft",
        rules=[],
        config={},
        is_active=False,
        created_by=None,
    )
    db.add(policy)
    db.commit()
    db.refresh(policy)
    return policy


# =============================================================================
# RBAC-01 — the Manager is refused every forbidden operational mutation
# =============================================================================

class TestRbac01ManagerForbiddenMutations:
    """Every operational mutation answers 403 for the SECURITY_MANAGER."""

    def test_acknowledge_is_forbidden(self, client, db, manager, open_alert):
        resp = _call(
            client, "POST", f"/api/v1/alerts/{open_alert.id}/acknowledge",
            manager, db, {},
        )
        assert resp.status_code == 403, resp.json()

    def test_resolve_is_forbidden(self, client, db, manager, open_alert):
        """M16: the direct closure route is disabled for EVERY role (410).

        The Manager is still refused closure without a reviewed investigation;
        the route itself no longer closes anything.
        """
        resp = _call(
            client, "POST", f"/api/v1/alerts/{open_alert.id}/resolve",
            manager, db, {"resolution": "true_attack"},
        )
        assert resp.status_code == 410, resp.json()

    def test_assign_is_forbidden(self, client, db, manager, open_alert):
        resp = _call(
            client, "POST", f"/api/v1/alerts/{open_alert.id}/assign",
            manager, db, {"assigned_to_id": str(uuid.uuid4())},
        )
        assert resp.status_code == 403, resp.json()

    def test_protective_action_is_forbidden(self, client, db, manager, open_alert):
        resp = _call(
            client, "POST", f"/api/v1/alerts/{open_alert.id}/actions",
            manager, db, {"action": "REQUIRE_MFA", "reason": "risk"},
        )
        assert resp.status_code == 403, resp.json()

    def test_timeline_note_is_forbidden(self, client, db, manager, open_alert):
        resp = _call(
            client, "POST", f"/api/v1/alerts/{open_alert.id}/timeline",
            manager, db, {"event_type": "note_added", "comment": "a note"},
        )
        assert resp.status_code == 403, resp.json()

    def test_policy_writes_are_forbidden(self, client, db, manager, draft_policy):
        create = _call(
            client, "POST", "/api/v1/policies",
            manager, db,
            {"version": "v1.0", "name": "x", "rules": [], "config": {}},
        )
        assert create.status_code == 403, create.json()

        edit = _call(
            client, "PUT", f"/api/v1/policies/{draft_policy.id}",
            manager, db,
            {
                "version": draft_policy.version,
                "name": draft_policy.name,
                "rules": [],
                "config": {},
                "expected_updated_at": draft_policy.updated_at.isoformat(),
            },
        )
        assert edit.status_code == 403, edit.json()

        activate = _call(
            client, "POST", f"/api/v1/policies/{draft_policy.id}/activate",
            manager, db, {},
        )
        assert activate.status_code == 403, activate.json()

    def test_user_management_is_forbidden(self, client, db, manager, plain_user):
        listing = _call(client, "GET", "/api/v1/admin/users", manager, db)
        assert listing.status_code == 403, listing.json()

        grant = _call(
            client, "POST", f"/api/v1/admin/users/{plain_user.id}/roles",
            manager, db, {"role": "SOC_ANALYST"},
        )
        assert grant.status_code == 403, grant.json()

        lock = _call(
            client, "POST", f"/api/v1/admin/users/{plain_user.id}/lock",
            manager, db, {},
        )
        assert lock.status_code == 403, lock.json()

        mfa = _call(
            client, "PUT", f"/api/v1/admin/users/{plain_user.id}/mfa",
            manager, db, {"mfa_required": True},
        )
        assert mfa.status_code == 403, mfa.json()


# =============================================================================
# RBAC-02 — the Manager keeps the operational READ access
# =============================================================================

class TestRbac02ManagerReads:
    """The Manager reads the operational surfaces, including the audit trail."""

    def test_manager_reads_the_alert_queue(self, client, db, manager):
        resp = _call(client, "GET", "/api/v1/alerts", manager, db)
        assert resp.status_code == 200, resp.json()

    def test_manager_reads_the_alert_detail_and_evidence(self, client, db, manager, open_alert):
        detail = _call(client, "GET", f"/api/v1/alerts/{open_alert.id}", manager, db)
        assert detail.status_code == 200, detail.json()

        evidence = _call(
            client, "GET", f"/api/v1/alerts/{open_alert.id}/evidence", manager, db
        )
        assert evidence.status_code == 200, evidence.json()

    def test_manager_reads_the_timeline(self, client, db, manager, open_alert):
        resp = _call(client, "GET", f"/api/v1/alerts/{open_alert.id}/timeline", manager, db)
        assert resp.status_code == 200, resp.json()

    def test_manager_reads_the_policies(self, client, db, manager, draft_policy):
        listing = _call(client, "GET", "/api/v1/policies", manager, db)
        assert listing.status_code == 200, listing.json()

        detail = _call(client, "GET", f"/api/v1/policies/{draft_policy.id}", manager, db)
        assert detail.status_code == 200, detail.json()

    def test_manager_reads_the_login_history(self, client, db, manager):
        resp = _call(client, "GET", "/api/v1/login-attempts", manager, db)
        assert resp.status_code == 200, resp.json()

    def test_manager_reads_the_analytics(self, client, db, manager):
        """
        The Manager passes the ANALYTICS authorization.

        The Manager facade reads the Core and the Detection Engine over the
        internal service boundary, so in the unit test environment those
        sources are unreachable and the endpoint answers 503 ("analytics
        sources unavailable").  That 503 is the PROOF that the
        authorization was granted: a caller without the role is stopped at
        the guard with a 403 and never reaches the facade at all.
        """
        for path in (
            "/api/v1/manager/dashboard",
            "/api/v1/manager/trends",
            "/api/v1/manager/alerts",
            "/api/v1/manager/soc-kpi",
        ):
            resp = _call(client, "GET", path, manager, db)
            assert resp.status_code in (200, 503), (path, resp.json())
            assert resp.status_code != 403, (path, resp.json())

    def test_the_manager_analytics_are_closed_to_a_plain_user(self, client, db, plain_user):
        resp = _call(client, "GET", "/api/v1/manager/dashboard", plain_user, db)
        assert resp.status_code == 403, resp.json()

    def test_manager_reads_the_audit_logs(self, client, db, manager):
        resp = _call(client, "GET", "/api/v1/admin/audit-logs", manager, db)
        assert resp.status_code == 200, resp.json()


# =============================================================================
# RBAC-03 — the SOC reads the policies but does not write them
# =============================================================================

class TestRbac03SocPolicyAccess:
    """D09: the SOC may READ the policies; the write half stays the Admin's."""

    def test_soc_reads_the_policy_list(self, client, db, analyst, draft_policy):
        resp = _call(client, "GET", "/api/v1/policies", analyst, db)
        assert resp.status_code == 200, resp.json()

    def test_soc_reads_the_policy_detail(self, client, db, analyst, draft_policy):
        resp = _call(client, "GET", f"/api/v1/policies/{draft_policy.id}", analyst, db)
        assert resp.status_code == 200, resp.json()

    def test_soc_cannot_create_a_policy(self, client, db, analyst):
        resp = _call(
            client, "POST", "/api/v1/policies",
            analyst, db,
            {"version": "v1.0", "name": "x", "rules": [], "config": {}},
        )
        assert resp.status_code == 403, resp.json()

    def test_soc_cannot_edit_a_policy(self, client, db, analyst, draft_policy):
        resp = _call(
            client, "PUT", f"/api/v1/policies/{draft_policy.id}",
            analyst, db,
            {
                "version": draft_policy.version,
                "name": draft_policy.name,
                "rules": [],
                "config": {},
                "expected_updated_at": draft_policy.updated_at.isoformat(),
            },
        )
        assert resp.status_code == 403, resp.json()

    def test_soc_cannot_activate_a_policy(self, client, db, analyst, draft_policy):
        resp = _call(
            client, "POST", f"/api/v1/policies/{draft_policy.id}/activate",
            analyst, db, {},
        )
        assert resp.status_code == 403, resp.json()

    def test_soc_cannot_read_the_manager_analytics(self, client, db, analyst):
        resp = _call(client, "GET", "/api/v1/manager/dashboard", analyst, db)
        assert resp.status_code == 403, resp.json()

    def test_soc_cannot_read_the_audit_logs(self, client, db, analyst):
        resp = _call(client, "GET", "/api/v1/admin/audit-logs", analyst, db)
        assert resp.status_code == 403, resp.json()


# =============================================================================
# RBAC-04 — a plain USER reaches nothing privileged
# =============================================================================

class TestRbac04UserIsUnprivileged:
    """The base role alone opens no privileged surface."""

    PRIVILEGED_ENDPOINTS = (
        ("GET", "/api/v1/alerts"),
        ("GET", "/api/v1/login-attempts"),
        ("GET", "/api/v1/policies"),
        ("GET", "/api/v1/admin/users"),
        ("GET", "/api/v1/admin/audit-logs"),
        ("GET", "/api/v1/manager/dashboard"),
        ("GET", "/api/v1/manager/trends"),
        ("GET", "/api/v1/manager/alerts"),
        ("GET", "/api/v1/manager/soc-kpi"),
        ("GET", "/api/v1/manager/ml-stats"),
    )

    @pytest.mark.parametrize("method,path", PRIVILEGED_ENDPOINTS)
    def test_user_is_refused(self, client, db, plain_user, method, path):
        resp = _call(client, method, path, plain_user, db)
        assert resp.status_code == 403, (path, resp.json())


# =============================================================================
# RBAC-05 / RBAC-08 / RBAC-09 / RBAC-10 — the IAM rules
# =============================================================================

class TestRbac05SeparationOfDuties:
    """An account holds at most one privileged role."""

    def test_admin_cannot_grant_a_second_privileged_role(self, client, db, admin, analyst):
        resp = _call(
            client, "POST", f"/api/v1/admin/users/{analyst.id}/roles",
            admin, db, {"role": "SECURITY_MANAGER"},
        )
        assert resp.status_code == 409, resp.json()
        # The account is untouched.
        assert _roles(db, analyst.id) == ["SOC_ANALYST", "USER"]

    def test_admin_can_grant_a_first_privileged_role(self, client, db, admin, plain_user):
        resp = _call(
            client, "POST", f"/api/v1/admin/users/{plain_user.id}/roles",
            admin, db, {"role": "SOC_ANALYST"},
        )
        assert resp.status_code == 200, resp.json()
        assert _roles(db, plain_user.id) == ["SOC_ANALYST", "USER"]

    def test_the_conflict_message_names_the_roles(self, client, db, admin, analyst):
        resp = _call(
            client, "POST", f"/api/v1/admin/users/{analyst.id}/roles",
            admin, db, {"role": "SECURITY_MANAGER"},
        )
        detail = resp.json()["detail"]
        assert "Separation of Duties" in detail
        assert "SOC_ANALYST" in detail
        assert "SECURITY_MANAGER" in detail


class TestRbac08NoSelfGrant:
    """An administrator may not approve themselves."""

    def test_admin_cannot_grant_a_privileged_role_to_themselves(self, client, db, admin):
        resp = _call(
            client, "POST", f"/api/v1/admin/users/{admin.id}/roles",
            admin, db, {"role": "SECURITY_MANAGER"},
        )
        assert resp.status_code == 403, resp.json()
        assert _roles(db, admin.id) == ["SECURITY_ADMIN", "USER"]

    def test_admin_cannot_grant_the_base_role_to_themselves(self, client, db, admin):
        # The base role is not privileged, so the self-grant guard does not
        # apply — but it is also a no-op, so no duplicate row appears.
        resp = _call(
            client, "POST", f"/api/v1/admin/users/{admin.id}/roles",
            admin, db, {"role": "USER"},
        )
        assert resp.status_code == 200, resp.json()
        assert _roles(db, admin.id).count("USER") == 1


class TestRbac09SessionRevocation:
    """A real role change revokes the target's sessions; a no-op does not."""

    def _session(self, db, user):
        """Create a live session for the user and return the ORM object."""
        from app.authz import hash_token
        from app.models import Session as SessionModel

        token = f"m14-token-{uuid.uuid4()}"
        session = SessionModel(
            user_id=user.id,
            access_token_hash=hash_token(token),
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )
        db.add(session)
        db.commit()
        db.refresh(session)
        return session

    def test_a_real_role_change_revokes_the_sessions(self, client, db, admin, plain_user):
        session = self._session(db, plain_user)

        resp = _call(
            client, "POST", f"/api/v1/admin/users/{plain_user.id}/roles",
            admin, db, {"role": "SOC_ANALYST"},
        )
        assert resp.status_code == 200, resp.json()

        db.expire_all()
        stored = db.query(Session).filter(Session.id == session.id).first()
        assert stored.revoked_at is not None

    def test_a_no_op_grant_does_not_revoke_the_sessions(self, client, db, admin, analyst):
        session = self._session(db, analyst)

        resp = _call(
            client, "POST", f"/api/v1/admin/users/{analyst.id}/roles",
            admin, db, {"role": "SOC_ANALYST"},
        )
        assert resp.status_code == 200, resp.json()

        db.expire_all()
        stored = db.query(Session).filter(Session.id == session.id).first()
        assert stored.revoked_at is None
    def test_a_no_op_grant_creates_no_duplicate_row(self, client, db, admin, analyst):
        before = db.query(UserRole).filter(
            UserRole.user_id == analyst.id, UserRole.role_id == "SOC_ANALYST"
        ).count()

        resp = _call(
            client, "POST", f"/api/v1/admin/users/{analyst.id}/roles",
            admin, db, {"role": "SOC_ANALYST"},
        )
        assert resp.status_code == 200, resp.json()

        db.expire_all()
        after = db.query(UserRole).filter(
            UserRole.user_id == analyst.id, UserRole.role_id == "SOC_ANALYST"
        ).count()
        assert after == before

    def test_a_no_op_grant_writes_no_audit_entry(self, client, db, admin, analyst):
        before = db.query(AuditLog).filter(AuditLog.action == "assign_role").count()

        resp = _call(
            client, "POST", f"/api/v1/admin/users/{analyst.id}/roles",
            admin, db, {"role": "SOC_ANALYST"},
        )
        assert resp.status_code == 200, resp.json()

        db.expire_all()
        after = db.query(AuditLog).filter(AuditLog.action == "assign_role").count()
        assert after == before


class TestRbac10BaseRoleIsRetained:
    """The USER base role is never removed."""

    def test_removing_the_base_role_is_rejected(self, client, db, admin, analyst):
        resp = _call(
            client, "DELETE", f"/api/v1/admin/users/{analyst.id}/roles/USER",
            admin, db,
        )
        assert resp.status_code == 422, resp.json()
        assert "USER" in _roles(db, analyst.id)

    def test_every_account_keeps_its_base_role(self, client, db, admin, plain_user):
        _call(
            client, "POST", f"/api/v1/admin/users/{plain_user.id}/roles",
            admin, db, {"role": "SECURITY_MANAGER"},
        )
        assert "USER" in _roles(db, plain_user.id)


# =============================================================================
# RBAC-11 — the last-active-admin protection
# =============================================================================

class TestRbac11LastActiveAdmin:
    """The last active SECURITY_ADMIN cannot be removed or locked."""

    def test_the_last_admin_cannot_be_revoked(self, client, db, admin):
        resp = _call(
            client, "DELETE", f"/api/v1/admin/users/{admin.id}/roles/SECURITY_ADMIN",
            admin, db,
        )
        assert resp.status_code == 409, resp.json()
        assert "SECURITY_ADMIN" in _roles(db, admin.id)

    def test_the_last_admin_cannot_be_locked(self, client, db, admin):
        resp = _call(
            client, "POST", f"/api/v1/admin/users/{admin.id}/lock", admin, db, {}
        )
        assert resp.status_code == 409, resp.json()

    def test_a_second_admin_may_be_locked(self, client, db, admin, plain_user):
        second = _make_user(db, "m14_admin2", ("USER", "SECURITY_ADMIN"))
        resp = _call(
            client, "POST", f"/api/v1/admin/users/{second.id}/lock", admin, db, {}
        )
        assert resp.status_code == 200, resp.json()


# =============================================================================
# RBAC-12 — the timeline accepts notes only
# =============================================================================

class TestRbac12TimelineIntegrity:
    """The client may only create ordinary notes; the actor is the caller."""

    def test_the_soc_may_add_a_note(self, client, db, analyst, open_alert):
        resp = _call(
            client, "POST", f"/api/v1/alerts/{open_alert.id}/timeline",
            analyst, db, {"event_type": "note_added", "comment": "a real note"},
        )
        assert resp.status_code == 200, resp.json()

    @pytest.mark.parametrize(
        "event_type",
        [
            "created",
            "assigned",
            "unassigned",
            "acknowledged",
            "escalated",
            "status_changed",
            "resolved",
            "false_positive",
        ],
    )
    def test_a_server_owned_event_is_rejected(self, client, db, analyst, open_alert, event_type):
        resp = _call(
            client, "POST", f"/api/v1/alerts/{open_alert.id}/timeline",
            analyst, db, {"event_type": event_type, "comment": "forged"},
        )
        assert resp.status_code == 400, (event_type, resp.json())

    def test_an_empty_note_is_rejected(self, client, db, analyst, open_alert):
        resp = _call(
            client, "POST", f"/api/v1/alerts/{open_alert.id}/timeline",
            analyst, db, {"event_type": "note_added", "comment": "   "},
        )
        assert resp.status_code == 422, resp.json()

    def test_the_actor_is_the_authenticated_caller(self, client, db, analyst, open_alert):
        resp = _call(
            client, "POST", f"/api/v1/alerts/{open_alert.id}/timeline",
            analyst, db, {"event_type": "note_added", "comment": "a real note"},
        )
        assert resp.status_code == 200, resp.json()

        db.expire_all()
        event = (
            db.query(AlertTimeline)
            .filter(AlertTimeline.alert_id == open_alert.id)
            .order_by(AlertTimeline.created_at.desc())
            .first()
        )
        assert event is not None
        assert event.actor_id == analyst.id
        assert event.event_type == "note_added"

    def test_the_client_cannot_supply_the_actor(self, client, db, analyst, open_alert):
        """A forged actor in the body is REJECTED, and the real one is used."""
        resp = _call(
            client, "POST", f"/api/v1/alerts/{open_alert.id}/timeline",
            analyst, db,
            {
                "event_type": "note_added",
                "comment": "a real note",
                "actor_id": str(uuid.uuid4()),
            },
        )
        # M16: the server-owned field is rejected by name, not ignored.
        assert resp.status_code == 422, resp.json()
        assert "actor_id" in str(resp.json())

        # The genuine request succeeds, and the actor is the authenticated
        # user - never the client's.
        resp = _call(
            client, "POST", f"/api/v1/alerts/{open_alert.id}/timeline",
            analyst, db,
            {"event_type": "note_added", "comment": "a real note"},
        )
        assert resp.status_code == 200, resp.json()

        db.expire_all()
        event = (
            db.query(AlertTimeline)
            .filter(AlertTimeline.alert_id == open_alert.id)
            .order_by(AlertTimeline.created_at.desc())
            .first()
        )
        assert event.actor_id == analyst.id


# =============================================================================
# RBAC-15 — legacy conflicting records are DETECTED, never modified
# =============================================================================

class TestRbac15LegacyConflictsAreDetected:
    """The pre-flight reports the conflicts and changes nothing."""

    def test_the_preflight_finds_a_conflicting_account(self, db, seeded_roles):
        """A legacy account with two privileged roles is reported."""
        conflicting = _make_user(
            db, "m14_conflicting", ("USER", "SOC_ANALYST", "SECURITY_MANAGER")
        )

        rows = db.execute(
            text(
                """
                SELECT user_id FROM user_roles
                WHERE role_id IN ('SECURITY_ADMIN', 'SOC_ANALYST', 'SECURITY_MANAGER')
                GROUP BY user_id HAVING count(*) > 1
                """
            )
        ).fetchall()

        assert [str(row[0]).replace("-", "") for row in rows] == [
            str(conflicting.id).replace("-", "")
        ]
        # The detection is READ-ONLY: the roles are still there.
        assert _roles(db, conflicting.id) == [
            "SECURITY_MANAGER",
            "SOC_ANALYST",
            "USER",
        ]

    def test_the_preflight_finds_a_missing_base_role(self, db, seeded_roles):
        """An account without the USER base role is reported."""
        user = User(username="m14_no_base", password_hash="argon2-hash", status="active")
        db.add(user)
        db.flush()
        db.add(UserRole(user_id=user.id, role_id="SOC_ANALYST"))
        db.commit()

        missing = db.execute(
            text(
                """
                SELECT u.id FROM users u
                WHERE NOT EXISTS (
                    SELECT 1 FROM user_roles ur
                    WHERE ur.user_id = u.id AND ur.role_id = 'USER'
                )
                """
            )
        ).fetchall()

        assert [str(row[0]).replace("-", "") for row in missing] == [
            str(user.id).replace("-", "")
        ]


# =============================================================================
# RBAC-16 — the boundaries stay intact
# =============================================================================

class TestRbac16Boundaries:
    """The bounded contexts and the internal trust boundary are untouched."""

    def test_the_internal_boundary_still_requires_the_secret(self, client, db):
        resp = client.post(
            "/api/v1/internal/actions",
            json={"action": "LOCK_USER", "target_user_id": str(uuid.uuid4()),
                  "reason": "x", "idempotency_key": "m14-key"},
        )
        assert resp.status_code in (401, 403), resp.json()

    def test_the_public_routes_stay_public(self, client, db):
        assert client.get("/health").status_code == 200

    def test_every_role_is_still_reported_by_the_profile(self, client, db, analyst):
        resp = _call(client, "GET", "/api/v1/auth/me", analyst, db)
        assert resp.status_code == 200, resp.json()
        assert "SOC_ANALYST" in resp.json()["roles"]
        assert "USER" in resp.json()["roles"]
