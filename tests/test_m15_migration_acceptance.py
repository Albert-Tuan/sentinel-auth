"""M15 - real PostgreSQL migration acceptance and catalogue parity (F-M15-04).

Two dedicated owned disposable databases per run:

A. FRESH INSTALL: ``schema-detection-v3.4.sql`` applied from scratch.
B. UPGRADE: the M14 Detection shape (``schema-detection-v3.3.sql``) plus
   M14-shaped fixtures, then the REAL ``002-policy-governance.sql`` executed.

The comparison is on NORMALISED CATALOGUE DEFINITIONS -- column types,
nullability, defaults, constraints (by definition, not only by name),
indexes (by definition) and the canonical table set -- not on object names
or on string assertions about the migration file.

Every database is created and dropped by ``tests/owned_postgres.py`` with an
exact per-run ownership token.  Without PostgreSQL the module skips (NOT RUN).
"""
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from tests import owned_postgres

ROOT = Path(__file__).resolve().parent.parent
FRESH_SCHEMA = ROOT / "infra/postgres/schema-detection-v3.4.sql"
M14_SCHEMA = ROOT / "infra/postgres/schema-detection-v3.3.sql"
MIGRATION = ROOT / "infra/postgres/migrations/v3.4/002-policy-governance.sql"

GOVERNANCE_TABLES = (
    "policies", "policy_revisions", "policy_reviews", "policy_governance_events",
)


# ---------------------------------------------------------------------------
# Ownership + execution helpers
# ---------------------------------------------------------------------------

def _execute_sql(engine, sql: str) -> None:
    """Run a SQL script the way psql would: statement-wise, with autocommit.

    The migration carries its own BEGIN/COMMIT, so it is executed on a raw
    connection with autocommit, one statement at a time, exactly like
    ``psql -v ON_ERROR_STOP=1``.
    """
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        raw = conn.connection.driver_connection
        with raw.cursor() as cursor:
            cursor.execute(sql)


def _fresh_engine(database):
    return create_engine(database.url, pool_pre_ping=True)


@pytest.fixture(scope="module")
def databases():
    upgrade = owned_postgres.create_owned_database("the M15 migration upgrade")
    fresh = owned_postgres.create_owned_database("the M15 migration fresh install")
    try:
        yield fresh, upgrade
    finally:
        owned_postgres.drop_owned_database(upgrade)
        owned_postgres.drop_owned_database(fresh)


@pytest.fixture(scope="module")
def fresh(engine_factory, databases):
    fresh, _ = databases
    engine = engine_factory(fresh)
    _execute_sql(engine, FRESH_SCHEMA.read_text())
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def upgraded(engine_factory, databases):
    _, upgrade = databases
    engine = engine_factory(upgrade)
    _execute_sql(engine, M14_SCHEMA.read_text())
    _seed_m14_fixtures(engine)
    _execute_sql(engine, MIGRATION.read_text())
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def engine_factory():
    engines = []

    def _make(database):
        engine = create_engine(database.url, pool_pre_ping=True)
        engines.append(engine)
        return engine

    yield _make
    for engine in engines:
        engine.dispose()


# ---------------------------------------------------------------------------
# M14-shaped fixtures
# ---------------------------------------------------------------------------

def _seed_m14_fixtures(engine) -> None:
    """The historical shapes the migration must classify correctly.

    * an ACTIVE legacy policy,
    * a previously activated, now INACTIVE one,
    * a never-activated DRAFT,
    * a risk assessment that references the active policy.
    """
    with engine.begin() as conn:
        # The v3.3 schema may already seed a v1.0 policy; give it a stable
        # shape and free the single-active slot first.
        conn.execute(text(
            "UPDATE policies SET is_active = FALSE, activated_at = NULL "
            "WHERE version = 'v1.0'"
        ))
        conn.execute(text(
            "INSERT INTO policies (version, name, rules, config, is_active, "
            "activated_at, deactivated_at) VALUES "
            "('v-old-active', 'Legacy active', '[]'::jsonb, '{}'::jsonb, TRUE, "
            " NOW() - interval '10 days', NULL)"
        ))
        conn.execute(text(
            "INSERT INTO policies (version, name, rules, config, is_active, "
            "activated_at, deactivated_at) VALUES "
            "('v-old-superseded', 'Legacy superseded', '[]'::jsonb, '{}'::jsonb, FALSE, "
            " NOW() - interval '20 days', NOW() - interval '10 days')"
        ))
        conn.execute(text(
            "INSERT INTO policies (version, name, rules, config, is_active) VALUES "
            "('v-old-draft', 'Legacy draft', '[]'::jsonb, '{}'::jsonb, FALSE)"
        ))
        # Make the active slot single before the pre-flight runs.
        active_id = conn.execute(text(
            "SELECT id FROM policies WHERE version = 'v-old-active'"
        )).scalar_one()
        attempt_id = conn.execute(text(
            "INSERT INTO login_attempts (event_id, username_attempted, ip_address, "
            "user_agent, outcome) VALUES (:e, 'legacy', '127.0.0.1', 'ua', 'failure') "
            "RETURNING id"
        ), {"e": _uuid()}).scalar_one()
        conn.execute(text(
            "INSERT INTO risk_assessments "
            "(login_attempt_id, policy_id, rule_score, combined_score, risk_level) VALUES "
            "(:l, :p, 0.5, 0.5, 'medium')"
        ), {"l": attempt_id, "p": active_id})


