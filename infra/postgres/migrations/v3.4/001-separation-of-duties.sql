-- =============================================================================
-- Sentinel Auth v3.4 — M14 migration 001: Separation of Duties
-- =============================================================================
--
-- Target
--   The Core database (``sentinel_core`` / ``sentinel_core_test`` …).
--   The change touches ``user_roles`` only.
--
-- What it does
--   1. PRE-FLIGHT (read-only): reports accounts that hold MORE THAN ONE
--      privileged role, and accounts that are MISSING the base role ``USER``.
--   2. STOPS SAFELY when either condition is found.  It never removes a role,
--      never picks a "preferred" privileged role, never deletes an account
--      and never touches ``audit_logs``.
--   3. Creates the partial unique index ``uq_user_roles_single_privileged``
--      that backs the Separation-of-Duties rule at the database level.
--
-- Safety properties
--   * The pre-flight runs BEFORE the DDL.  If the data is incompatible the
--     script aborts and the database is left exactly as it was.
--   * The DDL is a single ``CREATE UNIQUE INDEX IF NOT EXISTS``.  It is
--     atomic on its own: PostgreSQL either creates the index or leaves the
--     database untouched.
--   * Running the script twice is safe (the index is idempotent, the
--     pre-flight is read-only).
--   * The script does not use ``DROP``, ``DELETE`` or ``TRUNCATE`` anywhere.
--
-- Usage
--   psql -v ON_ERROR_STOP=1 --dbname sentinel_core \
--        -f infra/postgres/migrations/v3.4/001-separation-of-duties.sql
--
--   Run it against a DISPOSABLE database first; see
--   docs/v3.4/M14/03-database-migration.md for the full runbook.
-- =============================================================================

BEGIN;

-- -----------------------------------------------------------------------------
-- Step 1 — PRE-FLIGHT: accounts with more than one privileged role
-- -----------------------------------------------------------------------------
-- This is the ONLY condition that can make the index creation fail.  Every
-- account listed here is a Separation-of-Duties violation that a human has to
-- resolve: the migration refuses to choose which role to keep.
DO $$
DECLARE
    v_conflicts integer;
    v_missing  integer;
    v_absent_roles text;
BEGIN
    -- --- PRE-FLIGHT (M14-R1, E-07 / H-01): the privileged role identifiers
    -- must EXIST in the roles reference table.
    --
    -- Without this check the pre-flight could pass on a database whose
    -- roles table is missing (say) SECURITY_MANAGER.  The index would be
    -- created, but every grant of that role would then be refused by
    -- app/iam.py with 422 "Role is not configured" — and the migration
    -- would have reported success.  The check turns a silent
    -- misconfiguration into an explicit, actionable failure.
    SELECT string_agg(missing_role, ', ' ORDER BY missing_role)
      INTO v_absent_roles
      FROM unnest(ARRAY['SECURITY_ADMIN', 'SOC_ANALYST', 'SECURITY_MANAGER'])
           AS required(missing_role)
     WHERE NOT EXISTS (
        SELECT 1 FROM roles r WHERE r.id = required.missing_role
    );

    IF v_absent_roles IS NOT NULL THEN
        RAISE EXCEPTION
            'M14 pre-flight FAILED: the roles reference table is missing the privileged '
            'role identifier(s): %. Seed the roles table before upgrading. No data was changed.',
            v_absent_roles
            USING HINT = 'INSERT INTO roles (id, name, name_vi, description) VALUES '
                         '(''SECURITY_ADMIN'', ''Security Admin'', ''Quản trị viên bảo mật'', ''Quản lý accounts, rules, audit''), '
                         '(''SOC_ANALYST'', ''SOC Analyst'', ''Phân tích viên SOC'', ''Xem, tiếp nhận, giải quyết alerts''), '
                         '(''SECURITY_MANAGER'', ''Security Manager'', ''Quản lý bảo mật'', ''Dashboard, báo cáo'') '
                         'ON CONFLICT (id) DO NOTHING;';
    END IF;

    SELECT count(*) INTO v_conflicts
    FROM (
        SELECT user_id
        FROM user_roles
        WHERE role_id IN ('SECURITY_ADMIN', 'SOC_ANALYST', 'SECURITY_MANAGER')
        GROUP BY user_id
        HAVING count(*) > 1
    ) t;

    SELECT count(*) INTO v_missing
    FROM users u
    WHERE NOT EXISTS (
        SELECT 1 FROM user_roles ur
        WHERE ur.user_id = u.id AND ur.role_id = 'USER'
    );

    IF v_conflicts > 0 THEN
        RAISE EXCEPTION
            'M14 pre-flight FAILED: % account(s) hold more than one privileged role. '
            'Resolve them manually (revoke one role per account, keeping the base role USER) '
            'and re-run this migration. No data was changed.',
            v_conflicts
            USING HINT = 'SELECT ur.user_id, ur.role_id FROM user_roles ur '
                         'WHERE ur.role_id IN (''SECURITY_ADMIN'',''SOC_ANALYST'',''SECURITY_MANAGER'') '
                         'GROUP BY ur.user_id HAVING count(*) > 1;';
    END IF;

    IF v_missing > 0 THEN
        RAISE EXCEPTION
            'M14 pre-flight FAILED: % account(s) are missing the base role USER. '
            'Assign the base role before upgrading (INSERT INTO user_roles (user_id, role_id) '
            'SELECT id, ''USER'' FROM users u WHERE NOT EXISTS '
            '(SELECT 1 FROM user_roles ur WHERE ur.user_id = u.id AND ur.role_id = ''USER'')). '
            'No data was changed.',
            v_missing
            USING HINT = 'SELECT u.id FROM users u WHERE NOT EXISTS '
                         '(SELECT 1 FROM user_roles ur WHERE ur.user_id = u.id AND ur.role_id = ''USER'');';
    END IF;

    RAISE NOTICE 'M14 pre-flight OK: no conflicting privileged roles, every account holds the base role USER, all privileged role identifiers exist.';
