"""Authorization dependency layer — bearer-token authentication + RBAC.

All human-facing routes use stateful opaque tokens backed by the sessions table.
Authentication validates the bearer token against PostgreSQL; authorization checks
roles against the DB in real-time so that role revocation takes effect immediately.

Service-to-service routes (``/api/v1/internal/*``) continue using X-Internal-Secret
(a separate trust boundary) and are NOT handled here.
"""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field
from app.time_utils import utc_now
from typing import TYPE_CHECKING, FrozenSet, Optional

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session as OrmSession

from app.db import get_core_db

if TYPE_CHECKING:
    from app.models import Session as SessionModel, User as UserModel


# =============================================================================
# Canonical token utilities
# =============================================================================

def hash_token(token: str) -> str:
    """SHA256 hash of an opaque token — matches sessions.access_token_hash."""
    return hashlib.sha256(token.encode()).hexdigest()


def generate_opaque_token() -> str:
    """Generate a new random opaque token."""
    return secrets.token_urlsafe(32)


# =============================================================================
# Canonical role vocabulary
# =============================================================================

#: The base role every account carries.
#:
#: It is NOT optional: the base role is what makes the account a customer of
#: the system at all (self-service, sessions, trusted devices, MFA).  A
#: privileged role is an ADDITION to it, never a replacement.
BASE_ROLE = "USER"

#: The roles that carry elevated authority.
#:
#: They are mutually exclusive (Separation of Duties, decision D03): an
#: account may hold AT MOST ONE of them.  The base role ``USER`` is not in
#: this set and is never affected by that rule.
PRIVILEGED_ROLES: FrozenSet[str] = frozenset({
    "SECURITY_ADMIN",
    "SOC_ANALYST",
    "SECURITY_MANAGER",
})

#: Every role the backend knows about.
ALL_ROLES: FrozenSet[str] = frozenset({BASE_ROLE}) | PRIVILEGED_ROLES


def is_privileged_role(role_id: str) -> bool:
    """True when the role id names one of the mutually exclusive roles."""
    return role_id in PRIVILEGED_ROLES


# =============================================================================
# Auth context
# =============================================================================

@dataclass
class AuthContext:
    """Authenticated caller identity, resolved from a bearer token."""
    request: Request
    session: "SessionModel"
    user: "UserModel"
    roles: FrozenSet[str] = field(default_factory=frozenset)


# =============================================================================
# Authentication dependency
# =============================================================================

async def get_current_auth_context(
    request: Request,
    db: OrmSession = Depends(get_core_db),
) -> AuthContext:
    """FastAPI dependency: authenticate a bearer token and return the caller's context.

    Raises HTTPException(401) if:
    - Authorization header is missing or malformed
    - Token hash has no matching Session
    - Session is revoked or expired
    - Associated User does not exist or is not active
    """
    # Import here to avoid circular import; models.py does not import authz.py
    from app.models import Role, Session as SessionModel, User as UserModel, UserRole

    auth_header = request.headers.get("Authorization", "")
    if not auth_header:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing Authorization header",
        )

    parts = auth_header.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Authorization header format",
        )

    token = parts[1]
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token is empty",
        )

    token_hash = hash_token(token)

    session: Optional[SessionModel] = db.query(SessionModel).filter(
        SessionModel.access_token_hash == token_hash,
        SessionModel.revoked_at.is_(None),
        SessionModel.expires_at > utc_now(),
    ).first()

    if session is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session",
        )

    user: Optional[UserModel] = db.query(UserModel).filter(
        UserModel.id == session.user_id,
    ).first()

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
        )

    if user.status != "active":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Account is not active",
        )

    # Resolve roles from DB in real-time — not from the token.
    # Role.id stores the canonical role identifier (e.g. 'SOC_ANALYST').
    role_rows = (
        db.query(Role.id)
        .join(UserRole, UserRole.role_id == Role.id)
        .filter(UserRole.user_id == user.id)
        .all()
    )
    roles: FrozenSet[str] = frozenset(row[0] for row in role_rows)

    return AuthContext(request=request, session=session, user=user, roles=roles)


# =============================================================================
# Role guard factory
# =============================================================================

def require_roles(*allowed_roles: str):
    """FastAPI dependency factory: require at least one of the given roles.

    Usage::

        @router.get("/alerts")
        async def list_alerts(
            ctx: AuthContext = Depends(require_roles("SOC_ANALYST", "SECURITY_MANAGER")),
        ) -> AlertListResponse:
            ...

    Raises HTTPException(403) if the authenticated user has none of the allowed roles.
    """
    async def _guard(
        ctx: AuthContext = Depends(get_current_auth_context),
    ) -> AuthContext:
        if not ctx.roles & frozenset(allowed_roles):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions",
            )
        return ctx

    return _guard


# =============================================================================
# Separation of Duties — shared conflict detection
# =============================================================================

#: The HTTP status the backend answers a Separation-of-Duties conflict with.
#:
#: It is a 409 (Conflict), not a 400 and not a 422: the request was
#: well-formed and the caller was allowed to make it, but the account's
#: current role state makes it impossible to satisfy.  The account would
#: end up with two mutually exclusive privileged roles.
SOD_CONFLICT_STATUS = 409

#: The message a Separation-of-Duties conflict is reported with.
#:
#: It names the roles that already conflict so the administrator does not
#: have to look them up, and it states the rule so the administrator knows
#: what to do next.
SOD_CONFLICT_DETAIL = (
    "Separation of Duties: an account may hold at most one privileged role "
    "(SECURITY_ADMIN, SOC_ANALYST, SECURITY_MANAGER). "
    "Revoke the existing privileged role before granting another one."
)


def privileged_roles_of(role_ids) -> list:
    """Return the privileged roles contained in ``role_ids``.

    The result is sorted so the conflict message is deterministic.
    """
    return sorted(role_id for role_id in role_ids if is_privileged_role(role_id))


def sod_conflict_detail(existing_privileged: list, requested_role: str) -> str:
    """Build the 409 detail for a Separation-of-Duties conflict.

    The message names the role the account already holds and the role the
    administrator tried to grant, because "409" alone does not tell the
    administrator WHICH conflict they have to resolve.
    """
    existing = ", ".join(existing_privileged) or "(none)"
    return (
        f"{SOD_CONFLICT_DETAIL} The account already holds: {existing}. "
        f"Requested: {requested_role}."
    )


def raise_sod_conflict(existing_privileged: list, requested_role: str) -> None:
    """Raise the controlled 409 for a Separation-of-Duties conflict.

    Raises:
        HTTPException: with status 409 and a message that names the
            conflicting roles.
    """
    raise HTTPException(
        status_code=SOD_CONFLICT_STATUS,
        detail=sod_conflict_detail(existing_privileged, requested_role),
    )


# =============================================================================
# Convenience helpers (imported by consumers)
# =============================================================================

def get_authenticated_user_id(ctx: AuthContext) -> str:
    """Return the authenticated user's ID string."""
    return ctx.user.id


def get_authenticated_roles(ctx: AuthContext) -> FrozenSet[str]:
    """Return the authenticated user's role set."""
    return ctx.roles
