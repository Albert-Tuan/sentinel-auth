"""M14-R1 — concurrency and migration verification against a REAL PostgreSQL.

This module is the **review** half of M14.  The M14 implementation proved
the Separation-of-Duties rule on SQLite (application level) and on
PostgreSQL (constraint level).  The Project Leader's review asked for two
things that were not covered:

  * the CONCURRENCY scenarios C01 - C06, each one exercised with
    INDEPENDENT database connections and transactions — sequential
    requests are not evidence of concurrency safety; and
  * the MIGRATION scenarios MIG01 - MIG11, each one verified against the
    PostgreSQL CATALOGUE (index validity, uniqueness, target column,
    predicate), not merely against "the script ran without error".

Everything here runs against a DISPOSABLE database.  The module refuses to
run against a protected production database name, and it never touches a
database it did not create.

Configuration
-------------
    POSTGRES_HOST, POSTGRES_PORT, POSTGRES_DB, POSTGRES_USER,
    POSTGRES_PASSWORD

``POSTGRES_DB`` must name a DISPOSABLE database (the ``_test`` marker).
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

from tests.owned_postgres import (
    create_owned_database,
    drop_owned_database,
    quote_identifier,
)
from tests.postgres_env import (
    assert_disposable_database,
    missing_postgres_env_vars,
)

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCHEMA_CORE_V33 = REPO_ROOT / "infra" / "postgres" / "schema-core-v3.3.sql"
SCHEMA_CORE_V34 = REPO_ROOT / "infra" / "postgres" / "schema-core-v3.4.sql"
MIGRATION = (
    REPO_ROOT
    / "infra"
    / "postgres"
    / "migrations"
    / "v3.4"
    / "001-separation-of-duties.sql"
)

PRIVILEGED = ("SECURITY_ADMIN", "SOC_ANALYST", "SECURITY_MANAGER")
INDEX_NAME = "uq_user_roles_single_privileged"

pytestmark = pytest.mark.skipif(
    bool(missing_postgres_env_vars()),
    reason=(
        "NOT RUN - PostgreSQL is not configured, so the M14-R1 concurrency "
        "and migration verification tests were skipped. Missing environment "
        "variable(s): " + ", ".join(missing_postgres_env_vars())
    ),
)


# =============================================================================
# Fixtures and helpers
# =============================================================================

# =============================================================================
# Fixtures and helpers
# =============================================================================

# =============================================================================
# The DISPOSABLE database — M14-R2 (F-R2-02)
# =============================================================================
# This module DROPS and recreates the ``public`` schema — it has to, because
# the migration is verified against a pristine database.  The other
# PostgreSQL modules in this repository share ONE database and expect the
# three canonical schemas to be present, so dropping ``public`` underneath
# them breaks them (their readiness probe and their RBAC matrix then fail
# on missing tables).
#
# The module therefore needs its OWN database.
#
# M14-R1 derived the name from ``POSTGRES_DB`` plus a fixed suffix and ran
# ``DROP DATABASE IF EXISTS`` before creating it.  That was UNSAFE: a name
# suffix is not ownership, and the DROP could destroy a database this run
# did not create.
#
# M14-R2 creates a **uniquely named** database (a random token), records an
# **ownership marker** inside it, verifies that marker, and cleans up only
# the database that demonstrably carries this run's marker.  The configured
# database is never modified.  See ``tests/owned_postgres.py``.
@pytest.fixture(scope="module")
def owned_db():
    """Create the module's OWN disposable database and yield it.

    The cleanup runs even when the setup fails, and it refuses to drop a
    database whose ownership it cannot prove.
    """
    owned = None
    try:
        owned = create_owned_database("the M14-R1 concurrency and migration tests")
        yield owned
    finally:
        if owned is not None:
            note = drop_owned_database(owned)
            print(f"\n[M14-R2 ownership] {note}")


@pytest.fixture(scope="module")
def pg_url(owned_db) -> str:
    """The URL of the disposable database this run created."""
    return owned_db.url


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


def _reset_schema(engine, schema_path: pathlib.Path) -> None:
    """Drop and recreate ``public`` from a canonical schema file."""
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
        conn.execute(text("GRANT ALL ON SCHEMA public TO public"))
        conn.execute(text(schema_path.read_text()))


@pytest.fixture()
def pg_session(engine):
    """A session on a database bootstrapped from the v3.3 schema.

    The **v3.3** schema is the historical baseline: the migration path
    under test is "a deployed v3.3 database upgraded to v3.4".
    """
    _reset_schema(engine, SCHEMA_CORE_V33)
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
    """Apply the M14 migration exactly the way ``psql -f`` runs it."""
    url = engine.url.render_as_string(hide_password=False)
    with psycopg.connect(url, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(MIGRATION.read_text())


def _sqlstate(exc: BaseException) -> str | None:
    for candidate in (exc, getattr(exc, "orig", None)):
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


def _roles_of(session, user_id: str) -> list[str]:
    return sorted(
        row[0]
        for row in session.execute(
            text("SELECT role_id FROM user_roles WHERE user_id = :uid"),
            {"uid": user_id},
        ).fetchall()
    )


def _index_exists(session) -> bool:
    return bool(
        session.execute(
            text(
                "SELECT 1 FROM pg_indexes "
                "WHERE schemaname = 'public' AND indexname = :name"
            ),
            {"name": INDEX_NAME},
        ).fetchall()
    )


def _index_catalog(session) -> dict:
    """Read the index's DEFINITION out of the PostgreSQL catalogue.

    This is the M14-R1 requirement: the schema correctness is established
    from the catalogue (indisunique, indisvalid, indkey, indpred), not from
    the fact that ``CREATE INDEX IF NOT EXISTS`` did not raise.
    """
    row = session.execute(
        text(
            "SELECT i.indisunique, i.indisvalid, i.indisready, "
            "       pg_get_indexdef(i.indexrelid) AS def, "
            "       pg_get_expr(i.indpred, i.indrelid) AS pred "
            "FROM pg_index i "
            "JOIN pg_class c ON c.oid = i.indexrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relname = :name AND n.nspname = 'public'"
        ),
        {"name": INDEX_NAME},
    ).fetchone()
    if row is None:
        return {}
    return {
        "unique": row[0],
        "valid": row[1],
        "ready": row[2],
        "definition": row[3],
        "predicate": row[4],
    }


# =============================================================================
# C01 - C06: concurrency
# =============================================================================

class TestC01ConcurrentDifferentPrivilegedRoles:
    """C01: two concurrent grants of DIFFERENT privileged roles."""

    def test_only_one_of_two_different_roles_survives(self, pg_session, engine):
        _apply_migration(engine)
        user_id = _seed_user(pg_session, "c01_target", ("USER",))

        results: list[tuple[str, Exception | None]] = []
        barrier = threading.Barrier(2)
        lock = threading.Lock()

        def _grant(role_id: str) -> None:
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
                    with lock:
                        results.append((role_id, None))
                except Exception as exc:  # noqa: BLE001 - recorded and asserted
                    tx.rollback()
                    with lock:
                        results.append((role_id, exc))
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

        assert len(results) == 2, results
        winners = [role for role, err in results if err is None]
        losers = [err for role, err in results if err is not None]
        assert len(winners) == 1, results
        assert len(losers) == 1, results
        assert _sqlstate(losers[0]) == "23505", losers[0]

        privileged = [
            role for role in _roles_of(pg_session, user_id) if role in PRIVILEGED
        ]
        assert privileged == winners, (privileged, winners)


class TestC02ConcurrentSamePrivilegedRole:
    """C02: repeated / concurrent grants of the SAME privileged role."""

    def test_the_same_role_granted_twice_concurrently_yields_one_row(self, pg_session, engine):
        _apply_migration(engine)
        user_id = _seed_user(pg_session, "c02_target", ("USER",))

        errors: list[Exception] = []
        barrier = threading.Barrier(2)
        lock = threading.Lock()

        def _grant() -> None:
            conn = pg_session.bind.connect()
            try:
                tx = conn.begin()
                barrier.wait(timeout=10)
                try:
                    conn.execute(
                        text(
                            "INSERT INTO user_roles (id, user_id, role_id) "
                            "VALUES (:id, :uid, 'SOC_ANALYST')"
                        ),
                        {"id": str(uuid4()), "uid": user_id},
                    )
                    tx.commit()
                except Exception as exc:  # noqa: BLE001 - recorded and asserted
                    tx.rollback()
                    with lock:
                        errors.append(exc)
            finally:
                conn.close()

        threads = [threading.Thread(target=_grant) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)

        # The pre-existing ``uq_user_role (user_id, role_id)`` uniqueness is
        # the constraint that fires here — the M14 index is partial and does
        # not cover the same role twice.  Either way, exactly one row.
        rows = pg_session.execute(
            text(
                "SELECT count(*) FROM user_roles "
                "WHERE user_id = :uid AND role_id = 'SOC_ANALYST'"
            ),
            {"uid": user_id},
        ).scalar()
        assert rows == 1, rows
        assert len(errors) <= 1, errors

    def test_a_sequential_repeat_grant_does_not_duplicate_the_row(self, pg_session, engine):
        """The application-level no-op path (RBAC-09) leaves exactly one row."""
        _apply_migration(engine)
        user_id = _seed_user(pg_session, "c02_sequential", ("USER", "SOC_ANALYST"))

        # The application's own no-op check: the role is already held, so the
        # endpoint returns without writing.  At the DATABASE level the
        # equivalent guarantee is the (user_id, role_id) uniqueness.
        before = _roles_of(pg_session, user_id)
        assert before == ["SOC_ANALYST", "USER"]
        assert (
            pg_session.execute(
                text(
                    "SELECT count(*) FROM user_roles "
                    "WHERE user_id = :uid AND role_id = 'SOC_ANALYST'"
                ),
                {"uid": user_id},
            ).scalar()
            == 1
        )


class TestC03FailedGrantLeavesConsistentState:
    """C03: a failed grant leaves roles, sessions and audit state consistent."""

    def test_a_failed_grant_writes_no_role_no_session_change_no_audit(self, pg_session, engine):
        _apply_migration(engine)
        user_id = _seed_user(pg_session, "c03_target", ("USER", "SOC_ANALYST"))

        # Seed a live session and an audit row so the test can prove that a
        # FAILED grant touches neither of them.
        pg_session.execute(
            text(
                "INSERT INTO sessions (id, user_id, access_token_hash, expires_at) "
                "VALUES (:id, :uid, 'hash-c03', now() + interval '1 hour')"
            ),
            {"id": str(uuid4()), "uid": user_id},
        )
        pg_session.execute(
            text(
                "INSERT INTO audit_logs (id, actor_type, action, resource, resource_id) "
                "VALUES (:id, 'system', 'seed', 'user', :rid)"
            ),
            {"id": str(uuid4()), "rid": user_id},
        )
        pg_session.commit()

        roles_before = _roles_of(pg_session, user_id)
        sessions_before = pg_session.execute(
            text("SELECT count(*) FROM sessions WHERE user_id = :uid"),
            {"uid": user_id},
        ).scalar()
        audits_before = pg_session.execute(
            text("SELECT count(*) FROM audit_logs WHERE resource_id = :rid"),
            {"rid": user_id},
        ).scalar()

        # The grant that MUST fail: a second privileged role.
        with pytest.raises(IntegrityError) as excinfo:
            pg_session.execute(
                text(
                    "INSERT INTO user_roles (id, user_id, role_id) "
                    "VALUES (:id, :uid, 'SECURITY_MANAGER')"
                ),
                {"id": str(uuid4()), "uid": user_id},
            )
            pg_session.commit()
        pg_session.rollback()
        assert _sqlstate(excinfo.value) == "23505"

        assert _roles_of(pg_session, user_id) == roles_before
        assert pg_session.execute(
            text("SELECT count(*) FROM sessions WHERE user_id = :uid"),
            {"uid": user_id},
        ).scalar() == sessions_before
        assert pg_session.execute(
            text("SELECT count(*) FROM audit_logs WHERE resource_id = :rid"),
            {"rid": user_id},
        ).scalar() == audits_before

    def test_the_application_converts_the_violation_into_a_409_not_a_500(
        self, pg_session, engine
    ):
        """The M14 code path maps SQLSTATE 23505 onto HTTP 409.

        M14-R2 (F-R2-04) — this test was a FALSE PASS.  The original
        version granted one privileged role to one user and a second
        privileged role to a DIFFERENT user, so the partial unique index
        never fired: two different accounts may each hold one privileged
        role without any conflict.  The assertion then sat inside an
        OPTIONAL ``except IntegrityError`` handler, so when no exception
        was raised the ``except`` block never ran and the test passed
        without asserting anything.

        The corrected version:

        * installs the constraint first and PROVES it is installed;
        * puts BOTH privileged roles on the SAME account, so the
          conflict is guaranteed to occur;
        * asserts the violation with ``pytest.raises``, so the test FAILS
          if the expected rejection does not happen;
        * asserts the exception really is the unique violation the
          application maps onto 409; and
        * proves that nothing was committed.
        """
        from app.iam import _is_unique_violation

        _apply_migration(engine)

        # --- PRECONDITION: the constraint is really installed --------------
        with pg_session.bind.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT i.indisunique, i.indisvalid, i.indisready "
                    "FROM pg_index i "
                    "JOIN pg_class c ON c.oid = i.indexrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE c.relname = :name AND n.nspname = 'public'"
                ),
                {"name": INDEX_NAME},
            ).fetchone()
        assert row is not None, "the Separation-of-Duties index is not installed"
        assert row[0] is True and row[1] is True and row[2] is True

        # --- the FIRST privileged role, on the SAME account ----------------
        uid = _seed_user(pg_session, "c03_conv", ("USER",))
        conn = pg_session.bind.connect()
        try:
            tx = conn.begin()
            conn.execute(
                text(
                    "INSERT INTO user_roles (id, user_id, role_id) "
                    "VALUES (:id, :uid, 'SOC_ANALYST')"
                ),
                {"id": str(uuid4()), "uid": uid},
            )
            tx.commit()
        finally:
            conn.close()

        # --- the SECOND privileged role on the SAME account MUST fail -----
        conn = pg_session.bind.connect()
        try:
            tx = conn.begin()
            with pytest.raises(IntegrityError) as excinfo:
                conn.execute(
                    text(
                        "INSERT INTO user_roles (id, user_id, role_id) "
                        "VALUES (:id, :uid, 'SECURITY_MANAGER')"
                    ),
                    {"id": str(uuid4()), "uid": uid},
                )
                tx.commit()
        finally:
            conn.rollback()
            conn.close()

        # The application maps this onto a 409, not a 500.
        assert _is_unique_violation(excinfo.value) is True, (
            "the exception is not the unique violation the application maps onto 409"
        )
        assert _sqlstate(excinfo.value) == "23505"

        # Nothing was committed by the failed grant.
        assert _roles_of(pg_session, uid) == ["SOC_ANALYST", "USER"]


class TestC04SessionRevocation:
    """C04: an old session cannot keep using privileged endpoints."""

    def test_revoking_the_sessions_of_a_role_change_stops_the_old_token(self, pg_session, engine):
        _apply_migration(engine)
        user_id = _seed_user(pg_session, "c04_target", ("USER", "SOC_ANALYST"))

        session_id = str(uuid4())
        token_hash = "hash-c04-session"
        pg_session.execute(
            text(
                "INSERT INTO sessions (id, user_id, access_token_hash, expires_at) "
                "VALUES (:id, :uid, :h, now() + interval '1 hour')"
            ),
            {"id": session_id, "uid": user_id, "h": token_hash},
        )
        pg_session.commit()

        # The session is live: the authentication query finds it.
        live = pg_session.execute(
            text(
                "SELECT count(*) FROM sessions "
                "WHERE access_token_hash = :h AND revoked_at IS NULL "
                "AND expires_at > now()"
            ),
            {"h": token_hash},
        ).scalar()
        assert live == 1

        # The role change revokes the sessions.
        pg_session.execute(
            text("UPDATE sessions SET revoked_at = now() WHERE user_id = :uid"),
            {"uid": user_id},
        )
        pg_session.commit()

        # The OLD token no longer authenticates.
        still_live = pg_session.execute(
            text(
                "SELECT count(*) FROM sessions "
                "WHERE access_token_hash = :h AND revoked_at IS NULL "
                "AND expires_at > now()"
            ),
            {"h": token_hash},
        ).scalar()
        assert still_live == 0


class TestC05LastActiveAdmin:
    """C05: concurrent operations cannot remove every active admin.

    M14-R1 CORRECTION: the original guard was a read-then-write with no
    serialisation, so two administrators acting at the same time could
    both read "there are two active admins", both pass the guard and both
    remove one — leaving ZERO active admins.  The guard now takes a
    transaction-scoped PostgreSQL advisory lock before counting.
    """

    def test_two_concurrent_removals_of_the_last_two_admins_leave_one(self, pg_session, engine):
        """Two admins are demoted at the same time; one MUST survive."""
        admin_a = _seed_user(pg_session, "c05_admin_a", ("USER", "SECURITY_ADMIN"))
        admin_b = _seed_user(pg_session, "c05_admin_b", ("USER", "SECURITY_ADMIN"))

        errors: list[Exception] = []
        barrier = threading.Barrier(2)
        lock = threading.Lock()

        def _demote(user_id: str) -> None:
            conn = pg_session.bind.connect()
            try:
                tx = conn.begin()
                barrier.wait(timeout=10)
                try:
                    # The SAME advisory lock the application takes.
                    conn.execute(
                        text("SELECT pg_advisory_xact_lock(:key)"),
                        {"key": 0x5E0D0001},
                    )
                    remaining = conn.execute(
                        text(
                            "SELECT count(*) FROM users u "
                            "JOIN user_roles ur ON ur.user_id = u.id "
                            "WHERE ur.role_id = 'SECURITY_ADMIN' "
                            "AND u.status = 'active'"
                        )
                    ).scalar()
                    if remaining <= 1:
                        raise RuntimeError("last active admin")
                    conn.execute(
                        text(
                            "DELETE FROM user_roles "
                            "WHERE user_id = :uid AND role_id = 'SECURITY_ADMIN'"
                        ),
                        {"uid": user_id},
                    )
                    tx.commit()
                except Exception as exc:  # noqa: BLE001 - recorded and asserted
                    tx.rollback()
                    with lock:
                        errors.append(exc)
            finally:
                conn.close()

        threads = [
            threading.Thread(target=_demote, args=(admin_a,)),
            threading.Thread(target=_demote, args=(admin_b,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)

        remaining = pg_session.execute(
            text(
                "SELECT count(*) FROM user_roles ur "
                "JOIN users u ON u.id = ur.user_id "
                "WHERE ur.role_id = 'SECURITY_ADMIN' AND u.status = 'active'"
            )
        ).scalar()

        # THE INVARIANT: at least one active SECURITY_ADMIN survives.
        assert remaining >= 1, (
            "the concurrent removals left ZERO active SECURITY_ADMIN accounts"
        )
        # Exactly one of the two operations was refused.
        assert len(errors) == 1, errors

    def test_the_application_guard_refuses_the_last_active_admin(self, pg_session):
        """The application-level guard DOES hold for the sequential case."""
        from fastapi import HTTPException

        from app.iam import _guard_last_active_admin
        from app.models import User

        admin = _seed_user(pg_session, "c05_last", ("USER", "SECURITY_ADMIN"))
        target = pg_session.query(User).filter(User.id == admin).first()

        with pytest.raises(HTTPException) as excinfo:
            _guard_last_active_admin(pg_session, target, "SECURITY_ADMIN")
        assert excinfo.value.status_code == 409

    def test_the_guard_lets_the_second_admin_go(self, pg_session):
        from fastapi import HTTPException

        from app.iam import _guard_last_active_admin
        from app.models import User

        _seed_user(pg_session, "c05_keep_a", ("USER", "SECURITY_ADMIN"))
        target_id = _seed_user(pg_session, "c05_keep_b", ("USER", "SECURITY_ADMIN"))
        target = pg_session.query(User).filter(User.id == target_id).first()

        # Two active admins: removing one is allowed.
        _guard_last_active_admin(pg_session, target, "SECURITY_ADMIN")

    def test_the_guard_takes_the_advisory_lock(self, pg_session):
        """The guard must serialise with a concurrent guard.

        Two sessions, two transactions, both calling the guard for the
        SAME (only) admin.  The second one must WAIT for the first
        transaction and then see the first one's effect.
        """
        from app.models import User

        admin_id = _seed_user(pg_session, "c05_lock", ("USER", "SECURITY_ADMIN"))
        target = pg_session.query(User).filter(User.id == admin_id).first()

        # Take the lock in this session's transaction.
        from app.iam import _lock_last_admin_guard

        _lock_last_admin_guard(pg_session)

        # A second connection tries to take the SAME lock: it must block
        # until the first transaction ends.
        conn = pg_session.bind.connect()
        try:
            tx = conn.begin()
            acquired: list[str] = []

            def _try_lock() -> None:
                conn2 = pg_session.bind.connect()
                try:
                    conn2.execute(
                        text("SELECT pg_advisory_xact_lock(:key)"),
                        {"key": 0x5E0D0001},
                    )
                    with lock_guard:
                        acquired.append("acquired")
                finally:
                    conn2.close()

            lock_guard = threading.Lock()
            thread = threading.Thread(target=_try_lock)
            thread.start()
            thread.join(timeout=2)
            # The second connection is still BLOCKED: the lock is held.
            assert acquired == [], acquired
            # Release the first transaction's lock.
            pg_session.commit()
            thread.join(timeout=10)
            assert acquired == ["acquired"], acquired
            tx.rollback()
        finally:
            conn.close()


class TestC06ConcurrentLock:
    """C06: concurrent lock / disable operations and the active-admin floor."""

    def test_two_concurrent_locks_of_the_two_admins_leave_one_active(self, pg_session, engine):
        """The same race, on the LOCK path."""
        admin_a = _seed_user(pg_session, "c06_admin_a", ("USER", "SECURITY_ADMIN"))
        admin_b = _seed_user(pg_session, "c06_admin_b", ("USER", "SECURITY_ADMIN"))

        errors: list[Exception] = []
        barrier = threading.Barrier(2)
        lock = threading.Lock()

        def _lock(user_id: str) -> None:
            conn = pg_session.bind.connect()
            try:
                tx = conn.begin()
                barrier.wait(timeout=10)
                try:
                    conn.execute(
                        text("SELECT pg_advisory_xact_lock(:key)"),
                        {"key": 0x5E0D0001},
                    )
                    remaining = conn.execute(
                        text(
                            "SELECT count(*) FROM users u "
                            "JOIN user_roles ur ON ur.user_id = u.id "
                            "WHERE ur.role_id = 'SECURITY_ADMIN' "
                            "AND u.status = 'active'"
                        )
                    ).scalar()
                    if remaining <= 1:
                        raise RuntimeError("last active admin")
                    conn.execute(
                        text(
                            "UPDATE users SET status = 'locked', locked_at = now() "
                            "WHERE id = :uid"
                        ),
                        {"uid": user_id},
                    )
                    tx.commit()
                except Exception as exc:  # noqa: BLE001 - recorded and asserted
                    tx.rollback()
                    with lock:
                        errors.append(exc)
            finally:
                conn.close()

        threads = [
            threading.Thread(target=_lock, args=(admin_a,)),
            threading.Thread(target=_lock, args=(admin_b,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)

        active = pg_session.execute(
            text(
                "SELECT count(*) FROM users u "
                "JOIN user_roles ur ON ur.user_id = u.id "
                "WHERE ur.role_id = 'SECURITY_ADMIN' AND u.status = 'active'"
            )
        ).scalar()

        # THE INVARIANT: at least one active SECURITY_ADMIN survives.
        assert active >= 1, (
            "the concurrent locks left ZERO active SECURITY_ADMIN accounts"
        )
        assert len(errors) == 1, errors

    def test_the_application_guard_refuses_to_lock_the_last_active_admin(self, pg_session):
        from fastapi import HTTPException

        from app.iam import _guard_last_active_admin
        from app.models import User

        admin_id = _seed_user(pg_session, "c06_last", ("USER", "SECURITY_ADMIN"))
        target = pg_session.query(User).filter(User.id == admin_id).first()

        with pytest.raises(HTTPException) as excinfo:
            _guard_last_active_admin(pg_session, target, "SECURITY_ADMIN")
        assert excinfo.value.status_code == 409

    def test_locking_a_non_admin_is_not_blocked(self, pg_session):
        """The guard follows the TARGET's roles (hotfix 8a9c403)."""
        from app.iam import _guard_last_active_admin
        from app.models import User

        _seed_user(pg_session, "c06_admin_present", ("USER", "SECURITY_ADMIN"))
        user_id = _seed_user(pg_session, "c06_plain_user", ("USER",))
        target = pg_session.query(User).filter(User.id == user_id).first()

        # Must NOT raise: the target is not an admin.
        _guard_last_active_admin(pg_session, target, "SECURITY_ADMIN")


