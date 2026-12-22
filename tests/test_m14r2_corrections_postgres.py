"""M14-R2 — targeted corrections verified against a REAL PostgreSQL.

This module is the **correction** half of M14-R2.  The Project Leader's
independent review of the M14-R1 archive produced five findings
(F-R2-01 … F-R2-05).  Each one is verified here.

What this module is
-------------------
It verifies the CORRECTIONS, and it separates the four kinds of evidence
explicitly, because the Leader asked for that separation:

  * **Static verification** — the source-level checks.
  * **Database-mechanism tests** — the catalogue and constraint checks
    (F-R2-01).  These prove the DATABASE refuses the wrong shape.
  * **Production-handler tests** — the real ``app.iam`` handlers invoked
    with genuine overlapping PostgreSQL transactions (F-R2-03, F-R2-05).
    These prove the APPLICATION behaves correctly.
  * **HTTP integration tests** — the FastAPI route over the real
    PostgreSQL engine (F-R2-04's HTTP contract).

The M14-R1 module's C05/C06 tests manually reproduced the locking and
mutation algorithm with raw SQL.  Those are kept — they are legitimate
database-mechanism evidence — but they are NOT presented as end-to-end
API verification.  The tests in this module drive the actual handlers.

Everything here runs against a DISPOSABLE database that THIS RUN created
and owns.  See ``tests/owned_postgres.py``.
"""
from __future__ import annotations

import os
import pathlib
import threading
from uuid import uuid4

import psycopg
import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from tests.owned_postgres import (
    create_owned_database,
    drop_owned_database,
    quote_identifier,
)
from tests.postgres_env import missing_postgres_env_vars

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
INDEX_NAME = "uq_user_roles_single_privileged"

pytestmark = pytest.mark.skipif(
    bool(missing_postgres_env_vars()),
    reason=(
        "NOT RUN - PostgreSQL is not configured, so the M14-R2 correction "
        "tests were skipped. Missing environment variable(s): "
        + ", ".join(missing_postgres_env_vars())
    ),
)


# =============================================================================
# Fixtures
# =============================================================================

@pytest.fixture(scope="module")
def owned_db():
    """The DISPOSABLE database this run created and therefore owns."""
    owned = None
    try:
        owned = create_owned_database("the M14-R2 correction tests")
        yield owned
    finally:
        if owned is not None:
            print(f"\n[M14-R2 ownership] {drop_owned_database(owned)}")


@pytest.fixture(scope="module")
def engine(owned_db) -> sa.engine.Engine:
    eng = create_engine(owned_db.url, future=True)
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
    """A session on a database bootstrapped from the v3.3 schema."""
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


# =============================================================================
# Helpers
# =============================================================================

def _seed_user(session, username: str, role_ids: tuple[str, ...], status: str = "active") -> str:
    """Create a user with the given roles and return its id."""
    user_id = str(uuid4())
    session.execute(
        text(
            "INSERT INTO users (id, username, password_hash, status) "
            "VALUES (:id, :username, 'hash', :status)"
        ),
        {"id": user_id, "username": username, "status": status},
    )
    for role_id in role_ids:
        session.execute(
            text(
                "INSERT INTO user_roles (id, user_id, role_id) "
                "VALUES (:id, :uid, :role)"
            ),
            {"id": str(uuid4()), "uid": user_id, "role": role_id},
        )
    session.commit()
    return user_id


def _apply_migration(engine) -> None:
    """Apply the M14 migration to the database."""
    with engine.begin() as conn:
        conn.execute(text(MIGRATION.read_text()))


def _sqlstate(exc: BaseException) -> str | None:
    orig = getattr(exc, "orig", None)
    if orig is None:
        return None
    code = getattr(orig, "pgcode", None)
    if code is None:
        diag = getattr(orig, "diag", None)
        code = getattr(diag, "sqlstate", None)
    return code


def _roles_of(session, user_id: str) -> list[str]:
    return sorted(
        row[0]
        for row in session.execute(
            text("SELECT role_id FROM user_roles WHERE user_id = :uid"),
            {"uid": user_id},
        )
    )


def token_hash_of_caller(session, caller_id: str) -> str:
    """The session hash of the caller's live session.

    The HTTP tests need a token that belongs to the CALLER (the
    administrator performing the change), not to the target.
    """
    row = session.execute(
        text(
            "SELECT access_token_hash FROM sessions "
            "WHERE user_id = :uid AND revoked_at IS NULL LIMIT 1"
        ),
        {"uid": caller_id},
    ).fetchone()
    assert row is not None, "the caller has no live session"
    return row[0]


def _active_admin_count(session) -> int:
    return int(
        session.execute(
            text(
                "SELECT count(*) FROM users u "
                "JOIN user_roles ur ON ur.user_id = u.id "
                "WHERE ur.role_id = 'SECURITY_ADMIN' AND u.status = 'active'"
            )
        ).scalar()
    )


# =============================================================================
# F-R2-01 — the migration catalogue verification
# =============================================================================
# EVIDENCE CLASS: DATABASE-MECHANISM.
#
# The M14-R1 verifier used LIKE substring matching for the predicate and
# for the index definition.  These tests prove the CORRECTED verifier
# accepts the intended index and REFUSES every weaker or wrong one.

def _create_index_variant(engine, ddl: str) -> None:
    """Create a candidate index with the given DDL."""
    with engine.begin() as conn:
        conn.execute(text(ddl))


def _run_migration_expect_failure(engine) -> str:
    """Run the migration and return the error message it raised.

    The migration is executed as a whole script, so a refusal surfaces
    as a database error.  The message is returned so the test can assert
    WHICH refusal happened.
    """
    try:
        with engine.begin() as conn:
            conn.execute(text(MIGRATION.read_text()))
    except sa.exc.DBAPIError as exc:
        message = str(getattr(exc, "orig", exc))
        return message
    return ""


