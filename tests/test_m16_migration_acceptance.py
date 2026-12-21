"""M16 - PostgreSQL migration acceptance for 003-alert-investigation-governance.

INV-22: the legacy migration preserves historical alerts without fabricating an
approval, and the fresh and upgraded schema are consistent.

The module owns two disposable databases: ``fresh`` (the canonical v3.4 schema)
and ``upgraded`` (the v3.3 schema + legacy alert data + migrations 001..003).
Both are created through ``tests/owned_postgres.py``.
"""
from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from tests import owned_postgres

ROOT = Path(__file__).resolve().parent.parent
FRESH_SCHEMA = ROOT / "infra/postgres/schema-detection-v3.4.sql"
V33_SCHEMA = ROOT / "infra/postgres/schema-detection-v3.3.sql"
CORE_SCHEMA = ROOT / "infra/postgres/schema-core-v3.4.sql"
M14_MIGRATION = ROOT / "infra/postgres/migrations/v3.4/001-separation-of-duties.sql"
M15_MIGRATION = ROOT / "infra/postgres/migrations/v3.4/002-policy-governance.sql"
M16_MIGRATION = ROOT / "infra/postgres/migrations/v3.4/003-alert-investigation-governance.sql"

GOVERNANCE_TABLES = (
    "alerts",
    "alert_timeline",
    "alert_investigations",
    "alert_reviews",
    "alert_action_operations",
)

_COLUMNS = """
SELECT table_name, column_name, data_type, is_nullable
  FROM information_schema.columns
 WHERE table_schema = 'public' AND table_name = ANY(:tables)
 ORDER BY table_name, column_name
"""
_CONSTRAINTS = """
SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid)
  FROM pg_constraint
 WHERE connamespace = 'public'::regnamespace
   AND conrelid = ANY(CAST(:tables AS regclass[]))
 ORDER BY 1, 2
"""
_INDEXES = """
SELECT tablename, indexname, indexdef
  FROM pg_indexes
 WHERE schemaname = 'public' AND tablename = ANY(:tables)
 ORDER BY 1, 2
"""


def _execute_sql(engine, sql: str) -> None:
    """Run a SQL script the way ``psql -f`` would.

    The migrations carry their own BEGIN/COMMIT, so they are executed on an
    AUTOCOMMIT driver connection with the WHOLE script in one ``execute``:
    psycopg sends it as one simple-query message, exactly like psql.  Splitting
    the script into statements would lose that and change DDL semantics.
    """
    import psycopg2

    url = engine.url.render_as_string(hide_password=False)
    conn = psycopg2.connect(url)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
    finally:
        conn.close()


@pytest.fixture(scope="module")
def databases():
    fresh = owned_postgres.create_owned_database("the M16 migration fresh install")
    upgrade = owned_postgres.create_owned_database("the M16 migration upgrade")
    try:
        yield fresh, upgrade
    finally:
        owned_postgres.drop_owned_database(upgrade)
        owned_postgres.drop_owned_database(fresh)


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


@pytest.fixture(scope="module")
def legacy_ids():
    """Identifiers of the historical rows seeded into the upgraded database."""
    return {
        "open": str(uuid.uuid4()),
        "acked": str(uuid.uuid4()),
        "resolved": str(uuid.uuid4()),
        "false_positive": str(uuid.uuid4()),
        "resolved_at": "2026-11-01 10:30:00+00",
    }


def _seed_legacy(engine, ids) -> None:
    """Seed the historical alert rows the migration must preserve unchanged."""
    with engine.begin() as conn:
        attempt = str(uuid.uuid4())
        conn.execute(text(
            "INSERT INTO login_attempts (id, event_id, username_attempted, outcome, timestamp)"
            " VALUES (:id, :ev, 'legacy', 'success', NOW())"
        ), {"id": attempt, "ev": str(uuid.uuid4())})
        for key, status, resolution, resolved_at in (
            ("open", "open", None, None),
            ("acked", "acknowledged", None, None),
            ("resolved", "resolved", "true_attack", ids["resolved_at"]),
            ("false_positive", "false_positive", "false_positive", ids["resolved_at"]),
        ):
            conn.execute(text(
                "INSERT INTO alerts (id, login_attempt_id, status, risk_level,"
                " resolution, resolved_at)"
                " VALUES (:id, :attempt, :status, 'high', :resolution, :resolved_at)"
            ), {
                "id": ids[key], "attempt": attempt, "status": status,
                "resolution": resolution, "resolved_at": resolved_at,
            })