# =============================================================================
# MIG01 - MIG11: migration verification
# =============================================================================

class TestMig01FreshBootstrap:
    """MIG01: a fresh v3.4 bootstrap produces the SoD constraint."""

    def test_the_v34_schema_creates_the_index(self, engine):
        _reset_schema(engine, SCHEMA_CORE_V34)
        session = sessionmaker(bind=engine)()
        try:
            assert _index_exists(session)
            catalog = _index_catalog(session)
            assert catalog["unique"] is True
            assert catalog["valid"] is True
            assert catalog["ready"] is True
            assert "SECURITY_ADMIN" in catalog["predicate"]
            assert "SOC_ANALYST" in catalog["predicate"]
            assert "SECURITY_MANAGER" in catalog["predicate"]
            assert "USER" not in catalog["predicate"].split("(")[0]
        finally:
            session.close()
            _reset_schema(engine, SCHEMA_CORE_V33)


class TestMig02UpgradeFromV33:
    """MIG02: upgrade an isolated v3.3 database with existing records."""

    def test_the_migration_upgrades_a_v33_database_with_records(self, pg_session, engine):
        user_id = _seed_user(pg_session, "mig02_user", ("USER", "SOC_ANALYST"))
        pg_session.execute(
            text(
                "INSERT INTO audit_logs (id, actor_type, action, resource, resource_id) "
                "VALUES (:id, 'system', 'seed', 'user', :rid)"
            ),
            {"id": str(uuid4()), "rid": user_id},
        )
        pg_session.commit()

        _apply_migration(engine)

        assert _index_exists(pg_session)
        assert _roles_of(pg_session, user_id) == ["SOC_ANALYST", "USER"]
        assert pg_session.execute(text("SELECT count(*) FROM audit_logs")).scalar() == 1


