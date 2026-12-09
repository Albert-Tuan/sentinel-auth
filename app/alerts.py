"""
SOC Alert Management - Alert CRUD, evidence and timeline.

Schema v3.3. Canonical decisions: docs/DECISIONS-DETECTION-v3.3.md

All endpoints are protected by bearer-token authentication + RBAC.

Authorization matrix (M14 — baseline audit, RBAC hardening & Separation of
Duties; decisions D01, D04, D05):

  - READ  (list, get, evidence, timeline): SOC_ANALYST or SECURITY_MANAGER
  - WRITE (acknowledge, resolve, assign, actions): SOC_ANALYST only
  - NOTE  (POST /alerts/{id}/timeline): SOC_ANALYST only

The ``SECURITY_MANAGER`` is a READ-ONLY governance role (D01).  It may
look at the alerts, the evidence, the timeline, the login history and the
policy information, and it may read the administrative audit logs (D09),
but it may NOT acknowledge, assign, resolve, note or request a protective
action.  The final closure confirmation of D04 belongs to M16 and is NOT
implemented here: this module keeps the legacy operational endpoints and
restricts them to the SOC.

The ``SECURITY_ADMIN`` is NOT a SOC role and the ``USER`` role gets 403 on
every alert endpoint.
"""
from datetime import datetime

from app.client_ip import get_client_ip
from app.time_utils import utc_now
from typing import List, Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session as OrmSession

from app.db import get_detection_db
from app import internal_client
from app.internal_client import REFUSAL_REASON_HEADER
from app.models import (
    Alert, AlertTimeline, LoginAttempt, RiskAssessment,
    DetectionLog, SocAnalyst,
)
from app.schemas import SecurityAction
from app.authz import (
    AuthContext,
    get_current_auth_context,
    require_roles,
    get_authenticated_user_id,
)

router = APIRouter(prefix="/api/v1", tags=["soc"])


# =============================================================================
# Enums
# =============================================================================

class AlertStatusEnum(str):
    OPEN = "open"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"
    FALSE_POSITIVE = "false_positive"


#: The four canonical alert statuses.  ``ESCALATED`` is deliberately NOT a
#: status - escalation is recorded as an ``alert_timeline`` event.
ALERT_STATUSES = frozenset({
    AlertStatusEnum.OPEN,
    AlertStatusEnum.ACKNOWLEDGED,
    AlertStatusEnum.RESOLVED,
    AlertStatusEnum.FALSE_POSITIVE,
})

#: Risk levels an alert can carry.  Kept in sync with the CHECK constraint
#: on ``alerts.risk_level``.
RISK_LEVELS = frozenset({"low", "medium", "high", "critical"})


class TimelineEventType(str):
    CREATED = "created"
    ASSIGNED = "assigned"
    UNASSIGNED = "unassigned"
    ACKNOWLEDGED = "acknowledged"
    ESCALATED = "escalated"
    NOTE_ADDED = "note_added"
    STATUS_CHANGED = "status_changed"
    RESOLVED = "resolved"
    FALSE_POSITIVE = "false_positive"


#: The canonical timeline event types.  Kept in sync with the CHECK
#: constraint on ``alert_timeline.event_type`` in the canonical schema.
TIMELINE_EVENT_TYPES = frozenset({
    TimelineEventType.CREATED,
    TimelineEventType.ASSIGNED,
    TimelineEventType.UNASSIGNED,
    TimelineEventType.ACKNOWLEDGED,
    TimelineEventType.ESCALATED,
    TimelineEventType.NOTE_ADDED,
    TimelineEventType.STATUS_CHANGED,
    TimelineEventType.RESOLVED,
    TimelineEventType.FALSE_POSITIVE,
})

