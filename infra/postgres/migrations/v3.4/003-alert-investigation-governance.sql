-- =============================================================================
-- Sentinel Auth v3.4 - M16 migration 003: Alert Investigation Governance
-- =============================================================================
--
-- Target
--   The Detection database (``sentinel_detection`` / ``sentinel_detection_test``).
--   It touches ``alerts`` and ``alert_timeline`` (extended) and creates
--   ``alert_investigations`` and ``alert_reviews``.
--   It does NOT touch the Core or the ML context.
--
-- What it does
--   1. Extends the ``alerts`` lifecycle CHECK constraint with the M16 states
--      (in_progress, pending_review, reopened) and adds the investigation
--      pointers / closure metadata columns.
--   2. Creates ``alert_investigations`` (one immutable row per round) and
--      ``alert_reviews`` (at most one final decision per investigation), with
--      their constraints and indexes.  No triggers (Leader decision B-04).
--   3. Extends ``alert_timeline`` with the M16 server-owned event types and the
--      investigation / review / operation correlation columns.
--   4. VERIFIES the resulting catalogue and refuses to finish unless it
--      matches.
--
-- Legacy classification (no fabrication)
--   Existing open / acknowledged alerts keep their historical meaning.
--   Existing resolved / false_positive alerts stay historical terminal records:
--   no investigation, no reviewer, no approval, no closing Manager id and no
--   new closure timestamp is invented for them.  ``closed_by_manager_id`` and
--   ``closed_at`` stay NULL on every legacy row, so an unreviewed historical
--   closure is distinguishable from a governed one (which always carries a
--   real Manager approval).
--
-- Safety properties
--   * Every statement is idempotent: re-running the migration is a no-op
--     (guarded by catalog checks).
--   * The migration does not use DROP TABLE, DELETE or TRUNCATE; it only
--     replaces the ``alerts`` status CHECK constraint (a widening, which keeps
--     every existing row valid).
--   * Historical ids and evidence are preserved.
--
-- ROLLBACK / RECOVERY
--   The preferred recovery is forward: fix the cause and re-run.  A manual
--   rollback is possible because the change is additive:
--     BEGIN;
--     ALTER TABLE alerts DROP CONSTRAINT IF EXISTS fk_alerts_current_investigation,
--       DROP CONSTRAINT IF EXISTS chk_alerts_status;
--     ALTER TABLE alerts ADD CONSTRAINT chk_alerts_status CHECK (status IN
--       ('open','acknowledged','resolved','false_positive'));
--     DROP TABLE IF EXISTS alert_action_operations, alert_reviews, alert_investigations;
--     COMMIT;
--   It is only safe when no governed (M16) alert exists.
--
-- Usage
--   psql -v ON_ERROR_STOP=1 --dbname sentinel_detection \
--        -f infra/postgres/migrations/v3.4/003-alert-investigation-governance.sql
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- Step 1 - alerts: lifecycle states, investigation pointers, closure metadata
-- -----------------------------------------------------------------------------

ALTER TABLE alerts ADD COLUMN IF NOT EXISTS current_investigation_id UUID;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS investigation_round INTEGER NOT NULL DEFAULT 0;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS closed_by_manager_id UUID;
ALTER TABLE alerts ADD COLUMN IF NOT EXISTS closed_at TIMESTAMPTZ;

-- Widen the lifecycle CHECK.  Dropping and re-adding is required because a
-- CHECK constraint cannot be altered in place; the new set is a superset of
-- the old one, so every existing row still satisfies it.  The historical
-- 'escalated' marker is a timeline event, never a status, and is not added.
--
-- The v3.3 install created this CHECK under the DEFAULT name
-- ``alerts_status_check``; v3.4 renamed it ``chk_alerts_status``.  Both are
-- dropped so the upgraded catalogue matches the fresh install exactly.
ALTER TABLE alerts DROP CONSTRAINT IF EXISTS chk_alerts_status;
ALTER TABLE alerts DROP CONSTRAINT IF EXISTS alerts_status_check;
ALTER TABLE alerts ADD CONSTRAINT chk_alerts_status CHECK (status IN (
    'open', 'acknowledged', 'in_progress', 'pending_review', 'reopened',
    'resolved', 'false_positive'
));

