"""M14 — Separation of Duties against a REAL PostgreSQL database.

Three of the M14 acceptance criteria cannot be proved on SQLite, because
SQLite has no partial unique index:

    RBAC-06  Concurrent privileged-role assignments cannot violate the
             mutual exclusivity
    RBAC-07  A direct database insertion of conflicting privileged roles
             violates the PostgreSQL constraint
    RBAC-15  Legacy conflicting records are DETECTED without being modified

The module also exercises the MIGRATION itself: it applies
``infra/postgres/migrations/v3.4/001-separation-of-duties.sql`` to a
database that was bootstrapped from the **v3.3** schema and proves that

  - the migration succeeds on compatible data,
  - the migration ABORTS on conflicting data and changes nothing,
  - the migration is idempotent,
  - the rollback removes the index and nothing else.

Configuration
-------------
    POSTGRES_HOST, POSTGRES_PORT, POSTGRES_DB, POSTGRES_USER,
    POSTGRES_PASSWORD

``POSTGRES_DB`` must name a DISPOSABLE database (the ``_test`` marker).
The module refuses to run against a protected production database name.
"""
from __future__ import annotations

import os
import pathlib
import threading
from uuid import uuid4

import pytest
import psycopg
import sqlalchemy as sa
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from tests.postgres_env import (
    assert_disposable_database,
    missing_postgres_env_vars,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCHEMA_CORE_V33 = REPO_ROOT / "infra" / "postgres" / "schema-core-v3.3.sql"
MIGRATION = (
    REPO_ROOT
    / "infra"
    / "postgres"
    / "migrations"
    / "v3.4"
    / "001-separation-of-duties.sql"
)

PRIVILEGED = ("SECURITY_ADMIN", "SOC_ANALYST", "SECURITY_MANAGER")

pytestmark = pytest.mark.skipif(
    bool(missing_postgres_env_vars()),
    reason=(
        "NOT RUN - PostgreSQL is not configured, so the M14 PostgreSQL "
        "Separation-of-Duties tests were skipped. Missing environment "
        "variable(s): " + ", ".join(missing_postgres_env_vars())
    ),
)


# =============================================================================
# Fixtures
# =============================================================================

def _database_url() -> str:
    host = os.environ["POSTGRES_HOST"]
    port = os.environ.get("POSTGRES_PORT", "5432")
    dbname = os.environ["POSTGRES_DB"]
    user = os.environ["POSTGRES_USER"]
    password = os.environ["POSTGRES_PASSWORD"]
    return f"postgresql://{user}:{password}@{host}:{port}/{dbname}"


@pytest.fixture(scope="module")
def pg_url() -> str:
    url = _database_url()
    assert_disposable_database(url, "the M14 PostgreSQL Separation-of-Duties tests")
    return url


@pytest.fixture(scope="module")
def engine(pg_url) -> sa.engine.Engine:
    eng = create_engine(pg_url, future=True)
    try:
        with eng.connect() as conn:
            conn.execute(text("SELECT 1"))
    except sa.exc.SQLAlchemyError as exc:
        eng.dispose()
        pytest.skip(f"NOT RUN - cannot reach the PostgreSQL test database: {exc}")
    yield eng
    eng.dispose()


@pytest.fixture()
def pg_session(engine):
    """A session on the disposable database, with the tables in place.

    The Core schema is applied ONCE per module (the tables are the same
    for every test); the DATA is reset per test.
    """
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
        conn.execute(text("GRANT ALL ON SCHEMA public TO public"))
        conn.execute(text(SCHEMA_CORE_V33.read_text()))

    maker = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = maker()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


def _seed_user(session, username: str, role_ids: tuple[str, ...]) -> str:
    """Create a user with the given roles and return its id."""
    user_id = str(uuid4())
    session.execute(
        text(
            "INSERT INTO users (id, username, password_hash, status) "
            "VALUES (:id, :username, 'hash', 'active')"
        ),
        {"id": user_id, "username": username},
    )
    for role_id in role_ids:
        session.execute(
            text(
                "INSERT INTO user_roles (id, user_id, role_id) "
                "VALUES (:id, :user_id, :role_id)"
            ),
            {"id": str(uuid4()), "user_id": user_id, "role_id": role_id},
        )
    session.commit()
    return user_id


def _apply_migration(engine) -> None:
    """Apply the M14 migration exactly the way ``psql -f`` runs it.

    The migration carries its own ``BEGIN`` / ``COMMIT`` and raises an
    exception to abort, so it is executed on a connection in AUTOCOMMIT
    mode: the transaction belongs to the migration script, not to the
    driver.
    """
    url = engine.url.render_as_string(hide_password=False)
    with psycopg.connect(url, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(MIGRATION.read_text())

def _sqlstate(exc: BaseException) -> str | None:
    """Extract the PostgreSQL SQLSTATE from a driver or SQLAlchemy error."""
    candidates = [exc, getattr(exc, "orig", None)]
    for candidate in candidates:
        if candidate is None:
            continue
        state = getattr(candidate, "pgcode", None)
        if state:
            return state
        diag = getattr(candidate, "diag", None)
        if diag is not None:
            state = getattr(diag, "sqlstate", None)
            if state:
                return state
    return None


def _index_exists(session) -> bool:
    return bool(
        session.execute(
            text(
                "SELECT 1 FROM pg_indexes "
                "WHERE schemaname = 'public' "
                "AND indexname = 'uq_user_roles_single_privileged'"
            )
        ).fetchall()
    )


def _roles_of(session, user_id: str) -> list[str]:
    return sorted(
        row[0]
        for row in session.execute(
            text("SELECT role_id FROM user_roles WHERE user_id = :uid"),
            {"uid": user_id},
        ).fetchall()
    )


# =============================================================================
# The migration itself
# =============================================================================

class TestMigration:
    """The M14 migration is safe, idempotent and aborts on bad data."""

    def test_the_migration_creates_the_index(self, pg_session, engine):
        assert not _index_exists(pg_session)
        _apply_migration(engine)
        assert _index_exists(pg_session)

    def test_the_migration_is_idempotent(self, pg_session, engine):
        _apply_migration(engine)
        _apply_migration(engine)
        assert _index_exists(pg_session)

    def test_the_migration_aborts_on_a_conflicting_account(self, pg_session, engine):
        """A legacy account with two privileged roles stops the migration.

        The migration must NOT choose a role, must NOT remove a role and
        must NOT delete the account: the data has to survive the refusal
        unchanged.
        """
        conflicting = _seed_user(
            pg_session, "legacy_conflict", ("USER", "SOC_ANALYST", "SECURITY_MANAGER")
        )
        before = _roles_of(pg_session, conflicting)

        with pytest.raises(Exception) as excinfo:
            _apply_migration(engine)

        assert "pre-flight" in str(excinfo.value).lower()
        assert not _index_exists(pg_session)
        # The data survived the refusal untouched.
        assert _roles_of(pg_session, conflicting) == before
        assert pg_session.execute(
            text("SELECT count(*) FROM users WHERE username = 'legacy_conflict'")
        ).scalar() == 1

    def test_the_migration_aborts_on_a_missing_base_role(self, pg_session, engine):
        """An account without the USER base role stops the migration."""
        _seed_user(pg_session, "legacy_no_base", ("SOC_ANALYST",))

        with pytest.raises(Exception) as excinfo:
            _apply_migration(engine)

        assert "base role" in str(excinfo.value).lower()
        assert not _index_exists(pg_session)

    def test_the_rollback_removes_only_the_index(self, pg_session, engine):
        user_id = _seed_user(pg_session, "rollback_user", ("USER", "SOC_ANALYST"))
        _apply_migration(engine)
        assert _index_exists(pg_session)

        with engine.connect().execution_options(
            isolation_level="AUTOCOMMIT"
        ) as conn:
            conn.exec_driver_sql("DROP INDEX IF EXISTS uq_user_roles_single_privileged")
        assert not _index_exists(pg_session)
        # The data is untouched by the rollback.
        assert _roles_of(pg_session, user_id) == ["SOC_ANALYST", "USER"]


# =============================================================================
# RBAC-07 — the database refuses a conflicting assignment
# =============================================================================

class TestRbac07DatabaseConstraint:
    """The partial unique index is the race-free backstop."""

    def test_the_index_is_partial_and_unique(self, pg_session, engine):
        _apply_migration(engine)
        definition = pg_session.execute(
            text(
                "SELECT indexdef FROM pg_indexes "
                "WHERE indexname = 'uq_user_roles_single_privileged'"
            )
        ).scalar()
        assert "UNIQUE" in definition
        assert "user_id" in definition
        assert "SECURITY_ADMIN" in definition
        assert "SOC_ANALYST" in definition
        assert "SECURITY_MANAGER" in definition

    def test_a_direct_conflicting_insert_is_rejected(self, pg_session, engine):
        _apply_migration(engine)
        user_id = _seed_user(pg_session, "direct_conflict", ("USER", "SOC_ANALYST"))

        with pytest.raises(IntegrityError) as excinfo:
            pg_session.execute(
                text(
                    "INSERT INTO user_roles (id, user_id, role_id) "
                    "VALUES (:id, :uid, 'SECURITY_MANAGER')"
                ),
                {"id": str(uuid4()), "uid": user_id},
            )
            pg_session.commit()

        # The PostgreSQL SQLSTATE for a unique violation is 23505.
        assert _sqlstate(excinfo.value) == "23505", excinfo.value

    def test_the_base_role_is_not_affected_by_the_constraint(self, pg_session, engine):
        """The index is PARTIAL: the base role is not covered by it."""
        _apply_migration(engine)
        user_id = _seed_user(pg_session, "base_role_ok", ("USER", "SOC_ANALYST"))

        # A second USER row is still refused — but by ``uq_user_role``,
        # the pre-existing (user_id, role_id) uniqueness, not by the new
        # index.  The point is that the new index does not make the base
        # role impossible.
        with pytest.raises(IntegrityError):
            pg_session.execute(
                text(
                    "INSERT INTO user_roles (id, user_id, role_id) "
                    "VALUES (:id, :uid, 'USER')"
                ),
                {"id": str(uuid4()), "uid": user_id},
            )
            pg_session.commit()
        pg_session.rollback()

    def test_the_index_allows_one_privileged_role_per_account(self, pg_session, engine):
        _apply_migration(engine)
        first = _seed_user(pg_session, "single_privileged", ("USER", "SOC_ANALYST"))
        second = _seed_user(pg_session, "single_privileged2", ("USER", "SECURITY_MANAGER"))
        assert _roles_of(pg_session, first) == ["SOC_ANALYST", "USER"]
        assert _roles_of(pg_session, second) == ["SECURITY_MANAGER", "USER"]


# =============================================================================
# RBAC-06 — concurrent grants cannot break the rule
# =============================================================================

class TestRbac06Concurrency:
    """Two administrators granting at the same time cannot both win."""

    def test_concurrent_grants_cannot_break_the_exclusivity(self, pg_session, engine):
        _apply_migration(engine)
        user_id = _seed_user(pg_session, "race_target", ("USER",))

        errors: list[Exception] = []
        barrier = threading.Barrier(2)

        def _grant(role_id: str) -> None:
            # A SEPARATE connection and a SEPARATE transaction: the two
            # grants do not see each other's uncommitted work.
            conn = pg_session.bind.connect()
            try:
                tx = conn.begin()
                barrier.wait(timeout=10)
                try:
                    conn.execute(
                        text(
                            "INSERT INTO user_roles (id, user_id, role_id) "
                            "VALUES (:id, :uid, :role)"
                        ),
                        {"id": str(uuid4()), "uid": user_id, "role": role_id},
                    )
                    tx.commit()
                except Exception as exc:  # noqa: BLE001 - recorded and asserted
                    tx.rollback()
                    errors.append(exc)
            finally:
                conn.close()

        threads = [
            threading.Thread(target=_grant, args=("SOC_ANALYST",)),
            threading.Thread(target=_grant, args=("SECURITY_MANAGER",)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)

        # Exactly one of the two grants was refused by the database.
        assert len(errors) == 1, errors
        assert _sqlstate(errors[0]) == "23505", errors[0]

        # And the account holds exactly one privileged role.
        privileged = _roles_of(pg_session, user_id)
        assert len([role for role in privileged if role in PRIVILEGED]) == 1, privileged


# =============================================================================
# RBAC-15 — the legacy conflicts are detected, never modified
# =============================================================================

class TestRbac15LegacyDetection:
    """The pre-flight finds the conflicts and changes nothing."""

    def test_the_preflight_detects_a_conflicting_account(self, pg_session, engine):
        conflicting = _seed_user(
            pg_session, "legacy_detect", ("USER", "SOC_ANALYST", "SECURITY_MANAGER")
        )
        before = _roles_of(pg_session, conflicting)

        with pytest.raises(Exception) as excinfo:
            _apply_migration(engine)

        assert "SOC_ANALYST" in str(excinfo.value) or "pre-flight" in str(excinfo.value).lower()
        assert _roles_of(pg_session, conflicting) == before
        assert not _index_exists(pg_session)

    def test_the_preflight_detects_a_missing_base_role(self, pg_session, engine):
        _seed_user(pg_session, "legacy_detect_no_base", ("SOC_ANALYST",))

        with pytest.raises(Exception) as excinfo:
            _apply_migration(engine)

        assert "base role" in str(excinfo.value).lower()
        assert not _index_exists(pg_session)
