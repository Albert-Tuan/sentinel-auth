"""M15 - Policy Governance: lifecycle, immutable revisions, independent review.

This module owns the governance half of the policy API:

* the canonical content serialization and hash (one implementation, reused by
  submit / review / activate / edit);
* the provenance and approval-state derivation (Leader decisions B-06, B-08);
* the four new routes -- submit, approve, request-changes, revisions/reviews --
  plus the activation route, which is replaced in place (M14 F-09 closure).

The design is binding: ``docs/v3.4/M15/01-policy-business-rules.md`` ...
``06-concurrency-and-security.md`` and ``00-leader-design-decisions.md``.

Concurrency model
-----------------
* The single-active slot is serialised by the transaction-scoped advisory lock
  ``_POLICY_ACTIVATION_LOCK_KEY = 0x5E0D0002`` (``L0``), acquired **first**.
  It is distinct from the M14 Core last-admin key ``0x5E0D0001``, and advisory
  locks are per-database, so the namespaces are disjoint on two grounds.
* The lock order is a total order ``L0 < L1 (policy) < L2 (revision) < L3
  (active policy)``.  A deadlock is *unlikely*, never *impossible* -- the
  PostgreSQL deadlock detector remains the backstop.
* Every state read that matters after a lock is taken uses
  ``populate_existing()``: the SQLAlchemy identity map does not refresh an
  already-loaded object from a ``SELECT ... FOR UPDATE``.

Audit
-----
``policy_governance_events`` is written in the **same** Detection transaction
as the mutation.  The Core ``audit_logs`` copy is a **separate** database and is
attempted **after** the commit, with no lock held.  If it fails, the governance
mutation stays committed, the failure is logged with the correlation id, and no
claim of a rollback or of a successful Core audit is made.
"""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status as http_status
from sqlalchemy import text
from sqlalchemy.orm import Session as OrmSession

from app.authz import AuthContext, require_roles
from app.db import get_core_db, get_detection_db
from app.iam import _audit
from app.models import Policy, PolicyGovernanceEvent, PolicyReview, PolicyRevision
from app.schemas import (
    PolicyActivateRequest,
    PolicyReviewRequest,
    PolicySubmitRequest,
)

logger = logging.getLogger(__name__)

policy_router = APIRouter(prefix="/api/v1/policies", tags=["policies"])

#: The transaction-scoped advisory lock that serialises every operation able
#: to modify the active-policy slot.  Distinct from the M14 Core key.
_POLICY_ACTIVATION_LOCK_KEY = 0x5E0D0002

#: The six lifecycle states.
LIFECYCLE_STATES = frozenset(
    {"draft", "pending_review", "changes_requested", "approved", "active", "superseded"}
)

#: The states from which an Admin may edit.  ``approved`` is editable: a
#: MEANINGFUL edit invalidates the approval and returns the policy to draft
#: (see ``app.detection.edit_policy``), a no-op edit preserves it.
EDITABLE_STATES = frozenset({"draft", "changes_requested", "approved"})

READ_ROLES = ("SECURITY_ADMIN", "SECURITY_MANAGER", "SOC_ANALYST")


# =============================================================================
# Canonical content and hash (one implementation)
# =============================================================================

def canonical_content(policy: Policy) -> Dict[str, Any]:
    """The exact reviewable content of a policy -- the only thing hashed.

    ``version``, ``name``, ``description``, ``rules`` and ``config``.  The
    change reason and the validation evidence are deliberately excluded: they
    are the submitter's statement and the server's verdict, not the content a
    reviewer approves.
    """
    return {
        "version": policy.version,
        "name": policy.name,
        "description": policy.description,
        "rules": policy.rules if isinstance(policy.rules, list) else [],
        "config": policy.config if isinstance(policy.config, dict) else {},
    }


def _normalise(value: Any) -> Any:
    """Round-trip through JSON so the hash sees exactly what a JSONB column
    stores (a dict key order or a tuple must not change the hash)."""
    return json.loads(json.dumps(value, sort_keys=True, ensure_ascii=False))


def canonical_serialization(content: Dict[str, Any]) -> str:
    """The deterministic serialization the hash is defined over."""
    return json.dumps(_normalise(content), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)