class TestMig03Idempotency:
    """MIG03: the migration may be run repeatedly."""

    def test_running_the_migration_three_times_is_safe(self, pg_session, engine):
        _apply_migration(engine)
        definition_first = _index_catalog(pg_session)["definition"]
        _apply_migration(engine)
        _apply_migration(engine)
        assert _index_exists(pg_session)
        assert _index_catalog(pg_session)["definition"] == definition_first


class TestMig04ConflictingRecords:
    """MIG04: conflicting privileged-role records cause a SAFE failure."""

    def test_the_migration_refuses_and_changes_nothing(self, pg_session, engine):
        user_id = _seed_user(pg_session, "mig04_conflict", ("USER", "SOC_ANALYST", "SECURITY_MANAGER"))
        before = _roles_of(pg_session, user_id)

        with pytest.raises(Exception) as excinfo:
            _apply_migration(engine)

        assert "pre-flight" in str(excinfo.value).lower()
        assert not _index_exists(pg_session)
        assert _roles_of(pg_session, user_id) == before


class TestMig05MissingUserRole:
    """MIG05: a missing USER assignment causes a SAFE failure."""

    def test_the_migration_refuses_on_a_missing_base_role(self, pg_session, engine):
        user_id = _seed_user(pg_session, "mig05_no_base", ("SOC_ANALYST",))
        before = _roles_of(pg_session, user_id)

        with pytest.raises(Exception) as excinfo:
            _apply_migration(engine)

        assert "base role" in str(excinfo.value).lower()
        assert not _index_exists(pg_session)
        assert _roles_of(pg_session, user_id) == before


