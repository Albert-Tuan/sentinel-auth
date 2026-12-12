"""M14 Final Gate follow-up - the SOC alert-action refusal, end to end.

D11-TEST-05 drives the internal Core client directly.  This test keeps that
one and adds the missing half: the ACTUAL Detection alert-action endpoint
``POST /api/v1/alerts/{id}/actions`` is invoked, Core refuses the protective
action with a definitive Last Active Admin refusal, and the Detection-side
consequences are asserted:

  * HTTP 409 with the stable refusal reason;
  * a refusal timeline entry is persisted;
  * no successful-action timeline entry is persisted;
  * no alternative protective action is invoked.

The whole stack runs on the SQLite test database, with the real Core router
reached through the ASGI transport installed by ``core_receiver``.
"""
from __future__ import annotations

from app.models import AlertTimeline, Role, User, UserRole
from tests.test_alert_actions import _act, _make_alert


def _make_last_active_admin(db) -> User:
    """The only active SECURITY_ADMIN - locking it must be refused."""
    if db.query(Role).filter(Role.id == "SECURITY_ADMIN").first() is None:
        db.add(Role(id="SECURITY_ADMIN", name="Security Admin", name_vi="Quản trị bảo mật"))
    admin = User(username="last_admin", password_hash="argon2-hash", status="active")
    db.add(admin)
    db.flush()
    db.add(UserRole(user_id=admin.id, role_id="SECURITY_ADMIN"))
    db.commit()
    db.refresh(admin)
    return admin


def test_soc_lock_of_last_active_admin_is_refused_and_recorded(
    client, db, user, core_receiver
):
    admin = _make_last_active_admin(db)
    alert, alert_id = _make_alert(db, admin.id)

    response = _act(client, alert_id, "LOCK_USER", user, db, reason="risk")

    # 1. The definitive refusal travels as a 409 with its stable reason.
    assert response.status_code == 409, response.text
    assert response.headers.get("X-Sentinel-Refusal-Reason") == "LAST_ACTIVE_ADMIN"
    assert "last active SECURITY_ADMIN" in response.json()["detail"]

    # 2. Exactly one Core call was made, and it was the requested action:
    #    no alternative protective action was substituted.
    core_receiver.assert_only_actions(expected_count=1)
    assert core_receiver.last()["json"]["action"] == "LOCK_USER"

    # 3. The refusal is recorded, and a success is NOT.
    entries = (
        db.query(AlertTimeline)
        .filter(AlertTimeline.alert_id == alert_id)
        .all()
    )
    comments = [entry.comment or "" for entry in entries]
    assert any("REFUSED" in comment for comment in comments), comments
    assert not any(
        comment.startswith("Security action applied") for comment in comments
    ), comments

    # 4. The admin was not locked by the refused action.
    db.expire_all()
    assert db.query(User).get(admin.id).status == "active"