@pytest.fixture(scope="module")
def fresh(engine_factory, databases):
    fresh_db, _ = databases
    engine = engine_factory(fresh_db)
    _execute_sql(engine, FRESH_SCHEMA.read_text())
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def upgraded(engine_factory, databases, legacy_ids):
    _, upgrade_db = databases
    engine = engine_factory(upgrade_db)
    # The historical single-database layout: the M14 migration reads Core's
    # ``roles`` from the same database, so the upgrade database carries both.
    _execute_sql(engine, CORE_SCHEMA.read_text())
    _execute_sql(engine, V33_SCHEMA.read_text())
    _seed_legacy(engine, legacy_ids)
    _execute_sql(engine, M14_MIGRATION.read_text())
    _execute_sql(engine, M15_MIGRATION.read_text())
    _execute_sql(engine, M16_MIGRATION.read_text())
    yield engine
    engine.dispose()


def _snapshot(engine) -> dict:
    tables = list(GOVERNANCE_TABLES)
    with engine.connect() as conn:
        columns = conn.execute(text(_COLUMNS), {"tables": tables}).fetchall()
        constraints = conn.execute(text(_CONSTRAINTS), {"tables": tables}).fetchall()
        indexes = conn.execute(text(_INDEXES), {"tables": tables}).fetchall()
    return {
        "columns": {tuple(r) for r in columns},
        "constraints": {tuple(r) for r in constraints},
        "indexes": {(t, n, d) for t, n, d in indexes if not n.endswith("_pkey")},
    }


# ---------------------------------------------------------------------------
# Parity
# ---------------------------------------------------------------------------

def test_the_fresh_install_and_the_upgrade_have_the_same_m16_catalogue(fresh, upgraded):
    a, b = _snapshot(fresh), _snapshot(upgraded)
    assert a["columns"] == b["columns"], set(a["columns"]) ^ set(b["columns"])
    assert a["constraints"] == b["constraints"], set(a["constraints"]) ^ set(b["constraints"])
    assert a["indexes"] == b["indexes"], set(a["indexes"]) ^ set(b["indexes"])


def test_the_detection_table_count_is_thirteen(fresh):
    with fresh.connect() as conn:
        count = conn.execute(text(
            "SELECT count(*) FROM information_schema.tables"
            " WHERE table_schema='public' AND table_type='BASE TABLE'"
        )).scalar_one()
    assert count == 13


def test_no_immutability_trigger_is_installed(upgraded):
    with upgraded.connect() as conn:
        triggers = conn.execute(text(
            "SELECT tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid"
            " WHERE NOT t.tgisinternal AND c.relname IN"
            " ('alert_investigations', 'alert_reviews')"
        )).fetchall()
    assert triggers == []


# ---------------------------------------------------------------------------
# Legacy preservation - no fabrication
# ---------------------------------------------------------------------------

def test_terminal_legacy_alerts_are_preserved_without_fabricated_approval(upgraded, legacy_ids):
    with upgraded.connect() as conn:
        rows = conn.execute(text(
            "SELECT id, status, resolution, closed_by_manager_id, closed_at,"
            " investigation_round, current_investigation_id"
            " FROM alerts WHERE id IN (:r, :f)"
        ), {"r": legacy_ids["resolved"], "f": legacy_ids["false_positive"]}).fetchall()
    assert len(rows) == 2
    for _id, status, resolution, manager_id, closed_at, round_, current in rows:
        assert status in ("resolved", "false_positive")
        assert manager_id is None, "no Manager id may be fabricated"
        assert closed_at is None, "no new closure timestamp may be fabricated"
        assert round_ == 0
        assert current is None
    assert {r[2] for r in rows} == {"true_attack", "false_positive"}


def test_no_investigation_or_review_is_fabricated(upgraded):
    with upgraded.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM alert_investigations")).scalar_one() == 0
        assert conn.execute(text("SELECT count(*) FROM alert_reviews")).scalar_one() == 0


