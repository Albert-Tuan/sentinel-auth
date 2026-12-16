"""
Pydantic schemas for Sentinel Auth API v3.3.
Sync with infra/postgres/schema-*-v3.3.sql definitions.
Canonical decisions: docs/DECISIONS-DETECTION-v3.3.md
"""
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID
from enum import Enum

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    field_validator,
    model_validator,
)


# =============================================================================
# Common / Shared schemas
# =============================================================================

class HealthResponse(BaseModel):
    status: str = "ok"


class ErrorResponse(BaseModel):
    detail: str
    code: Optional[str] = None


class PaginationParams(BaseModel):
    page: int = Field(default=1, ge=1)
    limit: int = Field(default=20, ge=1, le=100)


class PaginatedResponse(BaseModel):
    data: List[Any]
    total: int
    page: int
    limit: int
    pages: int


# =============================================================================
# Auth schemas
# =============================================================================

class UserRegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50, pattern=r"^[a-zA-Z0-9_]+$")
    email: Optional[str] = None
    password: str = Field(..., min_length=8)

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return v
        if "@" not in v or "(" in v or ")" in v:
            raise ValueError("Invalid email format")
        return v.lower()


class UserRegisterResponse(BaseModel):
    id: UUID
    username: str
    email: Optional[str] = None
    created_at: datetime


class LoginRequest(BaseModel):
    username: str
    password: str
    # Client IP is derived server-side from request.client.host.
    # The canonical resolver is app.client_ip.get_client_ip().
    # The application never reads X-Forwarded-For directly.


class LoginResponse(BaseModel):
    access_token: str = ""
    refresh_token: str = ""
    mfa_required: bool = False
    session_id: Optional[UUID] = None


class MfaVerifyRequest(BaseModel):
    session_id: UUID
    mfa_code: str = Field(..., pattern=r"^\d{6}$")


class MfaVerifyResponse(BaseModel):
    access_token: str
    refresh_token: str
    session_id: UUID


class RefreshRequest(BaseModel):
    refresh_token: str


class RefreshResponse(BaseModel):
    access_token: str
    refresh_token: Optional[str] = None


class LogoutResponse(BaseModel):
    status: str = "ok"


class SessionItem(BaseModel):
    id: UUID
    ip_address: Optional[str] = None
    user_agent: Optional[str] = None
    expires_at: datetime
    last_activity_at: Optional[datetime] = None
    created_at: datetime
    is_current: bool = False


class SessionList(BaseModel):
    sessions: List[SessionItem]
    total: int


# =============================================================================
# Admin schemas
# =============================================================================