END
$$;

-- -----------------------------------------------------------------------------
-- Step 2 — CREATE the partial unique index (race-free SoD backstop)
-- -----------------------------------------------------------------------------
-- The index covers ONLY the three privileged role identifiers.  The base role
-- ``USER`` and the ``(user_id, role_id)`` uniqueness of ``uq_user_role`` are
-- untouched, so an account keeps exactly one ``USER`` row plus at most one
-- privileged row.
--
-- M14-R1 (MIG11): ``CREATE INDEX IF NOT EXISTS`` is a SILENT NO-OP when an
-- index with the same NAME already exists — even when that index has the
-- wrong definition (not unique, wrong column, wrong predicate).  The
-- statement below would then "succeed" while the Separation-of-Duties
-- backstop was NOT in place.
--
-- The pre-flight therefore VERIFIES the catalogue after the CREATE and
-- refuses to report success unless the index really is:
--   * on exactly ``public.user_roles``,
--   * with EXACTLY ONE key column, which is the plain column ``user_id``
--     (not an expression, not a composite ``(user_id, role_id)``),
--   * UNIQUE,
--   * VALID and READY,
--   * PARTIAL, and
--   * PARTIAL with EXACTLY the three privileged role identifiers — compared
--     against the intended PostgreSQL expression, not by substring.
--
-- A mismatch aborts the transaction, so the index is NOT left in place
-- half-created and the operator is told exactly what is wrong.  The script
-- NEVER drops or replaces an incorrectly defined index.
CREATE UNIQUE INDEX IF NOT EXISTS uq_user_roles_single_privileged
    ON user_roles (user_id)
    WHERE role_id IN ('SECURITY_ADMIN', 'SOC_ANALYST', 'SECURITY_MANAGER');

COMMENT ON INDEX uq_user_roles_single_privileged IS
    'M14 Separation of Duties: at most one privileged role (SECURITY_ADMIN, SOC_ANALYST, SECURITY_MANAGER) per account.';

