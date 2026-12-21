-- =============================================================================
-- Sentinel Auth - Detection Engine Database Schema v3.4
-- Detection Engine has its own database
--
-- Version: 3.4
-- Date: 2026-12-08
-- Updated: 2026-12-08 (M15 policy governance: lifecycle, revisions, reviews)
-- Based on: v3.3 (unchanged below) + M15 Policy Governance
-- Canonical decisions: docs/DECISIONS-DETECTION-v3.3.md
--                      docs/v3.4/M15/03-database-and-migration.md
--
-- The v3.3 schema (``schema-detection-v3.3.sql``) is the HISTORICAL baseline
-- and is preserved byte-identical.  This file is the FRESH-INSTALL path for
-- v3.4 and must converge with the upgrade path,
-- ``infra/postgres/migrations/v3.4/002-policy-governance.sql``.
-- =============================================================================

-- =============================================================================
-- EXTENSIONS
-- =============================================================================

CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- =============================================================================
-- HELPER FUNCTIONS
-- =============================================================================

CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

-- =============================================================================
-- POLICIES (Detection Rules with JSONB Storage)
-- =============================================================================

CREATE TABLE IF NOT EXISTS policies (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    version             TEXT NOT NULL UNIQUE,
    name                TEXT,
    description         TEXT,
    rules               JSONB NOT NULL DEFAULT '[]',
    /*
    CANONICAL rule structure - see docs/DECISIONS-DETECTION-v3.3.md section 1
    7 required fields per rule: name, field, operator, value, weight, score, enabled

    [
        {
            "name": "unusual_hour",          // unique within policy
            "field": "hour_of_day",          // one of the 6 features (UC-DE-02)
            "operator": "not_between",       // == != > >= < <= in between not_between
            "value": [7, 22],                // number | bool | [min,max] | [allowed...]
            "weight": 0.30,                  // 0..1, confidence of the rule
            "score": 0.80,                   // 0..1, severity when triggered
            "enabled": true,
            "description": "Login outside 07:00-22:59 local time"
        },
        {
            "name": "multiple_failures",
            "field": "fail_count_24h",
            "operator": ">=",
            "value": 3,
            "weight": 0.40,
            "score": 0.90,
            "enabled": true,
            "description": "3 or more failed attempts in the last 24h"
        }
    ]

    Valid "field" values (exactly these 6):
      hour_of_day, fail_count_24h, ip_change_rate_7d,
      new_device, average_login_interval_seconds, deviation_score

    An unknown "field" must NOT raise: skip the rule, exclude it from the
    normalization denominator, and log reason="unknown_feature".
    */
    config              JSONB NOT NULL DEFAULT '{}',
    /*
    CANONICAL config structure - see docs/DECISIONS-DETECTION-v3.3.md section 3
    {
        "weights": {"rule": 0.4, "ml": 0.6},        // rule + ml must sum to 1.0
        "thresholds": {"low": 0.25, "medium": 0.5, "high": 0.75}  // must be non-decreasing
    }
    Invalid config must NOT raise: log reason="invalid_thresholds" and
    fall back to these defaults.
    */
    is_active           BOOLEAN NOT NULL DEFAULT FALSE,
    created_by          UUID,  -- Reference to users.id in core-db
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    activated_at        TIMESTAMPTZ,
    deactivated_at     TIMESTAMPTZ,
    -- M15 policy governance (v3.4).  Declared inline so this fresh-install
    -- schema matches the ORM exactly; the upgrade path adds them with ALTER.
    -- status is the governance view, is_active the runtime view, and
    -- chk_policies_status_active keeps them in agreement.
    status                 TEXT NOT NULL DEFAULT 'draft',
    -- lifecycle | legacy_active | bootstrap -- server-owned provenance.
    status_source          TEXT NOT NULL DEFAULT 'lifecycle',
    current_revision_id    UUID,
    approved_revision_id   UUID,
    approved_at            TIMESTAMPTZ,
    superseded_at          TIMESTAMPTZ,

    -- NOTE: Single-active policy enforcement is handled at the application level
    -- (see activate_policy() in app/policy_governance.py). PostgreSQL partial
    -- unique index below provides a DB-level safety net against concurrent
    -- activation.
    CONSTRAINT chk_policies_status CHECK (status IN (
        'draft', 'pending_review', 'changes_requested',
        'approved', 'active', 'superseded')),
    CONSTRAINT chk_policies_status_source CHECK (status_source IN (
        'lifecycle', 'legacy_active', 'bootstrap')),
    CONSTRAINT chk_policies_status_active CHECK ((status = 'active') = is_active),
    CONSTRAINT chk_policies_approved_revision CHECK (
        (status = 'approved' AND approved_revision_id IS NOT NULL AND approved_at IS NOT NULL)
     OR (status <> 'approved' AND approved_revision_id IS NULL AND approved_at IS NULL))
);