def content_hash(content: Dict[str, Any]) -> str:
    """``sha256:<hex>`` of the canonical serialization (UTF-8)."""
    digest = hashlib.sha256(canonical_serialization(content).encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def policy_content_hash(policy: Policy) -> str:
    return content_hash(canonical_content(policy))


def _rule_identity(rule: Any, position: int) -> str:
    """A stable identity for a rule: its name, or its position without one."""
    if isinstance(rule, dict) and rule.get("name"):
        return str(rule["name"])
    return f"#{position}"


def _rule_changes(before: List[Any], after: List[Any]) -> Dict[str, List[Any]]:
    """Added, removed and modified rules, compared canonically by identity.

    A rule is *modified* when it exists on both sides under the same identity
    but its canonical serialization differs (a changed weight, score,
    operator, value or enabled flag).  Order is significant when the two
    lists have the same identities in a different order.
    """
    before_index = {_rule_identity(r, i): r for i, r in enumerate(before)}
    after_index = {_rule_identity(r, i): r for i, r in enumerate(after)}
    added = [after_index[k] for k in after_index if k not in before_index]
    removed = [before_index[k] for k in before_index if k not in after_index]
    modified = []
    for key in after_index:
        if key in before_index and (
            canonical_serialization(before_index[key]) != canonical_serialization(after_index[key])
        ):
            modified.append({
                "name": key,
                "before": before_index[key],
                "after": after_index[key],
            })
    reordered = (
        not added and not removed
        and [_rule_identity(r, i) for i, r in enumerate(before)]
        != [_rule_identity(r, i) for i, r in enumerate(after)]
    )
    result: Dict[str, List[Any]] = {
        "added": added, "removed": removed, "modified": modified,
    }
    if reordered:
        result["reordered"] = True  # type: ignore[assignment]
    return result


def content_diff(
    after: Dict[str, Any], before: Dict[str, Any]
) -> Dict[str, Any]:
    """The structured evidence of an edit: what actually changed.

    Both arguments are canonical content dictionaries (see
    ``canonical_content``).  The comparison is canonical -- a dict key order
    or a re-serialization is never reported as a change.
    """
    changed_fields = [
        field for field in ("version", "name", "description", "rules", "config")
        if canonical_serialization(before.get(field)) != canonical_serialization(after.get(field))
    ]
    rules = _rule_changes(
        before.get("rules") or [], after.get("rules") or []
    )
    return {
        "changed_fields": changed_fields,
        "rules": rules,
        "config": {
            "before": before.get("config") or {},
            "after": after.get("config") or {},
            "changed": "config" in changed_fields,
        },
    }


# =============================================================================
# Provenance and approval state (B-06 / B-08)
# =============================================================================

def approval_state(db: OrmSession, policy: Policy) -> str:
    """The approval state, derived from the REVIEW HISTORY -- never from status.

    ``never_reviewed`` | ``pending`` | ``approved`` | ``changes_requested`` |
    ``approval_invalidated``.

    A bootstrap or legacy policy that is active has ``never_reviewed``: it is
    in force, but no Manager ever approved it, and the API never says it was.
    """
    reviews = (
        db.query(PolicyReview)
        .filter(PolicyReview.policy_id == policy.id)
        .order_by(PolicyReview.reviewed_at.desc())
        .all()
    )
    # Pending comes FIRST: the first submitted revision has no review yet, so
    # an empty history would otherwise be reported as never_reviewed.
    if policy.status == "pending_review":
        return "pending"
    if not reviews:
        return "never_reviewed"

    last = reviews[0]
    if last.decision == "changes_requested":
        return "changes_requested"

    # The last decision was an approval.  It is live while the policy still
    # points at that revision, or has already been activated from it
    # (activation clears the pointer to satisfy chk_policies_approved_revision,
    # so the history is the source).  A SUPERSEDED policy keeps its historical
    # approval evidence -- supersession is not a content-edit invalidation --
    # but it can never acquire one it did not have: a bootstrap/legacy policy
    # that was superseded without a review stays never_reviewed (above).
    revision = db.query(PolicyRevision).filter(
        PolicyRevision.id == last.revision_id
    ).first()
    if revision is not None and revision.content_hash == policy_content_hash(policy):
        if (
            policy.approved_revision_id == revision.id
            or policy.status in ("active", "superseded")
        ):
            return "approved"
    return "approval_invalidated"


def _revision_summary(
    db: OrmSession,
    policy: Policy,
    revision: Optional[PolicyRevision],
    review: Optional[PolicyReview] = None,
) -> Optional[Dict[str, Any]]:
    if revision is None:
        return None
    if review is None:
        review = db.query(PolicyReview).filter(
            PolicyReview.revision_id == revision.id
        ).first()
    return {
        "id": str(revision.id),
        "revision_number": revision.revision_number,
        "content_hash": revision.content_hash,
        "change_reason": revision.change_reason,
        "submitted_by_user_id": str(revision.submitted_by_user_id),
        "submitted_at": revision.submitted_at,
        "validation_evidence": revision.validation_evidence or {},
        "is_current": policy.current_revision_id == revision.id,
        "is_approved": policy.approved_revision_id == revision.id,
        "decision": review.decision if review else None,
        "reviewed_by_user_id": str(review.reviewed_by_user_id) if review else None,
        "reviewed_at": review.reviewed_at if review else None,
    }


def _comparison_baseline(
    db: OrmSession, policy: Policy, revision: Optional[PolicyRevision]
) -> Tuple[Optional[Dict[str, Any]], bool]:
    """The comparison baseline of a revision, and whether it changed (B-01).

    ``changed`` is informational only: it never invalidates an approval and
    never blocks an activation.  It is also true when the submission recorded
    NO baseline (nothing was active then) but an active policy exists now.
    """
    if revision is None:
        return None, False
    active = db.query(Policy).filter(Policy.is_active.is_(True)).first()
    active_id = active.id if active else None
    recorded = revision.comparison_baseline_policy_id
    changed = active_id != recorded
    if recorded is None:
        # No baseline was recorded; the flag still reports that the world
        # moved on (an active policy now exists).
        return None, changed
    baseline = db.query(Policy).filter(Policy.id == recorded).first()
    if baseline is None:
        return {"policy_id": str(recorded),
                "version": None, "changed": changed}, changed
    return {"policy_id": str(baseline.id), "version": baseline.version,
            "changed": changed}, changed


def policy_detail(db: OrmSession, policy: Policy) -> Dict[str, Any]:
    """The full ``PolicyDetail`` payload, extended with the governance fields."""
    current = None
    if policy.current_revision_id is not None:
        current = db.query(PolicyRevision).filter(
            PolicyRevision.id == policy.current_revision_id
        ).first()
    approved = None
    if policy.approved_revision_id is not None:
        approved = db.query(PolicyRevision).filter(
            PolicyRevision.id == policy.approved_revision_id
        ).first()
    else:
        # The pointer is deliberately cleared outside 'approved'
        # (chk_policies_approved_revision); the last approving decision in
        # the immutable history is still what the policy was approved from.
        last_approval = (
            db.query(PolicyReview)
            .filter(PolicyReview.policy_id == policy.id,
                    PolicyReview.decision == "approved")
            .order_by(PolicyReview.reviewed_at.desc())
            .first()
        )
        if last_approval is not None:
            approved = db.query(PolicyRevision).filter(
                PolicyRevision.id == last_approval.revision_id
            ).first()

    baseline, baseline_changed = _comparison_baseline(db, policy, current)
    state = approval_state(db, policy)

    return {
        "id": policy.id,
        "version": policy.version,
        "name": policy.name,
        "description": policy.description,
        "rules": policy.rules if isinstance(policy.rules, list) else [],
        "config": policy.config if isinstance(policy.config, dict) else {},
        "is_active": bool(policy.is_active),
        "created_by": policy.created_by,
        "created_at": policy.created_at,
        "updated_at": policy.updated_at,
        "activated_at": policy.activated_at,
        "deactivated_at": policy.deactivated_at,
        "status": policy.status,
        "status_source": policy.status_source,
        "approval_state": state,
        "approved": state == "approved",
        "pending_review": policy.status == "pending_review",
        "revision_number": current.revision_number if current else 0,
        "current_revision": _revision_summary(db, policy, current),
        "approved_revision": _revision_summary(db, policy, approved),
        "approved_at": policy.approved_at,
        "superseded_at": policy.superseded_at,
        "comparison_baseline": baseline,
        "comparison_baseline_changed": baseline_changed,
    }


def policy_list_item(db: OrmSession, policy: Policy) -> Dict[str, Any]:
    """The list shape, extended with the governance fields."""
    state = approval_state(db, policy)
    revision_number = 0
    if policy.current_revision_id is not None:
        revision = db.query(PolicyRevision).filter(
            PolicyRevision.id == policy.current_revision_id
        ).first()
        if revision is not None:
            revision_number = revision.revision_number
    return {
        "id": str(policy.id),
        "version": policy.version,
        "name": policy.name,
        "description": policy.description,
        "rule_count": len(policy.rules) if isinstance(policy.rules, list) else 0,
        "is_active": policy.is_active,
        "created_at": policy.created_at,
        "activated_at": policy.activated_at,
        "status": policy.status,
        "status_source": policy.status_source,
        "approval_state": state,
        "revision_number": revision_number,
        "review_state": (
            "pending" if policy.status == "pending_review"
            else "approved" if state == "approved"
            else "changes_requested" if state == "changes_requested"
            else "none"
        ),
        "approved": state == "approved",
        "pending_review": policy.status == "pending_review",
    }


# =============================================================================
# Shared helpers
# =============================================================================

def _governance_event(
    db: OrmSession,
    *,
    policy: Policy,
    actor: AuthContext,
    actor_role: str,
    event_type: str,
    previous_state: Optional[str],
    new_state: Optional[str],
    revision: Optional[PolicyRevision] = None,
    content_hash_value: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
) -> PolicyGovernanceEvent:
    """Add an authoritative governance event to the CURRENT transaction."""
    event = PolicyGovernanceEvent(
        id=uuid4(),
        policy_id=policy.id,
        revision_id=revision.id if revision is not None else None,
        actor_user_id=actor.user.id,
        actor_role=actor_role,
        event_type=event_type,
        previous_state=previous_state,
        new_state=new_state,
        content_hash=content_hash_value,
        details=details or {},
        created_at=datetime.now(timezone.utc),
    )
    db.add(event)
    return event


def _cross_context_audit(
    core_db: Optional[OrmSession],
    *,
    actor: AuthContext,
    action: str,
    policy: Policy,
    before_state: Optional[dict],
    after_state: Optional[dict],
    reason: Optional[str],
    correlation_id: str,
    governance_event_ids: Optional[Sequence[str]] = None,
) -> None:
    """Attempt the Core ``audit_logs`` copy AFTER the Detection commit.

    No lock is held here.  A failure is logged structurally -- with the
    correlation id, the authoritative event ids, the actor and the policy --
    and is NOT allowed to imply a Detection rollback or a successful Core
    audit.
    """
    event_ids = ",".join(governance_event_ids or ()) or "none"
    if core_db is None:
        return
    try:
        _audit(
            core_db,
            ctx=actor,
            action=action,
            resource="policy",
            resource_id=policy.id,
            before_state=before_state,
            after_state=after_state,
            reason=reason,
        )
        core_db.commit()
    except Exception as exc:  # noqa: BLE001 - the failure must not escape
        try:
            core_db.rollback()
        except Exception:  # noqa: BLE001
            pass
        logger.error(
            "policy governance cross-context audit failed: correlation_id=%s "
            "governance_event_id=%s policy_id=%s action=%s actor_id=%s error=%s: %s",
            correlation_id, event_ids, policy.id, action, actor.user.id,
            type(exc).__name__, exc,
        )


def _correlation_id() -> str:
    return str(uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


#: SQLSTATEs that mean "a concurrent transaction changed the row".
#: serialization_failure / deadlock_detected: retryable conflicts, handled
#: on their own (the transaction was aborted by PostgreSQL).
#: unique_violation / exclusion_violation: a conflict ONLY when the violated
#: constraint is one this operation expects (see ``expected_constraints``).
_CONFLICT_SQLSTATES = frozenset({"40001", "40P01"})
_CONSTRAINT_SQLSTATES = frozenset({"23505", "23P01"})


def _database_sqlstate(exc: BaseException) -> Optional[str]:
    """The PostgreSQL SQLSTATE of a DBAPI error, if there is one."""
    original = getattr(exc, "orig", None)
    for candidate in (original, exc):
        state = getattr(candidate, "sqlstate", None) or getattr(candidate, "pgcode", None)
        if state:
            return str(state)
    return None


def _violated_constraint(exc: BaseException) -> Optional[str]:
    """The name of the constraint the database actually rejected, if known."""
    original = getattr(exc, "orig", None)
    for candidate in (original, exc):
        diag = getattr(candidate, "diag", None)
        name = getattr(diag, "constraint_name", None) if diag is not None else None
        if not name:
            name = getattr(candidate, "constraint_name", None)
        if name:
            return str(name)
    return None


def _is_expected_conflict(
    exc: BaseException, expected_constraints: Optional[Iterable[str]] = None,
) -> bool:
    """True only for a REAL concurrency conflict of THIS operation.

    * serialization failure / deadlock -> yes (the transaction was aborted
      by PostgreSQL; a retry is the controlled remedy);
    * unique / exclusion violation -> only when the violated constraint is
      one the caller expects.  A foreign-key or CHECK violation, or an
      unexpected unique constraint, is NOT a concurrent user edit.
    """
    sqlstate = _database_sqlstate(exc)
    if sqlstate in _CONFLICT_SQLSTATES:
        return True
    if sqlstate in _CONSTRAINT_SQLSTATES:
        constraint = _violated_constraint(exc)
        return bool(constraint and constraint in set(expected_constraints or ()))
    return False


def _rollback(db: OrmSession) -> None:
    """Roll back, never raising: the caller is already handling a failure."""
    try:
        db.rollback()
    except Exception as exc:  # noqa: BLE001 - a rollback failure must not mask the cause
        logger.error("governance rollback failed: error=%s: %s", type(exc).__name__, exc)


def _commit_conflict(
    db: OrmSession,
    exc: BaseException,
    *,
    operation: str,
    message: str,
    problem: str,
    expected_constraints: Optional[Iterable[str]] = None,
) -> HTTPException:
    """Classify a failed FLUSH/COMMIT and return the safe HTTP error.

    An expected conflict -- a serialization/deadlock failure, or a unique/
    exclusion violation of a constraint THIS operation expects -- is a 409.
    Anything else -- a foreign-key or CHECK violation, an unexpected unique
    constraint, a connection loss, a disk error, an uncertain commit outcome --
    is a 5xx, and the message says only that the operation did not succeed: it
    never claims the durable state is unchanged, because after an uncertain
    COMMIT that cannot be known.
    """
    _rollback(db)
    if _is_expected_conflict(exc, expected_constraints):
        logger.warning("%s conflict: sqlstate=%s error=%s",
                       operation, _database_sqlstate(exc), type(exc).__name__)
        return HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail={"message": message, "problems": [problem]},
        )
    logger.error("%s failed: sqlstate=%s error=%s: %s", operation,
                 _database_sqlstate(exc), type(exc).__name__, exc)
    return HTTPException(
        status_code=http_status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail={"message": "The operation could not be completed",
                "problems": ["an unexpected error occurred; the operation did not "
                             "succeed"]},
    )


def _reject_server_owned(
    problems: List[str],
    status_code: int = http_status.HTTP_422_UNPROCESSABLE_ENTITY,
) -> None:
    if problems:
        raise HTTPException(
            status_code=status_code,
            detail={"message": "Policy is invalid", "problems": problems},
        )


def _body_server_owned(body: Any, fields: Tuple[str, ...]) -> List[str]:
    problems: List[str] = []
    if not hasattr(body, "model_dump"):
        return problems
    data = body.model_dump()
    for field in fields:
        if data.get(field) is not None:
            problems.append(f"{field} is managed by the server and cannot be set by the client")
    return problems


def _invalid_transition(policy: Policy, attempted: str) -> HTTPException:
    return HTTPException(
        status_code=http_status.HTTP_409_CONFLICT,
        detail={
            "message": "Invalid lifecycle transition",
            "problems": [f"cannot go from {policy.status!r} to {attempted!r}"],
        },
    )


def _lock_policy(db: OrmSession, policy_id: UUID) -> Optional[Policy]:
    """``L1``: the target policy row, refreshed under the lock."""
    return (
        db.query(Policy)
        .populate_existing()
        .filter(Policy.id == policy_id)
        .with_for_update()
        .first()
    )


def _lock_revision(db: OrmSession, revision_id: UUID) -> Optional[PolicyRevision]:
    """``L2``: the revision row, refreshed under the lock."""
    return (
        db.query(PolicyRevision)
        .populate_existing()
        .filter(PolicyRevision.id == revision_id)
        .with_for_update()
        .first()
    )


def _acquire_activation_lock(db: OrmSession) -> None:
    """``L0``: the global policy-activation advisory transaction lock.

    PostgreSQL-only.  On SQLite (the unit-test metadata) advisory locks do not
    exist, so the call is skipped -- the PostgreSQL concurrency tests are the
    evidence for it.
    """
    bind = db.get_bind()
    if bind.dialect.name != "postgresql":
        return
    db.execute(
        text("SELECT pg_advisory_xact_lock(:key)"),
        {"key": _POLICY_ACTIVATION_LOCK_KEY},
    )


# =============================================================================
# Read routes
# =============================================================================

@policy_router.get("/{policy_id}/revisions")
async def list_policy_revisions(
    policy_id: UUID,
    ctx: AuthContext = Depends(require_roles(*READ_ROLES)),
    db=Depends(get_detection_db),
) -> dict:
    """The immutable revision history, newest first.  Read-only for all roles."""
    policy = db.query(Policy).filter(Policy.id == policy_id).first()
    if policy is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="Policy not found")

    revisions = (
        db.query(PolicyRevision)
        .filter(PolicyRevision.policy_id == policy.id)
        .order_by(PolicyRevision.revision_number.desc())
        .all()
    )
    current_hash = policy_content_hash(policy)
    items = []
    for revision in revisions:
        review = db.query(PolicyReview).filter(PolicyReview.revision_id == revision.id).first()
        summary = _revision_summary(db, policy, revision, review)
        eligible, reason = _revision_eligibility(policy, revision, review, current_hash)
        summary["eligible_for_activation"] = eligible
        summary["ineligible_reason"] = reason
        items.append(summary)
    return {"policy_id": str(policy.id), "revisions": items}