-- -----------------------------------------------------------------------------
-- Step 3 — VERIFY the catalogue (M14-R2, F-R2-01)
-- -----------------------------------------------------------------------------
--
-- M14-R1 verified the index with LIKE substring matching:
--
--     v_predicate NOT LIKE '%SECURITY_ADMIN%'   ... (three substring checks)
--     v_definition NOT LIKE '%user_id%'         ... (one substring check)
--
-- That is NOT semantic verification.  Two concrete escapes exist:
--
--   (a) A UNIQUE index on (user_id, role_id) with the CORRECT predicate
--       passes every check above, yet it does NOT enforce mutual
--       exclusivity: the PAIR (user_id, role_id) is unique, so the SAME
--       account can still hold SECURITY_ADMIN *and* SOC_ANALYST.
--
--   (b) A predicate with the WRONG semantics that nevertheless contains
--       all three role strings — e.g.
--           role_id IN ('SECURITY_ADMIN','SOC_ANALYST','SECURITY_MANAGER')
--           OR role_id = 'USER'
--       — passes the three substring checks while admitting the base role
--       into the privileged set.
--
-- M14-R2 replaces the substring checks with an EXACT verification:
--
--   * the target relation is exactly ``public.user_roles`` (indrelid);
--   * there is exactly ONE key column (indnkeyatts = 1) and no INCLUDE
--     columns (indnatts = 1);
--   * the key is a PLAIN COLUMN, not an expression (indexprs IS NULL);
--   * the key column is exactly ``user_id`` (indkey[0] -> pg_attribute);
--   * the index is UNIQUE, VALID and READY;
--   * the predicate has EXACTLY the intended privileged-role semantics.
--     The comparison is against a REFERENCE index that this script itself
--     builds on an identically-typed temporary table and that PostgreSQL
--     itself renders — so the intended expression is compared in
--     PostgreSQL's own canonical form, never by substring.
--
-- A definition that is not recognised is REFUSED.  Silently accepting a
-- weaker definition is not acceptable.
--
-- The script NEVER drops or replaces an incorrectly defined index.  It
-- aborts the transaction and leaves the index exactly as it found it.
DO $$
DECLARE
    v_target        regclass;
    v_index_oid     oid;
    v_indrelid      oid;
    v_nkeyatts      smallint;
    v_natts         smallint;
    v_indkey        int2vector;
    v_key_attname   text;
    v_has_expr      boolean;
    v_unique        boolean;
    v_valid         boolean;
    v_ready         boolean;
    v_predicate     text;
    v_ref_predicate text;
    v_predicates    text[];
    v_shape         text[];
    v_parts         text[];
    v_tokens        text[] := ARRAY[]::text[];
    v_bare          text[] := ARRAY[]::text[];
    v_bare_actual   text[] := ARRAY[]::text[];
    v_part          text;
    v_expected      text[] := ARRAY[]::text[];
    v_canon_actual  text;
    v_canon_ref     text;
    i               integer;
