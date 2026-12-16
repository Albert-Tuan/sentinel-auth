-- =============================================================================
-- Sentinel Auth v3.4 - M15 migration 002: Policy Governance
-- =============================================================================
--
-- Target
--   The Detection database (``sentinel_detection`` / ``sentinel_detection_test`` ...).
--   It touches ``policies`` (extended) and creates ``policy_revisions``,
--   ``policy_reviews`` and ``policy_governance_events``.
--   It does NOT touch the Core or the ML context.
--
-- What it does
--   1. PRE-FLIGHT (read-only): detects legacy data that cannot be classified
--      unambiguously and STOPS SAFELY, changing nothing.
--   2. DDL: extends ``policies``, creates the three governance tables, the
--      constraints and the indexes.  No triggers (Leader decision B-04).
--   3. Classifies the legacy policies WITHOUT fabricating an approval:
--        is_active                       -> active       / legacy_active
--        activated_at IS NOT NULL, not active -> superseded / legacy_active
--        never activated                 -> draft        / lifecycle
--      No ``policy_reviews`` row and no reviewer identity is ever created.
--   4. VERIFIES the resulting catalogue against ``pg_catalog`` and refuses to
--      finish unless it matches.
--
-- Safety properties
--   * The pre-flight runs BEFORE any change.  On failure PostgreSQL rolls the
--     whole transaction back: the database is left exactly as it was.
--   * Every statement is idempotent: re-running the migration is a no-op.
--   * The historical policy ids, versions, rules and config are preserved;
--     ``risk_assessments.policy_id`` stays valid.
--   * ``idx_policies_single_active`` is preserved unchanged.
--   * The migration does not use DROP, DELETE or TRUNCATE.
--
-- Usage
--   psql -v ON_ERROR_STOP=1 --dbname sentinel_detection \
--        -f infra/postgres/migrations/v3.4/002-policy-governance.sql
--
--   Run it against a DISPOSABLE database first; see
--   docs/v3.4/M15/03-database-and-migration.md.
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- Step 1 - PRE-FLIGHT: legacy data that cannot be classified unambiguously
-- -----------------------------------------------------------------------------

DO $$
DECLARE
    v_bad text;
BEGIN
    -- (1) More than one active policy: the single-active invariant is already
    --     broken in the historical data; which one is "the" active policy is
    --     unknown and picking one would be a guess.
    SELECT string_agg(version, ', ' ORDER BY version) INTO v_bad
      FROM policies WHERE is_active = TRUE
     HAVING count(*) > 1;

    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION
            'M15 pre-flight FAILED: more than one policy is marked active (%). '
            'The single-active-policy invariant is already broken. No data was changed.', v_bad
            USING HINT = 'SELECT id, version, activated_at FROM policies WHERE is_active = TRUE;';
    END IF;

    -- (2) An activation timestamp that precedes the deactivation timestamp.
    SELECT string_agg(version, ', ' ORDER BY version) INTO v_bad
      FROM policies
     WHERE activated_at IS NOT NULL AND deactivated_at IS NOT NULL
       AND deactivated_at < activated_at;

    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION
            'M15 pre-flight FAILED: policy version(s) % have deactivated_at BEFORE activated_at. '
            'The historical timeline is inconsistent. No data was changed.', v_bad
            USING HINT = 'SELECT version, activated_at, deactivated_at FROM policies;';
    END IF;

    -- (3) A policy that was deactivated but never activated.
    SELECT string_agg(version, ', ' ORDER BY version) INTO v_bad
      FROM policies
     WHERE activated_at IS NULL AND deactivated_at IS NOT NULL;

    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION
            'M15 pre-flight FAILED: policy version(s) % carry a deactivation timestamp but no '
            'activation timestamp. No data was changed.', v_bad
            USING HINT = 'SELECT version, activated_at, deactivated_at FROM policies;';
    END IF;

    -- (4) A policy that is active but also carries a deactivation timestamp.
    SELECT string_agg(version, ', ' ORDER BY version) INTO v_bad
      FROM policies
     WHERE is_active = TRUE AND deactivated_at IS NOT NULL;

    IF v_bad IS NOT NULL THEN
        RAISE EXCEPTION
            'M15 pre-flight FAILED: policy version(s) % are active but also carry a deactivation '
            'timestamp. No data was changed.', v_bad
            USING HINT = 'SELECT version, is_active, activated_at, deactivated_at FROM policies;';
    END IF;
END
$$;

-- -----------------------------------------------------------------------------
-- Step 2 - DDL: the columns, the tables, the constraints, the indexes
-- -----------------------------------------------------------------------------

ALTER TABLE policies
    ADD COLUMN IF NOT EXISTS status                 TEXT NOT NULL DEFAULT 'draft',
    ADD COLUMN IF NOT EXISTS status_source          TEXT NOT NULL DEFAULT 'lifecycle',
    ADD COLUMN IF NOT EXISTS current_revision_id    UUID,
    ADD COLUMN IF NOT EXISTS approved_revision_id   UUID,
    ADD COLUMN IF NOT EXISTS approved_at            TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS superseded_at          TIMESTAMPTZ;