def test_open_and_acknowledged_alerts_keep_their_meaning(upgraded, legacy_ids):
    with upgraded.connect() as conn:
        rows = conn.execute(text(
            "SELECT id, status FROM alerts WHERE id IN (:o, :a)"
        ), {"o": legacy_ids["open"], "a": legacy_ids["acked"]}).fetchall()
    assert {r[0]: r[1] for r in rows} == {
        uuid.UUID(legacy_ids["open"]): "open",
        uuid.UUID(legacy_ids["acked"]): "acknowledged",
    }


def test_the_widened_status_constraint_accepts_the_legacy_rows(fresh):
    """The M16 states are accepted by the lifecycle CHECK (real rows)."""
    with fresh.begin() as conn:
        attempt = str(uuid.uuid4())
        conn.execute(text(
            "INSERT INTO login_attempts (id, event_id, username_attempted, outcome, timestamp)"
            " VALUES (:id, :ev, 'widened', 'success', NOW())"
        ), {"id": attempt, "ev": str(uuid.uuid4())})
        for status in ("in_progress", "pending_review", "reopened"):
            conn.execute(text(
                "INSERT INTO alerts (login_attempt_id, status) VALUES (:a, :s)"
            ), {"a": attempt, "s": status})


# ---------------------------------------------------------------------------
# Rerun / rollback
# ---------------------------------------------------------------------------

def test_the_migration_is_idempotent(upgraded):
    before = _snapshot(upgraded)
    _execute_sql(upgraded, M16_MIGRATION.read_text())
    assert _snapshot(upgraded) == before


def test_the_documented_rollback_restores_the_legacy_shape(engine_factory, databases):
    """Roll back on a THROWAWAY copy so the upgraded fixture stays intact."""
    _, upgrade_db = databases
    rollback_db = owned_postgres.create_owned_database("the M16 rollback check")
    try:
        engine = engine_factory(rollback_db)
        _execute_sql(engine, V33_SCHEMA.read_text())
        _execute_sql(engine, M16_MIGRATION.read_text())
        with engine.begin() as conn:
            conn.execute(text(
                "ALTER TABLE alerts DROP CONSTRAINT IF EXISTS fk_alerts_current_investigation;"
                " ALTER TABLE alerts DROP CONSTRAINT IF EXISTS chk_alerts_status;"
                " ALTER TABLE alerts ADD CONSTRAINT chk_alerts_status CHECK (status IN"
                " ('open','acknowledged','resolved','false_positive'));"
                " DROP TABLE IF EXISTS alert_action_operations, alert_reviews, alert_investigations;"
            ))
        with engine.connect() as conn:
            tables = conn.execute(text(
                "SELECT table_name FROM information_schema.tables"
                " WHERE table_schema='public' AND table_name IN"
                " ('alert_action_operations','alert_investigations','alert_reviews')"
            )).fetchall()
            column = conn.execute(text(
                "SELECT count(*) FROM information_schema.columns"
                " WHERE table_name='alerts' AND column_name='closed_by_manager_id'"
            )).scalar_one()
        assert tables == []
        # The additive columns remain (documented: the rollback is only safe
        # when no governed alert exists); the governance tables are gone.
        assert column == 1
    finally:
        owned_postgres.drop_owned_database(rollback_db)


# ---------------------------------------------------------------------------
# INV-16/17 - the schema invariants actually reject inconsistent state
# ---------------------------------------------------------------------------

def _attempt(conn) -> str:
    attempt = str(uuid.uuid4())
    conn.execute(text(
        "INSERT INTO login_attempts (id, event_id, username_attempted, outcome, timestamp)"
        " VALUES (:id, :ev, 'invariants', 'success', NOW())"
    ), {"id": attempt, "ev": str(uuid.uuid4())})
    return attempt


def _investigation(conn, alert_id: str, round_number: int = 1) -> str:
    inv = str(uuid.uuid4())
    soc = str(uuid.uuid4())
    conn.execute(text(
        "INSERT INTO alert_investigations (id, alert_id, round_number, summary,"
        " reasoning, proposed_conclusion, soc_analyst_id, assigned_soc_id,"
        " submitted_by_user_id, subject_user_id)"
        " VALUES (:id, :a, :r, 's', 'r', 'confirmed_attack',"
        " (SELECT id FROM soc_analysts LIMIT 1), :soc, :soc, :subject)"
    ), {"id": inv, "a": alert_id, "r": round_number, "soc": soc, "subject": str(uuid.uuid4())})
    return inv