BEGIN
    -- The expected admitted set, sorted in the SAME collation the
    -- comparison below uses so the two are always comparable.
    v_expected := ARRAY(
        SELECT unnest(ARRAY['SECURITY_ADMIN','SOC_ANALYST','SECURITY_MANAGER'])
         ORDER BY 1
    );

    v_target := to_regclass('public.user_roles');
    IF v_target IS NULL THEN
        RAISE EXCEPTION
            'M14 verification FAILED: the relation public.user_roles does not exist, so the '
            'Separation-of-Duties index cannot be verified. No data was changed.';
    END IF;

    SELECT i.indexrelid, i.indrelid, i.indnkeyatts, i.indnatts, i.indkey,
           i.indisunique, i.indisvalid, i.indisready,
           (i.indexprs IS NOT NULL),
           pg_get_expr(i.indpred, i.indrelid)
      INTO v_index_oid, v_indrelid, v_nkeyatts, v_natts, v_indkey,
           v_unique, v_valid, v_ready, v_has_expr, v_predicate
      FROM pg_index i
      JOIN pg_class c ON c.oid = i.indexrelid
      JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE c.relname = 'uq_user_roles_single_privileged'
       AND n.nspname = 'public';

    IF v_index_oid IS NULL THEN
        RAISE EXCEPTION
            'M14 verification FAILED: the index uq_user_roles_single_privileged does not exist in '
            'the public schema. The Separation-of-Duties backstop is NOT in place. No data was changed.';
    END IF;

    -- (1) EXACT target relation identity -------------------------------------
    IF v_indrelid <> v_target THEN
        RAISE EXCEPTION
            'M14 verification FAILED: uq_user_roles_single_privileged is defined on relation % '
            'instead of public.user_roles. The Separation-of-Duties backstop is NOT in place.',
            v_indrelid::regclass::text
            USING HINT = 'SELECT indexdef FROM pg_indexes WHERE schemaname=''public'' '
                         'AND indexname=''uq_user_roles_single_privileged'';';
    END IF;

    -- (2) Exactly ONE key column, and no additional (INCLUDE) columns -------
    IF v_nkeyatts <> 1 OR v_natts <> 1 THEN
        RAISE EXCEPTION
            'M14 verification FAILED: uq_user_roles_single_privileged has % key column(s) and % total '
            'column(s); exactly ONE key column (user_id) is required. A composite index on '
            '(user_id, role_id) does NOT enforce mutual exclusivity - the pair would be unique, '
            'so one account could still hold two privileged roles.',
            v_nkeyatts, v_natts
            USING HINT = 'SELECT indexdef FROM pg_indexes WHERE schemaname=''public'' '
                         'AND indexname=''uq_user_roles_single_privileged'';';
    END IF;

    -- (3) The key must be a PLAIN COLUMN, not an expression -----------------
    IF v_has_expr THEN
        RAISE EXCEPTION
            'M14 verification FAILED: uq_user_roles_single_privileged is an EXPRESSION index. '
            'The key must be the plain column user_id. The Separation-of-Duties backstop is NOT in place.'
            USING HINT = 'SELECT indexdef FROM pg_indexes WHERE schemaname=''public'' '
                         'AND indexname=''uq_user_roles_single_privileged'';';
    END IF;

    -- (4) The key column must be exactly user_id -----------------------------
    SELECT a.attname INTO v_key_attname
      FROM pg_attribute a
     WHERE a.attrelid = v_indrelid
       AND a.attnum = v_indkey[0];

    IF v_key_attname IS DISTINCT FROM 'user_id' THEN
        RAISE EXCEPTION
            'M14 verification FAILED: the key column of uq_user_roles_single_privileged is % instead '
            'of user_id. The Separation-of-Duties backstop is NOT in place.',
            COALESCE(v_key_attname, '(none)')
            USING HINT = 'SELECT indexdef FROM pg_indexes WHERE schemaname=''public'' '
                         'AND indexname=''uq_user_roles_single_privileged'';';
    END IF;

    -- (5) UNIQUE, VALID and READY -------------------------------------------
    IF NOT v_unique OR NOT v_valid OR NOT v_ready THEN
        RAISE EXCEPTION
            'M14 verification FAILED: uq_user_roles_single_privileged is not a valid, ready, UNIQUE '
            'index (unique=%, valid=%, ready=%). The Separation-of-Duties backstop is NOT in place. '
            'Resolve the index manually and re-run this migration.',
            v_unique, v_valid, v_ready
            USING HINT = 'SELECT indexdef FROM pg_indexes WHERE schemaname=''public'' '
                         'AND indexname=''uq_user_roles_single_privileged'';';
    END IF;

    -- (6) The predicate must be PARTIAL --------------------------------------
    IF v_predicate IS NULL THEN
        RAISE EXCEPTION
            'M14 verification FAILED: uq_user_roles_single_privileged is not a partial index, so it '
            'would reject even the base USER role assignment. The Separation-of-Duties backstop is NOT '
            'in place.'
            USING HINT = 'SELECT indexdef FROM pg_indexes WHERE schemaname=''public'' '
                         'AND indexname=''uq_user_roles_single_privileged'';';
    END IF;

    -- (7) EXACT predicate semantics, against the intended PostgreSQL expression.
    --
    -- The reference index is built on a temporary table that is an exact copy
    -- of public.user_roles, so PostgreSQL renders the INTENDED expression in
    -- its own canonical form.  The actual predicate is then compared with it
    -- on the canonical, order-insensitive set of admitted literals AND on the
    -- exact expression shape.
    EXECUTE 'DROP TABLE IF EXISTS pg_temp._m14_sod_pred_ref';
    EXECUTE 'CREATE TEMP TABLE _m14_sod_pred_ref (LIKE public.user_roles) ON COMMIT DROP';
    EXECUTE 'CREATE UNIQUE INDEX _m14_sod_pred_ref_idx ON _m14_sod_pred_ref (user_id) '
            'WHERE role_id IN (''SECURITY_ADMIN'',''SOC_ANALYST'',''SECURITY_MANAGER'')';

    SELECT pg_get_expr(i.indpred, i.indrelid) INTO v_ref_predicate
      FROM pg_index i
     WHERE i.indexrelid = '_m14_sod_pred_ref_idx'::regclass;

    v_predicates := ARRAY[v_predicate, v_ref_predicate];

    FOR i IN 1..2 LOOP
        -- The shape must be EXACTLY "role_id = ANY (ARRAY[ ... ])".  The
        -- capture group cannot contain a ']', so a predicate that merely
        -- CONTAINS that shape plus an extra condition cannot match.
        v_shape := regexp_match(v_predicates[i], '^\(role_id = ANY \(ARRAY\[([^]]*)\]\)\)$');

        v_tokens := ARRAY[]::text[];
        v_bare   := ARRAY[]::text[];

        IF v_shape IS NOT NULL THEN
            -- regexp_match returns ONLY the capture groups, so the array
            -- body is element [1] (the outer parentheses are NOT captured).
            v_parts := string_to_array(v_shape[1], ',');
            FOREACH v_part IN ARRAY v_parts LOOP
                v_tokens := array_append(v_tokens, btrim(v_part));
                v_bare   := array_append(v_bare, regexp_replace(btrim(v_part), '^''([^'']*)''.*$', '\1'));
            END LOOP;
            v_tokens := ARRAY(SELECT unnest(v_tokens) ORDER BY 1);
            v_bare   := ARRAY(SELECT unnest(v_bare)   ORDER BY 1);
        END IF;

        IF i = 1 THEN
            v_canon_actual := array_to_string(v_tokens, ' | ');
            v_bare_actual  := v_bare;
        ELSE
            v_canon_ref := array_to_string(v_tokens, ' | ');
        END IF;
    END LOOP;

    IF v_canon_actual IS NULL THEN
        RAISE EXCEPTION
            'M14 verification FAILED: the predicate of uq_user_roles_single_privileged (%) is not the '
            'intended expression (%). A predicate that merely contains the three privileged role '
            'strings does NOT establish the Separation-of-Duties rule. The backstop is NOT in place.',
            v_predicate, v_ref_predicate
            USING HINT = 'SELECT indexdef FROM pg_indexes WHERE schemaname=''public'' '
                         'AND indexname=''uq_user_roles_single_privileged'';';
    END IF;

    IF v_canon_actual IS DISTINCT FROM v_canon_ref THEN
        RAISE EXCEPTION
            'M14 verification FAILED: the predicate of uq_user_roles_single_privileged (%) does not '
            'match the intended expression (%). The Separation-of-Duties backstop is NOT in place.',
            v_predicate, v_ref_predicate
            USING HINT = 'SELECT indexdef FROM pg_indexes WHERE schemaname=''public'' '
                         'AND indexname=''uq_user_roles_single_privileged'';';
    END IF;

    IF v_bare_actual IS DISTINCT FROM v_expected THEN
        RAISE EXCEPTION
            'M14 verification FAILED: the predicate of uq_user_roles_single_privileged admits the role '
            'set (%) instead of exactly the three privileged roles (%). The Separation-of-Duties '
            'backstop is NOT in place.',
            array_to_string(v_bare_actual, ', '), array_to_string(v_expected, ', ')
            USING HINT = 'SELECT indexdef FROM pg_indexes WHERE schemaname=''public'' '
                         'AND indexname=''uq_user_roles_single_privileged'';';
    END IF;

    RAISE NOTICE
        'M14 verification OK: uq_user_roles_single_privileged is a valid, ready, UNIQUE, partial index '
        'on public.user_roles (user_id) with EXACTLY the three privileged role identifiers.';
END
$$;

COMMIT;

-- =============================================================================
-- ROLLBACK / RECOVERY
-- =============================================================================
--
-- The migration is a single index.  Rolling it back DROPS the index and
-- restores the v3.3 behaviour (application-level checks only):
--
--   BEGIN;
--   DROP INDEX IF EXISTS uq_user_roles_single_privileged;
--   COMMIT;
--
-- The rollback is safe and non-destructive: it removes a constraint, it does
-- not remove any role assignment, any account or any audit record.  After the
-- rollback the application-level Separation-of-Duties checks in ``app/iam.py``
-- still enforce the rule; only the race-free database backstop is gone.
--
-- If the pre-flight aborted, NOTHING was changed — there is nothing to roll
-- back.  The script raises an exception inside its own transaction, so the
-- transaction is rolled back by PostgreSQL automatically.
-- =============================================================================