class TestF01IndexVerification:
    """F-R2-01: the corrected catalogue verification."""

    # -- the ACCEPTED case -------------------------------------------------
    def test_the_intended_index_is_accepted(self, pg_session, engine):
        """The canonical index passes the verification."""
        _apply_migration(engine)

        with pg_session.bind.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT i.indisunique, i.indisvalid, i.indisready, "
                    "i.indnkeyatts, i.indnatts, "
                    "pg_get_expr(i.indpred, i.indrelid) "
                    "FROM pg_index i "
                    "JOIN pg_class c ON c.oid = i.indexrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE c.relname = :name AND n.nspname = 'public'"
                ),
                {"name": INDEX_NAME},
            ).fetchone()

        assert row is not None, "the migration did not create the index"
        assert row[0] is True, "the index is not UNIQUE"
        assert row[1] is True, "the index is not VALID"
        assert row[2] is True, "the index is not READY"
        assert row[3] == 1, "the index has more than one key column"
        assert row[4] == 1, "the index has additional (INCLUDE) columns"
        assert "SECURITY_ADMIN" in row[5]

    def test_an_accepted_index_really_rejects_a_conflicting_privileged_grant(
        self, pg_session, engine
    ):
        """The accepted index must GENUINELY enforce mutual exclusivity.

        This is the point of the whole finding: a composite index on
        (user_id, role_id) would have passed the M14-R1 checks while
        enforcing nothing.  Here the SAME account must not be able to
        hold two privileged roles.
        """
        _apply_migration(engine)
        user_id = _seed_user(pg_session, "f01_same_account", ("USER", "SOC_ANALYST"))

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

        assert _sqlstate(excinfo.value) == "23505", (
            "the index did not reject the conflicting privileged role"
        )
        assert _roles_of(pg_session, user_id) == ["SOC_ANALYST", "USER"]

    def test_the_base_user_role_is_still_grantable(self, pg_session, engine):
        """The partial predicate must not block the base role."""
        _apply_migration(engine)
        user_id = _seed_user(pg_session, "f01_base_role", ())
        pg_session.execute(
            text(
                "INSERT INTO user_roles (id, user_id, role_id) "
                "VALUES (:id, :uid, 'USER')"
            ),
            {"id": str(uuid4()), "uid": user_id},
        )
        pg_session.commit()
        assert "USER" in _roles_of(pg_session, user_id)

    # -- the REFUSED cases -------------------------------------------------
    def test_a_non_unique_index_is_refused(self, pg_session, engine):
        """A NON-UNIQUE index does not enforce mutual exclusivity."""
        _create_index_variant(
            engine,
            f"CREATE INDEX {INDEX_NAME} ON user_roles (user_id) "
            "WHERE role_id IN ('SECURITY_ADMIN','SOC_ANALYST','SECURITY_MANAGER')",
        )
        message = _run_migration_expect_failure(engine)
        assert "not a valid, ready, UNIQUE index" in message, message

    def test_a_wrong_key_column_is_refused(self, pg_session, engine):
        """The key must be user_id, not role_id."""
        _create_index_variant(
            engine,
            f"CREATE UNIQUE INDEX {INDEX_NAME} ON user_roles (role_id) "
            "WHERE role_id IN ('SECURITY_ADMIN','SOC_ANALYST','SECURITY_MANAGER')",
        )
        message = _run_migration_expect_failure(engine)
        assert "instead of user_id" in message, message

    def test_a_composite_unique_index_is_refused(self, pg_session, engine):
        """A composite (user_id, role_id) index enforces NOTHING.

        This is the exact escape the Leader identified: the pair is
        unique, so the same account can still hold two privileged roles,
        yet the M14-R1 substring checks would have passed it.
        """
        _create_index_variant(
            engine,
            f"CREATE UNIQUE INDEX {INDEX_NAME} ON user_roles (user_id, role_id) "
            "WHERE role_id IN ('SECURITY_ADMIN','SOC_ANALYST','SECURITY_MANAGER')",
        )
        message = _run_migration_expect_failure(engine)
        assert "key column(s)" in message, message
        assert "mutual exclusivity" in message, message

    def test_a_semantically_incorrect_predicate_is_refused(self, pg_session, engine):
        """A predicate with all three role strings but wrong semantics.

        The M14-R1 check was three LIKE substrings, so this predicate
        would have PASSED it while admitting the base role into the
        privileged set.
        """
        _create_index_variant(
            engine,
            f"CREATE UNIQUE INDEX {INDEX_NAME} ON user_roles (user_id) "
            "WHERE role_id IN ('SECURITY_ADMIN','SOC_ANALYST','SECURITY_MANAGER') "
            "OR role_id = 'USER'",
        )
        message = _run_migration_expect_failure(engine)
        assert "does not match the intended expression" in message, message

    def test_a_predicate_with_a_missing_condition_is_refused(self, pg_session, engine):
        """Two of the three privileged roles is not enough."""
        _create_index_variant(
            engine,
            f"CREATE UNIQUE INDEX {INDEX_NAME} ON user_roles (user_id) "
            "WHERE role_id IN ('SECURITY_ADMIN','SOC_ANALYST')",
        )
        message = _run_migration_expect_failure(engine)
        assert "does not match the intended expression" in message, message

    def test_a_predicate_with_an_additional_condition_is_refused(self, pg_session, engine):
        """An extra condition narrows the index in an unintended way."""
        _create_index_variant(
            engine,
            f"CREATE UNIQUE INDEX {INDEX_NAME} ON user_roles (user_id) "
            "WHERE role_id IN ('SECURITY_ADMIN','SOC_ANALYST','SECURITY_MANAGER') "
            "AND user_id IS NOT NULL",
        )
        message = _run_migration_expect_failure(engine)
        assert "does not match the intended expression" in message, message

    def test_an_index_on_the_wrong_relation_is_refused(self, pg_session, engine):
        """The index must be on public.user_roles."""
        _create_index_variant(
            engine,
            f"CREATE UNIQUE INDEX {INDEX_NAME} ON audit_logs (id) WHERE id IS NOT NULL",
        )
        message = _run_migration_expect_failure(engine)
        assert "instead of public.user_roles" in message, message

    def test_an_expression_index_is_refused(self, pg_session, engine):
        """The key must be a plain column, not an expression."""
        _create_index_variant(
            engine,
            f"CREATE UNIQUE INDEX {INDEX_NAME} ON user_roles (lower(user_id::text)) "
            "WHERE role_id IN ('SECURITY_ADMIN','SOC_ANALYST','SECURITY_MANAGER')",
        )
        message = _run_migration_expect_failure(engine)
        assert "EXPRESSION index" in message, message

    def test_a_non_partial_index_is_refused(self, pg_session, engine):
        """A non-partial index would reject even the base USER role."""
        _create_index_variant(
            engine,
            f"CREATE UNIQUE INDEX {INDEX_NAME} ON user_roles (user_id)",
        )
        message = _run_migration_expect_failure(engine)
        assert "not a partial index" in message, message

    # -- rerun and preservation --------------------------------------------
    def test_the_migration_reruns_cleanly_on_an_already_migrated_database(
        self, pg_session, engine
    ):
        """A second run of the migration is a no-op that still verifies."""
        _apply_migration(engine)
        # The second run must succeed: the index already exists and the
        # verifier must recognise it as correct.
        _apply_migration(engine)

        with pg_session.bind.connect() as conn:
            count = conn.execute(
                text(
                    "SELECT count(*) FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE c.relname = :name AND n.nspname = 'public'"
                ),
                {"name": INDEX_NAME},
            ).scalar()
        assert count == 1, "the rerun created a duplicate index"

    def test_a_refusal_preserves_the_existing_index_and_the_data(
        self, pg_session, engine
    ):
        """A refusal must NOT drop or replace the existing index.

        The migration is forbidden from silently repairing a wrong
        definition — it aborts and leaves the database exactly as it was.
        """
        _create_index_variant(
            engine,
            f"CREATE UNIQUE INDEX {INDEX_NAME} ON user_roles (user_id, role_id) "
            "WHERE role_id IN ('SECURITY_ADMIN','SOC_ANALYST','SECURITY_MANAGER')",
        )
        user_id = _seed_user(pg_session, "f01_preserved", ("USER", "SOC_ANALYST"))

        message = _run_migration_expect_failure(engine)
        assert message, "the migration accepted the composite index"

        # The index is still there, with its ORIGINAL definition.
        with pg_session.bind.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT i.indnkeyatts, pg_get_expr(i.indpred, i.indrelid) "
                    "FROM pg_index i "
                    "JOIN pg_class c ON c.oid = i.indexrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE c.relname = :name AND n.nspname = 'public'"
                ),
                {"name": INDEX_NAME},
            ).fetchone()

        assert row is not None, "the refusal dropped the index"
        assert row[0] == 2, "the refusal replaced the index definition"
        assert "SECURITY_ADMIN" in row[1]

        # And the data is untouched.
        assert _roles_of(pg_session, user_id) == ["SOC_ANALYST", "USER"]


# =============================================================================
# F-R2-02 — the disposable database ownership
# =============================================================================
# EVIDENCE CLASS: STATIC + DATABASE-MECHANISM.