#: The timeline event types that a CLIENT may create.
#:
#: Only the ordinary investigation notes belong here.  Every other event
#: type describes a LIFECYCLE transition of the alert, and those are
#: SERVER-OWNED: they are written by the business operation that caused
#: them (acknowledging, assigning, resolving, changing the status), with
#: the actor derived from the authenticated context.  A client that could
#: forge one of them could make the timeline claim that an alert was
#: acknowledged or resolved when it was not.
CLIENT_TIMELINE_EVENT_TYPES = frozenset({
    TimelineEventType.NOTE_ADDED,
})

#: The timeline event types that only the SERVER may create.
#:
#: This is the explicit complement of :data:`CLIENT_TIMELINE_EVENT_TYPES`
#: within :data:`TIMELINE_EVENT_TYPES`, so the two sets can never drift.
SERVER_OWNED_TIMELINE_EVENT_TYPES = (
    TIMELINE_EVENT_TYPES - CLIENT_TIMELINE_EVENT_TYPES
)


# =============================================================================
# Request/Response Schemas
# =============================================================================

class LoginAttemptSummary(BaseModel):
    id: str
    event_id: str
    timestamp: datetime
    outcome: str
    username_attempted: Optional[str] = None
    ip_address: Optional[str] = None
    user_agent: Optional[str] = None
    user_id: Optional[str] = None
    mfa_used: bool = False
    risk_level: Optional[str] = None
    detection_decision: Optional[str] = None

    class Config:
        from_attributes = True


class RiskAssessmentSummary(BaseModel):
    rule_score: Optional[float] = None
    ml_score: Optional[float] = None
    combined_score: Optional[float] = None
    ml_status: Optional[str] = None
    ml_model_version: Optional[str] = None
    ml_reason_codes: Optional[list] = None
    ml_features_used: Optional[dict] = None
    rule_hits: Optional[list] = None
    risk_level: Optional[str] = None
    decision: Optional[str] = None

    class Config:
        from_attributes = True


class DetectionLogSummary(BaseModel):
    id: str
    stage: str
    stage_detail: Optional[str] = None
    rule_name: Optional[str] = None
    triggered: Optional[bool] = None
    score_contribution: Optional[float] = None
    decision: Optional[str] = None
    reason: Optional[str] = None
    details: Optional[dict] = None
    created_at: datetime

    class Config:
        from_attributes = True


class AlertEvidence(BaseModel):
    alert: "AlertItem"
    login_attempt: Optional[LoginAttemptSummary] = None
    risk_assessment: Optional[RiskAssessmentSummary] = None
    detection_logs: List[DetectionLogSummary] = []
    timeline: List["TimelineEvent"] = []


class AlertItem(BaseModel):
    id: str
    login_attempt_id: str
    policy_id: Optional[str] = None
    status: str
    risk_level: Optional[str] = None
    detection_reason: Optional[str] = None
    detection_scores: Optional[dict] = None
    assigned_to_id: Optional[str] = None
    resolved_by_id: Optional[str] = None
    resolved_at: Optional[datetime] = None
    resolution: Optional[str] = None
    notes: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class AlertListResponse(BaseModel):
    alerts: List[AlertItem]
    total: int
    page: int
    limit: int


class TimelineEvent(BaseModel):
    id: str
    alert_id: str
    event_type: str
    actor_id: Optional[str] = None
    actor_type: str = "user"
    old_value: Optional[str] = None
    new_value: Optional[str] = None
    comment: Optional[str] = None
    ip_address: Optional[str] = None
    created_at: datetime

    class Config:
        from_attributes = True


class TimelineEventCreate(BaseModel):
    event_type: str
    comment: Optional[str] = None


class AlertAcknowledgeRequest(BaseModel):
    notes: Optional[str] = None


class AlertResolveRequest(BaseModel):
    resolution: str = Field(
        ...,
        description=(
            "Investigation outcome: true_attack | false_positive | "
            "benign_true_positive | insufficient_evidence"
        ),
    )
    notes: Optional[str] = None


class AlertAssignRequest(BaseModel):
    assigned_to_id: str
    notes: Optional[str] = None


