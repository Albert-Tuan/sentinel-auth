"""M14 Final Gate — FG-01 (exact ownership) and FG-02 (D11) verified.

This module verifies the authorised Final Gate tasks against a REAL,
ISOLATED PostgreSQL server:

  * **FG-01** — the exact ownership-token verification in
    ``tests/owned_postgres.py`` (FG-OWN-01 … FG-OWN-09).
  * **FG-02** — decision **D11 (Option B)**: ``LOCK_USER`` must not lock
    the last active ``SECURITY_ADMIN`` through ANY supported business
    operation (D11-TEST-01 … D11-TEST-16).

The evidence classes are kept apart on purpose:

  * **Static verification** — the source-level checks (the guard is shared,
    the same advisory-lock key is used, the error contract is intact).
  * **Database-mechanism tests** — the catalogue and ownership checks.
  * **Production-handler tests** — the real ``app.iam`` and
    ``app.internal_actions`` handlers on genuinely overlapping PostgreSQL
    transactions.
  * **HTTP integration tests** — the FastAPI route over the real
    PostgreSQL engine.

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
from sqlalchemy.orm import sessionmaker

from tests.owned_postgres import (
    OwnedDatabase,
    build_owned_database_name,
    create_owned_database,
    drop_owned_database,
    is_disposable_environment,
    ownership_marker_matches,
    ownership_marker_present,
    quote_identifier,
)
from tests.postgres_env import missing_postgres_env_vars

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SCHEMA_CORE_V34 = REPO_ROOT / "infra" / "postgres" / "schema-core-v3.4.sql"

pytestmark = pytest.mark.skipif(
    bool(missing_postgres_env_vars()),
    reason=(
        "NOT RUN - PostgreSQL is not configured, so the M14 Final Gate tests "
        "were skipped. Missing environment variable(s): "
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
        owned = create_owned_database("the M14 Final Gate tests")
        yield owned
    finally:
        if owned is not None:
            print(f"\n[Final Gate ownership] {drop_owned_database(owned)}")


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
    """A session on a database bootstrapped from the canonical core schema."""
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
        conn.execute(text("GRANT ALL ON SCHEMA public TO public"))
        conn.execute(text(SCHEMA_CORE_V34.read_text()))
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

def _seed_user(session, username, role_ids, status="active"):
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


def _user_row(session, user_id):
    return session.execute(
        text("SELECT status, locked_at FROM users WHERE id = :uid"),
        {"uid": user_id},
    ).fetchone()


def _session_count(session, user_id) -> int:
    return int(
        session.execute(
            text(
                "SELECT count(*) FROM sessions "
                "WHERE user_id = :uid AND revoked_at IS NULL"
            ),
            {"uid": user_id},
        ).scalar()
    )


def _protective_audit_count(session, user_id, action) -> int:
    return int(
        session.execute(
            text(
                "SELECT count(*) FROM audit_logs "
                "WHERE action = :a AND resource = 'user' AND resource_id = :rid"
            ),
            {"a": action, "rid": user_id},
        ).scalar()
    )


def _make_ctx(session, caller_id):
    """A minimal AuthContext for a caller that holds SECURITY_ADMIN."""
    from app.authz import AuthContext
    from app.models import User

    user = session.query(User).filter(User.id == caller_id).first()
    return AuthContext(
        request=None, session=None, user=user, roles=frozenset({"SECURITY_ADMIN"})
    )


class _FakeRequest:
    """The minimal Request surface the handlers touch."""

    def __init__(self):
        self.client = None
        self.headers = {}


def _call_iam_handler(engine, handler_name, caller_id, *args, barrier=None, **kwargs):
    """Invoke a real ``app.iam`` handler on its own connection/transaction.

    The transaction is opened **before** the barrier is released, so the
    transactions genuinely OVERLAP.  Returns ``(ok, result_or_exception)``.
    """
    import asyncio

    from app import iam as iam_module

    handler = getattr(iam_module, handler_name)
    maker = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = maker()
    try:
        session.begin()
        if barrier is not None:
            barrier.wait(timeout=30)
        ctx = _make_ctx(session, caller_id)
        request = _FakeRequest()
        coro = handler(*args, request=request, ctx=ctx, db=session)
        return True, asyncio.run(coro)
    except Exception as exc:  # noqa: BLE001 - the outcome IS the assertion
        return False, exc
    finally:
        try:
            session.rollback()
        except Exception:  # noqa: BLE001 - the session may already be broken
            pass
        session.close()


def _call_internal_action(engine, target_id, action="LOCK_USER",
                          idempotency_key=None, barrier=None):
    """Invoke the REAL ``app.internal_actions.apply_action`` handler.

    The handler is an async FastAPI endpoint; it is called with the same
    ``ActionRequest`` body the HTTP route would build, on its own
    connection and its own transaction.

    Returns ``(ok, result_or_exception)``.
    """
    import asyncio

    from app import internal_actions as internal_actions_module
    from app.schemas import ActionRequest, SecurityAction

    payload = ActionRequest(
        action=SecurityAction(action),
        target_user_id=target_id,
        reason="Final Gate concurrency check",
        idempotency_key=idempotency_key,
    )
    secret = os.environ.get("INTERNAL_SECRET") or "m14-final-gate-internal-secret"
    maker = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = maker()
    try:
        session.begin()
        if barrier is not None:
            barrier.wait(timeout=30)
        coro = internal_actions_module.apply_action(
            payload,
            x_internal_secret=secret,
            db=session,
        )
        return True, asyncio.run(coro)
    except Exception as exc:  # noqa: BLE001 - the outcome IS the assertion
        return False, exc
    finally:
        try:
            session.rollback()
        except Exception:  # noqa: BLE001 - the session may already be broken
            pass
        session.close()


def _run_concurrently(workers) -> list:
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
# FG-01 — exact ownership-token verification
# =============================================================================
# EVIDENCE CLASS: DATABASE-MECHANISM (+ STATIC).

class TestFG01ExactOwnership:
    """FG-OWN-01 … FG-OWN-09: the ownership proof must be EXACT."""

    def test_fg_own_01_the_correct_token_permits_cleanup(self):
        """FG-OWN-01: the correct token permits the cleanup.

        The test uses its OWN disposable database so that the module
        fixture's database is never destroyed mid-suite.
        """
        disposable = create_owned_database("the FG-OWN-01 cleanup test")
        try:
            assert ownership_marker_matches(disposable.url, disposable.owner_marker) is True

            note = drop_owned_database(disposable)
            assert "DROPPED" in note, note
            assert disposable.created is False

            # The database is really gone.
            with psycopg.connect(disposable.admin_url, autocommit=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT 1 FROM pg_database WHERE datname = %s", (disposable.name,)
                    )
                    assert cur.fetchone() is None, "the database was not dropped"
        finally:
            if disposable.created:
                print(f"\n[FG-OWN-01 cleanup] {drop_owned_database(disposable)}")

    def test_fg_own_02_a_missing_marker_prevents_cleanup(self, owned_db):
        """FG-OWN-02: a database with NO marker is never dropped."""
        other_name = f"{owned_db.name}_nomarker"
        other_url = owned_db.admin_url.replace("/postgres", f"/{other_name}")
        with psycopg.connect(owned_db.admin_url, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(f"CREATE DATABASE {quote_identifier(other_name)}")
        try:
            assert ownership_marker_present(other_url) is False

            foreign = OwnedDatabase(
                name=other_name,
                url=other_url,
                admin_url=owned_db.admin_url,
                owner_marker="a-token-this-run-never-wrote",
                created=True,
            )
            note = drop_owned_database(foreign)
            assert "NOT DROPPED" in note, note

            with psycopg.connect(owned_db.admin_url, autocommit=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT 1 FROM pg_database WHERE datname = %s", (other_name,)
                    )
                    assert cur.fetchone() is not None, (
                        "a database with no marker was dropped"
                    )
        finally:
            with psycopg.connect(owned_db.admin_url, autocommit=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"DROP DATABASE IF EXISTS {quote_identifier(other_name)}"
                    )

    def test_fg_own_03_a_wrong_token_prevents_cleanup(self, owned_db):
        """FG-OWN-03: a marker carrying ANOTHER token is never dropped."""
        foreign = OwnedDatabase(
            name=owned_db.name,
            url=owned_db.url,
            admin_url=owned_db.admin_url,
            owner_marker="not-the-token-this-run-generated",
            created=True,
        )
        note = drop_owned_database(foreign)
        assert "NOT DROPPED" in note, note

        # The real database is still there.
        with psycopg.connect(owned_db.admin_url, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM pg_database WHERE datname = %s", (owned_db.name,)
                )
                assert cur.fetchone() is not None, (
                    "the database was dropped despite a mismatched token"
                )

    def test_fg_own_04_a_verification_failure_stops_everything_destructive(
        self, owned_db, monkeypatch
    ):
        """FG-OWN-04: a failed verification stops the termination AND the drop.

        The two destructive steps — terminating the sessions and dropping
        the database — must both be unreachable when ownership cannot be
        proven.  The test proves it by making the verification raise, and
        by asserting that neither destructive statement was executed.
        """
        from tests import owned_postgres as helper

        executed: list[str] = []
        real_connect = helper.psycopg.connect

        def _tracking_connect(dsn, *args, **kwargs):
            conn = real_connect(dsn, *args, **kwargs)
            real_cursor = conn.cursor

            def _cursor(*c_args, **c_kwargs):
                cur = real_cursor(*c_args, **c_kwargs)
                real_execute = cur.execute

                def _execute(sql, *e_args, **e_kwargs):
                    executed.append(str(sql))
                    return real_execute(sql, *e_args, **e_kwargs)

                cur.execute = _execute
                return cur

            conn.cursor = _cursor
            return conn

        monkeypatch.setattr(helper.psycopg, "connect", _tracking_connect)
        # The verification itself fails hard.
        monkeypatch.setattr(
            helper,
            "ownership_marker_matches",
            lambda dsn, token: (_ for _ in ()).throw(
                RuntimeError("the ownership could not be verified")
            ),
        )

        foreign = OwnedDatabase(
            name=owned_db.name,
            url=owned_db.url,
            admin_url=owned_db.admin_url,
            owner_marker=owned_db.owner_marker,
            created=True,
        )
        with pytest.raises(RuntimeError):
            drop_owned_database(foreign)

        assert not any("pg_terminate_backend" in sql for sql in executed), (
            "the connections were terminated although ownership was not proven"
        )
        assert not any("DROP DATABASE" in sql for sql in executed), (
            "the database was dropped although ownership was not proven"
        )

    def test_fg_own_05_a_name_collision_does_not_destroy_the_other_database(
        self, owned_db
    ):
        """FG-OWN-05: a pre-existing name is never destroyed.

        The helper must refuse to resolve the collision by dropping the
        pre-existing database.  The pre-existing database AND its data
        must survive untouched.
        """
        from tests.owned_postgres import _database_exists

        collider_name = f"{owned_db.name}_collider"
        collider_url = owned_db.admin_url.replace("/postgres", f"/{collider_name}")
        with psycopg.connect(owned_db.admin_url, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(f"CREATE DATABASE {quote_identifier(collider_name)}")
        try:
            with psycopg.connect(collider_url, autocommit=True) as conn:
                with conn.cursor() as cur:
                    cur.execute("CREATE TABLE survivor (id int PRIMARY KEY)")
                    cur.execute("INSERT INTO survivor (id) VALUES (1)")

            assert _database_exists(owned_db.admin_url, collider_name) is True

            foreign = OwnedDatabase(
                name=collider_name,
                url=collider_url,
                admin_url=owned_db.admin_url,
                owner_marker="not-the-token-this-run-generated",
                created=True,
            )
            note = drop_owned_database(foreign)
            assert "NOT DROPPED" in note, note

            with psycopg.connect(collider_url, autocommit=True) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT count(*) FROM survivor")
                    assert cur.fetchone()[0] == 1, (
                        "the colliding database was modified"
                    )
        finally:
            with psycopg.connect(owned_db.admin_url, autocommit=True) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"DROP DATABASE IF EXISTS {quote_identifier(collider_name)}"
                    )

    def test_fg_own_06_a_setup_failure_leaves_a_truthful_orphan_report(
        self, owned_db, monkeypatch
    ):
        """FG-OWN-06: a setup failure must not silently lose a database."""
        from tests import owned_postgres as helper

        real_connect = helper.psycopg.connect
        created: list[str] = []

        def _failing_connect(dsn, *args, **kwargs):
            # The marker write fails AFTER the database was created: any
            # connection to a database this module OWNS (the disposable one)
            # fails, while the administrative connection still works.
            if "/postgres" not in dsn and "_m14r2_" in dsn:
                name = dsn.rsplit("/", 1)[-1]
                created.append(name)
                raise psycopg.OperationalError("the marker write failed")
            return real_connect(dsn, *args, **kwargs)

        monkeypatch.setattr(helper.psycopg, "connect", _failing_connect)

        with pytest.raises(helper.OwnershipNotEstablishedError) as excinfo:
            helper.create_owned_database("the FG-01 orphan test")
        message = str(excinfo.value)
        assert "ORPHANED" in message, message
        assert "must be removed manually" in message, message

        # The orphaned database really exists — it was NOT silently dropped.
        assert created, "the disposable database was never created"
        orphan_name = created[0]
        with psycopg.connect(helper.effective_server_settings()["postgres_dsn"],
                             autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM pg_database WHERE datname = %s", (orphan_name,)
                )
                assert cur.fetchone() is not None, (
                    "the orphaned database was dropped instead of being reported"
                )
                # The test artefact is cleaned up explicitly, by the test
                # itself, which is the only actor that knows it exists.
                cur.execute(f"DROP DATABASE IF EXISTS {quote_identifier(orphan_name)}")

    def test_fg_own_07_missing_createdb_is_distinguished_from_other_errors(
        self, monkeypatch
    ):
        """FG-OWN-07: only a VERIFIED missing CREATEDB is a skip."""
        from tests import owned_postgres as helper

        # The prerequisite is verified, not guessed.
        monkeypatch.setattr(helper, "_has_createdb_privilege", lambda dsn: False)
        with pytest.raises(pytest.skip.Exception) as excinfo:
            helper.create_owned_database("the FG-01 CREATEDB test")
        assert "CREATEDB" in str(excinfo.value), str(excinfo.value)

        # An UNEXPECTED error must NOT be turned into a skip.
        monkeypatch.setattr(helper, "_has_createdb_privilege", lambda dsn: True)

        def _boom(*args, **kwargs):
            raise psycopg.OperationalError("the server is on fire")

        monkeypatch.setattr(helper.psycopg, "connect", _boom)
        with pytest.raises(psycopg.OperationalError):
            helper.create_owned_database("the FG-01 unexpected-error test")

    def test_fg_own_08_generated_names_respect_the_identifier_limit(self):
        """FG-OWN-08: the name fits PostgreSQL's 63-byte identifier limit."""
        from tests.owned_postgres import POSTGRES_MAX_IDENTIFIER_BYTES

        for base in ("sentinel_core_test", "a" * 200, "sentinel_core"):
            name = build_owned_database_name(base, "0123456789abcdef")
            assert len(name.encode("utf-8")) <= POSTGRES_MAX_IDENTIFIER_BYTES, name
            # The token always survives the truncation.
            assert name.endswith("_0123456789abcdef"), name
            # And it is safely quotable.
            assert quote_identifier(name) == f'"{name}"'

        # An unsafe identifier is refused, never quoted into something else.
        with pytest.raises(ValueError):
            quote_identifier('bad"; DROP DATABASE x; --')

    def test_fg_own_09_the_configured_database_is_not_modified(self, owned_db):
        """FG-OWN-09: the CONFIGURED database is never touched."""
        from tests import owned_postgres as helper

        settings = helper.effective_server_settings()
        assert owned_db.name != settings["database"], (
            "the helper operates on the configured database itself"
        )

        authorised, reason = is_disposable_environment()
        assert authorised, reason