@policy_router.get("/{policy_id}/reviews")
async def list_policy_reviews(
    policy_id: UUID,
    ctx: AuthContext = Depends(require_roles(*READ_ROLES)),
    db=Depends(get_detection_db),
) -> dict:
    """The review decisions AND the authoritative governance events.

    Read-only for all roles.  The history is never pruned: an approval that
    was invalidated by a later edit stays visible with the reason it is no
    longer eligible.
    """
    policy = db.query(Policy).filter(Policy.id == policy_id).first()
    if policy is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="Policy not found")

    current_hash = policy_content_hash(policy)
    reviews = (
        db.query(PolicyReview)
        .filter(PolicyReview.policy_id == policy.id)
        .order_by(PolicyReview.reviewed_at.desc())
        .all()
    )
    review_items = []
    for review in reviews:
        revision = db.query(PolicyRevision).filter(PolicyRevision.id == review.revision_id).first()
        eligible, reason = _revision_eligibility(policy, revision, review, current_hash)
        review_items.append({
            "id": str(review.id),
            "revision_id": str(review.revision_id),
            "revision_number": revision.revision_number if revision else None,
            "decision": review.decision,
            "review_comment": review.review_comment,
            "reviewed_by_user_id": str(review.reviewed_by_user_id),
            "reviewed_at": review.reviewed_at,
            "revision_content_hash": review.revision_content_hash,
            "eligible_for_activation": eligible,
            "ineligible_reason": reason,
        })

    events = (
        db.query(PolicyGovernanceEvent)
        .filter(PolicyGovernanceEvent.policy_id == policy.id)
        .order_by(PolicyGovernanceEvent.created_at.asc())
        .all()
    )
    state = approval_state(db, policy)
    return {
        "policy_id": str(policy.id),
        "approval_state": state,
        "approved": state == "approved",
        "reviews": review_items,
        "events": [
            {
                "id": str(e.id),
                "policy_id": str(e.policy_id),
                "revision_id": str(e.revision_id) if e.revision_id else None,
                "actor_user_id": str(e.actor_user_id),
                "actor_role": e.actor_role,
                "event_type": e.event_type,
                "previous_state": e.previous_state,
                "new_state": e.new_state,
                "content_hash": e.content_hash,
                "details": e.details or {},
                "created_at": e.created_at,
            }
            for e in events
        ],
    }