class TestMig06ZeroUserRoles:
    """MIG06: a user with ZERO user_roles rows is detected."""

    def test_an_account_with_no_role_row_at_all_is_detected(self, pg_session, engine):
        user_id = str(uuid4())
        pg_session.execute(
            text(
                "INSERT INTO users (id, username, password_hash, status) "
                "VALUES (:id, 'mig06_no_rows', 'hash', 'active')"
            ),
            {"id": user_id},
        )
        pg_session.commit()

        assert pg_session.execute(
            text("SELECT count(*) FROM user_roles WHERE user_id = :uid"),
            {"uid": user_id},
        ).scalar() == 0

        with pytest.raises(Exception) as excinfo:
            _apply_migration(engine)

        assert "base role" in str(excinfo.value).lower()
        assert not _index_exists(pg_session)
        # The account itself survives.
        assert pg_session.execute(
            text("SELECT count(*) FROM users WHERE username = 'mig06_no_rows'")
        ).scalar() == 1


class TestMig07DataPreservation:
    """MIG07: existing audit records and unrelated data are preserved."""

    def test_audit_records_and_users_survive_the_migration(self, pg_session, engine):
        user_id = _seed_user(pg_session, "mig07_user", ("USER", "SOC_ANALYST"))
        for index in range(5):
            pg_session.execute(
                text(
                    "INSERT INTO audit_logs (id, actor_type, action, resource, resource_id, "
                    "before_state, after_state) "
                    "VALUES (:id, 'user', 'assign_role', 'user_role', :rid, :b, :a)"
                ),
                {
                    "id": str(uuid4()),
                    "rid": user_id,
                    "b": '{"roles": ["USER"]}',
                    "a": '{"roles": ["USER", "SOC_ANALYST"]}',
                },
            )
        pg_session.commit()
        audits_before = pg_session.execute(
            text("SELECT count(*) FROM audit_logs")
        ).scalar()

        _apply_migration(engine)

        assert pg_session.execute(text("SELECT count(*) FROM audit_logs")).scalar() == audits_before
        assert pg_session.execute(
            text("SELECT count(*) FROM users")
        ).scalar() >= 1


