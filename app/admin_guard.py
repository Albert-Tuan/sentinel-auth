"""The Last Active Admin guard — one implementation, shared by every writer.

M14 Final Gate (FG-02, decision D11 — Option B)
--------------------------------------------------
D11 states the binding business rule:

    **LOCK_USER must not lock the last active SECURITY_ADMIN through any
    supported business operation.**

"Any supported business operation" includes the IAM administration
endpoints, the SOC-requested protective actions and the internal Core
enforcement endpoint.  Before D11 the guard existed only in
``app/iam.py``; the ``LOCK_USER`` branch in ``app/internal_actions.py``
wrote ``user.status = "locked"`` without consulting it, so a SOC request
(or any caller holding the internal secret) could drive the deployment to
ZERO active administrators.

Why this module exists
----------------------
The rule must be enforced in **two** places, and it must be the *same*
rule in both — otherwise the two paths can drift apart again, which is
exactly the defect D11 closes.  The algorithm therefore lives here, in a
leaf module with no dependency on either router, and both
``app/iam.py`` and ``app/internal_actions.py`` import it.

The advisory-lock key is **not** duplicated: the module owns
``_LAST_ADMIN_LOCK_KEY`` and both callers use this one value, so the two
paths serialise against each other.  Two different keys would mean two
different locks and therefore no mutual exclusion at all.

The lock protocol
-----------------
The guard is a READ-THEN-WRITE.  Without a lock, two operations can both
read "there are two active admins", both pass the guard and both remove
(or lock) one — leaving the deployment with ZERO active SECURITY_ADMIN
accounts.

The order is fixed and is the same in every caller:

    1. take the advisory lock — FIRST;
    2. refresh the authoritative role/status state UNDER the lock;
    3. make the eligibility decision from that fresh state;
    4. count the active admins under the same lock;
    5. mutate, revoke sessions, audit and commit — still under the lock.

``pg_advisory_xact_lock`` is transaction-scoped, so the lock is released
automatically when the transaction ends.  There is no lock to leak and no
unlock path to get wrong.

A limit on the claim
--------------------
The advisory lock serialises the **eligibility decision** of this guard
against every other invocation of this guard.  It does **not** make all
deadlocks impossible: the advisory lock and the row locks acquired by the
ORM form a lock graph, and the tests in this milestone do not claim more
than that.

Lock ordering
-------------
Every caller takes the advisory lock **first** and the row locks
**afterwards** (the ORM's own ``SELECT ... FOR UPDATE`` behaviour on the
mutated rows).  The order is therefore always

    advisory lock  ->  row locks

and it is never inverted, which is what keeps the two paths deadlock-free
*with respect to each other*.
"""
from __future__ import annotations

from fastapi import HTTPException, status
from sqlalchemy import text

from app.models import User, UserRole

#: The advisory-lock key that serialises the last-active-admin guard.
#:
#: The value is arbitrary but FIXED: every guard invocation must take the
#: SAME key, or the lock would not serialise anything.  The internal
#: protective-action path uses this very key, so an IAM lock and a SOC
#: lock of the same account exclude each other.
_LAST_ADMIN_LOCK_KEY = 0x5E0D0001

#: The role that defines the protected population.
ADMIN_ROLE_ID = "SECURITY_ADMIN"

#: The machine-readable reason a Last Active Admin refusal is reported
#: with.
#:
#: It is stable on purpose: a client (the Detection Engine, a script, a
#: future UI) can branch on the reason instead of parsing a message.
LAST_ACTIVE_ADMIN_REASON = "LAST_ACTIVE_ADMIN"

#: The human-readable message of the refusal.
#:
#: The wording matches the message the IAM endpoints have always used, so
#: the existing UI, the existing end-to-end specs and the existing
#: regression tests keep working unchanged.
LAST_ACTIVE_ADMIN_DETAIL = "Cannot remove or lock the last active SECURITY_ADMIN"

#: The HTTP status a refusal is reported with.
LAST_ACTIVE_ADMIN_STATUS = status.HTTP_409_CONFLICT