def _revision_eligibility(
    policy: Policy,
    revision: Optional[PolicyRevision],
    review: Optional[PolicyReview],
    current_hash: str,
) -> Tuple[bool, Optional[str]]:
    if revision is None:
        return False, "the revision does not exist"
    if review is None:
        return False, "the revision has no review decision"
    if review.decision != "approved":
        return False, "the review decision was 'changes_requested'"
    if revision.content_hash != current_hash:
        return False, "the policy content changed after this revision was approved"
    if policy.status == "active":
        return False, "the revision was already activated"
    if policy.status != "approved":
        return False, f"the policy is {policy.status!r}, not 'approved'"
    if policy.approved_revision_id != revision.id:
        return False, "this revision is no longer the approved revision"
    return True, None


# =============================================================================
# Submit
# =============================================================================

@policy_router.post("/{policy_id}/submit", status_code=http_status.HTTP_201_CREATED)
async def submit_policy(
    policy_id: UUID,
    body: PolicySubmitRequest,
    ctx: AuthContext = Depends(require_roles("SECURITY_ADMIN")),
    db=Depends(get_detection_db),
    core_db=Depends(get_core_db),
) -> dict:
    """Submit a draft for review: create ONE immutable revision.

    All of the revision's identity fields are server-generated.  A client that
    supplies one gets a 422 that names it.
    """
    from app.detection import _policy_validation_problems, resolve_config

    _reject_server_owned(_body_server_owned(body, (
        "content_hash", "validation_evidence", "revision_number",
        "submitted_by_user_id", "submitted_at", "comparison_baseline_policy_id",
    )))
    if not body.change_reason or not body.change_reason.strip():
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": "Policy is invalid",
                    "problems": ["change_reason must not be empty or whitespace-only"]},
        )

    policy = _lock_policy(db, policy_id)
    if policy is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="Policy not found")

    if policy.status != "draft":
        raise _invalid_transition(policy, "pending_review")

    # Content concurrency: the token is validated under the row lock, with
    # the same canonical instant comparison the edit route uses.  A stale
    # token means the content the reviewer would see is not what the
    # submitter read.
    from app.detection import _same_instant

    if not _same_instant(policy.updated_at, body.expected_updated_at):
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail={"message": "Policy was modified by someone else",
                    "problems": ["expected_updated_at does not match the current "
                                 "policy; re-read the policy and retry"]},
        )

    if body.current_revision_id is not None and policy.current_revision_id != body.current_revision_id:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail={"message": "Policy was modified by someone else",
                    "problems": ["current_revision_id does not match the current revision"]},
        )

    problems = _policy_validation_problems(policy.rules, policy.config)
    if problems:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": "Policy is invalid", "problems": problems},
        )

    resolved, _ = resolve_config(policy.config)
    snapshot = canonical_content(policy)
    revision_hash = content_hash(snapshot)

    last_number = (
        db.query(PolicyRevision.revision_number)
        .filter(PolicyRevision.policy_id == policy.id)
        .order_by(PolicyRevision.revision_number.desc())
        .limit(1)
        .scalar()
    ) or 0
    revision = PolicyRevision(
        id=uuid4(),
        policy_id=policy.id,
        revision_number=last_number + 1,
        content_snapshot=snapshot,
        content_hash=revision_hash,
        change_reason=body.change_reason,
        validation_evidence={
            "valid": True,
            "problems": [],
            "resolved_config": {
                "weights": dict(resolved.weights),
                "thresholds": dict(resolved.thresholds),
            },
        },
        submitted_by_user_id=ctx.user.id,
        submitted_at=_now(),
        comparison_baseline_policy_id=(
            db.query(Policy.id).filter(Policy.is_active.is_(True)).scalar()
        ),
    )
    db.add(revision)
    try:
        db.flush()
    except Exception as exc:  # noqa: BLE001 - classified below
        raise _commit_conflict(
            db, exc, operation="policy submission (flush)",
            message="This revision has already been reviewed",
            problem="a concurrent submission won",
            expected_constraints=["uq_policy_revisions_number"],
        ) from exc

    previous = policy.status
    policy.current_revision_id = revision.id
    policy.status = "pending_review"
    policy.updated_at = _now()

    correlation = _correlation_id()
    submit_event = _governance_event(
        db, policy=policy, actor=ctx, actor_role="SECURITY_ADMIN",
        event_type="policy.submitted", previous_state=previous, new_state="pending_review",
        revision=revision, content_hash_value=revision_hash,
        details={
            "reason": body.change_reason,
            "revision_number": revision.revision_number,
            "comparison_baseline_policy_id": (
                str(revision.comparison_baseline_policy_id)
                if revision.comparison_baseline_policy_id else None
            ),
            "correlation_id": correlation,
        },
    )

    try:
        db.commit()
    except Exception as exc:  # noqa: BLE001 - classified below
        raise _commit_conflict(
            db, exc, operation="policy submission",
            message="This revision has already been reviewed",
            problem="a concurrent submission won",
            expected_constraints=["uq_policy_revisions_number"],
        ) from exc

    db.refresh(revision)
    db.refresh(policy)
    _cross_context_audit(
        core_db, actor=ctx, action="policy.submit", policy=policy,
        before_state={"status": previous},
        after_state={"status": policy.status, "revision_id": str(revision.id),
                     "content_hash": revision_hash},
        reason=body.change_reason, correlation_id=correlation,
        governance_event_ids=[str(submit_event.id)],
    )
    return {
        "policy_id": str(policy.id),
        "status": policy.status,
        "current_revision": _revision_summary(db, policy, revision),
    }