class AlertActionRequest(BaseModel):
    """Request a protective action from SOC (UC-DE-12)."""
    action: SecurityAction
    reason: str = Field(..., min_length=1)


class AlertActionResponse(BaseModel):
    status: str
    action: str
    details: dict


# =============================================================================
# Helpers
# =============================================================================

def _uuid_to_str(value) -> Optional[str]:
    """Normalise a UUID to a string for SQLite/PostgreSQL compatibility."""
    if value is None:
        return None
    if hasattr(value, "hex"):
        return str(value)


def _alert_to_dict(alert) -> dict:
    """Convert an Alert ORM object to a dict with string UUIDs.

    Needed because SQLite UUID columns return Python UUID objects while PostgreSQL
    UUID columns return UUID objects too. The Pydantic schema expects str fields.
    Using model_validate() is cleaner but validator inheritance makes it complex;
    this approach is explicit and works across both DB backends.
    """
    return {
        "id": str(alert.id),
        "login_attempt_id": str(alert.login_attempt_id),
        "policy_id": str(alert.policy_id) if alert.policy_id else None,
        "status": alert.status,
        "risk_level": alert.risk_level,
        "detection_reason": alert.detection_reason,
        "detection_scores": alert.detection_scores,
        "assigned_to_id": str(alert.assigned_to_id) if alert.assigned_to_id else None,
        "resolved_by_id": str(alert.resolved_by_id) if alert.resolved_by_id else None,
        "resolved_at": alert.resolved_at,
        "resolution": alert.resolution,
        "notes": alert.notes,
        "created_at": alert.created_at,
        "updated_at": alert.updated_at,
    }


def _timeline_to_dict(event) -> dict:
    """Convert an AlertTimeline ORM object to a dict with string UUIDs."""
    return {
        "id": str(event.id),
        "alert_id": str(event.alert_id),
        "event_type": event.event_type,
        "actor_id": str(event.actor_id) if event.actor_id else None,
        "actor_type": event.actor_type,
        "old_value": event.old_value,
        "new_value": event.new_value,
        "comment": event.comment,
        "ip_address": str(event.ip_address) if event.ip_address else None,
        "created_at": event.created_at,
    }


def _detection_log_to_dict(log) -> dict:
    """Convert a DetectionLog ORM object to a dict with string UUIDs."""
    return {
        "id": str(log.id),
        "stage": log.stage,
        "stage_detail": log.stage_detail,
        "rule_name": log.rule_name,
        "triggered": log.triggered,
        "score_contribution": log.score_contribution,
        "decision": log.decision,
        "reason": log.reason,
        "details": log.details,
        "created_at": log.created_at,
    }


def _create_timeline_event(
    db: OrmSession,
    alert_id: UUID,
    event_type: str,
    actor_id: Optional[str] = None,
    actor_type: str = "user",
    old_value: Optional[str] = None,
    new_value: Optional[str] = None,
    comment: Optional[str] = None,
    ip_address: Optional[str] = None,
) -> AlertTimeline:
    """Append an immutable entry to the alert timeline."""
    event = AlertTimeline(
        alert_id=alert_id,
        event_type=event_type,
        actor_id=actor_id,
        actor_type=actor_type,
        old_value=old_value,
        new_value=new_value,
        comment=comment,
        ip_address=ip_address,
    )
    db.add(event)
    return event


# =============================================================================
# Alert READ endpoints — SOC_ANALYST or SECURITY_MANAGER
# =============================================================================

