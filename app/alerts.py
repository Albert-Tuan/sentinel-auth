"""
SOC Alert Management - Alert CRUD, evidence and timeline.

Schema v3.3. Canonical decisions: docs/DECISIONS-DETECTION-v3.3.md

All endpoints are protected by bearer-token authentication + RBAC.

Authorization matrix (M14 baseline + M16 investigation governance;
decisions D01, D03, D04, D05, D09, D11):

  - READ  (list, get, evidence, timeline, investigations, reviews):
    SOC_ANALYST or SECURITY_MANAGER
  - WRITE (acknowledge, assign, actions, timeline note, start-investigation,
    submit-review): SOC_ANALYST only
  - REVIEW (approve, request-reinvestigation): SECURITY_MANAGER only

The ``SECURITY_MANAGER`` is a READ-ONLY governance role (D01) for the SOC
workflow.  It reviews a SUBMITTED investigation (D04) but may NOT
acknowledge, assign, edit/submit an investigation or request a protective
action.  ``POST /alerts/{id}/resolve`` is DISABLED (M16): the only closure
path is a submitted investigation plus an independent Manager approval.

The ``SECURITY_ADMIN`` is NOT a SOC role and the ``USER`` role gets 403 on
every alert endpoint.
"""
from datetime import datetime, timedelta
import hashlib
import json
import logging

from app.client_ip import get_client_ip
from app.time_utils import utc_now
from typing import List, Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import and_, or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as OrmSession

from app.db import get_detection_db
from app import alert_governance, internal_client
from app.internal_client import REFUSAL_REASON_HEADER
from app.models import (
    Alert, AlertActionOperation, AlertTimeline, LoginAttempt, RiskAssessment,
    DetectionLog, SocAnalyst,
)

logger = logging.getLogger(__name__)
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
    IN_PROGRESS = "in_progress"
    PENDING_REVIEW = "pending_review"
    REOPENED = "reopened"
    RESOLVED = "resolved"
    FALSE_POSITIVE = "false_positive"