ALTER TABLE alerts DROP CONSTRAINT IF EXISTS alerts_investigation_round_check;
ALTER TABLE alerts ADD CONSTRAINT alerts_investigation_round_check
    CHECK (investigation_round >= 0);

-- Closure consistency (F-M16-05D).  Additive and idempotent: legacy rows have
-- closed_by_manager_id = closed_at = NULL and satisfy both, and no legacy
-- review or reviewer is invented for them.
ALTER TABLE alerts DROP CONSTRAINT IF EXISTS chk_alerts_closure_pair;
ALTER TABLE alerts ADD CONSTRAINT chk_alerts_closure_pair
    CHECK ((closed_by_manager_id IS NULL) = (closed_at IS NULL));
ALTER TABLE alerts DROP CONSTRAINT IF EXISTS chk_alerts_closure_terminal;
ALTER TABLE alerts ADD CONSTRAINT chk_alerts_closure_terminal
    CHECK (closed_at IS NULL OR status IN ('resolved', 'false_positive'));

-- -----------------------------------------------------------------------------
-- Step 2 - alert_investigations (immutable SOC submissions)
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS alert_investigations (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    alert_id              UUID NOT NULL REFERENCES alerts(id) ON DELETE CASCADE,
    round_number          INTEGER NOT NULL CHECK (round_number >= 1),
    soc_analyst_id        UUID REFERENCES soc_analysts(id) ON DELETE SET NULL,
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

CREATE INDEX IF NOT EXISTS idx_alert_investigations_alert
    ON alert_investigations(alert_id, round_number);
CREATE INDEX IF NOT EXISTS idx_alert_investigations_submitter
    ON alert_investigations(submitted_by_user_id);
CREATE INDEX IF NOT EXISTS idx_alert_investigations_assignee
    ON alert_investigations(assigned_soc_id);

-- -----------------------------------------------------------------------------
-- Step 3 - alert_reviews (immutable independent Manager decisions)
-- -----------------------------------------------------------------------------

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

CREATE INDEX IF NOT EXISTS idx_alert_reviews_investigation
    ON alert_reviews(investigation_id);
CREATE INDEX IF NOT EXISTS idx_alert_reviews_alert
    ON alert_reviews(alert_id, reviewed_at);
CREATE INDEX IF NOT EXISTS idx_alert_reviews_reviewer
    ON alert_reviews(reviewed_by_user_id);

-- The mutual reference alerts <-> alert_investigations.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'fk_alerts_current_investigation'
    ) THEN
        ALTER TABLE alerts
            ADD CONSTRAINT fk_alerts_current_investigation
            FOREIGN KEY (current_investigation_id)
            REFERENCES alert_investigations(id) ON DELETE SET NULL;
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_alerts_current_investigation
    ON alerts(current_investigation_id);
CREATE INDEX IF NOT EXISTS idx_alerts_closed_by_manager
    ON alerts(closed_by_manager_id);

-- -----------------------------------------------------------------------------
-- Step 4 - alert_timeline: M16 typed events and correlation columns
-- -----------------------------------------------------------------------------

ALTER TABLE alert_timeline ADD COLUMN IF NOT EXISTS investigation_id UUID;
ALTER TABLE alert_timeline ADD COLUMN IF NOT EXISTS review_id UUID;
ALTER TABLE alert_timeline ADD COLUMN IF NOT EXISTS operation_id TEXT;