class UserStatus(str, Enum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    LOCKED = "locked"


class UserRole(str, Enum):
    USER = "USER"
    SECURITY_ADMIN = "SECURITY_ADMIN"
    SOC_ANALYST = "SOC_ANALYST"
    SECURITY_MANAGER = "SECURITY_MANAGER"


class UserItem(BaseModel):
    id: UUID
    username: str
    email: Optional[str] = None
    full_name: Optional[str] = None
    status: UserStatus
    admin_mfa_required: bool
    roles: List[str] = []
    last_login_at: Optional[datetime] = None
    failed_login_count: int
    locked_at: Optional[datetime] = None
    created_at: datetime


class UserList(BaseModel):
    users: List[UserItem]
    total: int
    page: int
    limit: int


class UserListFilter(BaseModel):
    role: Optional[str] = None
    status: Optional[UserStatus] = None


class RoleAssignRequest(BaseModel):
    role: UserRole


class MfaToggleRequest(BaseModel):
    mfa_required: bool


class AuditLogItem(BaseModel):
    id: UUID
    request_id: Optional[UUID] = None
    actor: str
    action: str
    resource: str
    resource_id: Optional[UUID] = None
    before_state: Optional[dict] = None
    after_state: Optional[dict] = None
    change_reason: Optional[str] = None
    ip_address: Optional[str] = None
    user_agent: Optional[str] = None
    created_at: datetime


class AuditLogList(BaseModel):
    logs: List[AuditLogItem]
    total: int
    page: int
    limit: int


class AuditLogFilter(BaseModel):
    actor: Optional[str] = None
    action: Optional[str] = None
    resource: Optional[str] = None
    from_time: Optional[datetime] = None
    to_time: Optional[datetime] = None


# =============================================================================
# Policy schemas (schema v3.3 - rules + config JSONB)
# Canonical structure: docs/DECISIONS-DETECTION-v3.3.md section 1
# =============================================================================

#: The 6 features every rule may reference (UC-DE-02)
ALLOWED_FEATURE_FIELDS = frozenset({
    "hour_of_day",
    "fail_count_24h",
    "ip_change_rate_7d",
    "new_device",
    "average_login_interval_seconds",
    "deviation_score",
})

#: Comparison operators a rule may use
ALLOWED_OPERATORS = frozenset({
    "==", "!=", ">", ">=", "<", "<=", "in", "between", "not_between",
})

#: Operators that require a 2-element [min, max] array
RANGE_OPERATORS = frozenset({"between", "not_between"})


class RuleDefinition(BaseModel):
    """One detection rule. All 7 fields are required - see DECISIONS section 1.2."""

    name: str = Field(..., min_length=1, max_length=100)
    field: str = Field(..., description="Must be one of the 6 features (UC-DE-02)")
    operator: str = Field(..., description="One of: == != > >= < <= in between not_between")
    value: Any = Field(..., description="number | bool | [min,max] | [allowed...]")
    weight: float = Field(..., ge=0.0, le=1.0, description="Rule confidence, 0..1")
    score: float = Field(..., ge=0.0, le=1.0, description="Severity when triggered, 0..1")
    enabled: bool = True
    description: Optional[str] = None

    @field_validator("operator")
    @classmethod
    def validate_operator(cls, v: str) -> str:
        if v not in ALLOWED_OPERATORS:
            raise ValueError(
                f"operator must be one of {sorted(ALLOWED_OPERATORS)}, got {v!r}"
            )
        return v

    @model_validator(mode="after")
    def check_field_and_value(self) -> "RuleDefinition":
        if self.field not in ALLOWED_FEATURE_FIELDS:
            raise ValueError(
                f"field must be one of {sorted(ALLOWED_FEATURE_FIELDS)}, got {self.field!r}"
            )
        if self.operator in RANGE_OPERATORS:
            if not isinstance(self.value, (list, tuple)) or len(self.value) != 2:
                raise ValueError(
                    f"operator {self.operator!r} requires value as [min, max]"
                )
        elif self.operator == "in":
            if not isinstance(self.value, (list, tuple)) or len(self.value) == 0:
                raise ValueError("operator 'in' requires a non-empty list of values")
        elif isinstance(self.value, (list, tuple)):
            raise ValueError(
                f"operator {self.operator!r} requires a single value, not a list"
            )
        return self


class PolicyWeights(BaseModel):
    """Weight of each scoring component. rule + ml must sum to 1.0."""

    rule: float = Field(default=0.4, ge=0.0, le=1.0)
    ml: float = Field(default=0.6, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def check_sum(self) -> "PolicyWeights":
        if self.rule > 0 and self.ml > 0:
            if abs(self.rule + self.ml - 1.0) > 1e-6:
                raise ValueError("weights.rule + weights.ml must equal 1.0")
        return self


class PolicyThresholds(BaseModel):
    """Risk level boundaries. Must be non-decreasing within 0..1."""

    low: float = Field(default=0.25, ge=0.0, le=1.0)
    medium: float = Field(default=0.50, ge=0.0, le=1.0)
    high: float = Field(default=0.75, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def check_ordering(self) -> "PolicyThresholds":
        if not (self.low <= self.medium <= self.high):
            raise ValueError("thresholds must satisfy low <= medium <= high")
        return self


class PolicyConfig(BaseModel):
    """contents of policies.config JSONB."""

    weights: PolicyWeights = Field(default_factory=PolicyWeights)
    thresholds: PolicyThresholds = Field(default_factory=PolicyThresholds)


class PolicyCreate(BaseModel):
    """Body of POST /api/v1/policies (UC-DE-15)."""

    version: str = Field(..., pattern=r"^v\d+(\.\d+)*$", examples=["v1.0"])
    name: Optional[str] = None
    description: Optional[str] = None
    rules: List[RuleDefinition] = Field(..., min_length=1)
    config: PolicyConfig = Field(default_factory=PolicyConfig)

    @field_validator("rules")
    @classmethod
    def check_unique_names(cls, rules: List[RuleDefinition]) -> List[RuleDefinition]:
        names = [r.name for r in rules]
        dupes = {n for n in names if names.count(n) > 1}
        if dupes:
            raise ValueError(f"duplicate rule names: {sorted(dupes)}")
        return rules


class PolicyItem(BaseModel):
    id: UUID
    version: str
    name: Optional[str] = None
    description: Optional[str] = None
    rules: List[RuleDefinition] = []
    config: PolicyConfig = Field(default_factory=PolicyConfig)
    is_active: bool
    created_by: Optional[UUID] = None
    created_at: datetime
    activated_at: Optional[datetime] = None
    deactivated_at: Optional[datetime] = None


class PolicyList(BaseModel):
    policies: List[PolicyItem]
    total: int


# =============================================================================
# F-1 — Policy Create/Edit contract (UC-DE-15)
# =============================================================================
#
# Contract decisions (see docs/DECISIONS-SYSTEM-v3.3.md section 10.5):
#
# 1. ``version`` is IMMUTABLE after creation.  ``risk_assessments.policy_id``
#    points at ``policies.id``, so the rules that produced a historical
#    assessment must never change underneath it.  Changing the rules of a
#    policy that is (or ever was) in service means creating a NEW policy
#    with a NEW version and activating that one.
#
# 2. The write body NEVER carries ``is_active``, ``created_by`` or any
#    timestamp.  ``is_active`` is owned by the activation endpoint, and the
#    audit columns are owned by the server.  ``extra="forbid"`` turns a
#    client that tries to set them into a loud rejection instead of a
#    silently ignored field.
#
# 3. The client MAY send ``rules``/``config`` verbatim (as raw JSON) so that
#    the *canonical* validators in ``app/detection.py`` -- ``validate_rule``
#    and ``resolve_config`` -- stay the single source of truth for what a
#    usable policy is.  Re-validating them with a second, parallel schema
#    would let the two drift apart.  The shapes below therefore only check
#    the *envelope* (types, presence).
# =============================================================================


class ServerOwnedPolicyFields(BaseModel):
    """Fields the server owns.  They must never be set by a client.

    They are DECLARED (rather than left to ``extra="forbid"``) so that the
    endpoint can reject them with an explicit 400 that names the offending
    field, instead of a generic 422 about an unexpected key.  A client that
    sends one of them is told exactly what went wrong.
    """

    is_active: Optional[bool] = Field(
        default=None, description="Server-managed. Must not be provided."
    )
    created_by: Optional[UUID] = Field(
        default=None, description="Server-managed. Must not be provided."
    )
    created_at: Optional[datetime] = Field(
        default=None, description="Server-managed. Must not be provided."
    )
    updated_at: Optional[datetime] = Field(
        default=None, description="Server-managed. Must not be provided."
    )
    activated_at: Optional[datetime] = Field(
        default=None, description="Server-managed. Must not be provided."
    )
    deactivated_at: Optional[datetime] = Field(
        default=None, description="Server-managed. Must not be provided."
    )


#: The exact set of fields a client is not allowed to write.
SERVER_OWNED_POLICY_FIELDS = frozenset({
    "is_active",
    "created_by",
    "created_at",
    "updated_at",
    "activated_at",
    "deactivated_at",
    # M15 governance fields: owned by the lifecycle routes, the migration and
    # the bootstrap -- never by a client.
    "status",
    "status_source",
    "current_revision_id",
    "approved_revision_id",
    "approved_at",
    "superseded_at",
})

#: The fields a client may never set on the review bodies.
SERVER_OWNED_REVIEW_FIELDS = frozenset({
    "reviewed_by_user_id",
    "reviewed_at",
    "decision",
    "revision_content_hash",
    "content_hash",
})


class PolicyCreateRequest(ServerOwnedPolicyFields):
    """Body of ``POST /api/v1/policies``.

    ``rules`` and ``config`` are raw JSON on purpose: the canonical
    validators in ``app/detection.py`` decide whether the policy is usable
    (they are the same validators the activation endpoint applies), so a
    policy that can be created can always be activated.
    """

    model_config = ConfigDict(extra="forbid")

    version: str = Field(..., pattern=r"^v\d+(\.\d+)*$", examples=["v1.0"])
    name: Optional[str] = Field(default=None, max_length=255)
    description: Optional[str] = None
    rules: List[Dict[str, Any]] = Field(..., min_length=1)
    config: Dict[str, Any] = Field(default_factory=dict)


class PolicyUpdateRequest(ServerOwnedPolicyFields):
    """Body of ``PUT /api/v1/policies/{policy_id}``.

    The version is NOT editable.  ``expected_updated_at`` is the optimistic
    concurrency token: the client sends the ``updated_at`` value it last
    read and the server answers 409 when the policy changed in the
    meantime.  Sending it is mandatory, because a blind write cannot
    detect a lost update.

    Only the fields that are actually sent are applied.  A field that is
    omitted keeps its current value, so a client can move one knob
    without resending the whole policy.
    """

    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = Field(default=None, max_length=255)
    description: Optional[str] = None
    rules: Optional[List[Dict[str, Any]]] = None
    config: Optional[Dict[str, Any]] = None
    expected_updated_at: datetime = Field(
        ...,
        description="Optimistic concurrency token: the updated_at the client last read.",
    )


class PolicyDetail(BaseModel):
    """Full representation of a policy, returned by Create/Edit.

    ``updated_at`` is exposed so a client can see when the policy last
    changed; ``PolicyItem`` deliberately stays as it is, because the
    listing endpoint's contract must not change.
    """

    id: UUID
    version: str
    name: Optional[str] = None
    description: Optional[str] = None
    rules: List[Dict[str, Any]] = Field(default_factory=list)
    config: Dict[str, Any] = Field(default_factory=dict)
    is_active: bool
    created_by: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime
    activated_at: Optional[datetime] = None
    deactivated_at: Optional[datetime] = None

    # --- M15 governance (all defaulted, so an existing response stays valid) ---
    status: str = "draft"
    status_source: str = "lifecycle"
    approval_state: str = "never_reviewed"
    approved: bool = False
    pending_review: bool = False
    revision_number: int = 0
    current_revision: Optional[dict] = None
    approved_revision: Optional[dict] = None
    approved_at: Optional[datetime] = None
    superseded_at: Optional[datetime] = None
    comparison_baseline: Optional[dict] = None
    comparison_baseline_changed: bool = False


# =============================================================================
# M15 - Policy Governance request bodies
# =============================================================================


class PolicySubmitRequest(BaseModel):
    """Body of ``POST /api/v1/policies/{policy_id}/submit``."""

    model_config = ConfigDict(extra="forbid")

    change_reason: str = Field(
        ...,
        min_length=1,
        max_length=2000,
        description="Why the content changed. Required, and must not be whitespace-only.",
    )
    expected_updated_at: datetime = Field(
        ...,
        description=(
            "Mandatory content-concurrency token: the policy's updated_at as the client "
            "last read it. The server compares it under the policy row lock and refuses "
            "a stale one with 409. A committed edit always advances it, even a no-op one."
        ),
    )
    current_revision_id: Optional[UUID] = Field(
        default=None,
        description=(
            "Optional additional check: the current revision the client last read. "
            "When supplied, the server refuses a stale one with 409."
        ),
    )
    # Server-owned: declared so the client gets an error that NAMES the field.
    content_hash: Optional[str] = Field(default=None, description="Server-managed. Must not be provided.")
    validation_evidence: Optional[dict] = Field(default=None, description="Server-managed. Must not be provided.")
    revision_number: Optional[int] = Field(default=None, description="Server-managed. Must not be provided.")
    submitted_by_user_id: Optional[UUID] = Field(default=None, description="Server-managed. Must not be provided.")
    submitted_at: Optional[datetime] = Field(default=None, description="Server-managed. Must not be provided.")
    comparison_baseline_policy_id: Optional[UUID] = Field(default=None, description="Server-managed. Must not be provided.")


class PolicyReviewRequest(BaseModel):
    """Body of the approve / request-changes routes."""

    model_config = ConfigDict(extra="forbid")

    expected_revision_id: UUID = Field(
        ..., description="The revision the reviewer read. The server refuses a stale one."
    )
    review_comment: Optional[str] = Field(
        default=None, max_length=4000,
        description="Required for a request-changes; must not be whitespace-only.",
    )
    # Server-owned: declared so the client gets an error that NAMES the field.
    reviewed_by_user_id: Optional[UUID] = Field(default=None, description="Server-managed. Must not be provided.")
    reviewed_at: Optional[datetime] = Field(default=None, description="Server-managed. Must not be provided.")
    decision: Optional[str] = Field(default=None, description="Server-managed. Must not be provided.")
    revision_content_hash: Optional[str] = Field(default=None, description="Server-managed. Must not be provided.")
    content_hash: Optional[str] = Field(default=None, description="Server-managed. Must not be provided.")


class PolicyActivateRequest(BaseModel):
    """Body of ``POST /api/v1/policies/{policy_id}/activate``."""

    model_config = ConfigDict(extra="forbid")

    expected_revision_id: UUID = Field(
        ..., description="The exact approved revision to activate."
    )
    # Server-owned: declared so the client gets an error that NAMES the field.
    status: Optional[str] = Field(default=None, description="Server-managed. Must not be provided.")
    is_active: Optional[bool] = Field(default=None, description="Server-managed. Must not be provided.")
    activated_at: Optional[datetime] = Field(default=None, description="Server-managed. Must not be provided.")
    approved_revision_id: Optional[UUID] = Field(default=None, description="Server-managed. Must not be provided.")
    content_hash: Optional[str] = Field(default=None, description="Server-managed. Must not be provided.")


# =============================================================================
# SOC Alert schemas
# =============================================================================

class AlertStatus(str, Enum):
    OPEN = "open"
    ACKNOWLEDGED = "acknowledged"
    RESOLVED = "resolved"
    FALSE_POSITIVE = "false_positive"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class LoginAttemptSummary(BaseModel):
    id: UUID
    event_id: UUID
    timestamp: datetime
    outcome: str
    username_attempted: Optional[str] = None
    ip_address: Optional[str] = None
    user_agent: Optional[str] = None
    mfa_used: bool = False
    risk_level: Optional[RiskLevel] = None


class RiskAssessmentSummary(BaseModel):
    rule_score: Optional[float] = None
    ml_score: Optional[float] = None
    combined_score: Optional[float] = None
    ml_status: Optional[str] = None
    ml_model_version: Optional[str] = None
    risk_level: Optional[RiskLevel] = None
    decision: Optional[str] = None


class AlertItem(BaseModel):
    id: UUID
    login_attempt_id: UUID
    status: AlertStatus
    risk_level: Optional[RiskLevel] = None
    detection_reason: Optional[str] = None
    detection_scores: Optional[dict] = None
    assigned_to_id: Optional[UUID] = None
    resolved_by_id: Optional[UUID] = None
    resolved_at: Optional[datetime] = None
    resolution: Optional[str] = None
    notes: Optional[str] = None
    created_at: datetime
    # Nested data
    login_attempt: Optional[LoginAttemptSummary] = None
    risk_assessment: Optional[RiskAssessmentSummary] = None


class AlertList(BaseModel):
    alerts: List[AlertItem]
    total: int
    page: int
    limit: int


class AlertFilter(BaseModel):
    status: Optional[AlertStatus] = None
    risk_level: Optional[RiskLevel] = None
    assigned_to_id: Optional[UUID] = None


class AlertTimelineItem(BaseModel):
    id: UUID
    alert_id: UUID
    event_type: str
    actor_id: Optional[UUID] = None
    actor_type: str = "user"
    old_value: Optional[str] = None
    new_value: Optional[str] = None
    comment: Optional[str] = None
    ip_address: Optional[str] = None
    created_at: datetime


class AlertTimelineList(BaseModel):
    timeline: List[AlertTimelineItem]
    total: int


class AlertNoteRequest(BaseModel):
    comment: str = Field(..., min_length=1, max_length=2000)


class AlertAssignRequest(BaseModel):
    assigned_to_id: UUID
    comment: Optional[str] = None


class AlertAcknowledgeRequest(BaseModel):
    notes: Optional[str] = None


class AlertResolveRequest(BaseModel):
    resolution: str = Field(
        ...,
        pattern=r"^(true_attack|false_positive|benign_true_positive|insufficient_evidence)$",
        description="One of: true_attack, false_positive, benign_true_positive, insufficient_evidence",
    )
    notes: Optional[str] = None


class AlertEscalateRequest(BaseModel):
    reason: str = Field(..., min_length=1)
    escalate_to_id: Optional[UUID] = None
    notes: Optional[str] = None


# =============================================================================
# Detection engine internal schemas
# API paths: /api/v1/internal/*  (see DECISIONS section 5)
# =============================================================================

class LoginEventRequest(BaseModel):
    """Body of POST /api/v1/internal/login-events (UC-DE-01).

    Sent by core-app's outbox poller, originating from the core-db
    outbox_events table.

    The model is STRICT (``extra="forbid"``): a misspelled field such as
    ``device_fingerprint_typo`` must be rejected loudly instead of being
    silently dropped.  Silently ignoring it would degrade the
    fingerprint-first device-novelty logic back to the User-Agent proxy
    without any visible error.
    """

    model_config = ConfigDict(extra="forbid")

    event_id: UUID = Field(..., description="Idempotency key from core-app")
    username_attempted: str = Field(..., min_length=1, max_length=50)
    user_id: Optional[UUID] = None
    outcome: str = Field(
        ...,
        # Must stay in sync with the CHECK constraint on
        # login_attempts.outcome in infra/postgres/schema-detection-v3.3.sql
        pattern=r"^(success|failure|mfa_required|mfa_success|mfa_failed|blocked|locked|rate_limited)$",
    )
    ip_address: Optional[str] = None
    user_agent: Optional[str] = None
    mfa_used: bool = False
    timestamp: datetime
    request_id: Optional[UUID] = None
    # Optional device fingerprint (SHA-256 hex digest of the canonical
    # header-derived fingerprint material).  Nullable and backward
    # compatible: an event sent by an older Core has no fingerprint and the
    # Detection Engine falls back to the User-Agent proxy for device
    # novelty.  Never carries raw header values or browser secrets.
    device_fingerprint: Optional[str] = Field(
        default=None,
        max_length=128,
        description="Optional SHA-256 device fingerprint; enables fingerprint-first new_device",
    )
    # Optional pre-computed features; if omitted the engine builds them
    features: Optional[Dict[str, Any]] = None


class LoginEventResponse(BaseModel):
    """Response of POST /api/v1/internal/login-events - returns 202 Accepted."""

    status: str = "accepted"
    event_id: UUID
    login_attempt_id: UUID
    processing: str = "pending"


class LoginAttemptStatusResponse(BaseModel):
    """Response of GET /api/v1/internal/login-attempts/{id}."""

    login_attempt_id: UUID
    status: str = Field(..., description="pending | processed | failed")
    risk_level: Optional[RiskLevel] = None
    decision: Optional[str] = None
    alert_id: Optional[UUID] = None


class DetectionFeatureVector(BaseModel):
    """The 6 features a rule may reference (UC-DE-02)."""

    hour_of_day: Optional[int] = Field(default=None, ge=0, le=23)
    fail_count_24h: Optional[int] = Field(default=None, ge=0)
    ip_change_rate_7d: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    new_device: Optional[bool] = None
    average_login_interval_seconds: Optional[int] = Field(default=None, ge=0)
    deviation_score: Optional[float] = Field(default=None, ge=0.0, le=1.0)


class RuleHit(BaseModel):
    """One evaluated rule. score_contribution values sum to rule_score."""

    rule_name: str
    rule_id: Optional[UUID] = None
    triggered: bool
    score: float = Field(..., ge=0.0, le=1.0, description="Rule's configured score")
    weight: float = Field(..., ge=0.0, le=1.0, description="Rule's configured weight")
    score_contribution: float = Field(
        ..., ge=0.0, le=1.0,
        description="score * weight / total_weight; sums exactly to rule_score",
    )
    reason: Optional[str] = None


class DetectionResponse(BaseModel):
    """Result of evaluating one login attempt (formula: DECISIONS section 2)."""

    rule_score: float = Field(..., ge=0.0, le=1.0)
    ml_score: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    combined_score: float = Field(..., ge=0.0, le=1.0)
    ml_status: str = Field(default="unavailable", description="success | unavailable | error")
    ml_model_version: Optional[str] = None
    ml_reason_codes: List[str] = []
    risk_level: RiskLevel
    decision: str = Field(..., description="allow | challenge | block")
    rule_hits: List[RuleHit] = []
    alert_id: Optional[UUID] = None


class MlScoreRequest(BaseModel):
    """Body of POST /api/v1/internal/ml/score sent to ML Service (UC-DE-03)."""

    request_id: UUID
    features: DetectionFeatureVector


class MlScoreResponse(BaseModel):
    """ML Service response. Field name is fixed by the ML team API contract."""

    normalized_anomaly_score: float = Field(..., ge=0.0, le=1.0)
    is_anomaly: bool = False
    model_version: Optional[str] = None
    reason_codes: List[str] = []
    model_status: str = "ready"


class SecurityAction(str, Enum):
    REQUIRE_MFA = "REQUIRE_MFA"
    REVOKE_SESSIONS = "REVOKE_SESSIONS"
    LOCK_USER = "LOCK_USER"
    FORCE_LOGOUT = "FORCE_LOGOUT"


class ActionRequest(BaseModel):
    """Body of POST /api/v1/internal/actions (UC-DE-07)."""

    action: SecurityAction
    target_user_id: UUID
    reason: str = Field(..., min_length=1)
    alert_id: Optional[UUID] = None
    severity: Optional[RiskLevel] = None
    idempotency_key: Optional[str] = None
    #: When the detection engine observed the risky event.  Recorded in the
    #: Core audit trail so the enforcement time and the detection time can
    #: be compared.
    detected_at: Optional[datetime] = None


class ActionResponse(BaseModel):
    status: str = "applied"
    action: SecurityAction
    target_user_id: UUID
    details: Optional[dict] = None


# =============================================================================
# Token / JWT schemas (for internal use)
# =============================================================================

class TokenPayload(BaseModel):
    sub: str  # user_id
    username: str
    roles: List[str]
    session_id: Optional[UUID] = None
    jti: Optional[str] = None
    exp: Optional[int] = None
    iat: Optional[int] = None
    type: str = "access"  # 'access' | 'refresh'