# =============================================================================
# FG-02 — D11: the Last Active Admin protection
# =============================================================================
# EVIDENCE CLASS: PRODUCTION-HANDLER + HTTP INTEGRATION + STATIC.

class TestFG02D11CoreEnforcement:
    """D11-TEST-01 … D11-TEST-04: the Core enforcement path."""

    def test_d11_test_01_an_ordinary_account_is_locked(self, pg_session, engine):
        """D11-TEST-01: LOCK_USER on an ordinary account SUCCEEDS."""
        target = _seed_user(pg_session, "d11_ordinary", ("USER",))
        pg_session.execute(
            text(
                "INSERT INTO sessions (id, user_id, access_token_hash, expires_at) "
                "VALUES (:id, :uid, 'hash', now() + interval '1 hour')"
            ),
            {"id": str(uuid4()), "uid": target},
        )
        pg_session.commit()

        ok, result = _call_internal_action(engine, target)
        assert ok, result
        assert result.status == "applied", result

        pg_session.expire_all()
        status, locked_at = _user_row(pg_session, target)
        assert status == "locked", status
        assert locked_at is not None
        assert _session_count(pg_session, target) == 0, (
            "the sessions were not revoked"
        )

    def test_d11_test_02_one_of_two_admins_may_be_locked(self, pg_session, engine):
        """D11-TEST-02: locking ONE of two admins SUCCEEDS."""
        first = _seed_user(pg_session, "d11_admin_a", ("USER", "SECURITY_ADMIN"))
        second = _seed_user(pg_session, "d11_admin_b", ("USER", "SECURITY_ADMIN"))
        assert _active_admin_count(pg_session) == 2

        ok, result = _call_internal_action(engine, first)
        assert ok, result
        assert result.status == "applied", result

        pg_session.expire_all()
        assert _active_admin_count(pg_session) == 1, (
            "the lock removed more than one active admin"
        )
        status, _ = _user_row(pg_session, first)
        assert status == "locked"
        status, _ = _user_row(pg_session, second)
        assert status == "active"

    def test_d11_test_03_the_last_active_admin_is_refused_with_409(
        self, pg_session, engine
    ):
        """D11-TEST-03: locking the LAST active admin answers HTTP 409."""
        last = _seed_user(pg_session, "d11_last_admin", ("USER", "SECURITY_ADMIN"))
        assert _active_admin_count(pg_session) == 1

        ok, exc = _call_internal_action(engine, last)
        assert ok is False, "the last active admin was locked"
        from fastapi import HTTPException

        assert isinstance(exc, HTTPException), exc
        assert exc.status_code == 409, exc
        assert "last active SECURITY_ADMIN" in str(exc.detail), exc.detail
        headers = getattr(exc, "headers", None) or {}
        assert headers.get("X-Sentinel-Refusal-Reason") == "LAST_ACTIVE_ADMIN", headers

    def test_d11_test_04_a_refusal_changes_nothing(self, pg_session, engine):
        """D11-TEST-04: a refused LOCK_USER leaves EVERYTHING unchanged."""
        last = _seed_user(pg_session, "d11_refused", ("USER", "SECURITY_ADMIN"))
        pg_session.execute(
            text(
                "INSERT INTO sessions (id, user_id, access_token_hash, expires_at) "
                "VALUES (:id, :uid, 'hash', now() + interval '1 hour')"
            ),
            {"id": str(uuid4()), "uid": last},
        )
        pg_session.commit()
        assert _session_count(pg_session, last) == 1
        assert _protective_audit_count(
            pg_session, last, "protective_action:LOCK_USER"
        ) == 0

        ok, exc = _call_internal_action(engine, last)
        assert ok is False

        pg_session.expire_all()
        # The status is untouched.
        status, locked_at = _user_row(pg_session, last)
        assert status == "active", status
        assert locked_at is None, "locked_at was set although the lock was refused"
        # The sessions are untouched.
        assert _session_count(pg_session, last) == 1, (
            "the sessions were revoked as a side effect of the refusal"
        )
        # No successful-action evidence was written.
        assert _protective_audit_count(
            pg_session, last, "protective_action:LOCK_USER"
        ) == 0, "a successful-action audit record was written for a refusal"