-- The legacy rows are classified BEFORE any CHECK is added: adding
-- chk_policies_status_active first would reject the historical
-- is_active = TRUE row whose status is still the column default 'draft'.
--
-- Classification (no fabricated approval):
--   is_active                    -> active     / legacy_active
--   was activated, not active    -> superseded / legacy_active
--   never activated              -> draft      / lifecycle (the default)
--
-- The guards on the default provenance make a re-run a no-op and leave a
-- bootstrap seed (status_source = 'bootstrap') untouched.
UPDATE policies SET status = 'active', status_source = 'legacy_active'
 WHERE is_active = TRUE AND status_source = 'lifecycle' AND status = 'draft';

UPDATE policies SET status = 'superseded', status_source = 'legacy_active'
 WHERE is_active = FALSE AND activated_at IS NOT NULL
   AND status_source = 'lifecycle' AND status = 'draft';

-- PostgreSQL has no ADD CONSTRAINT IF NOT EXISTS: guard on pg_constraint.
-- (The M14-R1 lesson: a name that exists with a different definition must be
-- caught by the catalogue verification in Step 4, not silently accepted.)
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                    WHERE conname = 'chk_policies_status'
                      AND conrelid = 'policies'::regclass) THEN
        ALTER TABLE policies ADD CONSTRAINT chk_policies_status
            CHECK (status IN ('draft', 'pending_review', 'changes_requested',
                              'approved', 'active', 'superseded'));
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                    WHERE conname = 'chk_policies_status_source'
                      AND conrelid = 'policies'::regclass) THEN
        ALTER TABLE policies ADD CONSTRAINT chk_policies_status_source
            CHECK (status_source IN ('lifecycle', 'legacy_active', 'bootstrap'));
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                    WHERE conname = 'chk_policies_status_active'
                      AND conrelid = 'policies'::regclass) THEN
        ALTER TABLE policies ADD CONSTRAINT chk_policies_status_active
            CHECK ((status = 'active') = is_active);
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                    WHERE conname = 'chk_policies_approved_revision'
                      AND conrelid = 'policies'::regclass) THEN
        ALTER TABLE policies ADD CONSTRAINT chk_policies_approved_revision
            CHECK (
                (status = 'approved' AND approved_revision_id IS NOT NULL
                                     AND approved_at IS NOT NULL)
             OR (status <> 'approved' AND approved_revision_id IS NULL
                                     AND approved_at IS NULL)
            );
    END IF;
END
$$;