#: The response header that carries the machine-readable refusal reason.
#:
#: The existing 409 detail message stays exactly as it was, so the current
#: UI, the current end-to-end specs and the current regression tests keep
#: matching on it.  The header is the *additional* machine-readable
#: channel: a client can branch on ``LAST_ACTIVE_ADMIN`` without parsing
#: an English sentence.
REFUSAL_REASON_HEADER = "X-Sentinel-Refusal-Reason"


def _lock_last_admin_guard(db) -> None:
    """Serialise the last-active-admin guard for the current transaction.

    ``pg_advisory_xact_lock`` is released automatically when the
    transaction ends, so there is no lock to leak, no unlock path to get
    wrong and no deadlock risk from holding it across the request: a
    transaction that cannot take the lock simply waits for the other one
    to commit.

    On a dialect without PostgreSQL advisory locks (the SQLite-backed
    unit tests) the call is a no-op — SQLite serialises writers at the
    database level anyway, and the guard's semantics are unchanged.
    """
    bind = getattr(db, "bind", None)
    dialect = getattr(getattr(bind, "dialect", None), "name", "")
    if dialect != "postgresql":
        return
    db.execute(
        text("SELECT pg_advisory_xact_lock(:key)"),
        {"key": _LAST_ADMIN_LOCK_KEY},
    )


def _refresh_locked_admin_state(db, user_ids) -> dict:
    """Re-read the authoritative role/status state of the given accounts.

    The guard used to make its eligibility decisions from objects that
    were loaded BEFORE the advisory lock was taken, so the decision could
    be made against state that a concurrent transaction had already
    changed.  SQLAlchemy's identity map keeps the loaded instance and
    does NOT refresh it when a row lock is taken unless the ORM is told
    to.

    This helper therefore:

    * expires every relevant identity-map entry, so the next read goes
      back to the database rather than to the cached Python object; and
    * returns the FRESH role and status values, read under the lock that
      the caller already holds.

    The returned mapping is keyed by the user id and holds:

    * ``roles``    — the set of role ids the account currently holds;
    * ``status``   — the account's current status;
    * ``is_admin`` — whether it holds ``SECURITY_ADMIN`` right now.
    """
    ids = [uid for uid in dict.fromkeys(user_ids) if uid is not None]
    if not ids:
        return {}

    # Expire the identity-map copies so the reads below are real reads
    # against the database rather than the stale cached attributes.
    for model in (User, UserRole):
        db.expire_all()

    roles_by_user: dict = {uid: set() for uid in ids}
    for uid, role_id in (
        db.query(UserRole.user_id, UserRole.role_id)
        .filter(UserRole.user_id.in_(ids))
        .all()
    ):
        roles_by_user.setdefault(uid, set()).add(role_id)

    status_by_user: dict = {
        uid: status
        for uid, status in db.query(User.id, User.status)
        .filter(User.id.in_(ids))
        .all()
    }

    state: dict = {}
    for uid in ids:
        roles = roles_by_user.get(uid, set())
        state[uid] = {
            "roles": roles,
            "status": status_by_user.get(uid),
            "is_admin": ADMIN_ROLE_ID in roles,
        }
    return state


def _count_active_admins(db) -> int:
    """The number of ACTIVE accounts that hold ``SECURITY_ADMIN``.

    The count is read under the advisory lock the caller holds, so it
    reflects every transaction that committed before the lock was
    acquired.
    """
    return int(
        db.query(User.id)
        .join(UserRole, UserRole.user_id == User.id)
        .filter(UserRole.role_id == ADMIN_ROLE_ID, User.status == "active")
        .count()
    )


def last_active_admin_conflict_detail() -> str:
    """The 409 detail of a Last Active Admin refusal.

    The wording is deliberately **unchanged** from the message the IAM
    endpoints have always used.  The existing UI, the existing end-to-end
    specs and the existing regression tests match on that string, and
    changing it would be a contract change that D11 does not ask for.

    The machine-readable reason travels beside it, in the
    ``X-Sentinel-Refusal-Reason`` response header, so a client can branch
    on the reason without parsing an English sentence.
    """
    return LAST_ACTIVE_ADMIN_DETAIL


