"""M16 - Alert investigation lifecycle and independent Manager review.

This module owns the GOVERNED part of the alert lifecycle:

    open -> acknowledged -> in_progress -> pending_review
         -> resolved | false_positive   (Manager approval)
         -> reopened                   (Manager requests reinvestigation)
    reopened -> in_progress            (assigned SOC resumes)

Design rules (docs/v3.4/M16/01-investigation-business-rules.md):

* **D04** - a NEW alert closure always requires a submitted investigation and
  an independent Manager approval.  There is no direct closure path.
* **D03** - separation of duties: the reviewer is a durable ACCOUNT id and
  must differ from both the submitting and the assigned SOC account, even if
  a role changed later.
* **D01** - the Manager reviews; it never acknowledges, assigns, edits an
  investigation or runs a protective action.
* **D05 / D11** - protective actions stay immediate and keep the Core Last
  Active Admin guard (see ``app.alerts``).

Concurrency: every lifecycle operation takes a row-level lock on the alert
(``SELECT ... FOR UPDATE``) FIRST, then reads the authoritative state and
writes the lifecycle change, the investigation/review row and the timeline
evidence in ONE Detection transaction.  The unique constraints
(``(alert_id, round_number)`` and ``investigation_id``) are the backstop.
"""
from __future__ import annotations

from datetime import datetime
import logging
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session as OrmSession

from app.authz import AuthContext, get_authenticated_user_id
from app.models import (
    Alert,
    AlertInvestigation,
    AlertReview,
    AlertTimeline,
    LoginAttempt,
    RiskAssessment,
    SocAnalyst,
)
from app.time_utils import utc_now

logger = logging.getLogger(__name__)

#: The seven M16 lifecycle states.
ALERT_STATUSES = (
    "open",
    "acknowledged",
    "in_progress",
    "pending_review",
    "reopened",
    "resolved",
    "false_positive",
)

#: States after which the alert is closed and no longer editable.
TERMINAL_STATUSES = frozenset({"resolved", "false_positive"})

#: The approved investigation conclusions.
CONCLUSIONS = frozenset({"confirmed_attack", "false_positive", "insufficient_evidence"})

#: conclusion -> terminal alert status on approval.  ``insufficient_evidence``
#: closes as ``resolved`` (the alert is closed) BUT the reviewed conclusion is
#: preserved as ``insufficient_evidence`` and is never counted as a confirmed
#: attack (see the analytics section of the M16 design).
CONCLUSION_TO_STATUS = {
    "confirmed_attack": "resolved",
    "false_positive": "false_positive",
    "insufficient_evidence": "resolved",
}

#: Timeline event types written by the M16 server-owned operations.
EV_INVESTIGATION_STARTED = "investigation_started"
EV_INVESTIGATION_SUBMITTED = "investigation_submitted"
EV_INVESTIGATION_APPROVED = "investigation_approved"
EV_REINVESTIGATION_REQUESTED = "reinvestigation_requested"
EV_ACTION_ATTEMPTED = "action_attempted"
EV_ACTION_APPLIED = "action_applied"
EV_ACTION_REFUSED = "action_refused"
EV_ACTION_FAILED = "action_failed"
EV_ACTION_UNKNOWN = "action_unknown"


# =============================================================================
# Helpers
# =============================================================================

def _as_str(value: Any) -> Optional[str]:
    return None if value is None else str(value)


def _num(value: Any) -> Optional[float]:
    """A Decimal / int / float as a plain JSON number (None stays None)."""
    return None if value is None else float(value)


def is_manager(ctx: AuthContext) -> bool:
    return "SECURITY_MANAGER" in ctx.roles


def is_soc(ctx: AuthContext) -> bool:
    return "SOC_ANALYST" in ctx.roles


def actor_account_id(ctx: AuthContext) -> str:
    """The authenticated CORE account id (``users.id``) - never client input."""
    return str(get_authenticated_user_id(ctx))


def soc_profile(db: OrmSession, ctx: AuthContext) -> Optional[SocAnalyst]:
    return (
        db.query(SocAnalyst)
        .filter(SocAnalyst.user_id == _uuid(actor_account_id(ctx)))
        .first()
    )