@pytest.mark.parametrize(
    "status, closed, closed_at",
    [
        # closed columns are both-or-neither
        ("resolved", True, None),
        ("resolved", False, "2026-12-01 00:00:00+00"),
        # a closure timestamp only exists for a terminal status
        ("in_progress", False, "2026-12-01 00:00:00+00"),
    ],
)
def test_the_closure_consistency_checks_reject_bad_rows(fresh, status, closed, closed_at):
    from sqlalchemy.exc import IntegrityError

    # closed_by_manager_id is a CORE users.id carried as a plain value: the
    # Detection schema has no ``users`` table (different bounded context).
    manager = str(uuid.uuid4())
    with fresh.begin() as conn:
        attempt = _attempt(conn)
    with pytest.raises(IntegrityError):
        with fresh.begin() as conn:
            conn.execute(text(
                "INSERT INTO alerts (login_attempt_id, status, closed_by_manager_id,"
                " closed_at) VALUES (:a, :s, :m, :t)"
            ), {
                "a": attempt, "s": status,
                "m": manager if closed else None,
                "t": closed_at,
            })


def test_the_round_and_review_backstops_are_unique(fresh):
    from sqlalchemy.exc import IntegrityError

    with fresh.begin() as conn:
        attempt = _attempt(conn)
        alert = conn.execute(text(
            "INSERT INTO alerts (login_attempt_id, status) VALUES (:a, 'pending_review')"
            " RETURNING id"
        ), {"a": attempt}).scalar_one()
    with fresh.begin() as conn:
        inv = _investigation(conn, str(alert))
    # A second investigation for the SAME (alert, round) is the concurrent
    # duplicate backstop - and a second review for the same investigation.
    with pytest.raises(IntegrityError):
        with fresh.begin() as conn:
            _investigation(conn, str(alert), round_number=1)
    with fresh.begin() as conn:
        conn.execute(text(
            "INSERT INTO alert_reviews (investigation_id, alert_id, decision,"
            " approved_conclusion, reviewed_by_user_id)"
            " VALUES (:i, :a, 'approved', 'confirmed_attack', :m)"
        ), {"i": inv, "a": alert, "m": str(uuid.uuid4())})
    with pytest.raises(IntegrityError):
        with fresh.begin() as conn:
            conn.execute(text(
                "INSERT INTO alert_reviews (investigation_id, alert_id, decision,"
                " approved_conclusion, reviewed_by_user_id)"
                " VALUES (:i, :a, 'approved', 'false_positive', :m)"
            ), {"i": inv, "a": alert, "m": str(uuid.uuid4())})


def test_a_review_must_carry_the_conclusion_its_decision_implies(fresh):
    from sqlalchemy.exc import IntegrityError

    with fresh.begin() as conn:
        attempt = _attempt(conn)
        alert = conn.execute(text(
            "INSERT INTO alerts (login_attempt_id, status) VALUES (:a, 'pending_review')"
            " RETURNING id"
        ), {"a": attempt}).scalar_one()
        inv = _investigation(conn, str(alert))
    # Approved without an approved conclusion, and a reinvestigation decision
    # without a reason, are both rejected by the CHECK constraints.
    for values in (
        {"decision": "approved", "approved_conclusion": None, "comment": "x"},
        {"decision": "request_reinvestigation", "approved_conclusion": None,
         "comment": None},
    ):
        with pytest.raises(IntegrityError):
            with fresh.begin() as conn:
                conn.execute(text(
                    "INSERT INTO alert_reviews (investigation_id, alert_id, decision,"
                    " approved_conclusion, review_comment, reviewed_by_user_id)"
                    " VALUES (:i, :a, :d, :c, :r, :m)"
                ), {"i": inv, "a": alert, "d": values["decision"],
                    "c": values["approved_conclusion"], "r": values["comment"],
                    "m": str(uuid.uuid4())})