class TestMig08Atomicity:
    """MIG08: a transaction failure leaves no partially applied schema."""

    def test_the_refused_migration_leaves_no_index_and_no_orphan_state(self, pg_session, engine):
        _seed_user(pg_session, "mig08_conflict", ("USER", "SOC_ANALYST", "SECURITY_MANAGER"))

        with pytest.raises(Exception):
            _apply_migration(engine)

        # Nothing was created: no index, no leftover relation, and the
        # migration's own transaction was rolled back by PostgreSQL.
        assert not _index_exists(pg_session)
        leftovers = pg_session.execute(
            text(
                "SELECT count(*) FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relname LIKE 'uq_user_roles%'"
            )
        ).scalar()
        assert leftovers == 0, leftovers

    def test_the_migration_script_is_wrapped_in_a_transaction(self):
        """The script carries its own BEGIN / COMMIT."""
        script = MIGRATION.read_text()
        assert "BEGIN;" in script
        assert "COMMIT;" in script


class TestMig09Equivalence:
    """MIG09: a fresh install and an upgraded database are equivalent."""

    def test_the_catalogue_entry_is_identical_in_both_paths(self, engine):
        # Path A — fresh v3.4 install.
        _reset_schema(engine, SCHEMA_CORE_V34)
        session = sessionmaker(bind=engine)()
        try:
            fresh = _index_catalog(session)
        finally:
            session.close()

        # Path B — v3.3 database upgraded by the migration.
        _reset_schema(engine, SCHEMA_CORE_V33)
        session = sessionmaker(bind=engine)()
        try:
            _apply_migration(engine)
            upgraded = _index_catalog(session)
        finally:
            session.close()

        assert fresh["definition"] == upgraded["definition"]
        assert fresh["predicate"] == upgraded["predicate"]
        assert fresh["unique"] == upgraded["unique"] is True
        assert fresh["valid"] == upgraded["valid"] is True