def require_active_soc_profile(db: OrmSession, ctx: AuthContext) -> SocAnalyst:
    """The authenticated SOC analyst's active profile, or 403.

    Eligibility comes from the Detection identity contract
    (``soc_analysts.is_active``); the actor id comes from the auth context.
    """
    profile = soc_profile(db, ctx)
    if profile is None or not profile.is_active:
        raise HTTPException(
            status_code=403,
            detail="An active SOC analyst profile is required for this operation",
        )
    return profile


def lock_alert(db: OrmSession, alert_id: UUID) -> Alert:
    """Load the alert FOR UPDATE (row-level lock, documented lock order: alert first)."""
    alert = (
        db.query(Alert)
        .filter(Alert.id == alert_id)
        .populate_existing()
        .with_for_update()
        .first()
    )
    if alert is None:
        raise HTTPException(status_code=404, detail="Alert not found")
    return alert


def _uuid(value: Any) -> Optional[UUID]:
    """Coerce to a UUID object for UUID(as_uuid=True) columns (SQLite units)."""
    if value is None or isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return value


def _timeline(
    db: OrmSession,
    alert: Alert,
    event_type: str,
    *,
    actor_id: Optional[str],
    old_value: Optional[str] = None,
    new_value: Optional[str] = None,
    comment: Optional[str] = None,
    investigation_id: Optional[str] = None,
    review_id: Optional[str] = None,
    operation_id: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> AlertTimeline:
    event = AlertTimeline(
        alert_id=alert.id,
        event_type=event_type,
        actor_id=_uuid(actor_id),
        actor_type="user" if actor_id else "system",
        old_value=old_value,
        new_value=new_value,
        comment=comment,
        ip_address=ip_address,
        investigation_id=_uuid(investigation_id),
        review_id=_uuid(review_id),
        operation_id=operation_id,
    )
    db.add(event)
    return event


def _transition_error(alert: Alert, target: str) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail=(
            f"Invalid lifecycle transition: alert is {alert.status!r}, "
            f"cannot move to {target!r}"
        ),
    )


def _clean(value: Optional[str]) -> str:
    return (value or "").strip()


# =============================================================================
# Transaction errors (M15 principles applied to the M16 governance writes)
# =============================================================================

#: serialization failure / deadlock: PostgreSQL aborted the transaction, a
#: retry is the controlled remedy.
_CONFLICT_SQLSTATES = frozenset({"40001", "40P01"})
#: unique / exclusion violation: a real conflict only for a constraint THIS
#: operation expects.
_CONSTRAINT_SQLSTATES = frozenset({"23505", "23P01"})


def _sqlstate(exc: BaseException) -> Optional[str]:
    orig = getattr(exc, "orig", None)
    for candidate in (orig, getattr(orig, "orig", None) if orig is not None else None):
        if candidate is None:
            continue
        state = getattr(candidate, "pgcode", None) or getattr(candidate, "sqlstate", None)
        if state:
            return str(state)
        args = getattr(candidate, "args", None)
        if args and isinstance(args[0], str) and len(args[0]) >= 5 and args[0][:5].isalnum():
            return args[0][:5]
    return None


def _violated_constraint(exc: BaseException) -> Optional[str]:
    orig = getattr(exc, "orig", None)
    for candidate in (orig, getattr(orig, "orig", None) if orig is not None else None):
        if candidate is None:
            continue
        diag = getattr(candidate, "diag", None)
        name = getattr(diag, "constraint_name", None) if diag is not None else None
        if name:
            return str(name)
    return None


def _is_expected_conflict(
    exc: BaseException, expected_constraints: Optional[Any] = None,
) -> bool:
    state = _sqlstate(exc)
    if state in _CONFLICT_SQLSTATES:
        return True
    if state in _CONSTRAINT_SQLSTATES:
        constraint = _violated_constraint(exc)
        return bool(constraint and constraint in set(expected_constraints or ()))
    return False