CREATE TABLE IF NOT EXISTS policy_revisions (
    id                            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    policy_id                     UUID NOT NULL REFERENCES policies(id) ON DELETE RESTRICT,
    revision_number               INTEGER NOT NULL,
    content_snapshot              JSONB NOT NULL,
    content_hash                  TEXT NOT NULL,
    change_reason                 TEXT NOT NULL,
    validation_evidence           JSONB NOT NULL DEFAULT '{}'::jsonb,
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

-- -----------------------------------------------------------------------------
-- Step 3 - VERIFY the catalogue
-- -----------------------------------------------------------------------------
--
-- (The legacy classification is Step 2, before the CHECKs.)

DO $$
DECLARE
    v_def   text;
    v_count integer;
BEGIN
    -- The status column: NOT NULL, default 'draft'.
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
         WHERE table_schema = 'public' AND table_name = 'policies'
           AND column_name = 'status' AND is_nullable = 'NO'
           AND column_default LIKE '''draft''%'
    ) THEN
        RAISE EXCEPTION 'M15 verification FAILED: policies.status is missing or not NOT NULL DEFAULT draft';
    END IF;

    -- is_active stays NOT NULL (B-03).
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
         WHERE table_schema = 'public' AND table_name = 'policies'
           AND column_name = 'is_active' AND is_nullable = 'NO'
    ) THEN
        RAISE EXCEPTION 'M15 verification FAILED: policies.is_active must remain NOT NULL';
    END IF;

    -- The status CHECK lists all six states.
    SELECT pg_get_constraintdef(oid) INTO v_def FROM pg_constraint
     WHERE conname = 'chk_policies_status' AND conrelid = 'policies'::regclass;
    IF v_def IS NULL THEN
        RAISE EXCEPTION 'M15 verification FAILED: chk_policies_status is missing';
    END IF;
    IF v_def NOT LIKE '%draft%' OR v_def NOT LIKE '%pending_review%'
       OR v_def NOT LIKE '%changes_requested%' OR v_def NOT LIKE '%approved%'
       OR v_def NOT LIKE '%active%' OR v_def NOT LIKE '%superseded%' THEN
        RAISE EXCEPTION 'M15 verification FAILED: chk_policies_status does not cover the six states: %', v_def;
    END IF;

    -- The status/is_active consistency CHECK references both columns.
    SELECT pg_get_constraintdef(oid) INTO v_def FROM pg_constraint
     WHERE conname = 'chk_policies_status_active' AND conrelid = 'policies'::regclass;
    IF v_def IS NULL OR v_def NOT LIKE '%status%' OR v_def NOT LIKE '%is_active%' THEN
        RAISE EXCEPTION 'M15 verification FAILED: chk_policies_status_active is missing or does not cover status and is_active: %', v_def;
    END IF;

    -- The revision number uniqueness covers (policy_id, revision_number).
    SELECT pg_get_constraintdef(oid) INTO v_def FROM pg_constraint
     WHERE conname = 'uq_policy_revisions_number';
    IF v_def IS NULL OR v_def NOT LIKE '%policy_id%' OR v_def NOT LIKE '%revision_number%' THEN
        RAISE EXCEPTION 'M15 verification FAILED: uq_policy_revisions_number is missing or wrong: %', v_def;
    END IF;

    -- The one-decision-per-revision uniqueness covers revision_id.
    SELECT pg_get_constraintdef(oid) INTO v_def FROM pg_constraint
     WHERE conname = 'uq_policy_reviews_revision';
    IF v_def IS NULL OR v_def NOT LIKE '%revision_id%' THEN
        RAISE EXCEPTION 'M15 verification FAILED: uq_policy_reviews_revision is missing or wrong: %', v_def;
    END IF;

    -- The governance event types are constrained.
    SELECT pg_get_constraintdef(oid) INTO v_def FROM pg_constraint
     WHERE conname = 'chk_policy_governance_events_type';
    IF v_def IS NULL OR v_def NOT LIKE '%policy.activated%' OR v_def NOT LIKE '%policy.superseded%' THEN
        RAISE EXCEPTION 'M15 verification FAILED: chk_policy_governance_events_type is missing or incomplete: %', v_def;
    END IF;

    -- B-04: no immutability trigger on the governance tables.
    SELECT count(*) INTO v_count FROM pg_trigger
     WHERE NOT tgisinternal
       AND tgrelid IN ('policy_revisions'::regclass, 'policy_reviews'::regclass);
    IF v_count <> 0 THEN
        RAISE EXCEPTION 'M15 verification FAILED: expected 0 user triggers on policy_revisions/policy_reviews (B-04), found %', v_count;
    END IF;

    -- The single-active partial unique index is intact.
    IF NOT EXISTS (
        SELECT 1 FROM pg_index i
          JOIN pg_class c ON c.oid = i.indexrelid
         WHERE c.relname = 'idx_policies_single_active'
           AND i.indisunique AND i.indisvalid AND i.indisready
           AND pg_get_expr(i.indpred, i.indrelid) LIKE '%is_active%'
    ) THEN
        RAISE EXCEPTION 'M15 verification FAILED: idx_policies_single_active is missing or not a valid unique partial index';
    END IF;

    -- Every policy has a status in the allowed set.
    SELECT count(*) INTO v_count FROM policies
     WHERE status NOT IN ('draft', 'pending_review', 'changes_requested',
                          'approved', 'active', 'superseded');
    IF v_count <> 0 THEN
        RAISE EXCEPTION 'M15 verification FAILED: % policy row(s) have an invalid status', v_count;
    END IF;
END
$$;

COMMIT;

-- =============================================================================
-- ROLLBACK / RECOVERY
-- =============================================================================
--
-- The rollback is DESTRUCTIVE of the M15 data: it removes the review history.
-- It must not be run against a database already used for governance.
-- The PREFERRED recovery is forward: fix the cause and re-run this migration
-- (it is idempotent).
--
-- BEGIN;
-- DROP TABLE IF EXISTS policy_governance_events;
-- DROP TABLE IF EXISTS policy_reviews;
-- DROP TABLE IF EXISTS policy_revisions;
-- ALTER TABLE policies DROP CONSTRAINT IF EXISTS chk_policies_approved_revision;
-- ALTER TABLE policies DROP CONSTRAINT IF EXISTS chk_policies_status_active;
-- ALTER TABLE policies DROP CONSTRAINT IF EXISTS chk_policies_status_source;
-- ALTER TABLE policies DROP CONSTRAINT IF EXISTS chk_policies_status;
-- ALTER TABLE policies DROP COLUMN IF EXISTS superseded_at;
-- ALTER TABLE policies DROP COLUMN IF EXISTS approved_at;
-- ALTER TABLE policies DROP COLUMN IF EXISTS approved_revision_id;
-- ALTER TABLE policies DROP COLUMN IF EXISTS current_revision_id;
-- ALTER TABLE policies DROP COLUMN IF EXISTS status_source;
-- ALTER TABLE policies DROP COLUMN IF EXISTS status;
-- COMMIT;