#: The seven M16 alert lifecycle states.  ``ESCALATED`` is deliberately NOT a
#: status - escalation is recorded as an ``alert_timeline`` event.
ALERT_STATUSES = frozenset({
    AlertStatusEnum.OPEN,
    AlertStatusEnum.ACKNOWLEDGED,
    AlertStatusEnum.IN_PROGRESS,
    AlertStatusEnum.PENDING_REVIEW,
    AlertStatusEnum.REOPENED,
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
    # --- M16 investigation governance (server-owned) ---
    INVESTIGATION_STARTED = "investigation_started"
    INVESTIGATION_SUBMITTED = "investigation_submitted"
    INVESTIGATION_APPROVED = "investigation_approved"
    REINVESTIGATION_REQUESTED = "reinvestigation_requested"
    ACTION_ATTEMPTED = "action_attempted"
    ACTION_APPLIED = "action_applied"
    ACTION_REFUSED = "action_refused"
    ACTION_FAILED = "action_failed"
    ACTION_UNKNOWN = "action_unknown"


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
    TimelineEventType.INVESTIGATION_STARTED,
    TimelineEventType.INVESTIGATION_SUBMITTED,
    TimelineEventType.INVESTIGATION_APPROVED,
    TimelineEventType.REINVESTIGATION_REQUESTED,
    TimelineEventType.ACTION_ATTEMPTED,
    TimelineEventType.ACTION_APPLIED,
    TimelineEventType.ACTION_REFUSED,
    TimelineEventType.ACTION_FAILED,
    TimelineEventType.ACTION_UNKNOWN,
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
    # M16 (F-M16-05A): a client may not supply server-owned timeline fields -
    # actor, timestamps, investigation/review/operation correlation.  They are
    # rejected by name (422), never silently ignored.
    model_config = ConfigDict(extra="forbid")

    event_type: str
    comment: Optional[str] = None


class AlertAcknowledgeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notes: Optional[str] = None


class AlertResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resolution: str = Field(
        ...,
        description=(
            "Investigation outcome: true_attack | false_positive | "
            "benign_true_positive | insufficient_evidence"
        ),
    )
    notes: Optional[str] = None


class AlertAssignRequest(BaseModel):
    # M16 (F-M16-05): strict - an unknown field is a 422, never ignored.
    model_config = ConfigDict(extra="forbid")

    assigned_to_id: str
    notes: Optional[str] = None
    #: Optimistic concurrency: the assignment the client saw.  When it no
    #: longer matches, the request is a 409 instead of an overwrite of
    #: another analyst's assignment.
    expected_assigned_to_id: Optional[str] = None


class AlertActionRequest(BaseModel):
    """Request a protective action from SOC (UC-DE-12).

    ``operation_id`` is the explicit identity of ONE logical operation.  A
    client that retries (including after an unknown outcome) sends the SAME
    id; a genuinely new operation sends a NEW id.  When omitted the server
    mints one, so every fresh request is a distinct operation while an
    explicit retry stays idempotent.
    """
    action: SecurityAction
    reason: str = Field(..., min_length=1)
    operation_id: Optional[str] = Field(None, min_length=8, max_length=200)

    # M16 (F-M16-05): no server-owned field can ride along.
    model_config = ConfigDict(extra="forbid")


class AlertActionResponse(BaseModel):
    status: str
    action: str
    details: dict
    #: typed enforcement outcome: ``applied`` | ``refused`` | ``failed`` | ``unknown``
    enforcement: Optional[str] = None
    #: the durable identity of the logical operation (reuse it to retry)
    operation_id: Optional[str] = None
    #: stable, machine-readable operation state, so the client never has to
    #: parse a human message to tell these apart:
    #: ``applied`` | ``already_applied`` | ``in_progress`` | ``refused`` |
    #: ``failed`` | ``unknown`` | ``operation_conflict``
    operation_state: Optional[str] = None


# --- M16: investigation / review contracts --------------------------------

class InvestigationSubmitRequest(BaseModel):
    """The mandatory evidence of a SOC investigation submission."""
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(..., min_length=1, max_length=8000)
    reasoning: str = Field(..., min_length=1, max_length=20000)
    proposed_conclusion: str = Field(
        ...,
        description="confirmed_attack | false_positive | insufficient_evidence",
    )
    no_action_rationale: Optional[str] = Field(None, max_length=4000)


class InvestigationReviewRequest(BaseModel):
    """A Manager decision targets the EXACT current investigation."""
    model_config = ConfigDict(extra="forbid")

    investigation_id: str
    comment: Optional[str] = Field(None, max_length=4000)
    residual_risk_accepted: bool = False


class ReinvestigationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    investigation_id: str
    reason: str = Field(..., min_length=1, max_length=4000)


class InvestigationItem(BaseModel):
    id: str
    alert_id: str
    round_number: int
    assigned_soc_id: str
    submitted_by_user_id: str
    subject_user_id: Optional[str] = None
    subject_username: Optional[str] = None
    summary: str
    reasoning: str
    evidence_snapshot: Optional[dict] = None
    actions_taken: Optional[list] = None
    no_action_rationale: Optional[str] = None
    proposed_conclusion: str
    submitted_at: datetime


class ReviewItem(BaseModel):
    id: str
    investigation_id: str
    alert_id: str
    reviewed_by_user_id: str
    decision: str
    approved_conclusion: Optional[str] = None
    review_comment: Optional[str] = None
    residual_risk_accepted: bool = False
    reviewed_at: datetime


def _investigation_to_dict(row) -> dict:
    return {
        "id": str(row.id),
        "alert_id": str(row.alert_id),
        "round_number": row.round_number,
        "assigned_soc_id": str(row.assigned_soc_id),
        "submitted_by_user_id": str(row.submitted_by_user_id),
        "subject_user_id": _uuid_to_str(row.subject_user_id),
        "subject_username": row.subject_username,
        "summary": row.summary,
        "reasoning": row.reasoning,
        "evidence_snapshot": row.evidence_snapshot,
        "actions_taken": row.actions_taken,
        "no_action_rationale": row.no_action_rationale,
        "proposed_conclusion": row.proposed_conclusion,
        "submitted_at": row.submitted_at,
    }


def _review_to_dict(row) -> dict:
    return {
        "id": str(row.id),
        "investigation_id": str(row.investigation_id),
        "alert_id": str(row.alert_id),
        "reviewed_by_user_id": str(row.reviewed_by_user_id),
        "decision": row.decision,
        "approved_conclusion": row.approved_conclusion,
        "review_comment": row.review_comment,
        "residual_risk_accepted": bool(row.residual_risk_accepted),
        "reviewed_at": row.reviewed_at,
    }


# =============================================================================
# Helpers
# =============================================================================

def _uuid_to_str(value) -> Optional[str]:
    """Normalise a UUID to a string for SQLite/PostgreSQL compatibility."""
    if value is None:
        return None
    if hasattr(value, "hex"):
        return str(value)


def _parse_uuid(value: str, field: str) -> UUID:
    """Parse a client-supplied UUID or answer 422 (never a 500)."""
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=422, detail=f"{field} must be a valid UUID")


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


def _as_uuid(value) -> Optional[UUID]:
    """Coerce a value to a UUID object for the UUID(as_uuid=True) columns.

    On PostgreSQL a value is already a UUID, but under the SQLite unit-test
    engine a plain string would reach the bind processor and fail
    ('str' object has no attribute 'hex').  Invalid values are left alone so
    the database still rejects them.
    """
    if value is None or isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return value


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
    investigation_id: Optional[str] = None,
    review_id: Optional[str] = None,
    operation_id: Optional[str] = None,
) -> AlertTimeline:
    """Append an immutable entry to the alert timeline."""
    event = AlertTimeline(
        alert_id=alert_id,
        event_type=event_type,
        actor_id=_as_uuid(actor_id),
        actor_type=actor_type,
        old_value=old_value,
        new_value=new_value,
        comment=comment,
        ip_address=ip_address,
        investigation_id=_as_uuid(investigation_id),
        review_id=_as_uuid(review_id),
        operation_id=operation_id,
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
    """Acknowledge an open alert (open -> acknowledged, SOC only)."""
    alert = alert_governance.acknowledge(db, ctx, alert_id, request.notes)
    return AlertItem.model_validate(_alert_to_dict(alert))


@router.post("/alerts/{alert_id}/resolve")
async def resolve_alert(
    alert_id: UUID,
    ctx: AuthContext = Depends(require_roles("SOC_ANALYST", "SECURITY_MANAGER")),
) -> None:
    """DISABLED (M16, D04): there is no direct closure path.

    A new alert closure requires a submitted investigation
    (``POST /alerts/{id}/submit-review``) and an independent Manager
    approval (``POST /alerts/{id}/approve``).  This route answers an explicit
    410 Gone - it never closes an unreviewed alert.
    """
    raise HTTPException(
        status_code=410,
        detail=(
            "Direct alert resolution is disabled (M16). Submit an investigation "
            "for Manager review: POST /api/v1/alerts/{id}/submit-review, then the "
            "Manager decides with POST /api/v1/alerts/{id}/approve or "
            "/request-reinvestigation."
        ),
    )


@router.post("/alerts/{alert_id}/assign")
async def assign_alert(
    alert_id: UUID,
    request: AlertAssignRequest,
    ctx: AuthContext = Depends(require_roles("SOC_ANALYST")),
    db: OrmSession = Depends(get_detection_db),
) -> AlertItem:
    """Assign an alert to an eligible active SOC analyst (SOC only)."""
    expected = (
        request.expected_assigned_to_id
        if "expected_assigned_to_id" in request.model_fields_set
        else alert_governance.UNSET
    )
    alert = alert_governance.assign(
        db, ctx, alert_id, request.assigned_to_id, request.notes,
        expected_assigned_to_id=expected,
    )
    return AlertItem.model_validate(_alert_to_dict(alert))


# =============================================================================
# M16 investigation governance
# =============================================================================

@router.post("/alerts/{alert_id}/start-investigation")
async def start_investigation(
    alert_id: UUID,
    ctx: AuthContext = Depends(require_roles("SOC_ANALYST")),
    db: OrmSession = Depends(get_detection_db),
) -> AlertItem:
    """acknowledged|reopened -> in_progress, by the ASSIGNED SOC analyst."""
    alert = alert_governance.start_investigation(db, ctx, alert_id)
    return AlertItem.model_validate(_alert_to_dict(alert))


@router.post("/alerts/{alert_id}/submit-review", response_model=InvestigationItem)
async def submit_review(
    alert_id: UUID,
    request: InvestigationSubmitRequest,
    ctx: AuthContext = Depends(require_roles("SOC_ANALYST")),
    db: OrmSession = Depends(get_detection_db),
) -> InvestigationItem:
    """in_progress -> pending_review: create ONE immutable investigation."""
    investigation = alert_governance.submit_investigation(
        db,
        ctx,
        alert_id,
        summary=request.summary,
        reasoning=request.reasoning,
        proposed_conclusion=request.proposed_conclusion,
        no_action_rationale=request.no_action_rationale,
    )
    return InvestigationItem.model_validate(_investigation_to_dict(investigation))


@router.post("/alerts/{alert_id}/approve", response_model=ReviewItem)
async def approve_investigation(
    alert_id: UUID,
    request: InvestigationReviewRequest,
    ctx: AuthContext = Depends(require_roles("SECURITY_MANAGER")),
    db: OrmSession = Depends(get_detection_db),
) -> ReviewItem:
    """pending_review -> resolved | false_positive, independent Manager only."""
    review = alert_governance.approve(
        db,
        ctx,
        alert_id,
        _parse_uuid(request.investigation_id, "investigation_id"),
        comment=request.comment,
        residual_risk_accepted=request.residual_risk_accepted,
    )
    return ReviewItem.model_validate(_review_to_dict(review))


@router.post("/alerts/{alert_id}/request-reinvestigation", response_model=ReviewItem)
async def request_reinvestigation(
    alert_id: UUID,
    request: ReinvestigationRequest,
    ctx: AuthContext = Depends(require_roles("SECURITY_MANAGER")),
    db: OrmSession = Depends(get_detection_db),
) -> ReviewItem:
    """pending_review -> reopened, with a mandatory reason (Manager only)."""
    review = alert_governance.request_reinvestigation(
        db,
        ctx,
        alert_id,
        _parse_uuid(request.investigation_id, "investigation_id"),
        reason=request.reason,
    )
    return ReviewItem.model_validate(_review_to_dict(review))


@router.get("/alerts/{alert_id}/investigations", response_model=List[InvestigationItem])
async def get_investigations(
    alert_id: UUID,
    ctx: AuthContext = Depends(require_roles("SOC_ANALYST", "SECURITY_MANAGER")),
    db: OrmSession = Depends(get_detection_db),
) -> List[InvestigationItem]:
    """Every investigation round of the alert, oldest first."""
    rows = alert_governance.list_investigations(db, alert_id)
    return [InvestigationItem.model_validate(_investigation_to_dict(r)) for r in rows]


@router.get("/alerts/{alert_id}/reviews", response_model=List[ReviewItem])
async def get_reviews(
    alert_id: UUID,
    ctx: AuthContext = Depends(require_roles("SOC_ANALYST", "SECURITY_MANAGER")),
    db: OrmSession = Depends(get_detection_db),
) -> List[ReviewItem]:
    """Every Manager review of the alert, oldest first."""
    rows = alert_governance.list_reviews(db, alert_id)
    return [ReviewItem.model_validate(_review_to_dict(r)) for r in rows]


#: Lease duration (seconds) for an in-flight protective-action claim.
#: Exceeding this allows a recovery worker to take over with a higher
#: monotonic ``claim_token`` and converge using the same Core idempotency key.
OPERATION_LEASE_SECONDS = 30.0

#: Terminal operation states: once reached, a stale worker can never regress
#: the operation back to ``unknown`` or ``in_progress``.
_TERMINAL_OPERATION_STATES = frozenset({"applied", "refused", "failed"})

#: The PostgreSQL constraint names owned by protective-action registration.
_OPERATION_UNIQUE_CONSTRAINTS = frozenset({
    "uq_alert_action_operations_key",
    "uq_alert_timeline_operation",
})


def _operation_request_hash(action_value: str, target_user_id: UUID) -> str:
    """Deterministic fingerprint binding an operation_id to action + target."""
    canonical = json.dumps(
        {"action": action_value, "target_user_id": str(target_user_id)},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _operation_headers(
    operation_id: str,
    operation_state: str,
    *,
    refusal_reason: Optional[str] = None,
) -> dict:
    headers = {
        "X-Sentinel-Operation-Id": operation_id,
        "X-Sentinel-Operation-State": operation_state,
    }
    if refusal_reason:
        headers[REFUSAL_REASON_HEADER] = refusal_reason
    return headers


def _get_operation(
    db: OrmSession, alert_id: UUID, operation_id: str
) -> Optional[AlertActionOperation]:
    """Read the authoritative claim row for ``(alert_id, operation_id)``."""
    return (
        db.query(AlertActionOperation)
        .filter(
            AlertActionOperation.alert_id == alert_id,
            AlertActionOperation.operation_id == operation_id,
        )
        .populate_existing()
        .first()
    )


def _raise_for_operation_row(
    op_row: AlertActionOperation,
    action_value: str,
    request_hash: str,
    operation_id: str,
    response: Response,
) -> AlertActionResponse:
    """Return replay response or raise typed HTTP error for an existing op row."""
    if op_row.action != action_value or op_row.request_hash != request_hash:
        raise HTTPException(
            status_code=409,
            detail=(
                f"operation_id {operation_id!r} was already used for "
                f"{op_row.action!r}; it cannot be reused for {action_value!r}"
            ),
            headers=_operation_headers(operation_id, "operation_conflict"),
        )
    if op_row.state == "applied":
        details = dict(op_row.result_details or {})
        details["operation_id"] = operation_id
        details["deduplicated"] = True
        details["already_applied"] = True
        for key, value in _operation_headers(operation_id, "already_applied").items():
            response.headers[key] = value
        return AlertActionResponse(
            status="already_applied",
            action=action_value,
            details=details,
            enforcement="applied",
            operation_id=operation_id,
            operation_state="already_applied",
        )
    if op_row.state == "refused":
        reason = op_row.refusal_reason
        raise HTTPException(
            status_code=409,
            detail=op_row.refusal_detail or (
                f"operation_id {operation_id!r} was already refused by Core. "
                "Start a new operation to try again."
            ),
            headers=_operation_headers(
                operation_id, "refused", refusal_reason=reason
            ),
        )
    if op_row.state == "failed":
        raise HTTPException(
            status_code=502,
            detail=(
                f"operation_id {operation_id!r} already failed definitively; "
                "Core did not apply it. Start a new operation to try again."
            ),
            headers=_operation_headers(operation_id, "failed"),
        )
    if op_row.state == "unknown":
        raise HTTPException(
            status_code=504,
            detail=(
                f"The outcome of the {action_value} action is unknown: Core did not "
                f"answer in time. It may have been applied. Retry with the same "
                f"operation_id ({operation_id!r})."
            ),
            headers=_operation_headers(operation_id, "unknown"),
        )
    # state == 'in_progress' (active lease held by another worker)
    raise HTTPException(
        status_code=409,
        detail=(
            f"operation_id {operation_id!r} is already in progress. "
            "Retry later with the same operation_id to observe its outcome."
        ),
        headers=_operation_headers(operation_id, "in_progress"),
    )


def _is_operation_registration_conflict(exc: BaseException) -> bool:
    """True ONLY for the registration's own unique violation.

    On PostgreSQL: SQLSTATE ``23505`` AND an exact match on
    ``uq_alert_action_operations_key`` or ``uq_alert_timeline_operation``.
    Any other integrity error (FK, CHECK, another unique index) is a real
    failure and is never treated as a duplicate operation.
    """
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    if sqlstate is not None:
        if sqlstate != "23505":
            return False
        diag = getattr(orig, "diag", None)
        constraint = getattr(diag, "constraint_name", None) if diag is not None else None
        if constraint:
            return constraint in _OPERATION_UNIQUE_CONSTRAINTS
        return any(name in str(orig) for name in _OPERATION_UNIQUE_CONSTRAINTS)
    # SQLite (unit-test matrix) carries no sqlstate/pgcode; match exact
    # unique constraint message only.
    message = str(orig or "")
    return (
        "UNIQUE constraint failed: alert_action_operations.alert_id, alert_action_operations.operation_id"
        in message
        or any(name in message for name in _OPERATION_UNIQUE_CONSTRAINTS)
    )


def _claim_operation(
    db: OrmSession,
    *,
    alert_id: UUID,
    operation_id: str,
    action_value: str,
    target_user_id: UUID,
    request_hash: str,
    actor_id: Optional[str],
    client_ip: Optional[str],
    reason: str,
    owner_id: str,
    response: Response,
):
    """Phase 1: atomic claim/lease takeover in a short committed transaction.

    Returns ``claim_token`` (int) when THIS worker owns the lease and may call
    Core, or an ``AlertActionResponse`` when the operation was already applied
    (replay).  Raises ``HTTPException`` for conflict, in_progress, refused or
    failed states, or safe 500 for unexpected database errors.
    """
    now = utc_now()
    lease_until = now + timedelta(seconds=OPERATION_LEASE_SECONDS)

    existing = _get_operation(db, alert_id, operation_id)
    if existing is None:
        op_row = AlertActionOperation(
            alert_id=alert_id,
            operation_id=operation_id,
            action=action_value,
            target_user_id=target_user_id,
            request_hash=request_hash,
            state="in_progress",
            claim_token=1,
            owner_id=owner_id,
            lease_expires_at=lease_until,
            created_at=now,
            updated_at=now,
        )
        db.add(op_row)
        _create_timeline_event(
            db=db,
            alert_id=alert_id,
            event_type=TimelineEventType.ACTION_ATTEMPTED,
            actor_id=actor_id,
            actor_type="user",
            new_value=action_value,
            comment=f"Requested {action_value}. Reason: {reason}",
            ip_address=client_ip,
            operation_id=operation_id,
        )
        try:
            # Explicit flush catches the exact unique constraint HERE, before
            # commit, and never autoflushes inside a later query.
            db.flush()
            db.commit()
            return 1
        except IntegrityError as exc:
            db.rollback()
            if not _is_operation_registration_conflict(exc):
                logger.error(
                    "unexpected IntegrityError while registering operation %s on alert %s: %s",
                    operation_id, alert_id, type(exc.orig).__name__ if getattr(exc, "orig", None) else type(exc).__name__,
                )
                raise HTTPException(
                    status_code=500,
                    detail="Could not register protective action due to a database error",
                ) from exc
            existing = _get_operation(db, alert_id, operation_id)
            if existing is None:
                # Legacy pre-existing action_attempted timeline row without an
                # operations row: treat as in_progress rather than executing twice.
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"operation_id {operation_id!r} is already in progress. "
                        "Retry later with the same operation_id to observe its outcome."
                    ),
                    headers=_operation_headers(operation_id, "in_progress"),
                )

    # Check action/target conflict before attempting any lease takeover.
    if existing.action != action_value or existing.request_hash != request_hash:
        raise HTTPException(
            status_code=409,
            detail=(
                f"operation_id {operation_id!r} was already used for "
                f"{existing.action!r}; it cannot be reused for {action_value!r}"
            ),
            headers=_operation_headers(operation_id, "operation_conflict"),
        )

    if existing.state in _TERMINAL_OPERATION_STATES:
        return _raise_for_operation_row(existing, action_value, request_hash, operation_id, response)

    # Atomic Compare-And-Swap claim for `unknown` or expired `in_progress` lease.
    # Increments the monotonic `claim_token` so any previous stale worker fails
    # its fenced finalize UPDATE.
    now = utc_now()
    lease_until = now + timedelta(seconds=OPERATION_LEASE_SECONDS)
    claimed = db.execute(
        update(AlertActionOperation)
        .where(
            AlertActionOperation.alert_id == alert_id,
            AlertActionOperation.operation_id == operation_id,
            AlertActionOperation.action == action_value,
            AlertActionOperation.request_hash == request_hash,
            or_(
                AlertActionOperation.state == "unknown",
                and_(
                    AlertActionOperation.state == "in_progress",
                    AlertActionOperation.lease_expires_at <= now,
                ),
            ),
        )
        .values(
            state="in_progress",
            claim_token=AlertActionOperation.claim_token + 1,
            owner_id=owner_id,
            lease_expires_at=lease_until,
            updated_at=now,
        )
        .returning(AlertActionOperation.claim_token),
        execution_options={"synchronize_session": False},
    ).scalar_one_or_none()
    db.commit()

    if claimed is not None:
        return int(claimed)

    # Lost the CAS race: re-read authoritative state and respond accurately.
    refreshed = _get_operation(db, alert_id, operation_id)
    if refreshed is None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"operation_id {operation_id!r} is already in progress. "
                "Retry later with the same operation_id to observe its outcome."
            ),
            headers=_operation_headers(operation_id, "in_progress"),
        )
    return _raise_for_operation_row(refreshed, action_value, request_hash, operation_id, response)