-- Partial unique index: only ONE policy can have is_active = TRUE at any time.
-- This is safe for concurrent inserts/updates because PostgreSQL will serialize
-- the competing transactions and reject all but the first to commit.
CREATE UNIQUE INDEX idx_policies_single_active
    ON policies ((1))
    WHERE is_active = TRUE;

CREATE TRIGGER trg_policies_updated_at
    BEFORE UPDATE ON policies
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE INDEX idx_policies_version ON policies(version);
CREATE INDEX idx_policies_active ON policies(is_active) WHERE is_active = TRUE;
CREATE INDEX idx_policies_created_by ON policies(created_by);

-- =============================================================================
-- M15 POLICY GOVERNANCE (v3.4)
-- =============================================================================
--
-- The lifecycle, the immutable revisions and the independent review.
-- See docs/v3.4/M15/03-database-and-migration.md and 02-state-machine-and-rbac.md.
--
-- Invariants enforced at the database level (Leader decision B-03):
--   * status is NOT NULL and one of the six lifecycle states;
--   * (status = 'active') = is_active   -- the runtime view and the
--     governance view cannot disagree;
--   * idx_policies_single_active is preserved unchanged (exactly one active);
--   * a revision number is unique within a policy;
--   * a submitted revision receives at most one final review decision.
--
-- Immutability (Leader decision B-04): there are NO immutability triggers.
-- It rests on the absence of UPDATE/DELETE application paths, the
-- ON DELETE RESTRICT references, the UNIQUE (revision_id) and the CHECK
-- constraints.  A privileged direct-SQL actor can still mutate rows; that
-- limitation is documented (M15-F-11).

CREATE TABLE IF NOT EXISTS policy_revisions (
    id                            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    policy_id                     UUID NOT NULL REFERENCES policies(id) ON DELETE RESTRICT,
    revision_number               INTEGER NOT NULL,
    content_snapshot              JSONB NOT NULL,
    content_hash                  TEXT NOT NULL,
    change_reason                 TEXT NOT NULL,
    validation_evidence           JSONB NOT NULL DEFAULT '{}'::jsonb,
    -- Logical reference to users.id in core-db (no cross-database FK).
    submitted_by_user_id          UUID NOT NULL,
    submitted_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    comparison_baseline_policy_id UUID,
    CONSTRAINT uq_policy_revisions_number UNIQUE (policy_id, revision_number),
    CONSTRAINT chk_policy_revisions_number_positive CHECK (revision_number >= 1),
    CONSTRAINT chk_policy_revisions_change_reason CHECK (btrim(change_reason) <> '')
);

CREATE TABLE IF NOT EXISTS policy_reviews (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    revision_id           UUID NOT NULL REFERENCES policy_revisions(id) ON DELETE RESTRICT,
    policy_id             UUID NOT NULL REFERENCES policies(id) ON DELETE RESTRICT,
    -- Logical reference to users.id in core-db (no cross-database FK).
    reviewed_by_user_id   UUID NOT NULL,
    decision              TEXT NOT NULL,
    review_comment        TEXT,
    reviewed_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    revision_content_hash TEXT NOT NULL,
    CONSTRAINT uq_policy_reviews_revision UNIQUE (revision_id),
    CONSTRAINT chk_policy_reviews_decision
        CHECK (decision IN ('approved', 'changes_requested')),
    CONSTRAINT chk_policy_reviews_comment
        CHECK (decision <> 'changes_requested'
               OR (review_comment IS NOT NULL AND btrim(review_comment) <> ''))
);