# =============================================================================
# Review (approve / request changes)
# =============================================================================

def _review_policy(
    *,
    policy_id: UUID,
    body: PolicyReviewRequest,
    ctx: AuthContext,
    db: OrmSession,
    core_db: Optional[OrmSession],
    decision: str,
) -> dict:
    _reject_server_owned(_body_server_owned(body, (
        "reviewed_by_user_id", "reviewed_at", "decision",
        "revision_content_hash", "content_hash",
    )))

    if decision == "changes_requested" and (
        not body.review_comment or not body.review_comment.strip()
    ):
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": "Policy is invalid",
                    "problems": ["review_comment is mandatory when requesting changes"]},
        )

    policy = _lock_policy(db, policy_id)
    if policy is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="Policy not found")

    if policy.status != "pending_review":
        raise _invalid_transition(policy, decision)

    revision = _lock_revision(db, body.expected_revision_id)
    if revision is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="Revision not found")
    if revision.policy_id != policy.id:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail={"message": "The revision is stale",
                    "problems": ["expected_revision_id belongs to another policy"]},
        )
    if policy.current_revision_id != revision.id:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail={"message": "The revision is stale",
                    "problems": ["expected_revision_id is not the current revision"]},
        )

    # Independence: immutable UUIDs, never usernames or roles.  Both the
    # author and the submitter are refused, and a later role change cannot
    # defeat it.
    if ctx.user.id == policy.created_by or ctx.user.id == revision.submitted_by_user_id:
        raise HTTPException(
            status_code=http_status.HTTP_403_FORBIDDEN,
            detail="a policy cannot be reviewed by the account that authored or submitted it",
        )

    previous = policy.status
    now = _now()
    review = PolicyReview(
        id=uuid4(),
        revision_id=revision.id,
        policy_id=policy.id,
        reviewed_by_user_id=ctx.user.id,
        decision=decision,
        review_comment=body.review_comment,
        reviewed_at=now,
        revision_content_hash=revision.content_hash,
    )
    db.add(review)

    if decision == "approved":
        policy.status = "approved"
        policy.approved_revision_id = revision.id
        policy.approved_at = now
        event_type = "policy.approved"
    else:
        policy.status = "changes_requested"
        policy.approved_revision_id = None
        policy.approved_at = None
        event_type = "policy.changes_requested"
    policy.updated_at = now

    correlation = _correlation_id()
    review_event = _governance_event(
        db, policy=policy, actor=ctx, actor_role="SECURITY_MANAGER",
        event_type=event_type, previous_state=previous, new_state=policy.status,
        revision=revision, content_hash_value=revision.content_hash,
        details={"reason": body.review_comment, "correlation_id": correlation},
    )

    try:
        db.commit()
    except Exception as exc:  # noqa: BLE001 - classified below
        raise _commit_conflict(
            db, exc, operation="policy review",
            message="This revision has already been reviewed",
            problem="another decision on this revision was committed first",
            expected_constraints=["uq_policy_reviews_revision"],
        ) from exc

    db.refresh(policy)
    db.refresh(review)
    _cross_context_audit(
        core_db, actor=ctx, action=f"policy.{event_type.split('.')[1]}", policy=policy,
        before_state={"status": previous},
        after_state={"status": policy.status, "revision_id": str(revision.id)},
        reason=body.review_comment, correlation_id=correlation,
        governance_event_ids=[str(review_event.id)],
    )
    return {
        "policy_id": str(policy.id),
        "status": policy.status,
        "approved_revision": _revision_summary(db, policy, revision, review),
        "approved_at": policy.approved_at,
        "review": {
            "id": str(review.id),
            "decision": review.decision,
            "review_comment": review.review_comment,
            "reviewed_by_user_id": str(review.reviewed_by_user_id),
            "reviewed_at": review.reviewed_at,
        },
    }