@router.get("/alerts", response_model=AlertListResponse)
async def list_alerts(
    ctx: AuthContext = Depends(require_roles("SOC_ANALYST", "SECURITY_MANAGER")),
    status: Optional[str] = Query(None),
    risk_level: Optional[str] = Query(None),
    assigned_to_id: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    db: OrmSession = Depends(get_detection_db),
) -> AlertListResponse:
    """List alerts with filtering.

    Allowed roles: SOC_ANALYST or SECURITY_MANAGER only.
    SECURITY_ADMIN is NOT a SOC role and gets 403.

    The filters are validated against the canonical vocabularies so an
    unknown status or risk level returns a clear 400 instead of an
    empty list that looks like "no alerts matched".
    """
    if status is not None and status not in ALERT_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=f"status must be one of {sorted(ALERT_STATUSES)}",
        )
    if risk_level is not None and risk_level not in RISK_LEVELS:
        raise HTTPException(
            status_code=400,
            detail=f"risk_level must be one of {sorted(RISK_LEVELS)}",
        )

    query = db.query(Alert)

    if status:
        query = query.filter(Alert.status == status)
    if risk_level:
        query = query.filter(Alert.risk_level == risk_level)
    if assigned_to_id:
        query = query.filter(Alert.assigned_to_id == assigned_to_id)

    query = query.order_by(Alert.created_at.desc())
    total = query.count()
    offset = (page - 1) * limit
    alerts = query.offset(offset).limit(limit).all()

    return AlertListResponse(
        alerts=[AlertItem.model_validate(_alert_to_dict(a)) for a in alerts],
        total=total,
        page=page,
        limit=limit,
    )


@router.get("/alerts/{alert_id}", response_model=AlertItem)
async def get_alert(
    alert_id: UUID,
    ctx: AuthContext = Depends(require_roles("SOC_ANALYST", "SECURITY_MANAGER")),
    db: OrmSession = Depends(get_detection_db),
) -> AlertItem:
    """Get single alert by ID."""
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")
    return AlertItem.model_validate(_alert_to_dict(alert))


@router.get("/alerts/{alert_id}/evidence", response_model=AlertEvidence)
async def get_alert_evidence(
    alert_id: UUID,
    ctx: AuthContext = Depends(require_roles("SOC_ANALYST", "SECURITY_MANAGER")),
    db: OrmSession = Depends(get_detection_db),
) -> AlertEvidence:
    """Get full evidence for alert investigation.

    ``alerts``/``login_attempts``/``risk_assessments``/``detection_logs``/
    ``alert_timeline`` all live in ``sentinel_detection``, so the whole
    evidence bundle is read through ONE Detection session.

    The alert subject is described by the Detection-owned
    ``login_attempts.username_attempted`` / ``login_attempts.user_id``.
    Detection does NOT query the Core ``users`` table: the Core database is
    a different bounded context, and reaching into it here would couple
    Detection's read path to Core's schema.  The username that Detection
    already captured at login time is the authoritative display name for
    the attempt, and ``user_id`` identifies the subject for actions.
    """
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")

    login_attempt = (
        db.query(LoginAttempt)
        .filter(LoginAttempt.id == alert.login_attempt_id)
        .first()
    )

    risk_assessment = None
    if login_attempt:
        risk_assessment = (
            db.query(RiskAssessment)
            .filter(RiskAssessment.login_attempt_id == login_attempt.id)
            .first()
        )

    detection_logs = []
    if login_attempt:
        logs = (
            db.query(DetectionLog)
            .filter(DetectionLog.login_attempt_id == login_attempt.id)
            .order_by(DetectionLog.created_at)
            .all()
        )
        detection_logs = [DetectionLogSummary.model_validate(_detection_log_to_dict(l)) for l in logs]

    timeline_events = (
        db.query(AlertTimeline)
        .filter(AlertTimeline.alert_id == alert_id)
        .order_by(AlertTimeline.created_at)
        .all()
    )

    login_summary = None
    if login_attempt:
        login_summary = LoginAttemptSummary(
            id=str(login_attempt.id),
            event_id=str(login_attempt.event_id),
            timestamp=login_attempt.timestamp,
            outcome=login_attempt.outcome,
            username_attempted=login_attempt.username_attempted,
            ip_address=str(login_attempt.ip_address) if login_attempt.ip_address else None,
            user_agent=login_attempt.user_agent,
            user_id=str(login_attempt.user_id) if login_attempt.user_id else None,
            mfa_used=login_attempt.mfa_used,
            risk_level=login_attempt.risk_level,
            detection_decision=login_attempt.detection_decision,
        )

    risk_summary = None
    if risk_assessment:
        risk_summary = RiskAssessmentSummary(
            rule_score=float(risk_assessment.rule_score) if risk_assessment.rule_score is not None else None,
            ml_score=float(risk_assessment.ml_score) if risk_assessment.ml_score is not None else None,
            combined_score=float(risk_assessment.combined_score) if risk_assessment.combined_score is not None else None,
            ml_status=risk_assessment.ml_status,
            ml_model_version=risk_assessment.ml_model_version,
            ml_reason_codes=risk_assessment.ml_reason_codes,
            ml_features_used=risk_assessment.ml_features_used,
            rule_hits=risk_assessment.rule_hits,
            risk_level=risk_assessment.risk_level,
            decision=risk_assessment.decision,
        )

    return AlertEvidence(
        alert=AlertItem.model_validate(_alert_to_dict(alert)),
        login_attempt=login_summary,
        risk_assessment=risk_summary,
        detection_logs=detection_logs,
        timeline=[TimelineEvent.model_validate(_timeline_to_dict(e)) for e in timeline_events],
    )