def _uuid() -> str:
    import uuid

    return str(uuid.uuid4())


# ---------------------------------------------------------------------------
# The catalogue snapshot
# ---------------------------------------------------------------------------

_COLUMNS = """
SELECT table_name, column_name, data_type, udt_name, is_nullable,
       COALESCE(column_default, '')
  FROM information_schema.columns
 WHERE table_schema = 'public' AND table_name = ANY(:tables)
 ORDER BY table_name, ordinal_position
"""

_TABLES = """
SELECT table_name FROM information_schema.tables
 WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
 ORDER BY table_name
"""

_CONSTRAINTS = """
SELECT c.relname AS table_name, con.conname,
       pg_get_constraintdef(con.oid) AS definition, con.contype
  FROM pg_constraint con
  JOIN pg_class c ON c.oid = con.conrelid
  JOIN pg_namespace n ON n.oid = c.relnamespace
 WHERE n.nspname = 'public' AND c.relname = ANY(:tables)
 ORDER BY c.relname, con.conname
"""

_INDEXES = """
SELECT tablename, indexname, indexdef
  FROM pg_indexes
 WHERE schemaname = 'public' AND tablename = ANY(:tables)
 ORDER BY tablename, indexname
"""


def _snapshot(engine) -> dict:
    tables = list(GOVERNANCE_TABLES)
    with engine.connect() as conn:
        columns = conn.execute(text(_COLUMNS), {"tables": tables}).fetchall()
        constraints = conn.execute(text(_CONSTRAINTS), {"tables": tables}).fetchall()
        indexes = conn.execute(text(_INDEXES), {"tables": tables}).fetchall()
        all_tables = [row[0] for row in conn.execute(text(_TABLES)).fetchall()]
    return {
        "columns": [tuple(row) for row in columns],
        "constraints": [tuple(row) for row in constraints],
        "indexes": [tuple(row) for row in indexes],
        # M15 scope only: later milestones add their own tables to the FRESH
        # schema, and this acceptance is about the M15 governance catalogue.
        # The M16 upgrade parity is asserted by tests/test_m16_migration_acceptance.py.
        "tables": [name for name in all_tables if name in GOVERNANCE_TABLES],
    }


def _governance_indexes_only(indexes):
    """Drop the indexes that differ only because of how the tables were created."""
    return [
        (table, name, definition)
        for table, name, definition in indexes
        if not name.endswith("_pkey")
    ]


# ---------------------------------------------------------------------------
# The parity assertions
# ---------------------------------------------------------------------------

def test_the_fresh_install_and_the_upgrade_have_the_same_governance_catalogue(fresh, upgraded):
    a = _snapshot(fresh)
    b = _snapshot(upgraded)

    # Columns: name, type, nullability, default.
    assert a["columns"] == b["columns"], (
        "column definitions differ",
        set(a["columns"]) ^ set(b["columns"]),
    )

    # Constraints: compared by DEFINITION, not only by name.
    def constraint_map(snapshot):
        return {(t, d): kind for t, _name, d, kind in snapshot["constraints"]}

    assert constraint_map(a) == constraint_map(b), (
        "constraint definitions differ",
        constraint_map(a).items() ^ constraint_map(b).items(),
    )

    # Indexes: compared by definition, except the implicit primary-key names
    # (which follow the table name and are identical here anyway).
    assert _governance_indexes_only(a["indexes"]) == _governance_indexes_only(b["indexes"])

    # The canonical table set is identical.
    assert a["tables"] == b["tables"]