def _finalize_operation(
    db: OrmSession,
    *,
    alert_id: UUID,
    operation_id: str,
    action_value: str,
    request_hash: str,
    claim_token: int,
    owner_id: str,
    new_state: str,
    timeline_event_type: str,
    timeline_comment: str,
    actor_id: Optional[str],
    client_ip: Optional[str],
    refusal_reason: Optional[str] = None,
    refusal_detail: Optional[str] = None,
    response_status: Optional[str] = None,
    result_details: Optional[dict] = None,
    error_detail: Optional[str] = None,
    response: Response,
) -> Optional[AlertActionResponse]:
    """Phase 3: fenced conditional finalize; stale workers write nothing."""
    now = utc_now()
    result = db.execute(
        update(AlertActionOperation)
        .where(
            AlertActionOperation.alert_id == alert_id,
            AlertActionOperation.operation_id == operation_id,
            AlertActionOperation.claim_token == claim_token,
            AlertActionOperation.owner_id == owner_id,
            AlertActionOperation.state == "in_progress",
        )
        .values(
            state=new_state,
            owner_id=None,
            lease_expires_at=None,
            refusal_reason=refusal_reason,
            refusal_detail=refusal_detail,
            response_status=response_status,
            result_details=result_details,
            error_detail=error_detail,
            completed_at=now if new_state in _TERMINAL_OPERATION_STATES else None,
            updated_at=now,
        ),
        execution_options={"synchronize_session": False},
    )
    if result.rowcount == 1:
        _create_timeline_event(
            db=db,
            alert_id=alert_id,
            event_type=timeline_event_type,
            actor_id=actor_id,
            actor_type="user",
            new_value=action_value,
            comment=timeline_comment,
            ip_address=client_ip,
            operation_id=operation_id,
        )
        db.commit()
        return None

    # Stale / zombie worker: lease was reclaimed by another worker (or already
    # finalized).  NEVER emit a timeline event and NEVER overwrite final state.
    db.rollback()
    authoritative = _get_operation(db, alert_id, operation_id)
    if authoritative is None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"operation_id {operation_id!r} ownership expired before finalize."
            ),
            headers=_operation_headers(operation_id, "in_progress"),
        )
    return _raise_for_operation_row(
        authoritative, action_value, request_hash, operation_id, response
    )