class TestF02DatabaseOwnership:
    """F-R2-02: the fixture must never destroy a database it did not create."""

    def test_a_pre_existing_database_is_not_deleted(self, pg_session, engine, owned_db):
        """A database that does NOT carry this run's marker is NOT dropped.

        The M14-R1 fixture ran ``DROP DATABASE IF EXISTS`` on a name it
        derived from ``POSTGRES_DB``.  This test proves the corrected
        cleanup refuses to drop a database it cannot prove it owns.

        M14 Final Gate (FG-01): the test itself used to run a
        ``DROP DATABASE IF EXISTS`` **before** creating the pre-existing
        database — which violated the very safety property it was meant to
        verify.  The pre-creation DROP is removed: the database is
        CREATED, never dropped-then-created.
        """
        from tests.owned_postgres import (
            OwnedDatabase,
            dsn_for,
            drop_owned_database,
            ownership_marker_present,
        )

        # Build a database that this run did NOT create: it has no
        # ownership marker, which is exactly the state of a database that
        # some other process or an earlier run left behind.
        #
        # NOTE: there is deliberately NO ``DROP DATABASE`` before the
        # CREATE.  A pre-existing name must never be resolved by dropping
        # it, and a test that violates that rule cannot prove it.
        other_name = f"{owned_db.name}_preexisting"
        with psycopg.connect(owned_db.admin_url, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(f"CREATE DATABASE {quote_identifier(other_name)}")
        # Give it a table and a row, so the test can prove the DATA
        # survives the refused cleanup.
        with psycopg.connect(dsn_for(other_name), autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "CREATE TABLE users (id uuid PRIMARY KEY, "
                    "username text, password_hash text, status text)"
                )
                cur.execute(
                    "INSERT INTO users (id, username, password_hash, status) "
                    "VALUES (gen_random_uuid(), 'survivor', 'hash', 'active')"
                )

        # It carries no marker, so the cleanup must refuse to drop it.
        assert ownership_marker_present(dsn_for(other_name)) is False

        foreign = OwnedDatabase(
            name=other_name,
            url=dsn_for(other_name),
            admin_url=owned_db.admin_url,
            owner_marker="a-marker-this-run-never-wrote",
            created=True,
        )
        note = drop_owned_database(foreign)
        assert "NOT DROPPED" in note, note

        # The database and its data must still be there.
        with psycopg.connect(foreign.url, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT count(*) FROM users WHERE username='survivor'")
                assert cur.fetchone()[0] == 1, "the pre-existing data was destroyed"

        with psycopg.connect(owned_db.admin_url, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(f"DROP DATABASE IF EXISTS {quote_identifier(other_name)}")

    def test_the_owned_database_carries_its_ownership_marker(self, owned_db):
        """The marker must be present and verifiable in the owned database."""
        from tests.owned_postgres import ownership_marker_present

        assert ownership_marker_present(owned_db.url) is True

    def test_the_owned_database_name_is_unique_per_run(self, owned_db):
        """The name must carry a per-run token, not a fixed suffix."""
        assert "_m14r2_" in owned_db.name
        assert owned_db.name != f"{owned_db.admin_url}"
        # The token part must not be a fixed constant.
        token = owned_db.name.rsplit("_m14r2_", 1)[1]
        assert len(token) >= 12, token
        assert all(c in "0123456789abcdef" for c in token), token

    def test_the_configured_database_is_never_modified(self, owned_db, engine):
        """The CONFIGURED database must not be the one being mutated."""
        import os

        configured = os.environ["POSTGRES_DB"]
        assert owned_db.name != configured, (
            "the owned database IS the configured database"
        )
        assert owned_db.name.startswith(configured)
        assert owned_db.name != configured

    def test_identifiers_are_safely_quoted(self):
        """The quoting helper must reject an unsafe identifier."""
        from tests.owned_postgres import quote_identifier as quote

        assert quote("sentinel_core_test_m14r2_ab12") == '"sentinel_core_test_m14r2_ab12"'
        with pytest.raises(ValueError):
            quote('evil"; DROP DATABASE postgres; --')
        with pytest.raises(ValueError):
            quote("")

    def test_a_missing_createdb_privilege_is_verified_not_guessed(self, monkeypatch):
        """Only a VERIFIED missing privilege may produce a skip.

        The M14-R1 fixture caught every ``psycopg.Error`` and reported it
        as "the role may not have CREATEDB".  This test proves the
        corrected code verifies the prerequisite explicitly.
        """
        import inspect

        from tests import owned_postgres

        source = inspect.getsource(owned_postgres.create_owned_database)
        assert "_has_createdb_privilege" in source, (
            "the prerequisite is not verified explicitly"
        )
        # The blanket exception handler must be GONE.
        assert "except psycopg.Error" not in source, (
            "a blanket psycopg.Error handler would misclassify real failures"
        )


# =============================================================================
# The production-handler harness
# =============================================================================
# EVIDENCE CLASS: PRODUCTION-HANDLER.
#
# The M14-R1 C05/C06 tests reproduced the locking and mutation algorithm
# with raw SQL.  That is legitimate DATABASE-MECHANISM evidence, but it
# is NOT proof that the shipped handlers behave that way — the test
# contained its own copy of the algorithm, so a defect in the real
# handler would not have been detected.
#
# The harness below invokes the REAL ``app.iam`` handlers.  Each worker
# thread opens its OWN connection and its OWN transaction, so the
# transactions genuinely overlap, and the handler under test is the one
# that production uses.

def _make_ctx(session, caller_id: str):
    """A minimal AuthContext for a caller that holds SECURITY_ADMIN.

    The handlers only read ``ctx.user.id`` (the self-approval check) and
    ``ctx.user`` for the audit row, so a real AuthContext over a real
    User row is enough — no token is minted, because the point of these
    tests is the CONCURRENCY, not the authentication.
    """
    from app.authz import AuthContext
    from app.models import User

    user = session.query(User).filter(User.id == caller_id).first()
    return AuthContext(request=None, session=None, user=user, roles=frozenset({"SECURITY_ADMIN"}))


def _call_handler(
    engine,
    handler_name: str,
    caller_id: str,
    *args,
    barrier: threading.Barrier | None = None,
    **kwargs,
):
    """Invoke a real ``app.iam`` handler on its own connection/transaction.

    The transaction is opened **before** the barrier is released, so the
    transactions genuinely OVERLAP: each worker holds an open
    transaction while the other one is inside the handler.

    Returns ``(ok, result_or_exception)``.
    """
    import asyncio

    from app import iam as iam_module

    handler = getattr(iam_module, handler_name)
    maker = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = maker()
    try:
        # Open the transaction explicitly, so it is live at the barrier.
        session.begin()
        if barrier is not None:
            barrier.wait(timeout=30)
        ctx = _make_ctx(session, caller_id)
        request = _FakeRequest()
        coro = handler(*args, request=request, ctx=ctx, db=session)
        result = asyncio.run(coro)
        return True, result
    except Exception as exc:  # noqa: BLE001 - the outcome IS the assertion
        return False, exc
    finally:
        try:
            session.rollback()
        except Exception:  # noqa: BLE001 - the session may already be broken
            pass
        session.close()


class _FakeRequest:
    """The minimal Request surface the handlers touch."""

    def __init__(self):
        self.client = None
        self.headers = {}


def _run_concurrently(engine, barrier: threading.Barrier, workers) -> list:
    """Run the workers on independent connections and collect the outcomes.

    The barrier synchronises the START of the transactions, so the
    transactions genuinely overlap.  ``time.sleep`` is deliberately NOT
    used as the synchroniser.
    """
    results: list = []
    guard = threading.Lock()

    def _worker(fn):
        def _run():
            try:
                outcome = fn()
            except Exception as exc:  # noqa: BLE001 - collected and asserted
                outcome = ("error", exc)
            with guard:
                results.append(outcome)

        return _run

    threads = [threading.Thread(target=_worker(fn)) for fn in workers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return results


# =============================================================================
# F-R2-03 — the last-active-admin guard under real concurrency
# =============================================================================
# EVIDENCE CLASS: PRODUCTION-HANDLER.
#
# The M14-R1 guard took the advisory lock AFTER the eligibility checks,
# and the eligibility checks read state loaded BEFORE the lock.  These
# tests drive the REAL handlers on genuinely overlapping transactions and
# assert the committed result.

class TestF03ProductionConcurrency:
    """F-R2-03: the real handlers preserve the invariant.

    The scenario shape matters.  The guard counts **active** accounts
    that hold ``SECURITY_ADMIN``, so a separate "caller" administrator
    would count towards the population and make the race unreachable.
    The realistic race is therefore: **two administrators, each acting
    on the other**.  Each worker is simultaneously a caller (it needs
    ``SECURITY_ADMIN`` to be authorised) and a target.

    With exactly two active admins, both concurrent removals are
    individually legitimate — the first one leaves one admin — so the
    SECOND one must observe the first one's commit and refuse.  That is
    precisely what the advisory lock plus the fresh read under it
    guarantees.
    """

    @staticmethod
    def _revoke(engine, caller_id: str, target_id: str, barrier):
        def _run():
            return _call_handler(
                engine,
                "revoke_role",
                caller_id,
                target_id,
                "SECURITY_ADMIN",
                barrier=barrier,
            )

        return _run

    @staticmethod
    def _lock(engine, caller_id: str, target_id: str, barrier):
        def _run():
            return _call_handler(
                engine, "lock_user", caller_id, target_id, barrier=barrier
            )

        return _run

    @staticmethod
    def _unlock(engine, caller_id: str, target_id: str, barrier):
        def _run():
            return _call_handler(
                engine, "unlock_user", caller_id, target_id, barrier=barrier
            )

        return _run

    @staticmethod
    def _grant_admin(engine, caller_id: str, target_id: str, barrier):
        from app.schemas import RoleAssignRequest, UserRole

        def _run():
            return _call_handler(
                engine,
                "assign_role",
                caller_id,
                target_id,
                RoleAssignRequest(role=UserRole.SECURITY_ADMIN),
                barrier=barrier,
            )

        return _run

    @staticmethod
    def _assert_one_success_one_conflict(results):
        """Exactly one operation succeeds; the other is a 409 conflict."""
        from fastapi import HTTPException

        oks = [r for r in results if r[0]]
        refusals = [r[1] for r in results if not r[0]]
        assert len(oks) == 1, f"expected exactly one success, got {len(oks)}"
        assert len(refusals) == 1, f"expected exactly one refusal, got {refusals}"
        assert isinstance(refusals[0], HTTPException), refusals[0]
        assert refusals[0].status_code == 409, refusals[0]
        return refusals[0]

    # -- the two races that must produce exactly one refusal --------------
    def test_two_concurrent_admin_revocations_leave_one_active_admin(
        self, pg_session, engine
    ):
        """Two admins demote each other at the same time; one must survive."""
        admin_a = _seed_user(pg_session, "f03_admin_a", ("USER", "SECURITY_ADMIN"))
        admin_b = _seed_user(pg_session, "f03_admin_b", ("USER", "SECURITY_ADMIN"))

        barrier = threading.Barrier(2)
        results = _run_concurrently(
            engine,
            barrier,
            [
                self._revoke(engine, admin_a, admin_b, barrier),
                self._revoke(engine, admin_b, admin_a, barrier),
            ],
        )

        self._assert_one_success_one_conflict(results)

        # THE INVARIANT, measured on the committed state.
        assert _active_admin_count(pg_session) == 1, (
            "the concurrent revocations did not leave exactly one active admin"
        )
        # And exactly one of the two role assignments was removed.
        roles_a = _roles_of(pg_session, admin_a)
        roles_b = _roles_of(pg_session, admin_b)
        removed = roles_a.count("SECURITY_ADMIN") + roles_b.count("SECURITY_ADMIN")
        assert removed == 1, (roles_a, roles_b)

    def test_two_concurrent_admin_locks_leave_one_active_admin(self, pg_session, engine):
        """Two admins lock each other at the same time; one must survive."""
        admin_a = _seed_user(pg_session, "f03l_admin_a", ("USER", "SECURITY_ADMIN"))
        admin_b = _seed_user(pg_session, "f03l_admin_b", ("USER", "SECURITY_ADMIN"))

        barrier = threading.Barrier(2)
        results = _run_concurrently(
            engine,
            barrier,
            [
                self._lock(engine, admin_a, admin_b, barrier),
                self._lock(engine, admin_b, admin_a, barrier),
            ],
        )

        self._assert_one_success_one_conflict(results)

        assert _active_admin_count(pg_session) == 1, (
            "the concurrent locks did not leave exactly one active admin"
        )
        statuses = dict(
            pg_session.execute(
                text("SELECT id, status FROM users WHERE id IN :ids").bindparams(
                    sa.bindparam("ids", expanding=True)
                ),
                {"ids": [admin_a, admin_b]},
            ).all()
        )
        assert sorted(statuses.values()) == ["active", "locked"], statuses

    def test_lock_versus_revoke_leave_one_active_admin(self, pg_session, engine):
        """A lock racing a revoke, each on the other admin."""
        admin_a = _seed_user(pg_session, "f03lr_admin_a", ("USER", "SECURITY_ADMIN"))
        admin_b = _seed_user(pg_session, "f03lr_admin_b", ("USER", "SECURITY_ADMIN"))

        barrier = threading.Barrier(2)
        results = _run_concurrently(
            engine,
            barrier,
            [
                self._lock(engine, admin_a, admin_b, barrier),
                self._revoke(engine, admin_b, admin_a, barrier),
            ],
        )

        self._assert_one_success_one_conflict(results)

        assert _active_admin_count(pg_session) == 1, (
            "the lock/revoke race did not leave exactly one active admin"
        )

    # -- the races where BOTH operations are individually legitimate -------
    def test_grant_admin_versus_lock_leaves_a_consistent_population(
        self, pg_session, engine
    ):
        """A grant racing a lock must not corrupt the admin population.

        Both operations are legitimate on their own, so the invariant —
        not the number of successes — is what must hold.
        """
        admin_a = _seed_user(pg_session, "f03gl_admin_a", ("USER", "SECURITY_ADMIN"))
        admin_b = _seed_user(pg_session, "f03gl_admin_b", ("USER", "SECURITY_ADMIN"))
        plain = _seed_user(pg_session, "f03gl_plain", ("USER",))

        barrier = threading.Barrier(2)
        results = _run_concurrently(
            engine,
            barrier,
            [
                self._grant_admin(engine, admin_a, plain, barrier),
                self._lock(engine, admin_b, admin_a, barrier),
            ],
        )

        from fastapi import HTTPException

        for ok, outcome in results:
            if not ok:
                assert isinstance(outcome, HTTPException), outcome
                assert outcome.status_code == 409, outcome

        assert _active_admin_count(pg_session) >= 1, (
            "the grant/lock race left ZERO active SECURITY_ADMIN accounts"
        )
        # The grant is either committed or not; it must never be half-written.
        assert _roles_of(pg_session, plain) in (
            ["USER"],
            ["SECURITY_ADMIN", "USER"],
        ), "the grant left a partial role state"

    def test_unlock_admin_versus_revoke_leaves_one_active_admin(
        self, pg_session, engine
    ):
        """An unlock racing a revoke must not break the invariant."""
        admin_a = _seed_user(pg_session, "f03ur_admin_a", ("USER", "SECURITY_ADMIN"))
        admin_b = _seed_user(pg_session, "f03ur_admin_b", ("USER", "SECURITY_ADMIN"))
        locked_admin = _seed_user(
            pg_session,
            "f03ur_locked_admin",
            ("USER", "SECURITY_ADMIN"),
            status="locked",
        )

        barrier = threading.Barrier(2)
        results = _run_concurrently(
            engine,
            barrier,
            [
                self._unlock(engine, admin_a, locked_admin, barrier),
                self._revoke(engine, admin_b, admin_a, barrier),
            ],
        )

        from fastapi import HTTPException

        for ok, outcome in results:
            if not ok:
                assert isinstance(outcome, HTTPException), outcome
                assert outcome.status_code == 409, outcome

        assert _active_admin_count(pg_session) >= 1, (
            "the unlock/revoke race left ZERO active SECURITY_ADMIN accounts"
        )

    def test_mixed_operations_on_different_admins_keep_the_invariant(
        self, pg_session, engine
    ):
        """Different operations on DIFFERENT admins must all be safe."""
        admin_a = _seed_user(pg_session, "f03m_admin_a", ("USER", "SECURITY_ADMIN"))
        admin_b = _seed_user(pg_session, "f03m_admin_b", ("USER", "SECURITY_ADMIN"))
        admin_c = _seed_user(pg_session, "f03m_admin_c", ("USER", "SECURITY_ADMIN"))

        barrier = threading.Barrier(3)
        results = _run_concurrently(
            engine,
            barrier,
            [
                self._revoke(engine, admin_a, admin_c, barrier),
                self._lock(engine, admin_b, admin_c, barrier),
                self._unlock(engine, admin_c, admin_c, barrier),
            ],
        )

        from fastapi import HTTPException

        for ok, outcome in results:
            if not ok:
                assert isinstance(outcome, HTTPException), outcome
                assert outcome.status_code == 409, outcome

        # The invariant must hold whatever the interleaving was.
        assert _active_admin_count(pg_session) >= 1, (
            "the mixed race left ZERO active SECURITY_ADMIN accounts"
        )


# =============================================================================
# F-R2-03 — the DETERMINISTIC stale-read regression
# =============================================================================
# EVIDENCE CLASS: PRODUCTION-HANDLER.
#
# The concurrency races above prove the INVARIANT holds.  They do NOT by
# themselves discriminate between the corrected guard and the M14-R1
# guard, because the M14-R1 guard already took the lock before it
# COUNTED — the count was already serialised.  What the M14-R1 guard got
# wrong was the ELIGIBILITY DECISION, which it made from state loaded
# BEFORE the lock.
#
# The test below targets that defect exactly, and it is deterministic:
# the interleaving is arranged by the test, not by luck.

def _wait_for_advisory_waiter(engine, timeout: float = 20.0) -> bool:
    """Wait until a connection is blocked on the advisory lock.

    The test arranges the interleaving by observing ``pg_stat_activity``:
    a connection waiting on an advisory lock reports a ``Lock`` wait event
    with ``pg_advisory_xact_lock`` in its query.  No ``time.sleep`` is
    used as the synchroniser.
    """
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with engine.connect() as conn:
            waiting = conn.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE wait_event_type = 'Lock' "
                    "AND query LIKE '%pg_advisory_xact_lock%'"
                )
            ).scalar()
        if waiting:
            return True
        time.sleep(0.02)
    return False


class TestF03DeterministicStaleRead:
    """F-R2-03: the eligibility decision must be made under the lock."""

    def test_a_role_revoked_after_the_eligibility_read_is_not_refused(
        self, pg_session, engine
    ):
        """The operation must observe the state that is current UNDER the lock.

        The arrangement
        --------------
        1. The main session takes the advisory lock and HOLDS it.
        2. A worker starts the real ``revoke_role`` handler.  It loads
           the target and sees the account is ACTIVE, so it proceeds —
           and then blocks on the advisory lock.
        3. While the lock is held, the main session LOCKS that account and
           commits.  The commit also releases the advisory lock.
        4. The worker acquires the lock and continues.

        The account is now LOCKED, so it is NOT an active admin and
        removing its ``SECURITY_ADMIN`` role costs the deployment
        nothing — the operation must be ALLOWED.

        The M14-R1 guard decided "the target is active" BEFORE the lock,
        from the stale snapshot, and then counted the active admins under
        the lock.  With only one other admin left, the count is 1 and the
        guard REFUSES with 409 — refusing an operation that was, by then,
        perfectly safe.  The corrected guard re-reads the state under the
        lock and lets it through.
        """
        from fastapi import HTTPException

        from app.iam import _LAST_ADMIN_LOCK_KEY

        # Two admins: the target and one bystander.  The bystander keeps
        # the active-admin count at 1 once the target has been locked.
        target_id = _seed_user(
            pg_session, "f03st_target", ("USER", "SECURITY_ADMIN")
        )
        bystander_id = _seed_user(
            pg_session, "f03st_bystander", ("USER", "SECURITY_ADMIN")
        )

        # The bystander performs the revocation, so it needs the role.
        barrier = threading.Barrier(1)
        outcome: list = []

        def _worker():
            ok, result = _call_handler(
                engine,
                "revoke_role",
                bystander_id,
                target_id,
                "SECURITY_ADMIN",
                barrier=barrier,
            )
            outcome.append((ok, result))

        # --- 1. the main session holds the advisory lock -------------------
        pg_session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": _LAST_ADMIN_LOCK_KEY},
        )

        thread = threading.Thread(target=_worker)
        thread.start()

        # --- 2. wait until the worker is blocked on the lock ---------------
        assert _wait_for_advisory_waiter(engine), (
            "the worker never blocked on the advisory lock"
        )

        # --- 3. lock the target and commit (this releases the lock) -------
        pg_session.execute(
            text("UPDATE users SET status = 'locked', locked_at = now() WHERE id = :uid"),
            {"uid": target_id},
        )
        pg_session.commit()

        thread.join(timeout=30)
        assert outcome, "the worker produced no outcome"

        ok, result = outcome[0]
        assert ok, (
            f"the revocation was refused ({result}) even though the target was "
            f"already locked and no longer an active admin"
        )
        assert isinstance(result, HTTPException) is False

        # The role was removed and the population is coherent.
        assert "SECURITY_ADMIN" not in _roles_of(pg_session, target_id)
        assert _active_admin_count(pg_session) == 1


# =============================================================================
# F-R2-04 — the false-pass test
# =============================================================================
# EVIDENCE CLASS: PRODUCTION-HANDLER + HTTP INTEGRATION.

class TestF04ConflictHandling:
    """F-R2-04: the conflict path must be really exercised.

    The M14-R1 test ``test_the_application_converts_the_violation_into_a_409_not_a_500``
    created TWO DIFFERENT users, granted one privileged role to each, and
    put its assertion inside an OPTIONAL ``except IntegrityError``
    handler.  The partial unique index never fired, no exception was
    raised, the ``except`` block never ran, and the test passed without
    asserting anything.

    These tests are the corrected replacements.
    """

    def test_the_constraint_is_installed_before_the_conflict_is_attempted(
        self, pg_session, engine
    ):
        """PRECONDITION: the Separation-of-Duties index really exists.

        Without this precondition the conflict test below could pass for
        the wrong reason — or fail for an unrelated one.
        """
        _apply_migration(engine)
        with pg_session.bind.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT i.indisunique, i.indisvalid, i.indisready, i.indnkeyatts "
                    "FROM pg_index i "
                    "JOIN pg_class c ON c.oid = i.indexrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE c.relname = :name AND n.nspname = 'public'"
                ),
                {"name": INDEX_NAME},
            ).fetchone()
        assert row is not None, "the Separation-of-Duties index is not installed"
        assert row[0] is True and row[1] is True and row[2] is True
        assert row[3] == 1, "the index is not a single-column index"

    def test_the_conflict_targets_the_same_account(self, pg_session, engine):
        """The SAME account must receive TWO privileged roles.

        This is the correction of the M14-R1 defect: two DIFFERENT
        accounts can each hold one privileged role without any conflict,
        so the original test could never trigger the index.
        """
        _apply_migration(engine)
        # The account starts with ONLY the base role, so the FIRST
        # privileged grant below genuinely succeeds.
        user_id = _seed_user(pg_session, "f04_same_account", ("USER",))

        # The FIRST privileged role is granted.
        pg_session.execute(
            text(
                "INSERT INTO user_roles (id, user_id, role_id) "
                "VALUES (:id, :uid, 'SECURITY_MANAGER')"
            ),
            {"id": str(uuid4()), "uid": user_id},
        )
        pg_session.commit()
        assert "SECURITY_MANAGER" in _roles_of(pg_session, user_id)

        # The SECOND privileged role on the SAME account MUST be refused.
        with pytest.raises(IntegrityError) as excinfo:
            pg_session.execute(
                text(
                    "INSERT INTO user_roles (id, user_id, role_id) "
                    "VALUES (:id, :uid, 'SECURITY_ADMIN')"
                ),
                {"id": str(uuid4()), "uid": user_id},
            )
            pg_session.commit()
        pg_session.rollback()

        assert _sqlstate(excinfo.value) == "23505", (
            "the conflict did not raise a unique violation"
        )
        # The failed grant left NOTHING behind.
        assert _roles_of(pg_session, user_id) == ["SECURITY_MANAGER", "USER"], (
            "the failed grant left a partial role state"
        )

    def test_the_application_maps_the_violation_onto_409_not_500(
        self, pg_session, engine
    ):
        """The real handler must answer HTTP 409 for the SAME account.

        The handler's application-level check fires BEFORE the database
        does, so this proves the application contract.  The database
        backstop is proved separately by the test above.
        """
        from fastapi import HTTPException

        from app.schemas import RoleAssignRequest, UserRole

        _apply_migration(engine)
        caller = _seed_user(pg_session, "f04_caller", ("USER", "SECURITY_ADMIN"))
        # The target ALREADY holds one privileged role, so the second one
        # is the conflict.  (A grant to an account that holds no
        # privileged role is legitimate and must SUCCEED.)
        target = _seed_user(pg_session, "f04_target", ("USER", "SOC_ANALYST"))

        ok, outcome = _call_handler(
            engine,
            "assign_role",
            caller,
            target,
            RoleAssignRequest(role=UserRole.SECURITY_ADMIN),
        )

        assert ok is False, "the conflicting grant was accepted"
        assert isinstance(outcome, HTTPException), outcome
        assert outcome.status_code == 409, (
            f"expected 409, got {outcome.status_code}"
        )
        assert "Separation of Duties" in str(outcome.detail), outcome.detail

        # Nothing was committed: no role, no session change, no audit row.
        assert _roles_of(pg_session, target) == ["SOC_ANALYST", "USER"], (
            "the refused grant committed a role"
        )
        audits = pg_session.execute(
            text("SELECT count(*) FROM audit_logs WHERE resource_id = :rid"),
            {"rid": target},
        ).scalar()
        assert audits == 0, "the refused grant still wrote an audit record"

    def test_the_http_contract_answers_409(self, pg_session, engine):
        """HTTP INTEGRATION: the route answers 409, not 500.

        The FastAPI application is driven over the REAL PostgreSQL engine,
        so this is the full HTTP contract, not a handler call.
        """
        from fastapi.testclient import TestClient

        from app.main import app as fastapi_app
        from app.db import get_core_db

        _apply_migration(engine)
        caller = _seed_user(pg_session, "f04_http_caller", ("USER", "SECURITY_ADMIN"))
        # The target ALREADY holds one privileged role, so the second one
        # is the conflict.
        target = _seed_user(pg_session, "f04_http_target", ("USER", "SOC_ANALYST"))

        # Build a real bearer token for the caller so the route's
        # authentication dependency is genuinely exercised.  The session
        # stores the HASH of the token, so the raw token is what goes
        # into the Authorization header.
        from app.authz import hash_token

        raw_token = "f04-http-caller-token"
        token_hash = hash_token(raw_token)
        pg_session.execute(
            text(
                "INSERT INTO sessions (id, user_id, access_token_hash, expires_at) "
                "VALUES (:id, :uid, :h, now() + interval '1 hour')"
            ),
            {"id": str(uuid4()), "uid": caller, "h": token_hash},
        )
        pg_session.commit()

        def _override():
            db = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
            try:
                yield db
            finally:
                db.close()

        fastapi_app.dependency_overrides[get_core_db] = _override
        try:
            # The client address is stored in an ``inet`` column, so the
            # TestClient must present a real address rather than its
            # default "testclient" placeholder.
            with TestClient(fastapi_app, client=("127.0.0.1", 51234)) as client:
                response = client.post(
                    f"/api/v1/admin/users/{target}/roles",
                    json={"role": "SECURITY_ADMIN"},
                    headers={"Authorization": f"Bearer {raw_token}"},
                )
        finally:
            fastapi_app.dependency_overrides.pop(get_core_db, None)

        assert response.status_code == 409, (
            f"expected HTTP 409, got {response.status_code}: {response.text[:400]}"
        )
        assert "Separation of Duties" in response.text, response.text[:400]
        # And no role was committed.
        assert _roles_of(pg_session, target) == ["SOC_ANALYST", "USER"], (
            "the refused grant committed a role"
        )