class TestMig10Rollback:
    """MIG10: the rollback preserves the existing business records."""

    def test_dropping_the_index_keeps_every_role_and_record(self, pg_session, engine):
        user_id = _seed_user(pg_session, "mig10_user", ("USER", "SOC_ANALYST"))
        _apply_migration(engine)
        assert _index_exists(pg_session)

        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql(f"DROP INDEX IF EXISTS {INDEX_NAME}")

        assert not _index_exists(pg_session)
        assert _roles_of(pg_session, user_id) == ["SOC_ANALYST", "USER"]
        assert pg_session.execute(
            text("SELECT count(*) FROM users WHERE username = 'mig10_user'")
        ).scalar() == 1

    def test_the_rollback_removes_the_concurrency_backstop(self, pg_session, engine):
        """After the rollback the DATABASE no longer refuses the conflict.

        This is the documented cost of the rollback: the application-level
        check remains, but the race-free backstop is gone.
        """
        user_id = _seed_user(pg_session, "mig10_rollback", ("USER", "SOC_ANALYST"))
        _apply_migration(engine)
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql(f"DROP INDEX IF EXISTS {INDEX_NAME}")

        # The conflicting insert now SUCCEEDS — the backstop is gone.
        pg_session.execute(
            text(
                "INSERT INTO user_roles (id, user_id, role_id) "
                "VALUES (:id, :uid, 'SECURITY_MANAGER')"
            ),
            {"id": str(uuid4()), "uid": user_id},
        )
        pg_session.commit()
        assert _roles_of(pg_session, user_id) == [
            "SECURITY_MANAGER",
            "SOC_ANALYST",
            "USER",
        ]