ALTER TABLE alert_timeline DROP CONSTRAINT IF EXISTS chk_alert_timeline_event_type;
ALTER TABLE alert_timeline DROP CONSTRAINT IF EXISTS alert_timeline_event_type_check;
ALTER TABLE alert_timeline ADD CONSTRAINT chk_alert_timeline_event_type CHECK (
    event_type IN (
        'created', 'acknowledged', 'assigned', 'unassigned',
        'escalated', 'note_added', 'status_changed', 'resolved', 'false_positive',
        'investigation_started', 'investigation_submitted',
        'investigation_approved', 'reinvestigation_requested',
        'action_attempted', 'action_applied', 'action_refused',
        'action_failed', 'action_unknown'
    )
);

CREATE INDEX IF NOT EXISTS idx_alert_timeline_investigation
    ON alert_timeline(investigation_id);

-- Operation identity (F-M16-01): one registration per (alert, operation_id).
-- The ATTEMPTED event registers the operation; a concurrent duplicate loses
-- this unique insert instead of enforcing the action twice.
CREATE UNIQUE INDEX IF NOT EXISTS uq_alert_timeline_operation
    ON alert_timeline(alert_id, operation_id)
    WHERE operation_id IS NOT NULL AND event_type = 'action_attempted';

-- -----------------------------------------------------------------------------
-- Step 4b - alert_action_operations (M16-R3 lease & fencing-token claim)
-- -----------------------------------------------------------------------------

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

DROP TRIGGER IF EXISTS trg_alert_action_operations_updated_at ON alert_action_operations;
CREATE TRIGGER trg_alert_action_operations_updated_at
    BEFORE UPDATE ON alert_action_operations
    FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();

CREATE INDEX IF NOT EXISTS idx_alert_action_operations_alert
    ON alert_action_operations(alert_id, created_at);
CREATE INDEX IF NOT EXISTS idx_alert_action_operations_state_lease
    ON alert_action_operations(state, lease_expires_at)
    WHERE state = 'in_progress';

-- -----------------------------------------------------------------------------
-- Step 5 - verify the resulting catalogue
-- -----------------------------------------------------------------------------

DO $$
DECLARE
    v_missing text := '';
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                    WHERE table_name = 'alerts' AND column_name = 'current_investigation_id') THEN
        v_missing := v_missing || ' alerts.current_investigation_id';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                    WHERE table_name = 'alerts' AND column_name = 'closed_by_manager_id') THEN
        v_missing := v_missing || ' alerts.closed_by_manager_id';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                    WHERE table_name = 'alerts' AND column_name = 'closed_at') THEN
        v_missing := v_missing || ' alerts.closed_at';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.columns
                    WHERE table_name = 'alert_timeline' AND column_name = 'operation_id') THEN
        v_missing := v_missing || ' alert_timeline.operation_id';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.tables
                    WHERE table_name = 'alert_investigations') THEN
        v_missing := v_missing || ' alert_investigations';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.tables
                    WHERE table_name = 'alert_reviews') THEN
        v_missing := v_missing || ' alert_reviews';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM information_schema.tables
                    WHERE table_name = 'alert_action_operations') THEN
        v_missing := v_missing || ' alert_action_operations';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'uq_alert_action_operations_key'
    ) THEN
        v_missing := v_missing || ' alert_action_operations uq_alert_action_operations_key';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_alert_action_operations_lease'
    ) THEN
        v_missing := v_missing || ' alert_action_operations chk_alert_action_operations_lease';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_alert_timeline_event_type'
          AND pg_get_constraintdef(oid) LIKE '%action_failed%'
    ) THEN
        v_missing := v_missing || ' alert_timeline action_failed event type';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_indexes
        WHERE indexname = 'uq_alert_timeline_operation'
    ) THEN
        v_missing := v_missing || ' alert_timeline uq_alert_timeline_operation';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_alerts_closure_pair'
    ) THEN
        v_missing := v_missing || ' alerts chk_alerts_closure_pair';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'chk_alerts_closure_terminal'
    ) THEN
        v_missing := v_missing || ' alerts chk_alerts_closure_terminal';
    END IF;
    IF v_missing <> '' THEN
        RAISE EXCEPTION 'M16 migration verification FAILED, missing:%', v_missing;
    END IF;
END $$;

COMMIT;