# =============================================================================
# F-R2-05 — production-path concurrency and session evidence
# =============================================================================
# EVIDENCE CLASS: PRODUCTION-HANDLER + HTTP INTEGRATION.
#
# The M14-R1 C05/C06 tests reproduced the algorithm with raw SQL.  Those
# are kept as DATABASE-MECHANISM evidence, but they do not prove the
# shipped handlers behave that way.  The tests below drive the real
# handlers.

class TestF05ProductionPath:
    """F-R2-05: the real handlers, the real sessions, the real audit."""

    def test_a_role_change_revokes_the_previously_valid_token(self, pg_session, engine):
        """C04 on the production path: the old token must stop working.

        The M14-R1 C04 test updated ``sessions`` with raw SQL.  This one
        performs an ACTUAL role change through the real handler and then
        authenticates with the previously valid token.
        """
        from app.authz import hash_token

        _apply_migration(engine)
        caller = _seed_user(pg_session, "f05_caller", ("USER", "SECURITY_ADMIN"))
        # The target holds only the base role, so the role change below is
        # a legitimate grant (not a Separation-of-Duties conflict).
        target = _seed_user(pg_session, "f05_target", ("USER",))

        raw_token = "f05-target-token"
        token_hash = hash_token(raw_token)
        session_id = str(uuid4())
        pg_session.execute(
            text(
                "INSERT INTO sessions (id, user_id, access_token_hash, expires_at) "
                "VALUES (:id, :uid, :h, now() + interval '1 hour')"
            ),
            {"id": session_id, "uid": target, "h": token_hash},
        )
        pg_session.commit()

        # The token IS valid before the role change.
        live = pg_session.execute(
            text(
                "SELECT count(*) FROM sessions WHERE access_token_hash = :h "
                "AND revoked_at IS NULL AND expires_at > now()"
            ),
            {"h": token_hash},
        ).scalar()
        assert live == 1, "the token was not live to begin with"

        # --- the ACTUAL role change, through the real handler -------------
        from app.schemas import RoleAssignRequest, UserRole

        ok, result = _call_handler(
            engine,
            "assign_role",
            caller,
            target,
            RoleAssignRequest(role=UserRole.SECURITY_MANAGER),
        )
        assert ok, f"the role change failed: {result}"
        assert "SECURITY_MANAGER" in _roles_of(pg_session, target)

        # --- the token MUST NOT work any more -----------------------------
        still_live = pg_session.execute(
            text(
                "SELECT count(*) FROM sessions WHERE access_token_hash = :h "
                "AND revoked_at IS NULL AND expires_at > now()"
            ),
            {"h": token_hash},
        ).scalar()
        assert still_live == 0, (
            "the role change did not revoke the previously valid token"
        )

        # The role and the audit match the committed operation.
        assert "SECURITY_MANAGER" in _roles_of(pg_session, target)
        audits = pg_session.execute(
            text(
                "SELECT count(*) FROM audit_logs "
                "WHERE action = 'assign_role' AND resource_id = :rid"
            ),
            {"rid": target},
        ).scalar()
        assert audits == 1, "the role change did not write exactly one audit record"

    def test_the_revoked_token_is_rejected_by_the_authentication_path(
        self, pg_session, engine
    ):
        """HTTP INTEGRATION: the revoked token must be refused with 401."""
        from fastapi.testclient import TestClient

        from app.authz import hash_token
        from app.db import get_core_db
        from app.main import app as fastapi_app

        _apply_migration(engine)
        caller = _seed_user(pg_session, "f05h_caller", ("USER", "SECURITY_ADMIN"))
        target = _seed_user(pg_session, "f05h_target", ("USER",))

        raw_token = "f05h-target-token"
        token_hash = hash_token(raw_token)
        # The CALLER needs a live session too: it performs the role change.
        caller_token = "f05h-caller-token"
        pg_session.execute(
            text(
                "INSERT INTO sessions (id, user_id, access_token_hash, expires_at) "
                "VALUES (:id, :uid, :h, now() + interval '1 hour')"
            ),
            {
                "id": str(uuid4()),
                "uid": caller,
                "h": hash_token(caller_token),
            },
        )
        pg_session.execute(
            text(
                "INSERT INTO sessions (id, user_id, access_token_hash, expires_at) "
                "VALUES (:id, :uid, :h, now() + interval '1 hour')"
            ),
            {"id": str(uuid4()), "uid": target, "h": token_hash},
        )
        pg_session.commit()

        def _override():
            db = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
            try:
                yield db
            finally:
                db.close()

        fastapi_app.dependency_overrides[get_core_db] = _override
        try:
            with TestClient(fastapi_app, client=("127.0.0.1", 51234)) as client:
                # BEFORE the role change the token works.  ``/me`` is an
                # endpoint every authenticated account may reach, so a
                # 200 here proves the TOKEN was accepted — a 403 would
                # only prove the token was recognised.
                before = client.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {raw_token}"},
                )
                assert before.status_code == 200, (
                    f"the valid token was refused: {before.status_code} {before.text[:300]}"
                )

                # Perform the role change through the same HTTP path.
                changed = client.post(
                    f"/api/v1/admin/users/{target}/roles",
                    json={"role": "SECURITY_MANAGER"},
                    headers={"Authorization": f"Bearer {caller_token}"},
                )
                assert changed.status_code == 200, (
                    f"the role change failed: {changed.status_code} {changed.text[:300]}"
                )

                # AFTER the role change the token must be refused.
                after = client.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {raw_token}"},
                )
                assert after.status_code == 401, (
                    f"the revoked token still worked: {after.status_code} {after.text[:300]}"
                )
        finally:
            fastapi_app.dependency_overrides.pop(get_core_db, None)

    def test_a_sequential_repeat_grant_is_an_idempotent_no_op(self, pg_session, engine):
        """The SEQUENTIAL repeat is an idempotent no-op (RBAC-09).

        This is the established contract: a grant of a role the account
        already holds writes nothing, revokes nothing and audits nothing.
        It is asserted here so the concurrent case below can be compared
        against it.
        """
        from app.schemas import RoleAssignRequest, UserRole

        _apply_migration(engine)
        caller = _seed_user(pg_session, "f05_seq_caller", ("USER", "SECURITY_ADMIN"))
        target = _seed_user(pg_session, "f05_seq_target", ("USER", "SOC_ANALYST"))

        ok, result = _call_handler(
            engine,
            "assign_role",
            caller,
            target,
            RoleAssignRequest(role=UserRole.SOC_ANALYST),
        )
        assert ok, f"the repeated grant failed: {result}"

        # No duplicate row, and no audit noise.
        count = pg_session.execute(
            text(
                "SELECT count(*) FROM user_roles "
                "WHERE user_id = :uid AND role_id = 'SOC_ANALYST'"
            ),
            {"uid": target},
        ).scalar()
        assert count == 1, f"the repeated grant produced {count} rows"

        audits = pg_session.execute(
            text(
                "SELECT count(*) FROM audit_logs "
                "WHERE action = 'assign_role' AND resource_id = :rid"
            ),
            {"rid": target},
        ).scalar()
        assert audits == 0, "the idempotent no-op still wrote an audit record"

    def test_concurrent_same_role_grants_produce_a_conflict(self, pg_session, engine):
        """Two concurrent grants of the SAME role: one wins, one conflicts.

        THE ESTABLISHED CONTRACT, DOCUMENTED
        -------------------------------------
        The Leader asked to document and test whether the losing
        operation of two concurrent SAME-role grants returns a conflict or
        an idempotent no-op, and to preserve the established contract
        unless a correction is required.

        The established contract is a **CONFLICT (HTTP 409)**, and this
        is why:

        * the SEQUENTIAL repeat is an idempotent no-op (RBAC-09) — the
          handler sees the role already held and returns early;
        * the CONCURRENT case is different: both handlers read the
          account's roles BEFORE either has committed, so both see an
          account that does NOT yet hold the role and both proceed to
          the INSERT.  The pre-existing ``uq_user_role (user_id, role_id)``
          uniqueness constraint then rejects the loser with SQLSTATE
          23505, and ``app.iam._is_unique_violation`` maps that onto the
          same controlled 409 the Separation-of-Duties conflict produces
          — a business conflict, never a 500.

        So the loser answers 409, and exactly ONE row is written.  The
        state is identical to the sequential no-op (one row), but the
        loser is told so, which is the safer contract for a client that
        cannot distinguish "already granted" from "granted by the other
        administrator".
        """
        from app.schemas import RoleAssignRequest, UserRole

        _apply_migration(engine)
        caller_a = _seed_user(pg_session, "f05_same_a", ("USER", "SECURITY_ADMIN"))
        caller_b = _seed_user(pg_session, "f05_same_b", ("USER", "SECURITY_ADMIN"))
        target = _seed_user(pg_session, "f05_same_target", ("USER",))

        barrier = threading.Barrier(2)
        results = _run_concurrently(
            engine,
            barrier,
            [
                lambda: _call_handler(
                    engine, "assign_role", caller_a, target,
                    RoleAssignRequest(role=UserRole.SECURITY_MANAGER),
                    barrier=barrier,
                ),
                lambda: _call_handler(
                    engine, "assign_role", caller_b, target,
                    RoleAssignRequest(role=UserRole.SECURITY_MANAGER),
                    barrier=barrier,
                ),
            ],
        )

        from fastapi import HTTPException

        oks = [r for r in results if r[0]]
        refusals = [r[1] for r in results if not r[0]]
        assert len(oks) == 1, f"expected exactly one success, got {len(oks)}"
        assert len(refusals) == 1, f"expected exactly one refusal, got {refusals}"
        assert isinstance(refusals[0], HTTPException), refusals[0]
        assert refusals[0].status_code == 409, refusals[0]

        # Exactly ONE row for the role — no duplicate.
        count = pg_session.execute(
            text(
                "SELECT count(*) FROM user_roles "
                "WHERE user_id = :uid AND role_id = 'SECURITY_MANAGER'"
            ),
            {"uid": target},
        ).scalar()
        assert count == 1, f"the concurrent grants produced {count} rows"

    def test_concurrent_conflicting_grants_produce_exactly_one_row(
        self, pg_session, engine
    ):
        """Two concurrent grants of DIFFERENT privileged roles.

        One must succeed and the other must be refused with a 409 — the
        Separation-of-Duties conflict, not a 500.
        """
        from app.schemas import RoleAssignRequest, UserRole

        _apply_migration(engine)
        caller_a = _seed_user(pg_session, "f05_conf_a", ("USER", "SECURITY_ADMIN"))
        caller_b = _seed_user(pg_session, "f05_conf_b", ("USER", "SECURITY_ADMIN"))
        target = _seed_user(pg_session, "f05_conf_target", ("USER",))

        barrier = threading.Barrier(2)
        results = _run_concurrently(
            engine,
            barrier,
            [
                lambda: _call_handler(
                    engine, "assign_role", caller_a, target,
                    RoleAssignRequest(role=UserRole.SECURITY_ADMIN),
                    barrier=barrier,
                ),
                lambda: _call_handler(
                    engine, "assign_role", caller_b, target,
                    RoleAssignRequest(role=UserRole.SOC_ANALYST),
                    barrier=barrier,
                ),
            ],
        )

        from fastapi import HTTPException

        oks = [r for r in results if r[0]]
        refusals = [r[1] for r in results if not r[0]]
        assert len(oks) == 1, f"expected exactly one success, got {len(oks)}"
        assert len(refusals) == 1, f"expected exactly one refusal, got {refusals}"
        assert isinstance(refusals[0], HTTPException), refusals[0]
        assert refusals[0].status_code == 409, refusals[0]

        # Exactly one privileged role on the account.
        privileged = [
            r for r in _roles_of(pg_session, target) if r != "USER"
        ]
        assert len(privileged) == 1, privileged