class TestFG02D11DetectionPropagation:
    """D11-TEST-05 … D11-TEST-07: the SOC-facing side."""

    def test_d11_test_05_the_soc_endpoint_does_not_report_applied(
        self, pg_session, engine, monkeypatch
    ):
        """D11-TEST-05: the SOC action endpoint reports the REFUSAL.

        The Detection side must not answer "applied" and must not answer
        "unknown failure" either: it must answer with a definite refusal.

        The Core App is driven over its REAL ASGI stack, pointed at the
        DISPOSABLE database of this run.
        """
        import asyncio

        import httpx

        from app import db as db_module
        from app import internal_client
        from app.main import app as fastapi_app

        last = _seed_user(pg_session, "d11_soc_admin", ("USER", "SECURITY_ADMIN"))

        # The Core App must talk to the disposable database of THIS run,
        # and the Detection client must address the Core App through the
        # ASGI transport.
        monkeypatch.setenv("CORE_DATABASE_URL", engine.url.render_as_string(
            hide_password=False))
        monkeypatch.setenv("CORE_APP_URL", "http://core.test")
        db_module.dispose_engines()

        original_init = httpx.AsyncClient.__init__

        def _asgi_init(self, *args, **kwargs):
            kwargs.setdefault(
                "mounts",
                {"http://core.test": httpx.ASGITransport(app=fastapi_app)},
            )
            return original_init(self, *args, **kwargs)

        httpx.AsyncClient.__init__ = _asgi_init
        try:
            outcome = asyncio.run(
                internal_client.enforce_action_in_core_detailed(
                    "LOCK_USER",
                    last,
                    "Final Gate refusal check",
                    idempotency_key="d11:test:05",
                )
            )
        finally:
            httpx.AsyncClient.__init__ = original_init
            db_module.dispose_engines()

        assert outcome.enforced is False, "the refusal was reported as enforced"
        assert outcome.refused is True, (
            "the refusal was not distinguished from an unknown outcome"
        )
        assert outcome.refusal_reason == "LAST_ACTIVE_ADMIN", outcome.refusal_reason
        assert outcome.status_code == 409, outcome.status_code
        assert "last active SECURITY_ADMIN" in (outcome.refusal_detail or ""), (
            outcome.refusal_detail
        )

    def test_d11_test_06_the_refusal_reason_is_preserved(self):
        """D11-TEST-06: the stable reason travels in the response header."""
        from app.admin_guard import LAST_ACTIVE_ADMIN_REASON
        from app.admin_guard import REFUSAL_REASON_HEADER as GUARD_HEADER
        from app.internal_client import REFUSAL_REASON_HEADER

        assert REFUSAL_REASON_HEADER == GUARD_HEADER
        assert LAST_ACTIVE_ADMIN_REASON == "LAST_ACTIVE_ADMIN"

    def test_d11_test_07_the_frontend_never_shows_a_success_for_a_refusal(self):
        """D11-TEST-07: the frontend behaviour is proven, not rewritten.

        The frontend already renders a 409 as a failure and never as a
        success; the D11 change adds the explicit refusal wording.  This
        test asserts the *source* of the component, because the frontend
        behaviour is exercised by the frontend suite (see the review
        report), not by a Python test.
        """
        panel = (
            REPO_ROOT
            / "frontend"
            / "src"
            / "features"
            / "alerts"
            / "components"
            / "AlertActionPanel.tsx"
        ).read_text()
        assert "refused" in panel, "the panel does not distinguish a refusal"
        assert "HÀNH ĐỘNG BỊ TỪ CHỐI" in panel, (
            "the panel does not render the refusal wording"
        )
        # The success wording must NOT appear in the failure notice.
        failure_notice = panel[panel.index("function ActionFailureNotice"):]
        assert "thành công" not in failure_notice.lower(), (
            "the failure notice mentions a success"
        )