# =============================================================================
# Alert WRITE endpoints — SOC_ANALYST only
#
# The SECURITY_MANAGER is a read-only governance role (D01), so every
# operational mutation below is restricted to the SOC.
# =============================================================================

@router.post("/alerts/{alert_id}/acknowledge")
async def acknowledge_alert(
    alert_id: UUID,
    request: AlertAcknowledgeRequest,
    ctx: AuthContext = Depends(require_roles("SOC_ANALYST")),
    db: OrmSession = Depends(get_detection_db),
) -> AlertItem:
    """Acknowledge an open alert."""
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")

    if alert.status != AlertStatusEnum.OPEN:
        raise HTTPException(
            status_code=400,
            detail=f"Alert is {alert.status}, only open alerts can be acknowledged",
        )

    old_status = alert.status
    alert.status = AlertStatusEnum.ACKNOWLEDGED

    if request.notes:
        if alert.notes:
            alert.notes += f"\n---\n{request.notes}"
        else:
            alert.notes = request.notes

    actor_id = get_authenticated_user_id(ctx)
    client_ip = get_client_ip(ctx.request) if ctx.request else None

    _create_timeline_event(
        db=db,
        alert_id=alert_id,
        event_type=TimelineEventType.ACKNOWLEDGED,
        actor_id=actor_id,
        actor_type="user",
        old_value=old_status,
        new_value=AlertStatusEnum.ACKNOWLEDGED,
        comment=request.notes,
        ip_address=client_ip,
    )

    db.commit()
    db.refresh(alert)
    return AlertItem.model_validate(_alert_to_dict(alert))