# =============================================================================
# The protective-action boundary
# =============================================================================
# EVIDENCE CLASS: STATIC + DATABASE-MECHANISM.
#
# M14-R2 asked for a REPORT on the protective-action boundary, not for a
# policy change: "Do not independently change the authorized emergency
# protective-action policy, risk scoring, or D05 semantics.  If a
# business decision is necessary, report it explicitly as an open
# decision."
#
# These tests establish the CURRENT behaviour as evidence for that
# report.  They deliberately assert the behaviour AS IT IS, so a future
# decision to close the gap is visible as a failing test rather than as
# a silent change.

class TestProtectiveActionBoundary:
    """The protective-action boundary, as it stands AFTER decision D11.

    M14-R2 documented the boundary as a DEFECT: the ``LOCK_USER`` branch
    of ``app/internal_actions.py`` wrote ``user.status = "locked"``
    without consulting the Last Active Admin guard, so a SOC request could
    empty the active-admin population.

    M14 Final Gate (FG-02) implements decision **D11 (Option B)**: the
    protective-action path now enforces the SAME invariant as the IAM
    path, under the SAME advisory-lock key.

    These tests are therefore UPDATED to assert the APPROVED D11
    behaviour.  The historical M14-R2 reports that describe the previous
    behaviour are preserved unchanged.
    """

    def test_internal_actions_now_invokes_the_last_active_admin_guard(self):
        """STATIC: the protective-action path DOES invoke the guard.

        Before D11 the path never referenced the guard.  It now uses the
        SHARED guard from ``app/admin_guard.py`` — the same algorithm and
        the same advisory-lock key as the IAM path.
        """
        import inspect

        from app import internal_actions

        source = inspect.getsource(internal_actions)
        assert "guard_lock_user_may_proceed" in source, (
            "the protective-action path does not call the shared guard"
        )
        assert "_lock_last_admin_guard" in source, (
            "the protective-action path does not take the advisory lock"
        )
        from app import admin_guard

        assert "_LAST_ADMIN_LOCK_KEY" in inspect.getsource(admin_guard), (
            "the shared guard does not define its advisory lock key"
        )

    def test_the_lock_user_branch_can_no_longer_leave_zero_active_admins(
        self, pg_session, engine
    ):
        """DATABASE-MECHANISM: the bypass is closed.

        The exact write the ``LOCK_USER`` branch used to perform is now
        rejected by the guard: the account stays ACTIVE and the
        active-admin population stays at one.

        The RAW write is still possible — a database administrator can
        always write to the table directly — but the APPLICATION path can
        no longer produce it, which is what D11 requires.
        """
        import asyncio

        from app import internal_actions
        from app.schemas import ActionRequest, SecurityAction

        admin_id = _seed_user(
            pg_session, "pab_last_admin", ("USER", "SECURITY_ADMIN")
        )
        assert _active_admin_count(pg_session) == 1

        maker = sessionmaker(bind=engine, autoflush=False, autocommit=False)
        session = maker()
        try:
            payload = ActionRequest(
                action=SecurityAction.LOCK_USER,
                target_user_id=admin_id,
                reason="D11 boundary check",
            )
            with pytest.raises(Exception) as excinfo:
                asyncio.run(
                    internal_actions.apply_action(
                        payload,
                        x_internal_secret=os.environ.get("INTERNAL_SECRET") or "m14r2-internal-secret",
                        db=session,
                    )
                )
            assert getattr(excinfo.value, "status_code", None) == 409, excinfo.value
        finally:
            session.rollback()
            session.close()

        pg_session.expire_all()
        status, locked_at = pg_session.execute(
            text("SELECT status, locked_at FROM users WHERE id = :uid"),
            {"uid": admin_id},
        ).fetchone()
        assert status == "active", status
        assert locked_at is None
        assert _active_admin_count(pg_session) == 1, (
            "the protective-action path left an active admin — the boundary "
            "report must be updated"
        )

    def test_the_iam_lock_endpoint_refuses_the_last_active_admin(self, pg_session, engine):
        """The IAM path DOES enforce the invariant.

        After D11 BOTH paths enforce it — this test is the contrast that
        used to make the boundary report meaningful, and it still proves
        the IAM path is intact.
        """
        from fastapi import HTTPException

        admin_id = _seed_user(pg_session, "pab_iam_admin", ("USER", "SECURITY_ADMIN"))
        caller_id = _seed_user(pg_session, "pab_iam_caller", ("USER", "SECURITY_ADMIN"))

        # With two admins the lock is allowed.
        ok, _ = _call_handler(engine, "lock_user", caller_id, admin_id)
        assert ok, "the lock of one of two admins was refused"

        # Now only the caller remains, and the caller is the target here.
        ok, outcome = _call_handler(engine, "lock_user", caller_id, caller_id)
        assert ok is False
        assert isinstance(outcome, HTTPException), outcome
        assert outcome.status_code == 409, outcome

    def test_the_protective_action_endpoint_is_reachable_for_a_privileged_account(self):
        """STATIC: the endpoint still applies to ANY target account.

        The endpoint resolves the target by id; D11 does not make
        privileged accounts unreachable — it makes the LAST active admin
        un-lockable.  An eligible administrator is still an ordinary
        target.
        """
        import inspect

        from app import internal_actions

        source = inspect.getsource(internal_actions.apply_action)
        assert "SECURITY_ADMIN" not in source, (
            "the protective-action endpoint now excludes privileged accounts "
            "outright — D11 only protects the LAST active admin"
        )