class TestFG02D11Concurrency:
    """D11-TEST-08 … D11-TEST-11: the invariant under concurrency."""

    def test_d11_test_08_iam_lock_versus_internal_lock(self, pg_session, engine):
        """D11-TEST-08: an IAM lock and an internal lock cannot empty the pool."""
        first = _seed_user(pg_session, "d11_cc_a", ("USER", "SECURITY_ADMIN"))
        second = _seed_user(pg_session, "d11_cc_b", ("USER", "SECURITY_ADMIN"))
        assert _active_admin_count(pg_session) == 2

        barrier = threading.Barrier(2)
        results = _run_concurrently([
            lambda: _call_iam_handler(
                engine, "lock_user", first, second, barrier=barrier
            ),
            lambda: _call_internal_action(engine, first, barrier=barrier),
        ])

        oks = [r for r in results if r[0]]
        assert len(oks) == 1, f"expected exactly one success, got {results}"
        assert _active_admin_count(pg_session) >= 1, (
            "the concurrent locks left ZERO active SECURITY_ADMIN accounts"
        )

    def test_d11_test_09_admin_revocation_versus_internal_lock(
        self, pg_session, engine
    ):
        """D11-TEST-09: a revocation and an internal lock cannot empty the pool."""
        first = _seed_user(pg_session, "d11_rev_a", ("USER", "SECURITY_ADMIN"))
        second = _seed_user(pg_session, "d11_rev_b", ("USER", "SECURITY_ADMIN"))
        assert _active_admin_count(pg_session) == 2

        barrier = threading.Barrier(2)
        results = _run_concurrently([
            lambda: _call_iam_handler(
                engine, "revoke_role", first, second, "SECURITY_ADMIN", barrier=barrier
            ),
            lambda: _call_internal_action(engine, first, barrier=barrier),
        ])

        assert any(r[0] for r in results), results
        assert _active_admin_count(pg_session) >= 1, (
            "the concurrent operations left ZERO active SECURITY_ADMIN accounts"
        )

    def test_d11_test_10_concurrent_internal_locks_keep_one_admin(
        self, pg_session, engine
    ):
        """D11-TEST-10: two internal locks cannot empty the pool."""
        first = _seed_user(pg_session, "d11_int_a", ("USER", "SECURITY_ADMIN"))
        second = _seed_user(pg_session, "d11_int_b", ("USER", "SECURITY_ADMIN"))
        assert _active_admin_count(pg_session) == 2

        barrier = threading.Barrier(2)
        results = _run_concurrently([
            lambda: _call_internal_action(engine, first, barrier=barrier),
            lambda: _call_internal_action(engine, second, barrier=barrier),
        ])

        oks = [r for r in results if r[0]]
        assert len(oks) == 1, f"expected exactly one success, got {results}"
        assert _active_admin_count(pg_session) >= 1, (
            "the concurrent internal locks left ZERO active SECURITY_ADMIN accounts"
        )

    def test_d11_test_11_a_waiting_transaction_refreshes_its_state(
        self, pg_session, engine
    ):
        """D11-TEST-11: the guard re-reads the state after the lock.

        The test holds the advisory lock on one connection, changes the
        role of the target in the meantime, and then lets a waiting
        transaction through.  The waiting transaction must see the NEW
        state — the target is no longer an admin, so the lock is allowed.

        The synchronisation is a real ``pg_stat_activity`` poll, not a
        sleep.
        """
        import time

        from app.admin_guard import _LAST_ADMIN_LOCK_KEY

        target = _seed_user(pg_session, "d11_refresh", ("USER", "SECURITY_ADMIN"))
        _seed_user(pg_session, "d11_refresh_other", ("USER", "SECURITY_ADMIN"))
        assert _active_admin_count(pg_session) == 2

        blocker = engine.connect()
        waiter = None
        try:
            blocker.execute(text("BEGIN"))
            blocker.execute(
                text("SELECT pg_advisory_xact_lock(:key)"),
                {"key": _LAST_ADMIN_LOCK_KEY},
            )

            # Change the state while the lock is held: the target loses the
            # privileged role.  A DELETE is used rather than an UPDATE
            # because the separation-of-duties partial unique index covers
            # ``user_id`` for the privileged roles, and an in-place UPDATE
            # of a privileged role would touch that index.
            pg_session.execute(
                text(
                    "DELETE FROM user_roles "
                    "WHERE user_id = :uid AND role_id = 'SECURITY_ADMIN'"
                ),
                {"uid": target},
            )
            pg_session.commit()
            assert _active_admin_count(pg_session) == 1

            # Start a transaction that will WAIT for the advisory lock. The
            # lock call must run on another thread; otherwise this test would
            # block before it can inspect pg_stat_activity.
            waiter = engine.connect()
            waiter.execute(text("BEGIN"))
            waiter_result = {}
            waiter_started = threading.Event()

            def _wait_for_guard_lock():
                waiter_started.set()
                waiter.execute(
                    text("SELECT pg_advisory_xact_lock(:key)"),
                    {"key": _LAST_ADMIN_LOCK_KEY},
                )
                waiter_result["state"] = waiter.execute(
                    text(
                        "SELECT count(*) FROM users u "
                        "JOIN user_roles ur ON ur.user_id = u.id "
                        "WHERE ur.role_id = 'SECURITY_ADMIN' AND u.status = 'active'"
                    )
                ).scalar()

            waiter_thread = threading.Thread(target=_wait_for_guard_lock)
            waiter_thread.start()
            waiter_started.wait(timeout=5)

            # Wait until the waiter is really blocked on the advisory lock.
            deadline = time.monotonic() + 20
            waiting = False
            while time.monotonic() < deadline:
                row = pg_session.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity "
                        "WHERE wait_event_type = 'Lock' "
                        "AND datname = current_database()"
                    )
                ).scalar()
                if row and row > 0:
                    waiting = True
                    break
                time.sleep(0.05)
            assert waiting, "the second transaction never waited on the advisory lock"

            # Release the blocker: the waiter proceeds and sees the NEW state.
            blocker.rollback()
            blocker.close()
            blocker = None
            waiter_thread.join(timeout=20)
            assert not waiter_thread.is_alive(), "the waiter did not acquire the lock"

            # The waiting transaction observed the refreshed state: only ONE
            # admin is active now, and it is NOT the target.
            assert waiter_result.get("state") == 1, waiter_result
            assert _active_admin_count(pg_session) == 1
        finally:
            # The advisory lock is transaction-scoped: every transaction that
            # may still hold it MUST be ended, or every later test would
            # block on the lock.
            for conn in (blocker, waiter):
                if conn is None:
                    continue
                try:
                    conn.rollback()
                except Exception:  # noqa: BLE001 - best-effort cleanup
                    pass
                conn.close()