def _transaction_error(
    db: OrmSession,
    exc: BaseException,
    *,
    operation: str,
    message: str,
    problem: str,
    expected_constraints: Optional[Any] = None,
) -> HTTPException:
    """Classify a failed FLUSH/COMMIT and return the safe HTTP error.

    An expected conflict (serialization failure, deadlock, or a unique /
    exclusion violation of a constraint this operation expects) is a 409.
    Anything else is a 5xx whose message never claims the durable state is
    unchanged - after an uncertain COMMIT that cannot be known.
    """
    try:
        db.rollback()
    except Exception as rollback_exc:  # noqa: BLE001 - must not mask the cause
        logger.error("governance rollback failed: error=%s: %s",
                     type(rollback_exc).__name__, rollback_exc)
    if _is_expected_conflict(exc, expected_constraints):
        logger.warning("%s conflict: sqlstate=%s error=%s",
                       operation, _sqlstate(exc), type(exc).__name__)
        return HTTPException(
            status_code=409,
            detail={"message": message, "problems": [problem]},
        )
    logger.error("%s failed: sqlstate=%s error=%s: %s",
                 operation, _sqlstate(exc), type(exc).__name__, exc)
    return HTTPException(
        status_code=500,
        detail={
            "message": "The operation could not be completed",
            "problems": ["an unexpected error occurred; the operation did not succeed"],
        },
    )


def _flush(
    db: OrmSession,
    *,
    operation: str,
    message: str,
    problem: str,
    expected_constraints: Optional[Any] = None,
) -> None:
    try:
        db.flush()
    except Exception as exc:  # noqa: BLE001 - classified below
        raise _transaction_error(
            db, exc, operation=f"{operation} (flush)", message=message,
            problem=problem, expected_constraints=expected_constraints,
        ) from exc


def _commit(
    db: OrmSession,
    *,
    operation: str,
    message: str,
    problem: str,
    expected_constraints: Optional[Any] = None,
) -> None:
    try:
        db.commit()
    except Exception as exc:  # noqa: BLE001 - classified below
        raise _transaction_error(
            db, exc, operation=operation, message=message,
            problem=problem, expected_constraints=expected_constraints,
        ) from exc


# =============================================================================
# SOC operations
# =============================================================================

def acknowledge(db: OrmSession, ctx: AuthContext, alert_id: UUID, notes: Optional[str]) -> Alert:
    alert = lock_alert(db, alert_id)
    if alert.status != "open":
        raise _transition_error(alert, "acknowledged")
    alert.status = "acknowledged"
    if notes:
        alert.notes = f"{alert.notes}\n---\n{notes}" if alert.notes else notes
    _timeline(
        db, alert, "acknowledged",
        actor_id=actor_account_id(ctx),
        old_value="open", new_value="acknowledged", comment=notes,
    )
    _commit(
        db, operation="alert acknowledge",
        message="The alert could not be acknowledged",
        problem="a concurrent change to the alert won",
    )
    db.refresh(alert)
    return alert


#: Sentinel distinguishing "expected_assigned_to_id omitted" (legacy clients)
#: from an explicit ``null`` ("I expect the alert to be unassigned").
UNSET = object()