@router.post("/alerts/{alert_id}/resolve")
async def resolve_alert(
    alert_id: UUID,
    request: AlertResolveRequest,
    ctx: AuthContext = Depends(require_roles("SOC_ANALYST")),
    db: OrmSession = Depends(get_detection_db),
) -> AlertItem:
    """Resolve or mark an alert as false positive."""
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")

    if request.resolution == "false_positive":
        new_status = AlertStatusEnum.FALSE_POSITIVE
    else:
        new_status = AlertStatusEnum.RESOLVED

    valid_from = [AlertStatusEnum.OPEN, AlertStatusEnum.ACKNOWLEDGED]
    if alert.status not in valid_from:
        raise HTTPException(
            status_code=400,
            detail=f"Cannot resolve alert from status: {alert.status}",
        )

    old_status = alert.status
    alert.status = new_status
    alert.resolution = request.resolution

    # resolved_by_id references soc_analysts.id — only fill if the user is a SocAnalyst
    analyst = db.query(SocAnalyst).filter(
        SocAnalyst.user_id == get_authenticated_user_id(ctx)
    ).first()
    if analyst:
        alert.resolved_by_id = analyst.id

    alert.resolved_at = utc_now()

    if request.notes:
        if alert.notes:
            alert.notes += f"\n---\nResolution: {request.notes}"
        else:
            alert.notes = f"Resolution: {request.notes}"

    actor_id = get_authenticated_user_id(ctx)
    client_ip = get_client_ip(ctx.request) if ctx.request else None

    _create_timeline_event(
        db=db,
        alert_id=alert_id,
        event_type=TimelineEventType.STATUS_CHANGED,
        actor_id=actor_id,
        actor_type="user",
        old_value=old_status,
        new_value=new_status,
        comment=request.notes,
        ip_address=client_ip,
    )

    _create_timeline_event(
        db=db,
        alert_id=alert_id,
        event_type=(
            TimelineEventType.FALSE_POSITIVE
            if new_status == AlertStatusEnum.FALSE_POSITIVE
            else TimelineEventType.RESOLVED
        ),
        actor_id=actor_id,
        actor_type="user",
        old_value=None,
        new_value=request.resolution,
        comment=request.notes,
        ip_address=client_ip,
    )

    db.commit()
    db.refresh(alert)
    return AlertItem.model_validate(_alert_to_dict(alert))


@router.post("/alerts/{alert_id}/assign")
async def assign_alert(
    alert_id: UUID,
    request: AlertAssignRequest,
    ctx: AuthContext = Depends(require_roles("SOC_ANALYST")),
    db: OrmSession = Depends(get_detection_db),
) -> AlertItem:
    """Assign an alert to a SOC analyst."""
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")

    # Validate assigned_to_id references an existing active SocAnalyst
    try:
        assigned_uuid = UUID(request.assigned_to_id)
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail="assigned_to_id must be a valid UUID",
        )

    analyst = db.query(SocAnalyst).filter(
        SocAnalyst.id == assigned_uuid,
        SocAnalyst.is_active == True,  # noqa: E712
    ).first()
    if not analyst:
        raise HTTPException(
            status_code=400,
            detail="assigned_to_id must reference an existing active SOC analyst",
        )

    old_assignee = alert.assigned_to_id
    # Store as string UUID to match SQLite UUID column (TEXT mode)
    alert.assigned_to_id = assigned_uuid

    event_type = (
        TimelineEventType.ASSIGNED if old_assignee is None
        else TimelineEventType.STATUS_CHANGED
    )
    actor_id = get_authenticated_user_id(ctx)
    client_ip = get_client_ip(ctx.request) if ctx.request else None

    _create_timeline_event(
        db=db,
        alert_id=alert_id,
        event_type=event_type,
        actor_id=actor_id,
        actor_type="user",
        old_value=old_assignee,
        new_value=request.assigned_to_id,
        comment=request.notes,
        ip_address=client_ip,
    )

    db.commit()
    db.refresh(alert)
    return AlertItem.model_validate(_alert_to_dict(alert))