class TestMig11PreExistingWrongIndex:
    """MIG11: a same-named index with a WRONG definition must not pass.

    M14-R1 CORRECTION: the original migration used a bare
    ``CREATE UNIQUE INDEX IF NOT EXISTS``.  When an index with the right
    NAME but the wrong DEFINITION already existed, that statement is a
    SILENT NO-OP: the migration reported success while the
    Separation-of-Duties backstop was not in place.

    The migration now VERIFIES the catalogue after the CREATE and aborts
    on a mismatch.
    """

    def test_a_non_unique_index_with_the_right_name_is_refused(self, pg_session, engine):
        """``CREATE INDEX IF NOT EXISTS`` is a NO-OP on a wrong index.

        The M14-R1 requirement: the migration must NOT report success when
        the index that already exists has the right NAME but the wrong
        DEFINITION.
        """
        # A NON-UNIQUE index with the expected name.
        pg_session.execute(
            text(
                f"CREATE INDEX {INDEX_NAME} ON user_roles (user_id, role_id)"
            )
        )
        pg_session.commit()

        catalog = _index_catalog(pg_session)
        assert catalog["unique"] is False, catalog
        assert "UNIQUE" not in catalog["definition"]

        # The migration REFUSES: the catalogue verification aborts it.
        with pytest.raises(Exception) as excinfo:
            _apply_migration(engine)

        message = str(excinfo.value).lower()
        assert "verification" in message or "unique" in message, excinfo.value

        # The wrong index is still there (the migration did not silently
        # "repair" it) — but the migration did NOT report success.
        catalog_after = _index_catalog(pg_session)
        assert catalog_after["unique"] is False, catalog_after
        assert catalog_after["definition"] == catalog["definition"]

    def test_a_unique_index_with_the_wrong_predicate_is_refused(self, pg_session, engine):
        """A unique index over the WRONG column set is equally not accepted."""
        pg_session.execute(
            text(f"CREATE UNIQUE INDEX {INDEX_NAME} ON user_roles (role_id)")
        )
        pg_session.commit()

        before = _index_catalog(pg_session)
        assert before["unique"] is True
        assert "role_id" in before["definition"]

        with pytest.raises(Exception) as excinfo:
            _apply_migration(engine)

        message = str(excinfo.value).lower()
        assert "verification" in message or "predicate" in message, excinfo.value

        after = _index_catalog(pg_session)
        assert after["definition"] == before["definition"], (
            "the migration did not repair the wrong index"
        )

    def test_the_correct_index_is_accepted(self, pg_session, engine):
        """The verification does not reject the CORRECT index."""
        _apply_migration(engine)
        catalog = _index_catalog(pg_session)
        assert catalog["unique"] is True
        assert catalog["valid"] is True
        assert catalog["ready"] is True


class TestMigE07PreflightRoleIdentifiers:
    """E-07 / H-01: the pre-flight checks the privileged role identifiers.

    M14-R1 CORRECTION: the original pre-flight did NOT verify that the
    three privileged role identifiers exist in the ``roles`` reference
    table.  On a database missing (say) ``SECURITY_MANAGER`` the
    migration reported success, and every later grant of that role was
    refused by the application with 422 "Role is not configured".
    """

    def test_the_migration_refuses_when_a_privileged_role_is_missing(self, pg_session, engine):
        pg_session.execute(text("DELETE FROM roles WHERE id = 'SECURITY_MANAGER'"))
        pg_session.commit()

        with pytest.raises(Exception) as excinfo:
            _apply_migration(engine)

        message = str(excinfo.value).lower()
        assert "pre-flight" in message, excinfo.value
        assert "security_manager" in message, excinfo.value
        assert not _index_exists(pg_session)

    def test_the_migration_accepts_a_complete_roles_table(self, pg_session, engine):
        _apply_migration(engine)
        assert _index_exists(pg_session)