def assign(
    db: OrmSession,
    ctx: AuthContext,
    alert_id: UUID,
    assigned_to_id: str,
    notes: Optional[str],
    expected_assigned_to_id: Any = UNSET,
) -> Alert:
    """Assign / reassign an alert to an eligible active SOC analyst.

    Conservative reassignment rule (documented): reassignment is allowed while
    the investigation is NOT frozen - open, acknowledged, in_progress or
    reopened - and refused (409) once a submission is pending review or the
    alert is terminal.  A submitted investigation keeps its own authorship, so
    reassignment never rewrites it.

    M16-R3 (R3-02): ``expected_assigned_to_id`` distinguishes three cases via
    ``UNSET`` (mirroring Pydantic ``model_fields_set``):

    * ``UNSET`` (field omitted) -> legacy compatibility, no precondition check;
    * ``None`` (explicit JSON ``null``) -> succeeds only if currently unassigned;
    * UUID string -> succeeds only if currently assigned to that exact analyst.

    The check runs on the freshly re-read LOCKED row (``populate_existing`` +
    ``FOR UPDATE``), so two concurrent assignments with the same expectation
    cannot both succeed.
    """
    alert = lock_alert(db, alert_id)
    if expected_assigned_to_id is not UNSET:
        current = _as_str(alert.assigned_to_id)
        expected = None if expected_assigned_to_id is None else (str(expected_assigned_to_id) or None)
        if current != expected:
            raise HTTPException(
                status_code=409,
                detail=(
                    "The assignment changed since you read the alert "
                    f"(expected {expected!r}, now {current!r}). Re-read and retry."
                ),
            )
    if alert.status in TERMINAL_STATUSES:
        raise HTTPException(status_code=409, detail="A closed alert cannot be reassigned")
    if alert.status == "pending_review":
        raise HTTPException(
            status_code=409,
            detail="The investigation is pending review and frozen; reassignment is refused",
        )
    try:
        assigned_uuid = UUID(assigned_to_id)
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=422, detail="assigned_to_id must be a valid UUID")

    analyst = (
        db.query(SocAnalyst)
        .filter(SocAnalyst.id == assigned_uuid, SocAnalyst.is_active.is_(True))
        .first()
    )
    if analyst is None:
        raise HTTPException(
            status_code=422,
            detail="assigned_to_id must reference an existing active SOC analyst",
        )

    old_assignee = _as_str(alert.assigned_to_id)
    alert.assigned_to_id = assigned_uuid
    _timeline(
        db, alert,
        "assigned" if old_assignee is None else "status_changed",
        actor_id=actor_account_id(ctx),
        old_value=old_assignee,
        new_value=str(assigned_uuid),
        comment=notes,
    )
    _commit(
        db, operation="alert assignment",
        message="The assignment could not be saved",
        problem="a concurrent change to the alert won",
    )
    db.refresh(alert)
    return alert


def start_investigation(db: OrmSession, ctx: AuthContext, alert_id: UUID) -> Alert:
    """acknowledged|reopened -> in_progress, by the ASSIGNED SOC only."""
    alert = lock_alert(db, alert_id)
    profile = require_active_soc_profile(db, ctx)
    if alert.assigned_to_id is None:
        raise HTTPException(
            status_code=409, detail="The alert must be assigned before an investigation starts"
        )
    if str(alert.assigned_to_id) != str(profile.id):
        raise HTTPException(
            status_code=403, detail="Only the assigned SOC analyst may investigate this alert"
        )
    if alert.status not in ("acknowledged", "reopened"):
        raise _transition_error(alert, "in_progress")

    old = alert.status
    alert.status = "in_progress"
    _timeline(
        db, alert, EV_INVESTIGATION_STARTED,
        actor_id=actor_account_id(ctx),
        old_value=old, new_value="in_progress",
        investigation_id=_as_str(alert.current_investigation_id),
    )
    _commit(
        db, operation="investigation start",
        message="The investigation could not be started",
        problem="a concurrent change to the alert won",
    )
    db.refresh(alert)
    return alert