def raise_last_active_admin_conflict() -> None:
    """Raise the controlled 409 for a Last Active Admin refusal.

    Raises:
        HTTPException: with status 409, the established detail message and
            the ``X-Sentinel-Refusal-Reason`` header carrying the stable
            reason ``LAST_ACTIVE_ADMIN``.
    """
    raise HTTPException(
        status_code=LAST_ACTIVE_ADMIN_STATUS,
        detail=last_active_admin_conflict_detail(),
        headers={REFUSAL_REASON_HEADER: LAST_ACTIVE_ADMIN_REASON},
    )


def _guard_last_active_admin(
    db,
    target: User,
    role_id: str,
    *,
    lock_already_held: bool = False,
) -> None:
    """Refuse an operation that would remove the last active admin.

    The guard fires ONLY when the target really holds ``role_id`` AND the
    operation would actually cost the deployment an active admin:

    * the role id is not ``SECURITY_ADMIN`` — the guard does not apply;
    * the target does not hold the role — the operation cannot possibly
      remove an admin, so the guard must stay silent.  This is the check
      the hotfix adds: the guard used to trust the role id the CALLER
      passed, so ``lock_user`` — which passed the literal
      ``"SECURITY_ADMIN"`` for EVERY target — blocked the lock of an
      ordinary ``USER`` with HTTP 409 "Cannot remove or lock the last
      active SECURITY_ADMIN";
    * the target is not active — an already locked/suspended admin is not
      an active admin, so the operation removes nothing;
    * another active admin exists — the operation leaves at least one.

    The guard is not weakened: it still refuses to lock or to strip the
    role from the last remaining active ``SECURITY_ADMIN``.

    The lock protocol
    -----------------
    The M14-R1 implementation took the advisory lock **after** the
    eligibility checks.  The eligibility checks read state that had been
    loaded BEFORE the lock, so the decision could be made against a stale
    view: a concurrent transaction could have revoked the role, locked
    the account or unlocked it between the read and the lock, and the
    guard would then act on the old picture.

    The corrected order is:

        1. take the advisory lock — FIRST;
        2. refresh the authoritative role/status state UNDER the lock;
        3. make the eligibility decision from that fresh state;
        4. count the active admins under the same lock.

    The caller keeps the invariant check, the mutation, the session
    revocation and the audit inside the same transaction, so the whole
    operation is atomic with respect to every other guarded operation.
    """
    if role_id != ADMIN_ROLE_ID:
        return

    # --- L0: the advisory lock, taken BEFORE any state-dependent decision.
    #
    # ``pg_advisory_xact_lock`` is re-entrant within one transaction, so a
    # caller that already holds the lock may pass ``lock_already_held`` and
    # avoid a redundant acquisition.  The state is still re-read under the
    # lock in that case, so the decision is never made from a stale view.
    if not lock_already_held:
        _lock_last_admin_guard(db)

    # --- refresh the authoritative state under the lock -------------------
    state = _refresh_locked_admin_state(db, [target.id]).get(target.id)
    if state is None:
        return
    if not state["is_admin"]:
        # The account does not hold SECURITY_ADMIN (any more).  The
        # operation cannot remove an admin, so the guard stays silent.
        return
    if state["status"] != "active":
        # An already locked/suspended admin is not an active admin, so the
        # operation removes nothing.
        return

    # --- the count, under the same lock ------------------------------------
    if _count_active_admins(db) <= 1:
        raise_last_active_admin_conflict()


def guard_lock_user_may_proceed(db, target: User) -> None:
    """The D11 check for a ``LOCK_USER`` on ``target``.

    This is the entry point the **internal protective-action path** uses.
    It answers the question D11 asks: *may this account be locked without
    emptying the active-admin population?*

    The decision is based on the target's **actual** role membership and
    **actual** status, read fresh under the advisory lock — never on a
    role name supplied by a caller.

    The caller must hold the advisory lock already (that is the protocol);
    this function therefore acquires it only when the caller did not.
    """
    _guard_last_active_admin(db, target, ADMIN_ROLE_ID)
