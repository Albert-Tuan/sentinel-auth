"""Core IAM endpoints owned by the Security Administrator.

The router intentionally covers account read, role assignment, account lock/
unlock, persistent MFA toggling and audit-log read. Account create/edit and
Detection policy administration remain outside this Core IAM milestone.

The shared entrypoint must include this router at `/api/v1/admin`; that
registration is intentionally left to the `app/main.py` owner.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import or_, text

from app.admin_guard import (
    _LAST_ADMIN_LOCK_KEY,
    _count_active_admins,
    _guard_last_active_admin,
    _lock_last_admin_guard,
    _refresh_locked_admin_state,
)
from app.authz import (
    AuthContext,
    BASE_ROLE,
    PRIVILEGED_ROLES,
    is_privileged_role,
    privileged_roles_of,
    raise_sod_conflict,
    require_roles,
)
from app.db import get_core_db
from app.models import AuditLog, Role, Session, User, UserRole
from app.schemas import (
    AuditLogItem,
    AuditLogList,
    MfaToggleRequest,
    RoleAssignRequest,
    UserItem,
    UserList,
    UserRole as UserRoleEnum,
    UserStatus,
)
from app.time_utils import utc_now


def _is_unique_violation(exc: BaseException) -> bool:
    """Return True for PostgreSQL unique-constraint violations."""
    from sqlalchemy.exc import IntegrityError

    if not isinstance(exc, IntegrityError):
        return False
    original = getattr(exc, "orig", None)
    sqlstate = getattr(original, "pgcode", None)
    if sqlstate is None:
        sqlstate = getattr(getattr(original, "diag", None), "sqlstate", None)
    return sqlstate == "23505" or "uq_user_roles_single_privileged" in str(exc)


router = APIRouter(prefix="/api/v1/admin", tags=["iam-admin"])

#: The privileged roles.  They are mutually exclusive (Separation of Duties,
#: decision D03) — see :mod:`app.authz`.
_SPECIAL_ROLES = set(PRIVILEGED_ROLES)


def _audit(
    db,
    *,
    ctx: AuthContext,
    action: str,
    resource: str,
    resource_id=None,
    before_state: Optional[dict] = None,
    after_state: Optional[dict] = None,
    reason: Optional[str] = None,
    request: Optional[Request] = None,
) -> None:
    db.add(
        AuditLog(
            actor_id=ctx.user.id,
            actor_type="user",
            action=action,
            resource=resource,
            resource_id=resource_id,
            before_state=before_state,
            after_state=after_state,
            change_reason=reason,
            ip_address=(request.client.host if request and request.client else None),
            user_agent=request.headers.get("User-Agent") if request else None,
        )
    )


def _roles(db, user_id) -> list[str]:
    return [row[0] for row in db.query(UserRole.role_id).filter(UserRole.user_id == user_id).all()]


def _user_has_role(db, user_id, role_id: str) -> bool:
    """True when the user holds the role.

    The last-active-admin guard is driven by the roles the TARGET holds,
    never by the role id the caller happened to pass in.
    """
    return (
        db.query(UserRole.id)
        .filter(UserRole.user_id == user_id, UserRole.role_id == role_id)
        .first()
        is not None
    )


def _user_item(db, user: User) -> UserItem:
    return UserItem(
        id=user.id,
        username=user.username,
        email=user.email,
        full_name=user.full_name,
        status=user.status,
        admin_mfa_required=user.admin_mfa_required,
        roles=sorted(_roles(db, user.id)),
        last_login_at=user.last_login_at,
        failed_login_count=user.failed_login_count,
        locked_at=user.locked_at,
        created_at=user.created_at,
    )


def _revoke_sessions(db, user_id) -> int:
    return int(
        db.query(Session)
        .filter(Session.user_id == user_id, Session.revoked_at.is_(None))
        .update({Session.revoked_at: utc_now()}, synchronize_session=False)
        or 0
    )


#: The Last Active Admin guard lives in ``app/admin_guard.py``.
#:
#: M14 Final Gate (FG-02, decision D11) moved the algorithm into a shared
#: leaf module so that the IAM endpoints and the internal protective-action
#: path enforce the SAME rule under the SAME advisory-lock key.  The names
#: below are re-exported here so the existing callers — and the existing
#: regression tests — keep working unchanged.

@router.get("/users", response_model=UserList)
async def list_users(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    role: Optional[UserRoleEnum] = None,
    account_status: Optional[UserStatus] = Query(None, alias="status"),
    ctx: AuthContext = Depends(require_roles("SECURITY_ADMIN")),
    db=Depends(get_core_db),
) -> UserList:
    query = db.query(User)
    if role is not None:
        query = query.join(UserRole, UserRole.user_id == User.id).filter(UserRole.role_id == role.value)
    if account_status is not None:
        query = query.filter(User.status == account_status.value)
    total = query.distinct().count()
    users = (
        query.distinct()
        .order_by(User.created_at.desc())
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    return UserList(users=[_user_item(db, user) for user in users], total=total, page=page, limit=limit)


@router.post("/users/{user_id}/roles", response_model=UserItem)
async def assign_role(
    user_id: UUID,
    body: RoleAssignRequest,
    request: Request,
    ctx: AuthContext = Depends(require_roles("SECURITY_ADMIN")),
    db=Depends(get_core_db),
) -> UserItem:
    """Grant a role to an account.

    Separation of Duties (decision D03) is enforced HERE, at the
    application level, and is BACKED by a partial unique index on
    ``user_roles`` (see ``infra/postgres/migrations/``).  The application
    check produces the actionable 409; the index is the race-free
    backstop for two concurrent grants.

    The rules:

    * An account may hold AT MOST ONE privileged role.  Granting a second
      one answers **409** — never a 500 from the database, and never a
      silent partial write.
    * An administrator may NOT grant a privileged role to THEMSELVES
      (403).  A privileged role is a grant made by somebody else; an
      administrator who grants it to their own account has approved
      themselves, which is exactly what Separation of Duties forbids.
    * The base role ``USER`` is always present on every account and is
      never removed by this endpoint.
    * A NO-OP (the account already holds the role) is a no-op: no
      duplicate row, no session revocation, no audit noise.
    """
    role_id = body.role.value
    if role_id not in {BASE_ROLE, *_SPECIAL_ROLES}:
        raise HTTPException(status_code=422, detail="Unsupported role")
    target = db.query(User).filter(User.id == user_id).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    if db.query(Role).filter(Role.id == role_id).first() is None:
        raise HTTPException(status_code=422, detail="Role is not configured")

    # --- M14-R2 (F-R2-03): the advisory lock comes FIRST --------------------
    # A grant of SECURITY_ADMIN changes the ACTIVE-ADMIN population, so it
    # takes the SAME advisory lock as every other operation that can change
    # that population.  The lock is taken BEFORE any state-dependent
    # decision, and the authoritative state is then re-read under it.
    if role_id == "SECURITY_ADMIN":
        _lock_last_admin_guard(db)
        _refresh_locked_admin_state(db, [target.id])

    # --- Separation of Duties: the administrator may not self-approve ------
    if is_privileged_role(role_id) and target.id == ctx.user.id:
        raise HTTPException(
            status_code=403,
            detail=(
                "An administrator cannot grant a privileged role to their own "
                "account. Separation of Duties requires another administrator "
                "to make the grant."
            ),
        )

    before = _roles(db, target.id)

    # --- No-op: the account already holds the role ------------------------
    # Nothing changes, so nothing is written, nothing is revoked and
    # nothing is audited.  This is what keeps a repeated grant from
    # producing duplicate rows or a pointless session revocation.
    if role_id in before:
        return _user_item(db, target)

    # --- Separation of Duties: the privileged roles are exclusive ---------
    if is_privileged_role(role_id):
        existing_privileged = privileged_roles_of(before)
        if existing_privileged:
            raise_sod_conflict(existing_privileged, role_id)

    db.add(UserRole(user_id=target.id, role_id=role_id, assigned_by=ctx.user.id))
    try:
        db.flush()
    except Exception as exc:  # noqa: BLE001 - the DB raised a constraint error
        db.rollback()
        # The partial unique index fired: another administrator granted a
        # privileged role to this account between our read and our write.
        # It is the same business conflict, so it is the same 409.
        if _is_unique_violation(exc):
            current = privileged_roles_of(_roles(db, target.id))
            raise_sod_conflict(current, role_id)
        raise

    revoked = _revoke_sessions(db, target.id)
    after = sorted([*before, role_id])
    _audit(
        db,
        ctx=ctx,
        action="assign_role",
        resource="user_role",
        resource_id=target.id,
        before_state={"roles": sorted(before)},
        after_state={"roles": after, "sessions_revoked": revoked},
        request=request,
    )
    db.commit()
    return _user_item(db, target)


@router.delete("/users/{user_id}/roles/{role_id}", response_model=UserItem)
async def revoke_role(
    user_id: UUID,
    role_id: str,
    request: Request,
    ctx: AuthContext = Depends(require_roles("SECURITY_ADMIN")),
    db=Depends(get_core_db),
) -> UserItem:
    if role_id == BASE_ROLE:
        raise HTTPException(status_code=422, detail="The USER base role cannot be removed")
    if role_id not in _SPECIAL_ROLES:
        raise HTTPException(status_code=422, detail="Unsupported role")
    target = db.query(User).filter(User.id == user_id).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    assignment = db.query(UserRole).filter(UserRole.user_id == target.id, UserRole.role_id == role_id).first()
    if assignment is None:
        raise HTTPException(status_code=404, detail="Role assignment not found")
    # The guard takes the advisory lock itself and re-reads the
    # authoritative state under it (M14-R2, F-R2-03).
    _guard_last_active_admin(db, target, role_id)
    before = _roles(db, target.id)
    db.delete(assignment)
    revoked = _revoke_sessions(db, target.id)
    _audit(
        db,
        ctx=ctx,
        action="revoke_role",
        resource="user_role",
        resource_id=target.id,
        before_state={"roles": sorted(before)},
        after_state={"roles": sorted(set(before) - {role_id}), "sessions_revoked": revoked},
        request=request,
    )
    db.commit()
    return _user_item(db, target)


@router.post("/users/{user_id}/lock", response_model=UserItem)
async def lock_user(
    user_id: UUID,
    request: Request,
    ctx: AuthContext = Depends(require_roles("SECURITY_ADMIN")),
    db=Depends(get_core_db),
) -> UserItem:
    target = db.query(User).filter(User.id == user_id).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")

    # --- M14-R2 (F-R2-03): the lock FIRST, the state re-read UNDER it -----
    # Locking an account can remove an active admin, so the operation takes
    # the advisory lock before it decides anything.  The "is it already
    # locked?" decision and the last-admin decision are then both made from
    # the state that is current UNDER the lock, not from the state that was
    # loaded before it.
    _lock_last_admin_guard(db)
    state = _refresh_locked_admin_state(db, [target.id]).get(target.id)
    if state is not None and state["status"] != "locked":
        _guard_last_active_admin(
            db, target, "SECURITY_ADMIN", lock_already_held=True
        )
        before = {"status": target.status, "locked_at": target.locked_at.isoformat() if target.locked_at else None}
        target.status = "locked"
        target.locked_at = utc_now()
        revoked = _revoke_sessions(db, target.id)
        _audit(
            db,
            ctx=ctx,
            action="lock_user",
            resource="user",
            resource_id=target.id,
            before_state=before,
            after_state={"status": target.status, "sessions_revoked": revoked},
            request=request,
        )
        db.commit()
    return _user_item(db, target)


@router.delete("/users/{user_id}/lock", response_model=UserItem)
async def unlock_user(
    user_id: UUID,
    request: Request,
    ctx: AuthContext = Depends(require_roles("SECURITY_ADMIN")),
    db=Depends(get_core_db),
) -> UserItem:
    target = db.query(User).filter(User.id == user_id).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")

    # --- M14-R2 (F-R2-03): the same lock protocol -------------------------
    # Unlocking an account can ADD an active admin, so it takes the same
    # advisory lock as every other operation that can change the
    # active-admin population.  It never needs the last-admin REFUSAL — it
    # can only increase the population — but it must not interleave with a
    # revocation in a way that makes the population unreadable.
    _lock_last_admin_guard(db)
    _refresh_locked_admin_state(db, [target.id])

    before = {"status": target.status, "locked_at": target.locked_at.isoformat() if target.locked_at else None}
    target.status = "active"
    target.locked_at = None
    _audit(
        db,
        ctx=ctx,
        action="unlock_user",
        resource="user",
        resource_id=target.id,
        before_state=before,
        after_state={"status": "active"},
        request=request,
    )
    db.commit()
    return _user_item(db, target)


@router.put("/users/{user_id}/mfa", response_model=UserItem)
async def toggle_mfa(
    user_id: UUID,
    body: MfaToggleRequest,
    request: Request,
    ctx: AuthContext = Depends(require_roles("SECURITY_ADMIN")),
    db=Depends(get_core_db),
) -> UserItem:
    target = db.query(User).filter(User.id == user_id).first()
    if target is None:
        raise HTTPException(status_code=404, detail="User not found")
    before = {"admin_mfa_required": target.admin_mfa_required}
    target.admin_mfa_required = body.mfa_required
    revoked = _revoke_sessions(db, target.id)
    _audit(
        db,
        ctx=ctx,
        action="toggle_mfa",
        resource="user",
        resource_id=target.id,
        before_state=before,
        after_state={
            "admin_mfa_required": target.admin_mfa_required,
            "sessions_revoked": revoked,
        },
        request=request,
    )
    db.commit()
    return _user_item(db, target)


@router.get("/audit-logs", response_model=AuditLogList)
async def list_audit_logs(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    actor: Optional[str] = None,
    action: Optional[str] = None,
    resource: Optional[str] = None,
    from_time: Optional[datetime] = Query(None, alias="from"),
    to_time: Optional[datetime] = Query(None, alias="to"),
    ctx: AuthContext = Depends(require_roles("SECURITY_ADMIN", "SECURITY_MANAGER")),
    db=Depends(get_core_db),
) -> AuditLogList:
    """Read the administrative audit trail.

    Decision D09: the ``SECURITY_MANAGER`` may READ the administrative
    audit logs — that is the governance evidence a reviewer needs.  This
    is a READ endpoint and it grants nothing else: the Manager cannot
    reach the user directory, the role assignment, the account lock or
    the MFA toggle, because those are separate routes behind their own
    ``SECURITY_ADMIN`` guard.

    The ``SECURITY_ADMIN`` keeps the same access as before.
    """
    query = db.query(AuditLog)
    if actor:
        actor_user = db.query(User.id).filter(User.username == actor).first()
        actor_id = actor_user[0] if actor_user else None
        query = query.filter(
            or_(
                AuditLog.actor_id == actor_id if actor_id else False,
                AuditLog.actor_type == actor,
            )
        )
    if action:
        query = query.filter(AuditLog.action == action)
    if resource:
        query = query.filter(AuditLog.resource == resource)
    if from_time:
        query = query.filter(AuditLog.created_at >= from_time)
    if to_time:
        query = query.filter(AuditLog.created_at <= to_time)
    total = query.count()
    rows = query.order_by(AuditLog.created_at.desc()).offset((page - 1) * limit).limit(limit).all()
    result = []
    for row in rows:
        actor_value = row.actor_type
        if row.actor_id:
            actor_user = db.query(User).filter(User.id == row.actor_id).first()
            actor_value = actor_user.username if actor_user else str(row.actor_id)
        result.append(
            AuditLogItem(
                id=row.id,
                request_id=row.request_id,
                actor=actor_value,
                action=row.action,
                resource=row.resource,
                resource_id=row.resource_id,
                before_state=row.before_state,
                after_state=row.after_state,
                change_reason=row.change_reason,
                ip_address=str(row.ip_address) if row.ip_address else None,
                user_agent=row.user_agent,
                created_at=row.created_at,
            )
        )
    return AuditLogList(logs=result, total=total, page=page, limit=limit)