def _alert_evidence_snapshot(
    db: OrmSession, alert: Alert, *, investigation_round: Optional[int] = None
) -> Dict[str, Any]:
    """The Detection evidence available NOW, captured at submission time.

    It is a snapshot so later changes to the mutable risk assessment cannot
    rewrite what the analyst saw (M17 explainability is out of scope).  It
    pins the alert/subject identity, the login event, the risk-assessment
    values and the policy reference, so the Manager can compare this exact
    snapshot with the later live evidence.

    ``investigation_round`` is the round this snapshot belongs to, passed
    explicitly by the caller: at submission time the round row does not exist
    yet and ``alert.investigation_round`` still holds the PREVIOUS round, so
    reading it here would record round N-1 for the round-N submission.
    """
    attempt = (
        db.query(LoginAttempt).filter(LoginAttempt.id == alert.login_attempt_id).first()
    )
    assessment = (
        db.query(RiskAssessment)
        .filter(RiskAssessment.login_attempt_id == alert.login_attempt_id)
        .first()
        if attempt is not None
        else None
    )
    snapshot: Dict[str, Any] = {
        "alert_id": str(alert.id),
        "status_at_submission": alert.status,
        "risk_level": alert.risk_level,
        "detection_reason": alert.detection_reason,
        "detection_scores": alert.detection_scores,
        "login_attempt_id": str(alert.login_attempt_id),
        # The policy that scored the attempt, as recorded on the alert.
        "policy_id": _as_str(alert.policy_id),
        "subject_user_id": _as_str(attempt.user_id) if attempt is not None else None,
        "subject_username": attempt.username_attempted if attempt is not None else None,
        "investigation_round": int(
            investigation_round
            if investigation_round is not None
            else (alert.investigation_round or 0)
        ),
        # Always present so a reader has a stable shape; None when the attempt
        # has no risk assessment.
        "risk_assessment": None,
    }
    if attempt is not None:
        snapshot["login_attempt"] = {
            "event_id": str(attempt.event_id),
            "timestamp": attempt.timestamp.isoformat() if attempt.timestamp else None,
            "outcome": attempt.outcome,
            "username_attempted": attempt.username_attempted,
            "user_id": _as_str(attempt.user_id),
            "ip_address": _as_str(attempt.ip_address),
            "risk_level": attempt.risk_level,
            "detection_decision": attempt.detection_decision,
        }
    if assessment is not None:
        # The immutable values the decision was based on.  Numeric columns
        # are stored as Decimal, so they are serialised as plain numbers.
        snapshot["risk_assessment"] = {
            "assessment_id": str(assessment.id),
            "policy_id": _as_str(assessment.policy_id),
            "rule_score": _num(assessment.rule_score),
            "ml_score": _num(assessment.ml_score),
            "combined_score": _num(assessment.combined_score),
            "ml_status": assessment.ml_status,
            "ml_model_version": assessment.ml_model_version,
            "rule_hits": assessment.rule_hits,
            "ml_reason_codes": assessment.ml_reason_codes,
            "risk_level": assessment.risk_level,
            "decision": assessment.decision,
            "assessed_at": (
                assessment.created_at.isoformat() if assessment.created_at else None
            ),
        }
    return snapshot


def _enforcement_events(db: OrmSession, alert: Alert) -> List[Dict[str, Any]]:
    """The protective-action evidence recorded on the alert so far."""
    events = (
        db.query(AlertTimeline)
        .filter(
            AlertTimeline.alert_id == alert.id,
            AlertTimeline.event_type.in_((
                EV_ACTION_ATTEMPTED, EV_ACTION_APPLIED, EV_ACTION_REFUSED,
                EV_ACTION_FAILED, EV_ACTION_UNKNOWN,
            )),
        )
        .order_by(AlertTimeline.created_at)
        .all()
    )
    return [
        {
            "event_type": e.event_type,
            "action": e.new_value,
            "operation_id": e.operation_id,
            "outcome": {
                EV_ACTION_APPLIED: "applied",
                EV_ACTION_REFUSED: "refused",
                EV_ACTION_FAILED: "failed",
                EV_ACTION_UNKNOWN: "unknown",
                EV_ACTION_ATTEMPTED: "attempted",
            }[e.event_type],
            "comment": e.comment,
            "actor_id": _as_str(e.actor_id),
            "at": e.created_at.isoformat() if e.created_at else None,
        }
        for e in events
    ]