CREATE TABLE IF NOT EXISTS policy_governance_events (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    policy_id      UUID NOT NULL REFERENCES policies(id) ON DELETE RESTRICT,
    revision_id    UUID REFERENCES policy_revisions(id) ON DELETE RESTRICT,
    actor_user_id  UUID NOT NULL,
    actor_role     TEXT NOT NULL,
    event_type     TEXT NOT NULL,
    previous_state TEXT,
    new_state      TEXT,
    content_hash   TEXT,
    details        JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT chk_policy_governance_events_type CHECK (event_type IN (
        'policy.created',
        'policy.edited',
        'policy.submitted',
        'policy.approved',
        'policy.changes_requested',
        'policy.approval_invalidated',
        'policy.activated',
        'policy.superseded'
    ))
);

CREATE INDEX IF NOT EXISTS idx_policy_revisions_policy
    ON policy_revisions (policy_id, revision_number DESC);
CREATE INDEX IF NOT EXISTS idx_policy_reviews_policy
    ON policy_reviews (policy_id, reviewed_at DESC);
CREATE INDEX IF NOT EXISTS idx_policy_reviews_revision
    ON policy_reviews (revision_id);
CREATE INDEX IF NOT EXISTS idx_policy_governance_events_policy
    ON policy_governance_events (policy_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_policy_governance_events_correlation
    ON policy_governance_events ((details->>'correlation_id'))
    WHERE details ? 'correlation_id';

-- =============================================================================
-- LOGIN ATTEMPTS (All login events from core-app)
-- =============================================================================

CREATE TABLE IF NOT EXISTS login_attempts (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id              UUID NOT NULL UNIQUE,  -- Idempotency key from core-app
    user_id               UUID,  -- NULL if login failed
    username_attempted    TEXT,
    outcome               TEXT NOT NULL
                            CHECK (outcome IN (
                                'success', 'failure', 'mfa_required',
                                'mfa_success', 'mfa_failed', 'blocked', 'locked', 'rate_limited'
                            )),
    mfa_used              BOOLEAN NOT NULL DEFAULT FALSE,
    ip_address            INET,
    user_agent            TEXT,
    -- Optional device fingerprint (hashed representation) sent by core-app.
    -- NULL for events produced by an older Core; the Detection Engine then
    -- falls back to the User-Agent proxy for device novelty.
    -- No cross-database foreign key: a fingerprint is not a Core-DB row.
    device_fingerprint    TEXT,
    timestamp             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    status                TEXT NOT NULL DEFAULT 'pending'
                            CHECK (status IN ('pending', 'processed', 'failed')),
    policy_id             UUID REFERENCES policies(id) ON DELETE SET NULL,
    request_id            UUID NOT NULL DEFAULT gen_random_uuid(),
    primary_alert_id      UUID,  -- FK added after alerts table
    risk_level            TEXT CHECK (risk_level IN ('low', 'medium', 'high', 'critical')),
    detection_decision    TEXT CHECK (detection_decision IN ('allow', 'challenge', 'block')),
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TRIGGER trg_login_attempts_updated_at
    BEFORE UPDATE ON login_attempts
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE INDEX idx_login_attempts_event_id ON login_attempts(event_id);
CREATE INDEX idx_login_attempts_user_id ON login_attempts(user_id);
CREATE INDEX idx_login_attempts_timestamp ON login_attempts(timestamp);
CREATE INDEX idx_login_attempts_outcome ON login_attempts(outcome);
CREATE INDEX idx_login_attempts_risk_level ON login_attempts(risk_level);
CREATE INDEX idx_login_attempts_request_id ON login_attempts(request_id);
CREATE INDEX idx_login_attempts_username ON login_attempts(username_attempted);
CREATE INDEX idx_login_attempts_ip ON login_attempts(ip_address);
CREATE INDEX idx_login_attempts_policy ON login_attempts(policy_id);
CREATE INDEX idx_login_attempts_status ON login_attempts(status);
CREATE INDEX idx_login_attempts_device_fingerprint ON login_attempts(device_fingerprint);

-- =============================================================================
-- RISK ASSESSMENTS (Per Login Attempt - 1:1)
-- =============================================================================

CREATE TABLE IF NOT EXISTS risk_assessments (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    login_attempt_id   UUID NOT NULL REFERENCES login_attempts(id) ON DELETE CASCADE,
    policy_id          UUID REFERENCES policies(id) ON DELETE SET NULL,
    rule_score         NUMERIC(5,4),
    ml_score           NUMERIC(5,4),
    combined_score     NUMERIC(5,4),
    ml_status          TEXT CHECK (ml_status IN ('success', 'unavailable', 'error')),
    ml_model_version  TEXT,
    rule_hits          JSONB,
    ml_reason_codes    JSONB,
    ml_features_used   JSONB,
    risk_level         TEXT CHECK (risk_level IN ('low', 'medium', 'high', 'critical')),
    decision           TEXT CHECK (decision IN ('allow', 'challenge', 'block')),
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),

    CONSTRAINT uq_risk_assessment_login UNIQUE (login_attempt_id)
);

CREATE INDEX idx_risk_assessments_login ON risk_assessments(login_attempt_id);
CREATE INDEX idx_risk_assessments_risk_level ON risk_assessments(risk_level);
CREATE INDEX idx_risk_assessments_policy ON risk_assessments(policy_id);
CREATE INDEX idx_risk_assessments_ml_status ON risk_assessments(ml_status);

-- =============================================================================
-- DETECTION LOGS (Detailed Audit Trail)
-- =============================================================================

CREATE TABLE IF NOT EXISTS detection_logs (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    login_attempt_id    UUID REFERENCES login_attempts(id) ON DELETE SET NULL,
    request_id          UUID,
    stage               TEXT NOT NULL
                            CHECK (stage IN ('rule_evaluation', 'ml_call', 'scoring', 'action_sent')),
    stage_detail        TEXT,
    rule_id             UUID,
    rule_name           TEXT,
    triggered           BOOLEAN,
    score_contribution  NUMERIC(5,4),
    decision            TEXT CHECK (decision IN ('allow', 'challenge', 'block')),
    reason              TEXT,
    details             JSONB,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_detection_logs_login ON detection_logs(login_attempt_id);
CREATE INDEX idx_detection_logs_stage ON detection_logs(stage);
CREATE INDEX idx_detection_logs_request ON detection_logs(request_id);
CREATE INDEX idx_detection_logs_decision ON detection_logs(decision);
CREATE INDEX idx_detection_logs_triggered ON detection_logs(triggered) WHERE triggered = TRUE;

-- =============================================================================
-- SOC ANALYSTS (Linked to users in core-db)
-- =============================================================================

CREATE TABLE IF NOT EXISTS soc_analysts (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id         UUID NOT NULL UNIQUE,  -- Reference to users.id in core-db
    display_name    TEXT,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    max_alerts      INTEGER NOT NULL DEFAULT 50,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TRIGGER trg_soc_analysts_updated_at
    BEFORE UPDATE ON soc_analysts
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE INDEX idx_soc_analysts_user ON soc_analysts(user_id);
CREATE INDEX idx_soc_analysts_active ON soc_analysts(is_active);

-- =============================================================================
-- ALERTS (SOC Workflow)
-- =============================================================================

CREATE TABLE IF NOT EXISTS alerts (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    login_attempt_id   UUID NOT NULL REFERENCES login_attempts(id) ON DELETE CASCADE,
    policy_id          UUID REFERENCES policies(id) ON DELETE SET NULL,
    request_id         UUID,
    status             TEXT NOT NULL DEFAULT 'open'
                        CONSTRAINT chk_alerts_status
                        CHECK (status IN ('open', 'acknowledged', 'in_progress',
                                          'pending_review', 'reopened',
                                          'resolved', 'false_positive')),
    risk_level         TEXT CHECK (risk_level IN ('low', 'medium', 'high', 'critical')),
    detection_reason   TEXT,
    detection_scores   JSONB,
    assigned_to_id     UUID REFERENCES soc_analysts(id) ON DELETE SET NULL,
    -- M16: the SOC reference of the analyst who did the work.  Historical
    -- for legacy closures; set from the approved investigation on new ones.
    resolved_by_id     UUID REFERENCES soc_analysts(id) ON DELETE SET NULL,
    resolved_at        TIMESTAMPTZ,
    resolution         TEXT,
    -- M16 investigation governance pointers and closure metadata.
    -- current_investigation_id is the FK added after alert_investigations
    -- exists (the two tables reference each other).
    current_investigation_id UUID,
    investigation_round INTEGER NOT NULL DEFAULT 0,
    -- cross-context: references users.id in core-db (the Manager).  It is
    -- NOT a soc_analysts FK and NOT a cross-database foreign key.
    closed_by_manager_id UUID,
    closed_at          TIMESTAMPTZ,
    notes              TEXT,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CHECK (investigation_round >= 0),
    -- M16 closure consistency: governed closure = Manager AND timestamp;
    -- legacy closure = neither (see migration 003).
    CONSTRAINT chk_alerts_closure_pair
        CHECK ((closed_by_manager_id IS NULL) = (closed_at IS NULL)),
    CONSTRAINT chk_alerts_closure_terminal
        CHECK (closed_at IS NULL OR status IN ('resolved', 'false_positive'))
);

CREATE TRIGGER trg_alerts_updated_at
    BEFORE UPDATE ON alerts
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE INDEX idx_alerts_login_attempt ON alerts(login_attempt_id);
CREATE INDEX idx_alerts_status ON alerts(status);
CREATE INDEX idx_alerts_risk_level ON alerts(risk_level);
CREATE INDEX idx_alerts_assigned_to ON alerts(assigned_to_id);
CREATE INDEX idx_alerts_resolved_by ON alerts(resolved_by_id);
CREATE INDEX idx_alerts_created ON alerts(created_at);
CREATE INDEX idx_alerts_policy ON alerts(policy_id);

-- Add FK from login_attempts to alerts (primary_alert_id)
ALTER TABLE login_attempts
    ADD CONSTRAINT fk_login_attempt_primary_alert
    FOREIGN KEY (primary_alert_id) REFERENCES alerts(id) ON DELETE SET NULL;

-- =============================================================================
-- ALERT TIMELINE (SOC Action Audit Trail)
-- =============================================================================

CREATE TABLE IF NOT EXISTS alert_timeline (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    alert_id        UUID NOT NULL REFERENCES alerts(id) ON DELETE CASCADE,
    event_type      TEXT NOT NULL CONSTRAINT chk_alert_timeline_event_type CHECK (event_type IN (
                        'created', 'acknowledged', 'assigned', 'unassigned',
                        'escalated', 'note_added', 'status_changed', 'resolved', 'false_positive',
                        -- M16 investigation governance (server-owned)
                        'investigation_started', 'investigation_submitted',
                        'investigation_approved', 'reinvestigation_requested',
                        'action_attempted', 'action_applied', 'action_refused',
                        'action_failed', 'action_unknown'
                    )),
    actor_id        UUID,  -- Reference to users.id in core-db
    actor_type      TEXT NOT NULL CHECK (actor_type IN ('user', 'system')),
    old_value       TEXT,
    new_value       TEXT,
    comment         TEXT,
    ip_address      INET,
    -- M16: optional correlation to the governed investigation / review and
    -- the protective-operation identity.  Server-owned, never client set.
    investigation_id UUID,
    review_id        UUID,
    operation_id     TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_alert_timeline_alert ON alert_timeline(alert_id);
CREATE INDEX idx_alert_timeline_created ON alert_timeline(created_at);
CREATE INDEX idx_alert_timeline_actor ON alert_timeline(actor_id);
CREATE INDEX idx_alert_timeline_event_type ON alert_timeline(event_type);
CREATE INDEX idx_alert_timeline_investigation ON alert_timeline(investigation_id);

-- M16 operation identity (F-M16-01): ONE protective-operation registration per
-- (alert, operation_id).  The ATTEMPTED event is the registration and is
-- inserted first, so a concurrent duplicate delivery loses this unique insert
-- instead of enforcing the action twice.  Partial: only the registration event
-- is constrained, so the later applied/refused/failed/unknown evidence for the
-- same operation is still recorded.
CREATE UNIQUE INDEX IF NOT EXISTS uq_alert_timeline_operation
    ON alert_timeline(alert_id, operation_id)
    WHERE operation_id IS NOT NULL AND event_type = 'action_attempted';

-- =============================================================================
-- ALERT INVESTIGATIONS (M16 - immutable SOC submissions)
-- =============================================================================
-- One row per investigation ROUND of an alert.  A submitted row is immutable:
-- the application never UPDATEs or DELETEs it (no trigger - Leader decision:
-- no database immutability triggers unless separately authorized).
--
-- assigned_soc_id / submitted_by_user_id / subject_user_id are CORE account
-- ids (users.id) resolved server-side from the authentication context.  Only
-- the SOC analyst PROFILE (soc_analyst_id) is a soc_analysts FK.

CREATE TABLE IF NOT EXISTS alert_investigations (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    alert_id              UUID NOT NULL REFERENCES alerts(id) ON DELETE CASCADE,
    round_number          INTEGER NOT NULL CHECK (round_number >= 1),
    -- soc_analysts.id profile of the assignee at submission time
    soc_analyst_id        UUID REFERENCES soc_analysts(id) ON DELETE SET NULL,
    -- cross-context users.id (core-db)
    assigned_soc_id       UUID NOT NULL,
    submitted_by_user_id  UUID NOT NULL,
    subject_user_id       UUID,
    subject_username      TEXT,
    summary               TEXT NOT NULL CHECK (length(trim(summary)) > 0),
    reasoning             TEXT NOT NULL CHECK (length(trim(reasoning)) > 0),
    evidence_snapshot     JSONB NOT NULL DEFAULT '{}'::jsonb,
    actions_taken         JSONB NOT NULL DEFAULT '[]'::jsonb,
    no_action_rationale   TEXT,
    proposed_conclusion   TEXT NOT NULL CHECK (proposed_conclusion IN (
                              'confirmed_attack', 'false_positive', 'insufficient_evidence'
                          )),
    submitted_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_alert_investigations_round UNIQUE (alert_id, round_number)
);

CREATE INDEX idx_alert_investigations_alert ON alert_investigations(alert_id, round_number);
CREATE INDEX idx_alert_investigations_submitter ON alert_investigations(submitted_by_user_id);
CREATE INDEX idx_alert_investigations_assignee ON alert_investigations(assigned_soc_id);

-- =============================================================================
-- ALERT REVIEWS (M16 - immutable independent Manager decisions)
-- =============================================================================
-- At most ONE final review per submitted investigation (unique on
-- investigation_id).  reviewed_by_user_id is a CORE users.id; it is never a
-- soc_analysts FK.

CREATE TABLE IF NOT EXISTS alert_reviews (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    investigation_id        UUID NOT NULL REFERENCES alert_investigations(id) ON DELETE CASCADE,
    alert_id                UUID NOT NULL REFERENCES alerts(id) ON DELETE CASCADE,
    reviewed_by_user_id     UUID NOT NULL,
    decision                TEXT NOT NULL CHECK (decision IN (
                                'approved', 'request_reinvestigation'
                            )),
    approved_conclusion     TEXT CHECK (approved_conclusion IN (
                                'confirmed_attack', 'false_positive', 'insufficient_evidence'
                            )),
    review_comment          TEXT,
    residual_risk_accepted  BOOLEAN NOT NULL DEFAULT FALSE,
    reviewed_at             TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_alert_reviews_investigation UNIQUE (investigation_id),
    CHECK (decision <> 'approved' OR approved_conclusion IS NOT NULL),
    CHECK (decision <> 'request_reinvestigation'
           OR (review_comment IS NOT NULL AND length(trim(review_comment)) > 0)),
    CHECK (residual_risk_accepted = FALSE OR decision = 'approved')
);

CREATE INDEX idx_alert_reviews_investigation ON alert_reviews(investigation_id);
CREATE INDEX idx_alert_reviews_alert ON alert_reviews(alert_id, reviewed_at);
CREATE INDEX idx_alert_reviews_reviewer ON alert_reviews(reviewed_by_user_id);

-- The mutual reference alerts <-> alert_investigations, added once both exist.
ALTER TABLE alerts
    ADD CONSTRAINT fk_alerts_current_investigation
    FOREIGN KEY (current_investigation_id) REFERENCES alert_investigations(id) ON DELETE SET NULL;

CREATE INDEX idx_alerts_current_investigation ON alerts(current_investigation_id);
CREATE INDEX idx_alerts_closed_by_manager ON alerts(closed_by_manager_id);

-- =============================================================================
-- ALERT ACTION OPERATIONS (M16-R3 - durable lease & fencing-token claim)
-- =============================================================================
-- Owns the execution lease and final outcome of each logical protective-action
-- operation keyed by (alert_id, operation_id).  Separating mutable claim state
-- from the append-only alert_timeline keeps the audit trail immutable while
-- preventing concurrent duplicate retries and stale-worker regressions:
--
--   * claim_token is monotonic (BIGINT) and increments on every claim takeover;
--   * finalize updates conditionally WHERE claim_token = :token AND owner_id =
--     :owner AND state = 'in_progress', so a stale worker never overwrites a
--     terminal state or emits a duplicate action_applied timeline event;
--   * no Detection row lock is held across the Core HTTP call.

CREATE TABLE IF NOT EXISTS alert_action_operations (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    alert_id          UUID NOT NULL REFERENCES alerts(id) ON DELETE CASCADE,
    operation_id      TEXT NOT NULL,
    action            TEXT NOT NULL,
    target_user_id    UUID NOT NULL,
    request_hash      TEXT NOT NULL,
    state             TEXT NOT NULL,
    claim_token       BIGINT NOT NULL DEFAULT 1,
    owner_id          TEXT,
    lease_expires_at  TIMESTAMPTZ,
    refusal_reason    TEXT,
    refusal_detail    TEXT,
    response_status   TEXT,
    result_details    JSONB,
    error_detail      TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    completed_at      TIMESTAMPTZ,
    CONSTRAINT uq_alert_action_operations_key UNIQUE (alert_id, operation_id),
    CONSTRAINT chk_alert_action_operations_action CHECK (
        action IN ('REQUIRE_MFA', 'REVOKE_SESSIONS', 'LOCK_USER', 'FORCE_LOGOUT')
    ),
    CONSTRAINT chk_alert_action_operations_state CHECK (
        state IN ('in_progress', 'applied', 'refused', 'failed', 'unknown')
    ),
    CONSTRAINT chk_alert_action_operations_claim_token CHECK (claim_token >= 1),
    CONSTRAINT chk_alert_action_operations_lease CHECK (
        (state = 'in_progress' AND lease_expires_at IS NOT NULL AND owner_id IS NOT NULL)
        OR state <> 'in_progress'
    )
);

CREATE TRIGGER trg_alert_action_operations_updated_at
    BEFORE UPDATE ON alert_action_operations
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE INDEX idx_alert_action_operations_alert
    ON alert_action_operations(alert_id, created_at);
CREATE INDEX idx_alert_action_operations_state_lease
    ON alert_action_operations(state, lease_expires_at)
    WHERE state = 'in_progress';

-- =============================================================================


-- SEED DATA: Default Policy v1.0
-- CANONICAL - must match docs/DECISIONS-DETECTION-v3.3.md section 1.5
-- Every rule has all 7 required fields: name, field, operator, value, weight, score, enabled
-- Sum of enabled weights = 0.30 + 0.40 + 0.20 + 0.30 = 1.20 (used as normalization denominator)
-- =============================================================================

-- M15 bootstrap provenance (Leader decision B-02): the fresh-install default
-- policy is ACTIVE with status_source = 'bootstrap'.  It is NEVER a review:
-- no policy_reviews row and no reviewer identity is created for it, and no
-- API route can mint this provenance.  The UI labels it "KHỞI TẠO" and never
-- presents it as human-approved.
INSERT INTO policies (version, name, description, rules, config, is_active,
                      status, status_source, created_at) VALUES
    (
        'v1.0',
        'Default Detection Policy',
        'Default policy for v1.0 with basic rules',
        '[
            {
                "name": "unusual_hour",
                "field": "hour_of_day",
                "operator": "not_between",
                "value": [7, 22],
                "weight": 0.30,
                "score": 0.80,
                "enabled": true,
                "description": "Login outside 07:00-22:59 local time"
            },
            {
                "name": "multiple_failures",
                "field": "fail_count_24h",
                "operator": ">=",
                "value": 3,
                "weight": 0.40,
                "score": 0.90,
                "enabled": true,
                "description": "3 or more failed attempts in the last 24h"
            },
            {
                "name": "new_device",
                "field": "new_device",
                "operator": "==",
                "value": true,
                "weight": 0.20,
                "score": 0.50,
                "enabled": true,
                "description": "Login from a device not seen before"
            },
            {
                "name": "high_deviation",
                "field": "deviation_score",
                "operator": ">=",
                "value": 0.70,
                "weight": 0.30,
                "score": 0.70,
                "enabled": true,
                "description": "Behaviour deviates strongly from the user baseline"
            }
        ]'::jsonb,
        '{
            "weights": {"rule": 0.4, "ml": 0.6},
            "thresholds": {"low": 0.25, "medium": 0.5, "high": 0.75}
        }'::jsonb,
        TRUE,
        'active',
        'bootstrap',
        NOW()
    )
ON CONFLICT (version) DO NOTHING;

-- =============================================================================
-- COMMENTS
-- =============================================================================

COMMENT ON TABLE policies IS 'Detection policies with JSONB rules and config.';
COMMENT ON TABLE login_attempts IS 'All login events received from core-app via HTTP.';
COMMENT ON TABLE risk_assessments IS 'Per-attempt risk scoring (1:1 with login_attempts).';
COMMENT ON TABLE detection_logs IS 'Detailed audit trail for each detection stage.';
COMMENT ON TABLE soc_analysts IS 'SOC analyst profiles linked to users in core-db.';
COMMENT ON TABLE alerts IS 'SOC alerts (1:N with login_attempts via primary_alert_id).';
COMMENT ON TABLE alert_timeline IS 'Immutable audit trail for SOC analyst actions.';
COMMENT ON TABLE policy_revisions IS 'M15: immutable snapshots of a policy content, one per submission.';
COMMENT ON TABLE policy_reviews IS 'M15: the independent Manager decision history, at most one final decision per revision.';
COMMENT ON TABLE policy_governance_events IS 'M15: the authoritative governance audit, written in the same transaction as the mutation it records.';
COMMENT ON COLUMN policies.status IS 'M15 lifecycle state: draft|pending_review|changes_requested|approved|active|superseded.';
COMMENT ON COLUMN policies.status_source IS 'M15 provenance: lifecycle|legacy_active|bootstrap. Server-owned, never client-writable.';

-- =============================================================================
-- DETECTION LOG STAGES EXPLAINED
-- =============================================================================

-- rule_evaluation: Each rule is evaluated (rule_name, triggered, score_contribution)
--   score_contribution = (rule.score * rule.weight) / SUM(weight of all enabled rules)
--   so contributions sum exactly to rule_score (see DECISIONS section 4.5)
-- ml_call: ML Service is called (success/failed/skipped)
-- scoring: Scores are combined (rule_score, ml_score, combined_score)
-- action_sent: Action is sent to core-app (action_type, target)

-- =============================================================================
-- CANONICAL SCORING FORMULAS
-- See docs/DECISIONS-DETECTION-v3.3.md section 2 for the full specification
-- =============================================================================
--
-- STEP 1 - rule_score (0..1)
--   contribution(rule) = rule.score * rule.weight        for enabled+triggered rules
--   rule_score = min(1.0, SUM(contribution) / SUM(weight of ALL enabled rules))
--   If no rules enabled -> rule_score = 0.0
--
-- STEP 2 - ml_score (0..1, NULL when ML unavailable)
--   ml_score = normalized_anomaly_score from ML Service
--   ml_status = 'success' | 'unavailable' (timeout > 5s) | 'error'
--
-- STEP 3 - combined_score (0..1)
--   if ml_status = 'success':  combined = w_rule * rule_score + w_ml * ml_score
--   otherwise:                 combined = rule_score        (graceful degradation)
--
-- STEP 4 - risk_level from config.thresholds (low/medium/high)
--   combined < low                          -> low
--   low <= combined < medium                -> medium
--   medium <= combined < high               -> high
--   combined >= high                        -> critical
--
-- STEP 5 - decision
--   low, medium  -> 'allow'     (no alert)
--   high         -> 'challenge' (REQUIRE_MFA, alert created)
--   critical     -> 'block'     (LOCK_USER/REVOKE_SESSIONS, alert created)
--
-- Worked example with the seeded v1.0 policy:
--   features: hour=2, fail_24h=5, new_device=true, deviation=0.8
--   contributions: 0.80*0.30=0.240  0.90*0.40=0.360  0.50*0.20=0.100  0.70*0.30=0.210
--   numerator=0.910  denominator=1.20  -> rule_score = 0.7583
--   ml_score=0.72 (success)
--   combined = 0.4*0.7583 + 0.6*0.72 = 0.7353  -> HIGH -> REQUIRE_MFA + alert
--   If ML had timed out: combined = 0.7583 -> CRITICAL (stricter, by design)