@router.post("/alerts/{alert_id}/actions")
async def request_security_action(
    alert_id: UUID,
    request: AlertActionRequest,
    response: Response,
    ctx: AuthContext = Depends(require_roles("SOC_ANALYST")),
    db: OrmSession = Depends(get_detection_db),
) -> AlertActionResponse:
    """Apply a protective action (UC-DE-13 / UC-DE-11).

    Detection does NOT mutate Core state directly.  The enforced state
    (``users.detection_mfa_once``, ``users.status``, revoked ``sessions``)
    lives in ``sentinel_core``, a different bounded context.  Detection asks
    Core through ``POST /api/v1/internal/actions``; Core owns the
    enforcement rules, the audit trail and the idempotency bookkeeping.

    **Atomic claim & fencing (M16-R3, R3-01).**  Phase 1 atomically claims
    ``(alert_id, operation_id)`` in ``alert_action_operations`` with a TTL
    lease and monotonic ``claim_token`` and commits BEFORE calling Core.
    Phase 2 calls Core with NO Detection row lock held.  Phase 3 finalizes
    conditionally ``WHERE claim_token = :token AND owner_id = :owner AND
    state = 'in_progress'`` so a stale/zombie worker can never regress a
    terminal state or emit a duplicate ``action_applied`` timeline event.
    """
    # --- read the alert (NO lock across the Core call) --------------------
    alert = db.query(Alert).filter(Alert.id == alert_id).first()
    if not alert:
        raise HTTPException(status_code=404, detail="Alert not found")

    if alert.status not in ALERT_STATUSES:
        raise HTTPException(status_code=409, detail="Alert is in an unsupported state")

    login_attempt = (
        db.query(LoginAttempt)
        .filter(LoginAttempt.id == alert.login_attempt_id)
        .first()
    )
    if not login_attempt or not login_attempt.user_id:
        raise HTTPException(status_code=400, detail="No user associated with this alert")

    action = request.action
    if action not in (
        SecurityAction.REQUIRE_MFA,
        SecurityAction.REVOKE_SESSIONS,
        SecurityAction.LOCK_USER,
        SecurityAction.FORCE_LOGOUT,
    ):
        raise HTTPException(status_code=400, detail=f"Unsupported action: {action.value}")

    actor_id = get_authenticated_user_id(ctx)
    client_ip = get_client_ip(ctx.request) if ctx.request else None
    operation_id = request.operation_id or f"op-{uuid4()}"
    request_hash = _operation_request_hash(action.value, login_attempt.user_id)
    owner_id = f"w-{uuid4()}"

    # --- Phase 1: atomic claim / lease takeover (committed before Core) ----
    claim = _claim_operation(
        db,
        alert_id=alert_id,
        operation_id=operation_id,
        action_value=action.value,
        target_user_id=login_attempt.user_id,
        request_hash=request_hash,
        actor_id=actor_id,
        client_ip=client_ip,
        reason=request.reason,
        owner_id=owner_id,
        response=response,
    )
    if isinstance(claim, AlertActionResponse):
        return claim
    claim_token = claim

    # --- Phase 2: call Core HTTP (no Detection DB lock held) ---------------
    outcome = await internal_client.enforce_action_in_core_detailed(
        action.value,
        login_attempt.user_id,
        request.reason,
        idempotency_key=f"alert:{alert_id}:action:{operation_id}",
        alert_id=alert_id,
        detected_at=login_attempt.timestamp,
    )

    # --- Phase 3: fenced conditional finalize ------------------------------
    if outcome.enforced:
        core_response = outcome.response or {}
        core_status = core_response.get("status", "applied")
        details = dict(core_response.get("details") or {})
        details["reason"] = request.reason
        details["alert_id"] = str(alert_id)
        details["operation_id"] = operation_id
        op_state = "already_applied" if core_status == "already_applied" else "applied"
        if op_state == "already_applied":
            details.setdefault("deduplicated", True)
            details.setdefault("already_applied", True)
        fenced_replay = _finalize_operation(
            db,
            alert_id=alert_id,
            operation_id=operation_id,
            action_value=action.value,
            request_hash=request_hash,
            claim_token=claim_token,
            owner_id=owner_id,
            new_state="applied",
            timeline_event_type=TimelineEventType.ACTION_APPLIED,
            timeline_comment=(
                f"Protective action applied: {action.value}. Reason: {request.reason}"
            ),
            actor_id=actor_id,
            client_ip=client_ip,
            response_status=core_status,
            result_details=details,
            response=response,
        )
        if fenced_replay is not None:
            return fenced_replay
        for key, value in _operation_headers(operation_id, op_state).items():
            response.headers[key] = value
        return AlertActionResponse(
            status=core_status,
            action=action.value,
            details=details,
            enforcement="applied",
            operation_id=operation_id,
            operation_state=op_state,
        )

    if outcome.refused:
        refusal_detail = outcome.refusal_detail or (
            f"Core refused the {action.value} action ({outcome.refusal_reason}). "
            "The protective action was NOT applied."
        )
        fenced_replay = _finalize_operation(
            db,
            alert_id=alert_id,
            operation_id=operation_id,
            action_value=action.value,
            request_hash=request_hash,
            claim_token=claim_token,
            owner_id=owner_id,
            new_state="refused",
            timeline_event_type=TimelineEventType.ACTION_REFUSED,
            timeline_comment=(
                f"Protective action {action.value} was REFUSED by Core "
                f"({outcome.refusal_reason}). The action was NOT applied. "
                f"Reason: {request.reason}"
            ),
            actor_id=actor_id,
            client_ip=client_ip,
            refusal_reason=outcome.refusal_reason,
            refusal_detail=refusal_detail,
            response=response,
        )
        if fenced_replay is not None:
            return fenced_replay
        raise HTTPException(
            status_code=outcome.status_code or 409,
            detail=refusal_detail,
            headers=_operation_headers(
                operation_id, "refused", refusal_reason=outcome.refusal_reason
            ),
        )

    if outcome.unknown:
        fenced_replay = _finalize_operation(
            db,
            alert_id=alert_id,
            operation_id=operation_id,
            action_value=action.value,
            request_hash=request_hash,
            claim_token=claim_token,
            owner_id=owner_id,
            new_state="unknown",
            timeline_event_type=TimelineEventType.ACTION_UNKNOWN,
            timeline_comment=(
                f"Protective action {action.value} has an UNKNOWN outcome "
                f"({outcome.error}). It may or may not have been applied by Core. "
                f"Retry with operation_id={operation_id!r} to converge. "
                f"Reason: {request.reason}"
            ),
            actor_id=actor_id,
            client_ip=client_ip,
            error_detail=outcome.error,
            response=response,
        )
        if fenced_replay is not None:
            return fenced_replay
        raise HTTPException(
            status_code=504,
            detail=(
                f"The outcome of the {action.value} action is unknown: Core did not "
                f"answer in time. It may have been applied. Retry with the same "
                f"operation_id ({operation_id!r})."
            ),
            headers=_operation_headers(operation_id, "unknown"),
        )

    # Definitive failure: Core answered with an error, or the secret is missing.
    fenced_replay = _finalize_operation(
        db,
        alert_id=alert_id,
        operation_id=operation_id,
        action_value=action.value,
        request_hash=request_hash,
        claim_token=claim_token,
        owner_id=owner_id,
        new_state="failed",
        timeline_event_type=TimelineEventType.ACTION_FAILED,
        timeline_comment=(
            f"Protective action {action.value} was NOT enforced by Core "
            f"({outcome.error or 'unknown error'}). Reason: {request.reason}"
        ),
        actor_id=actor_id,
        client_ip=client_ip,
        error_detail=outcome.error,
        response=response,
    )
    if fenced_replay is not None:
        return fenced_replay
    raise HTTPException(
        status_code=502,
        detail=(
            f"Core did not apply the {action.value} action. "
            "The protective action was NOT enforced."
        ),
        headers=_operation_headers(operation_id, "failed"),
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