@router.post("/alerts/{alert_id}/actions")
async def request_security_action(
    alert_id: UUID,
    request: AlertActionRequest,
    ctx: AuthContext = Depends(require_roles("SOC_ANALYST")),
    db: OrmSession = Depends(get_detection_db),
) -> AlertActionResponse:
    """Apply a protective action (UC-DE-13 / UC-DE-11).

    Detection does NOT mutate Core state directly.  The enforced state
    (``users.detection_mfa_once``, ``users.status``, revoked ``sessions``)
    lives in ``sentinel_core``, a different bounded context with its own
    schema.  Detection asks Core to apply the action through the canonical
    internal boundary:

        POST /api/v1/internal/actions

    (see ``docs/assignments/CONTRACT_CORE_DETECTION.md`` section C).  Core
    owns the enforcement rules, the audit trail and the idempotency
    bookkeeping; Detection owns the alert and its timeline.

    The idempotency key is derived from the alert and the action, so
    retrying the same request - or a redelivery after a timeout - is a
    no-op on the Core side instead of a second revocation.
    """
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")

    login_attempt = (
        db.query(LoginAttempt)
        .filter(LoginAttempt.id == alert.login_attempt_id)
        .first()
    )

    if not login_attempt or not login_attempt.user_id:
        raise HTTPException(
            status_code=400,
            detail="No user associated with this alert",
        )

    action = request.action

    # The Core boundary validates the action enum itself; an unsupported
    # value is rejected before anything is sent.
    if action not in (
        SecurityAction.REQUIRE_MFA,
        SecurityAction.REVOKE_SESSIONS,
        SecurityAction.LOCK_USER,
        SecurityAction.FORCE_LOGOUT,
    ):
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported action: {action.value}",
        )

    outcome = await internal_client.enforce_action_in_core_detailed(
        action.value,
        login_attempt.user_id,
        request.reason,
        idempotency_key=f"alert:{alert_id}:{action.value}",
        alert_id=alert_id,
        # The Detection-owned timestamp of the risky attempt.  Core records
        # it in its audit trail next to the enforcement time.
        detected_at=login_attempt.timestamp,
    )

    actor_id = get_authenticated_user_id(ctx)
    client_ip = get_client_ip(ctx.request) if ctx.request else None

    if not outcome.enforced:
        # Core did not enforce the action (unreachable, rejected, or the
        # internal secret is not configured).  Report the failure honestly
        # instead of claiming the action was applied, and record the failed
        # attempt in the timeline so the SOC can see that the action was
        # requested but did not take effect.
        #
        # M14 Final Gate (FG-02, D11): a Core REFUSAL is a different
        # outcome from an unknown failure.  Core understood the request and
        # rejected it on business grounds (the Last Active Admin guard), so
        # the analyst must be told the request was REFUSED — not that
        # something went wrong, and never that it was applied.
        #
        # The refusal keeps its own reason, its own status code and its own
        # timeline wording.  It is never silently discarded, and it never
        # substitutes another protective action.
        if outcome.refused:
            _create_timeline_event(
                db=db,
                alert_id=alert_id,
                event_type=TimelineEventType.NOTE_ADDED,
                actor_id=actor_id,
                actor_type="user",
                new_value=action.value,
                comment=(
                    f"Security action {action.value} was REFUSED by Core "
                    f"({outcome.refusal_reason}). The action was NOT applied. "
                    f"Reason: {request.reason}"
                ),
                ip_address=client_ip,
            )
            db.commit()
            raise HTTPException(
                status_code=outcome.status_code or 409,
                detail=outcome.refusal_detail
                or (
                    f"Core refused the {action.value} action "
                    f"({outcome.refusal_reason}). The protective action was "
                    f"NOT applied."
                ),
                headers={
                    REFUSAL_REASON_HEADER: outcome.refusal_reason,
                },
            )

        _create_timeline_event(
            db=db,
            alert_id=alert_id,
            event_type=TimelineEventType.NOTE_ADDED,
            actor_id=actor_id,
            actor_type="user",
            new_value=action.value,
            comment=(
                f"Security action {action.value} was NOT enforced by Core "
                f"({outcome.error or 'unknown error'}). Reason: {request.reason}"
            ),
            ip_address=client_ip,
        )
        db.commit()
        raise HTTPException(
            status_code=502,
            detail=(
                f"Core did not apply the {action.value} action. "
                "The protective action was NOT enforced."
            ),
        )

    core_response = outcome.response or {}
    details = dict(core_response.get("details") or {})
    details["reason"] = request.reason
    details["alert_id"] = str(alert_id)

    _create_timeline_event(
        db=db,
        alert_id=alert_id,
        event_type=TimelineEventType.NOTE_ADDED,
        actor_id=actor_id,
        actor_type="user",
        new_value=action.value,
        comment=f"Security action applied: {action.value}. Reason: {request.reason}",
        ip_address=client_ip,
    )

    db.commit()

    return AlertActionResponse(
        status=core_response.get("status", "applied"),
        action=action.value,
        details=details,
    )