def submit_investigation(
    db: OrmSession,
    ctx: AuthContext,
    alert_id: UUID,
    *,
    summary: str,
    reasoning: str,
    proposed_conclusion: str,
    no_action_rationale: Optional[str] = None,
) -> AlertInvestigation:
    """in_progress -> pending_review.  Creates ONE immutable investigation row.

    The submitted snapshot is frozen: later enforcement events stay visible on
    the timeline but never rewrite this row.
    """
    alert = lock_alert(db, alert_id)
    profile = require_active_soc_profile(db, ctx)
    if alert.assigned_to_id is None or str(alert.assigned_to_id) != str(profile.id):
        raise HTTPException(
            status_code=403, detail="Only the assigned SOC analyst may submit this investigation"
        )
    if alert.status != "in_progress":
        raise _transition_error(alert, "pending_review")

    summary = _clean(summary)
    reasoning = _clean(reasoning)
    if not summary:
        raise HTTPException(status_code=422, detail="summary must not be empty")
    if not reasoning:
        raise HTTPException(status_code=422, detail="reasoning must not be empty")
    if proposed_conclusion not in CONCLUSIONS:
        raise HTTPException(
            status_code=422,
            detail=f"proposed_conclusion must be one of {sorted(CONCLUSIONS)}",
        )

    enforcement = _enforcement_events(db, alert)
    if not enforcement and not _clean(no_action_rationale):
        raise HTTPException(
            status_code=422,
            detail=(
                "no_action_rationale is required when no protective action was performed"
            ),
        )

    attempt = (
        db.query(LoginAttempt).filter(LoginAttempt.id == alert.login_attempt_id).first()
    )
    round_number = int(alert.investigation_round or 0) + 1
    investigation = AlertInvestigation(
        alert_id=alert.id,
        round_number=round_number,
        soc_analyst_id=_uuid(profile.id),
        assigned_soc_id=_uuid(profile.user_id),
        submitted_by_user_id=_uuid(actor_account_id(ctx)),
        subject_user_id=_uuid(attempt.user_id) if attempt is not None else None,
        subject_username=attempt.username_attempted if attempt is not None else None,
        summary=summary,
        reasoning=reasoning,
        evidence_snapshot=_alert_evidence_snapshot(
            db, alert, investigation_round=round_number
        ),
        actions_taken=enforcement,
        no_action_rationale=_clean(no_action_rationale) or None,
        proposed_conclusion=proposed_conclusion,
        submitted_at=utc_now(),
    )
    db.add(investigation)
    _flush(
        db, operation="investigation submission",
        message="This investigation round has already been submitted",
        problem="a concurrent submission won",
        expected_constraints=["uq_alert_investigations_round"],
    )

    alert.investigation_round = round_number
    alert.current_investigation_id = investigation.id
    alert.status = "pending_review"

    _timeline(
        db, alert, EV_INVESTIGATION_SUBMITTED,
        actor_id=actor_account_id(ctx),
        old_value="in_progress", new_value="pending_review",
        comment=summary,
        investigation_id=str(investigation.id),
    )
    _commit(
        db, operation="investigation submission",
        message="This investigation round has already been submitted",
        problem="a concurrent submission won",
        expected_constraints=["uq_alert_investigations_round"],
    )
    db.refresh(investigation)
    return investigation


# =============================================================================
# Manager review
# =============================================================================

def _review_guard(
    db: OrmSession,
    ctx: AuthContext,
    alert: Alert,
    investigation_id: UUID,
) -> AlertInvestigation:
    """Shared preconditions of approve / request-reinvestigation."""
    if alert.status != "pending_review":
        raise _transition_error(alert, "a Manager review")
    investigation = (
        db.query(AlertInvestigation)
        .filter(AlertInvestigation.id == investigation_id)
        .first()
    )
    if investigation is None:
        raise HTTPException(status_code=404, detail="Investigation not found")
    if str(investigation.alert_id) != str(alert.id):
        raise HTTPException(
            status_code=409, detail="Investigation does not belong to this alert"
        )
    if str(alert.current_investigation_id) != str(investigation.id):
        raise HTTPException(
            status_code=409,
            detail="Stale investigation: it is not the current investigation of this alert",
        )
    reviewer = actor_account_id(ctx)
    if reviewer in (
        str(investigation.submitted_by_user_id),
        str(investigation.assigned_soc_id),
    ):
        raise HTTPException(
            status_code=403,
            detail="Independent review required: a Manager may not review their own investigation",
        )
    return investigation