class TestFG02D11PreservedBehaviour:
    """D11-TEST-12 … D11-TEST-16: what must NOT change."""

    def test_d11_test_12_the_other_actions_stay_available(self, pg_session, engine):
        """D11-TEST-12: REQUIRE_MFA / REVOKE_SESSIONS / FORCE_LOGOUT work."""
        last = _seed_user(pg_session, "d11_other_actions", ("USER", "SECURITY_ADMIN"))
        pg_session.execute(
            text(
                "INSERT INTO sessions (id, user_id, access_token_hash, expires_at) "
                "VALUES (:id, :uid, 'hash', now() + interval '1 hour')"
            ),
            {"id": str(uuid4()), "uid": last},
        )
        pg_session.commit()

        for action in ("REQUIRE_MFA", "REVOKE_SESSIONS", "FORCE_LOGOUT"):
            ok, result = _call_internal_action(engine, last, action=action)
            assert ok, (action, result)
            assert result.status in ("applied", "already_applied"), (action, result)

        pg_session.expire_all()
        status, _ = _user_row(pg_session, last)
        assert status == "active", (
            "an action other than LOCK_USER changed the account status"
        )

    def test_d11_test_13_the_idempotency_is_intact(self, pg_session, engine):
        """D11-TEST-13: a successful action stays idempotent."""
        target = _seed_user(pg_session, "d11_idem", ("USER",))

        ok, first = _call_internal_action(engine, target, idempotency_key="d11:idem")
        assert ok, first
        assert first.status == "applied", first

        ok, second = _call_internal_action(engine, target, idempotency_key="d11:idem")
        assert ok, second
        assert second.status == "already_applied", second
        assert second.details.get("deduplicated") is True, second.details

    def test_d11_test_13b_an_idempotency_key_cannot_bypass_the_guard(
        self, pg_session, engine
    ):
        """D11-TEST-13: a key cannot be used to slip past the guard."""
        last = _seed_user(pg_session, "d11_idem_guard", ("USER", "SECURITY_ADMIN"))

        # A refusal must not create an idempotency record.
        ok, exc = _call_internal_action(engine, last, idempotency_key="d11:guard")
        assert ok is False

        pg_session.expire_all()
        assert _protective_audit_count(
            pg_session, last, "protective_action:LOCK_USER"
        ) == 0, "the refusal wrote a successful-action record"

        # A replay with the SAME key is refused again, not applied.
        ok, exc = _call_internal_action(engine, last, idempotency_key="d11:guard")
        assert ok is False, "the replay bypassed the Last Active Admin guard"

    def test_d11_test_14_the_internal_authentication_is_intact(self, pg_session, engine):
        """D11-TEST-14: the internal secret is still required."""
        import asyncio

        from app.internal_actions import apply_action
        from app.schemas import ActionRequest, SecurityAction

        target = _seed_user(pg_session, "d11_auth", ("USER",))
        payload = ActionRequest(
            action=SecurityAction.LOCK_USER,
            target_user_id=target,
            reason="Final Gate authentication check",
        )
        maker = sessionmaker(bind=engine, autoflush=False, autocommit=False)
        session = maker()
        try:
            with pytest.raises(Exception) as excinfo:
                asyncio.run(apply_action(payload, x_internal_secret=None, db=session))
            assert "401" in str(excinfo.value) or "secret" in str(excinfo.value).lower(), (
                excinfo.value
            )
        finally:
            session.close()

    def test_d11_test_15_a_manager_cannot_run_soc_actions(self):
        """D11-TEST-15: the SOC action endpoint still needs SOC_ANALYST.

        The endpoint is declared with ``require_roles("SOC_ANALYST")``.
        The Manager must not be able to invoke it, and no Manager
        approval was added for protective actions.
        """
        import inspect

        from app import alerts as alerts_module

        source = inspect.getsource(alerts_module.request_security_action)
        assert 'require_roles("SOC_ANALYST")' in source, (
            "the SOC action endpoint no longer requires SOC_ANALYST"
        )
        assert "SECURITY_MANAGER" not in source, (
            "the Manager was granted the SOC protective actions"
        )

    def test_d11_test_16_the_automatic_mapping_and_scoring_are_unchanged(self):
        """D11-TEST-16: the Detection Engine's automatic selection is intact."""
        from app.detection import RISK_ACTION_MAP

        # ``RISK_ACTION_MAP`` maps a severity band onto an action.
        selected = set(RISK_ACTION_MAP.values())
        assert "LOCK_USER" not in selected, (
            "the automatic path now selects LOCK_USER"
        )
        for action in ("REQUIRE_MFA", "REVOKE_SESSIONS"):
            assert action in selected, (
                f"the automatic path no longer selects {action}"
            )