# =============================================================================
# Alert Timeline READ endpoint — SOC_ANALYST or SECURITY_MANAGER
# =============================================================================

@router.get("/alerts/{alert_id}/timeline", response_model=List[TimelineEvent])
async def get_alert_timeline(
    alert_id: UUID,
    ctx: AuthContext = Depends(require_roles("SOC_ANALYST", "SECURITY_MANAGER")),
    db: OrmSession = Depends(get_detection_db),
) -> List[TimelineEvent]:
    """Get timeline events for an alert."""
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")

    events = (
        db.query(AlertTimeline)
        .filter(AlertTimeline.alert_id == alert_id)
        .order_by(AlertTimeline.created_at.asc())
        .all()
    )
    return [TimelineEvent.model_validate(_timeline_to_dict(e)) for e in events]


@router.post("/alerts/{alert_id}/timeline")
async def add_timeline_event(
    alert_id: UUID,
    request: TimelineEventCreate,
    ctx: AuthContext = Depends(require_roles("SOC_ANALYST")),
    db: OrmSession = Depends(get_detection_db),
) -> TimelineEvent:
    """Append an ordinary investigation NOTE to an alert's timeline.

    Timeline integrity (M14, Step E).  Three rules:

    * **Only the SOC may write here.**  The ``SECURITY_MANAGER`` is a
      read-only governance role (D01) and therefore cannot add a note.
    * **Only ordinary notes.**  The lifecycle events (``created``,
      ``assigned``, ``acknowledged``, ``resolved``, ``false_positive``,
      ``status_changed``, …) are SERVER-OWNED: they are written by the
      business operation that caused them, with the actor taken from the
      authenticated context.  A client that could forge one of them could
      make the timeline claim that an alert was resolved when it was not.
    * **The actor is the authenticated caller.**  It is derived from
      ``ctx`` and never from the request body, and the timestamp is the
      database's ``created_at`` — the client cannot supply either.

    The historical timeline rows are untouched: this endpoint only
    APPENDS.
    """
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")

    # --- The event type must be one the client may create ------------------
    if request.event_type not in TIMELINE_EVENT_TYPES:
        raise HTTPException(
            status_code=400,
            detail=(
                f"event_type must be one of {sorted(TIMELINE_EVENT_TYPES)}, "
                f"got {request.event_type!r}"
            ),
        )

    if request.event_type in SERVER_OWNED_TIMELINE_EVENT_TYPES:
        raise HTTPException(
            status_code=400,
            detail=(
                f"event_type {request.event_type!r} is a server-owned lifecycle "
                f"event and cannot be created by a client. Permitted client "
                f"event types: {sorted(CLIENT_TIMELINE_EVENT_TYPES)}."
            ),
        )

    # --- The note must carry content ----------------------------------------
    comment = (request.comment or "").strip()
    if not comment:
        raise HTTPException(
            status_code=422,
            detail="comment must not be empty — a timeline note has to carry content",
        )

    actor_id = get_authenticated_user_id(ctx)
    client_ip = get_client_ip(ctx.request) if ctx.request else None

    event = _create_timeline_event(
        db=db,
        alert_id=alert_id,
        event_type=request.event_type,
        actor_id=actor_id,
        actor_type="user",
        comment=comment,
        ip_address=client_ip,
    )

    db.commit()
    db.refresh(event)
    return TimelineEvent.model_validate(_timeline_to_dict(event))


AlertEvidence.model_rebuild()