def test_the_single_active_index_exists_on_both(fresh, upgraded):
    for engine in (fresh, upgraded):
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT indexdef FROM pg_indexes WHERE indexname = 'idx_policies_single_active'"
            )).fetchone()
        assert row is not None
        assert "UNIQUE" in row[0] and "is_active" in row[0]


def test_no_immutability_trigger_is_installed(upgraded):
    with upgraded.connect() as conn:
        count = conn.execute(text(
            "SELECT count(*) FROM pg_trigger WHERE NOT tgisinternal "
            "AND tgrelid IN ('policy_revisions'::regclass, 'policy_reviews'::regclass)"
        )).scalar_one()
    assert count == 0


def test_the_check_constraints_carry_the_lifecycle_and_provenance_rules(upgraded):
    with upgraded.connect() as conn:
        definitions = dict(conn.execute(text(
            "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conrelid = 'policies'::regclass"
        )).fetchall())
    for state in ("draft", "pending_review", "changes_requested",
                  "approved", "active", "superseded"):
        assert state in definitions["chk_policies_status"]
    assert "legacy_active" in definitions["chk_policies_status_source"]
    assert "bootstrap" in definitions["chk_policies_status_source"]
    assert "is_active" in definitions["chk_policies_status_active"]
    assert "approved_revision_id" in definitions["chk_policies_approved_revision"]


# ---------------------------------------------------------------------------
# The legacy classification
# ---------------------------------------------------------------------------

def test_the_legacy_classification_is_correct(upgraded):
    with upgraded.connect() as conn:
        rows = dict(conn.execute(text(
            "SELECT version, status || '/' || status_source FROM policies"
        )).fetchall())
    assert rows["v-old-active"] == "active/legacy_active"
    assert rows["v-old-superseded"] == "superseded/legacy_active"
    assert rows["v-old-draft"] == "draft/lifecycle"
    # The seeded v1.0 was never activated in this fixture: it stays a draft
    # with lifecycle provenance.
    assert rows["v1.0"] == "draft/lifecycle"


def test_no_approval_or_revision_is_fabricated(upgraded):
    with upgraded.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM policy_reviews")).scalar_one() == 0
        assert conn.execute(text("SELECT count(*) FROM policy_revisions")).scalar_one() == 0
        assert conn.execute(text(
            "SELECT count(*) FROM policies WHERE approved_revision_id IS NOT NULL "
            "OR approved_at IS NOT NULL"
        )).scalar_one() == 0


def test_identifiers_and_historical_references_are_preserved(upgraded):
    with upgraded.connect() as conn:
        active_id, rules, config = conn.execute(text(
            "SELECT id, rules, config FROM policies WHERE version = 'v-old-active'"
        )).fetchone()
        referenced = conn.execute(text(
            "SELECT count(*) FROM risk_assessments WHERE policy_id = :p"
        ), {"p": active_id}).scalar_one()
    assert referenced == 1
    assert rules == []
    assert config == {}


# ---------------------------------------------------------------------------
# Re-execution, incompatible data, transaction failure, rollback
# ---------------------------------------------------------------------------

def test_re_execution_after_governance_data_preserves_the_history(upgraded):
    """A second run must neither destroy nor reclassify legitimate history."""
    with upgraded.begin() as conn:
        policy_id = conn.execute(text(
            "SELECT id FROM policies WHERE version = 'v-old-draft'"
        )).scalar_one()
        revision_id = conn.execute(text(
            "INSERT INTO policy_revisions (policy_id, revision_number, content_snapshot, "
            "content_hash, change_reason, submitted_by_user_id) VALUES "
            "(:p, 1, '{}'::jsonb, 'sha256:x', 'r', :u) RETURNING id"
        ), {"p": policy_id, "u": _uuid()}).scalar_one()
        conn.execute(text(
            "INSERT INTO policy_reviews (revision_id, policy_id, reviewed_by_user_id, "
            "decision, revision_content_hash) VALUES (:r, :p, :u, 'approved', 'sha256:x')"
        ), {"r": revision_id, "p": policy_id, "u": _uuid()})
        conn.execute(text(
            "UPDATE policies SET status = 'approved', approved_revision_id = :r, "
            "approved_at = NOW(), current_revision_id = :r WHERE id = :p"
        ), {"r": revision_id, "p": policy_id})

    before = _snapshot(upgraded)
    _execute_sql(upgraded, MIGRATION.read_text())
    after = _snapshot(upgraded)

    assert before == after
    with upgraded.connect() as conn:
        state = conn.execute(text(
            "SELECT status, status_source, approved_revision_id FROM policies "
            "WHERE version = 'v-old-draft'"
        )).fetchone()
        assert conn.execute(text("SELECT count(*) FROM policy_reviews")).scalar_one() == 1
        assert conn.execute(text("SELECT count(*) FROM policy_revisions")).scalar_one() == 1
    assert state[0] == "approved" and state[1] == "lifecycle"
    assert state[2] is not None


