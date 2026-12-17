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
    SocAnalyst,
)
from app.time_utils import utc_now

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
EV_ACTION_UNKNOWN = "action_unknown"


# =============================================================================
# Helpers
# =============================================================================

def _as_str(value: Any) -> Optional[str]:
    return None if value is None else str(value)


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
    db.commit()
    db.refresh(alert)
    return alert


def assign(
    db: OrmSession,
    ctx: AuthContext,
    alert_id: UUID,
    assigned_to_id: str,
    notes: Optional[str],
) -> Alert:
    """Assign / reassign an alert to an eligible active SOC analyst.

    Conservative reassignment rule (documented): reassignment is allowed while
    the investigation is NOT frozen - open, acknowledged, in_progress or
    reopened - and refused (409) once a submission is pending review or the
    alert is terminal.  A submitted investigation keeps its own authorship, so
    reassignment never rewrites it.
    """
    alert = lock_alert(db, alert_id)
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
    db.commit()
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
    db.commit()
    db.refresh(alert)
    return alert


def _alert_evidence_snapshot(db: OrmSession, alert: Alert) -> Dict[str, Any]:
    """The Detection evidence available NOW, captured at submission time.

    It is a snapshot so later changes to the mutable risk assessment cannot
    rewrite what the analyst saw (M17 explainability is out of scope).
    """
    attempt = (
        db.query(LoginAttempt).filter(LoginAttempt.id == alert.login_attempt_id).first()
    )
    snapshot: Dict[str, Any] = {
        "alert_id": str(alert.id),
        "status_at_submission": alert.status,
        "risk_level": alert.risk_level,
        "detection_reason": alert.detection_reason,
        "detection_scores": alert.detection_scores,
        "login_attempt_id": str(alert.login_attempt_id),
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
    return snapshot


def _enforcement_events(db: OrmSession, alert: Alert) -> List[Dict[str, Any]]:
    """The protective-action evidence recorded on the alert so far."""
    events = (
        db.query(AlertTimeline)
        .filter(
            AlertTimeline.alert_id == alert.id,
            AlertTimeline.event_type.in_(
                (EV_ACTION_ATTEMPTED, EV_ACTION_APPLIED, EV_ACTION_REFUSED, EV_ACTION_UNKNOWN)
            ),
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
        evidence_snapshot=_alert_evidence_snapshot(db, alert),
        actions_taken=enforcement,
        no_action_rationale=_clean(no_action_rationale) or None,
        proposed_conclusion=proposed_conclusion,
        submitted_at=utc_now(),
    )
    db.add(investigation)
    db.flush()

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
    db.commit()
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
    db.flush()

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
    db.commit()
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
    db.flush()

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
    db.commit()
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