@policy_router.post("/{policy_id}/approve")
async def approve_policy(
    policy_id: UUID,
    body: PolicyReviewRequest,
    ctx: AuthContext = Depends(require_roles("SECURITY_MANAGER")),
    db=Depends(get_detection_db),
    core_db=Depends(get_core_db),
) -> dict:
    """Approve the exact current revision.  SECURITY_MANAGER only."""
    return _review_policy(
        policy_id=policy_id, body=body, ctx=ctx, db=db, core_db=core_db,
        decision="approved",
    )


@policy_router.post("/{policy_id}/request-changes")
async def request_policy_changes(
    policy_id: UUID,
    body: PolicyReviewRequest,
    ctx: AuthContext = Depends(require_roles("SECURITY_MANAGER")),
    db=Depends(get_detection_db),
    core_db=Depends(get_core_db),
) -> dict:
    """Request changes on the current revision.  SECURITY_MANAGER only.

    The comment is mandatory and must not be whitespace-only (the database
    enforces it too).
    """
    return _review_policy(
        policy_id=policy_id, body=body, ctx=ctx, db=db, core_db=core_db,
        decision="changes_requested",
    )


# =============================================================================
# Activate (replaces the legacy direct-activation path -- M14 F-09)
# =============================================================================

@policy_router.post("/{policy_id}/activate")
async def activate_policy(
    policy_id: UUID,
    body: PolicyActivateRequest,
    ctx: AuthContext = Depends(require_roles("SECURITY_ADMIN")),
    db=Depends(get_detection_db),
    core_db=Depends(get_core_db),
) -> dict:
    """Activate the EXACT approved revision.  SECURITY_ADMIN only.

    The whole sequence is one Detection transaction: supersede the previous
    active policy, activate the approved one, persist both governance events.
    On any failure the transaction rolls back and the previous active policy
    stays active.
    """
    from app.detection import _policy_validation_problems

    _reject_server_owned(_body_server_owned(body, (
        "status", "is_active", "activated_at", "approved_revision_id", "content_hash",
    )))

    # L0 FIRST, before any policy row lock.
    _acquire_activation_lock(db)

    # L1: the target policy, refreshed under the lock.
    policy = _lock_policy(db, policy_id)
    if policy is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="Policy not found")

    if policy.status != "approved":
        raise _invalid_transition(policy, "active")

    # L2: the revision.
    revision = _lock_revision(db, body.expected_revision_id)
    if revision is None:
        raise HTTPException(status_code=http_status.HTTP_404_NOT_FOUND, detail="Revision not found")
    if revision.policy_id != policy.id:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail={"message": "The revision is stale",
                    "problems": ["expected_revision_id belongs to another policy"]},
        )
    if policy.approved_revision_id != revision.id:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail={"message": "The revision is stale",
                    "problems": ["expected_revision_id is not the approved revision"]},
        )
    if policy.current_revision_id != revision.id:
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail={"message": "The revision is stale",
                    "problems": ["expected_revision_id is not the current revision"]},
        )

    review = db.query(PolicyReview).filter(PolicyReview.revision_id == revision.id).first()
    if review is None or review.decision != "approved":
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail={"message": "The revision is stale",
                    "problems": ["the revision has no approving review"]},
        )

    if revision.content_hash != policy_content_hash(policy):
        raise HTTPException(
            status_code=http_status.HTTP_409_CONFLICT,
            detail={"message": "The approved content no longer matches the policy",
                    "problems": ["the policy content changed after it was approved"]},
        )

    problems = _policy_validation_problems(policy.rules, policy.config)
    if problems:
        raise HTTPException(
            status_code=http_status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": "Policy is invalid", "problems": problems},
        )

    # L3: a FRESH active-policy query, taken AFTER L0, refreshed under lock.
    previous_active = (
        db.query(Policy)
        .populate_existing()
        .filter(Policy.is_active.is_(True))
        .with_for_update()
        .first()
    )
    comparison_baseline_changed = (
        (previous_active.id if previous_active else None)
        != revision.comparison_baseline_policy_id
    )

    now = _now()
    correlation = _correlation_id()
    superseded_payload = None
    related_event_ids: List[str] = []

    # Supersede BEFORE activate, then FLUSH: the partial unique index needs
    # the slot released before it is claimed.
    if previous_active is not None and previous_active.id != policy.id:
        old_state = previous_active.status
        previous_active.is_active = False
        previous_active.deactivated_at = now
        previous_active.status = "superseded"
        previous_active.superseded_at = now
        supersede_event = _governance_event(
            db, policy=previous_active, actor=ctx, actor_role="SECURITY_ADMIN",
            event_type="policy.superseded", previous_state=old_state, new_state="superseded",
            details={
                "correlation_id": correlation,
                "replaced_by_policy_id": str(policy.id),
                "replaced_by_version": policy.version,
            },
        )
        related_event_ids.append(str(supersede_event.id))
        superseded_payload = {
            "id": str(previous_active.id),
            "version": previous_active.version,
            "status": "superseded",
        }
        try:
            db.flush()
        except Exception as exc:  # noqa: BLE001 - classified below
            raise _commit_conflict(
                db, exc, operation=f"policy activation supersede (correlation_id={correlation})",
                message="Invalid lifecycle transition",
                problem="another activation won the active slot",
                expected_constraints=["idx_policies_single_active"],
            ) from exc

    previous = policy.status
    policy.is_active = True
    policy.activated_at = now
    policy.deactivated_at = None
    policy.status = "active"
    # chk_policies_approved_revision requires the approval pointer to be
    # empty outside the 'approved' state.  The decision itself is preserved
    # forever in policy_reviews; nothing is lost.
    policy.approved_revision_id = None
    policy.approved_at = None
    policy.updated_at = now

    activate_event = _governance_event(
        db, policy=policy, actor=ctx, actor_role="SECURITY_ADMIN",
        event_type="policy.activated", previous_state=previous, new_state="active",
        revision=revision, content_hash_value=revision.content_hash,
        details={
            "correlation_id": correlation,
            "superseded_policy_id": (
                str(previous_active.id) if superseded_payload else None
            ),
            "comparison_baseline_changed": comparison_baseline_changed,
        },
    )
    related_event_ids.append(str(activate_event.id))

    try:
        db.commit()
    except Exception as exc:  # noqa: BLE001 - classified below
        raise _commit_conflict(
            db, exc, operation=f"policy activation (correlation_id={correlation})",
            message="Invalid lifecycle transition",
            problem="another activation won the active slot",
            expected_constraints=["idx_policies_single_active"],
        ) from exc

    db.refresh(policy)
    _cross_context_audit(
        core_db, actor=ctx, action="policy.activate", policy=policy,
        before_state={"status": previous},
        after_state={"status": "active", "revision_id": str(revision.id)},
        reason=None, correlation_id=correlation,
        governance_event_ids=related_event_ids,
    )
    return {
        "status": "activated",
        "version": policy.version,
        "policy_id": str(policy.id),
        "activated_at": policy.activated_at,
        "activated_revision": {
            "id": str(revision.id),
            "revision_number": revision.revision_number,
            "content_hash": revision.content_hash,
        },
        "superseded_policy": superseded_payload,
        "comparison_baseline_changed": comparison_baseline_changed,
    }