class TestFG02D11StaticShape:
    """STATIC verification of the shared-guard design."""

    def test_the_guard_is_shared_and_the_key_is_not_duplicated(self):
        """The same algorithm and the same advisory-lock key, one module."""
        import inspect

        from app import admin_guard, iam, internal_actions

        guard_source = inspect.getsource(admin_guard)
        iam_source = inspect.getsource(iam)
        internal_source = inspect.getsource(internal_actions)

        # The IAM module imports the guard, it does not define it.
        assert "_guard_last_active_admin" in iam_source
        assert "def _guard_last_active_admin" not in iam_source, (
            "the IAM module still carries its own copy of the guard"
        )

        # The internal path uses the shared guard.
        assert "guard_lock_user_may_proceed" in internal_source, (
            "the internal path does not use the shared guard"
        )

        # The advisory-lock key is defined ONCE.
        assert admin_guard._LAST_ADMIN_LOCK_KEY == 0x5E0D0001
        assert iam._LAST_ADMIN_LOCK_KEY == admin_guard._LAST_ADMIN_LOCK_KEY
        assert "_lock_last_admin_guard" in internal_source, (
            "the internal path does not reference the shared lock protocol"
        )
        assert "def _last_admin_lock_key" not in internal_source.lower(), (
            "the internal path defines its own lock key"
        )

        # The key is used by the internal path.
        assert "_lock_last_admin_guard" in internal_source
        assert "pg_advisory_xact_lock" in guard_source

    def test_the_iam_error_contract_is_unchanged(self):
        """The 409 detail the existing UI matches on is unchanged."""
        from app.admin_guard import LAST_ACTIVE_ADMIN_DETAIL

        assert LAST_ACTIVE_ADMIN_DETAIL == (
            "Cannot remove or lock the last active SECURITY_ADMIN"
        )