def approve(
    db: OrmSession,
    ctx: AuthContext,
    alert_id: UUID,
    investigation_id: UUID,
    *,
    comment: Optional[str] = None,
    residual_risk_accepted: bool = False,
) -> AlertReview:
    """pending_review -> resolved | false_positive, with an immutable review."""
    alert = lock_alert(db, alert_id)
    investigation = _review_guard(db, ctx, alert, investigation_id)
    conclusion = investigation.proposed_conclusion

    if conclusion == "insufficient_evidence" and not residual_risk_accepted:
        raise HTTPException(
            status_code=422,
            detail=(
                "Closing with insufficient evidence requires the Manager to accept the "
                "rationale and the residual risk explicitly"
            ),
        )

    target_status = CONCLUSION_TO_STATUS[conclusion]
    reviewer = actor_account_id(ctx)
    now = utc_now()

    review = AlertReview(
        investigation_id=investigation.id,
        alert_id=alert.id,
        reviewed_by_user_id=_uuid(reviewer),
        decision="approved",
        approved_conclusion=conclusion,
        review_comment=_clean(comment) or None,
        residual_risk_accepted=bool(residual_risk_accepted),
        reviewed_at=now,
    )
    db.add(review)
    _flush(
        db, operation="investigation approval",
        message="This investigation has already been reviewed",
        problem="a concurrent review won",
        expected_constraints=["uq_alert_reviews_investigation"],
    )

    old_status = alert.status
    alert.status = target_status
    alert.resolution = conclusion
    alert.resolved_by_id = _uuid(investigation.soc_analyst_id)
    alert.resolved_at = now
    alert.closed_by_manager_id = _uuid(reviewer)
    alert.closed_at = now

    _timeline(
        db, alert, EV_INVESTIGATION_APPROVED,
        actor_id=reviewer,
        old_value=old_status, new_value=target_status,
        comment=_clean(comment) or None,
        investigation_id=str(investigation.id),
        review_id=str(review.id),
    )
    _timeline(
        db, alert, "false_positive" if target_status == "false_positive" else "resolved",
        actor_id=reviewer,
        new_value=conclusion,
        comment=(
            "Approved conclusion: insufficient_evidence (residual risk accepted)"
            if conclusion == "insufficient_evidence"
            else f"Approved conclusion: {conclusion}"
        ),
        investigation_id=str(investigation.id),
        review_id=str(review.id),
    )
    _commit(
        db, operation="investigation approval",
        message="This investigation has already been reviewed",
        problem="a concurrent review won",
        expected_constraints=["uq_alert_reviews_investigation"],
    )
    db.refresh(review)
    return review


def request_reinvestigation(
    db: OrmSession,
    ctx: AuthContext,
    alert_id: UUID,
    investigation_id: UUID,
    *,
    reason: str,
) -> AlertReview:
    """pending_review -> reopened.  The previous evidence is preserved."""
    alert = lock_alert(db, alert_id)
    investigation = _review_guard(db, ctx, alert, investigation_id)
    reason = _clean(reason)
    if not reason:
        raise HTTPException(
            status_code=422, detail="A meaningful reason is required to request reinvestigation"
        )

    reviewer = actor_account_id(ctx)
    review = AlertReview(
        investigation_id=investigation.id,
        alert_id=alert.id,
        reviewed_by_user_id=_uuid(reviewer),
        decision="request_reinvestigation",
        approved_conclusion=None,
        review_comment=reason,
        residual_risk_accepted=False,
        reviewed_at=utc_now(),
    )
    db.add(review)
    _flush(
        db, operation="reinvestigation request",
        message="This investigation has already been reviewed",
        problem="a concurrent review won",
        expected_constraints=["uq_alert_reviews_investigation"],
    )

    old_status = alert.status
    alert.status = "reopened"
    # The current investigation stays referenced for history, but the alert is
    # no longer governed by it: a NEW round is required before approval.
    alert.current_investigation_id = None

    _timeline(
        db, alert, EV_REINVESTIGATION_REQUESTED,
        actor_id=reviewer,
        old_value=old_status, new_value="reopened",
        comment=reason,
        investigation_id=str(investigation.id),
        review_id=str(review.id),
    )
    _commit(
        db, operation="reinvestigation request",
        message="This investigation has already been reviewed",
        problem="a concurrent review won",
        expected_constraints=["uq_alert_reviews_investigation"],
    )
    db.refresh(review)
    return review


# =============================================================================
# Read operations
# =============================================================================

def list_investigations(db: OrmSession, alert_id: UUID) -> List[AlertInvestigation]:
    if db.query(Alert).filter(Alert.id == alert_id).first() is None:
        raise HTTPException(status_code=404, detail="Alert not found")
    return (
        db.query(AlertInvestigation)
        .filter(AlertInvestigation.alert_id == alert_id)
        .order_by(AlertInvestigation.round_number)
        .all()
    )


def list_reviews(db: OrmSession, alert_id: UUID) -> List[AlertReview]:
    if db.query(Alert).filter(Alert.id == alert_id).first() is None:
        raise HTTPException(status_code=404, detail="Alert not found")
    return (
        db.query(AlertReview)
        .filter(AlertReview.alert_id == alert_id)
        .order_by(AlertReview.reviewed_at)
        .all()
    )