def test_incompatible_legacy_data_fails_transactionally(databases, engine_factory):
    """The pre-flight stops before any change, and the transaction rolls back."""
    _, upgrade = databases
    database = owned_postgres.create_owned_database("the M15 migration failure")
    try:
        engine = engine_factory(database)
        _execute_sql(engine, M14_SCHEMA.read_text())
        with engine.begin() as conn:
            # A deactivation timestamp without an activation one: the
            # pre-flight refuses it.
            conn.execute(text(
                "INSERT INTO policies (version, rules, config, is_active, deactivated_at) "
                "VALUES ('v-broken', '[]'::jsonb, '{}'::jsonb, FALSE, NOW())"
            ))
        before = _snapshot(engine)
        # Execute the real migration file with psql, exactly as documented:
        # ON_ERROR_STOP makes psql stop at the first failing statement, so
        # the pre-flight message is the reported error.
        import shutil
        import subprocess

        if shutil.which("psql") is None:
            pytest.skip("NOT RUN - psql is not available to execute the migration script")
        result = subprocess.run(
            ["psql", "-v", "ON_ERROR_STOP=1", "--dbname", database.url,
             "-f", str(MIGRATION)],
            capture_output=True, text=True, timeout=120,
        )
        assert result.returncode != 0
        assert "pre-flight FAILED" in result.stderr, result.stderr
        # Nothing was changed: not even the columns were added.
        assert _snapshot(engine) == before
        engine.dispose()
    finally:
        owned_postgres.drop_owned_database(database)


def test_the_documented_rollback_removes_the_governance_schema(databases, engine_factory):
    """The destructive rollback is verified on disposable data ONLY.

    It is a schema downgrade, not a transaction rollback: the governance
    history is lost by design.  The forward path (re-running the migration)
    is the preferred recovery.
    """
    _, upgrade = databases
    database = owned_postgres.create_owned_database("the M15 migration rollback")
    try:
        engine = engine_factory(database)
        _execute_sql(engine, M14_SCHEMA.read_text())
        _execute_sql(engine, MIGRATION.read_text())
        with engine.connect() as conn:
            assert conn.execute(text(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'policies' AND column_name = 'status'"
            )).scalar_one() == 1

        rollback = (
            "BEGIN;"
            "DROP TABLE IF EXISTS policy_governance_events;"
            "DROP TABLE IF EXISTS policy_reviews;"
            "DROP TABLE IF EXISTS policy_revisions;"
            "ALTER TABLE policies DROP CONSTRAINT IF EXISTS chk_policies_approved_revision;"
            "ALTER TABLE policies DROP CONSTRAINT IF EXISTS chk_policies_status_active;"
            "ALTER TABLE policies DROP CONSTRAINT IF EXISTS chk_policies_status_source;"
            "ALTER TABLE policies DROP CONSTRAINT IF EXISTS chk_policies_status;"
            "ALTER TABLE policies DROP COLUMN IF EXISTS superseded_at;"
            "ALTER TABLE policies DROP COLUMN IF EXISTS approved_at;"
            "ALTER TABLE policies DROP COLUMN IF EXISTS approved_revision_id;"
            "ALTER TABLE policies DROP COLUMN IF EXISTS current_revision_id;"
            "ALTER TABLE policies DROP COLUMN IF EXISTS status_source;"
            "ALTER TABLE policies DROP COLUMN IF EXISTS status;"
            "COMMIT;"
        )
        _execute_sql(engine, rollback)
        with engine.connect() as conn:
            assert conn.execute(text(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'policies' AND column_name = 'status'"
            )).scalar_one() == 0
            assert conn.execute(text(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_name IN ('policy_reviews', 'policy_revisions', "
                "'policy_governance_events')"
            )).scalar_one() == 0
        # The forward path restores it.
        _execute_sql(engine, MIGRATION.read_text())
        with engine.connect() as conn:
            assert conn.execute(text(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'policies' AND column_name = 'status'"
            )).scalar_one() == 1
        engine.dispose()
    finally:
        owned_postgres.drop_owned_database(database)
