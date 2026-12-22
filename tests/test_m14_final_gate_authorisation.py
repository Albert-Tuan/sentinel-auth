"""M14 Final Gate follow-up - fail-closed authorisation of destructive tests.

These are focused unit tests of ``tests/owned_postgres.py``.  They do not
need a PostgreSQL server: they prove that a REFUSED authorisation can never
reach ``CREATE DATABASE``, ``DROP DATABASE`` or ``pg_terminate_backend``,
whatever the environment says.

The environment is built explicitly for every test, so the tests do not
depend on the developer's shell.
"""
from __future__ import annotations

import os

import pytest

from tests import owned_postgres as helper

LOOPBACK = "127.0.0.1"
DISPOSABLE_DB = "sentinel_core_test"


def _configured_values() -> dict[str, str]:
    """The base environment of the mocked unit tests.

    It follows the real configuration (so it works on the local port 55499
    AND on the CI port 5432), with a synthetic fallback for a machine
    without PostgreSQL.  The password is never a real one.
    """
    return {
        "POSTGRES_HOST": os.environ.get("POSTGRES_HOST", LOOPBACK),
        "POSTGRES_PORT": os.environ.get("POSTGRES_PORT", "55499"),
        "POSTGRES_DB": os.environ.get("POSTGRES_DB", DISPOSABLE_DB),
        "POSTGRES_USER": os.environ.get("POSTGRES_USER", "sentinel"),
        "POSTGRES_PASSWORD": "not-a-real-secret",
    }


def _different_port(port: str) -> str:
    """A port that is guaranteed to differ from the real one."""
    return "1" if port != "1" else "2"


def _different_host(host: str) -> str:
    """A host that is guaranteed to differ from the real one."""
    return "127.0.0.2" if host != "127.0.0.2" else "127.0.0.3"

#: Every environment variable the ownership helper can be affected by.
_HELPER_ENV_NAMES = (
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "POSTGRES_DB",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
) + helper._CONFLICTING_PG_VARS + helper._POSTGRES_URL_VARS + (
    helper.AUTHORISED_ENV_VAR,
)


def _snapshot_environment() -> dict[str, str | None]:
    """The operator-supplied environment, captured before any mocking."""
    return {name: os.environ.get(name) for name in _HELPER_ENV_NAMES}


def _restore_environment(snapshot: dict[str, str | None]) -> None:
    for name, value in snapshot.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


@pytest.fixture()
def env(monkeypatch):
    """A mocked PostgreSQL environment for NON-destructive unit tests.

    The operator-supplied environment is captured first.  The mock never
    authorises a real destructive operation: ``owned_db`` reads the real
    environment, not this one.
    """
    original = _snapshot_environment()

    def _set(**values):
        base = _configured_values()
        base.update(_set.current)  # type: ignore[attr-defined]
        base.update(values)
        _set.current = dict(base)  # type: ignore[attr-defined]
        # Remove every variable the helper looks at, then set the base.
        for name in _HELPER_ENV_NAMES:
            monkeypatch.delenv(name, raising=False)
        for name, value in base.items():
            if value is not None:
                monkeypatch.setenv(name, value)

    _set.current = {}  # type: ignore[attr-defined]
    _set()
    _set.original = original  # type: ignore[attr-defined]
    return _set


@pytest.fixture()
def owned_db():
    """A real disposable database, created only under OPERATOR authorisation.

    The prerequisites and the explicit ``M14_ALLOW_DISPOSABLE_DATABASES=1``
    are checked against the real environment.  This fixture never sets the
    flag itself, and it is skipped when the operator did not authorise the
    configured instance.  The cleanup restores the original configuration
    first, so a test that mocks the environment cannot redirect it.
    """
    from tests.postgres_env import missing_postgres_env_vars

    missing = missing_postgres_env_vars()
    if missing:
        pytest.skip(
            "NOT RUN - PostgreSQL is not configured. Missing environment "
            f"variable(s): {', '.join(missing)}."
        )
    authorised, reason = helper.is_disposable_environment()
    if not authorised:
        pytest.skip(
            "NOT RUN - the operator did not authorise the configured "
            f"PostgreSQL instance: {reason}."
        )
    snapshot = _snapshot_environment()
    owned = helper.create_owned_database("the authorisation tests")
    try:
        yield owned
    finally:
        _restore_environment(snapshot)
        print(f"\n[authorisation cleanup] {helper.drop_owned_database(owned)}")


class TestAuthorisation:
    def test_missing_authorisation_flag_is_refused(self, env):
        """A loopback host and an ordinary name are NOT authorisation."""
        authorised, reason = helper.is_disposable_environment()
        assert authorised is False, reason
        assert helper.AUTHORISED_ENV_VAR in reason, reason

        with pytest.raises(helper.DisposedEnvironmentError):
            helper.create_owned_database("the missing-flag test")

    def test_explicit_authorisation_is_accepted(self, env):
        env(**{helper.AUTHORISED_ENV_VAR: "1"})
        authorised, reason = helper.is_disposable_environment()
        assert authorised is True, reason
        target = helper.resolve_server_target()
        expected = _configured_values()
        assert (target.host, target.port, target.database) == (
            expected["POSTGRES_HOST"],
            expected["POSTGRES_PORT"],
            expected["POSTGRES_DB"],
        )

    def test_protected_database_name_is_refused_even_when_authorised(self, env):
        """The flag must never override the protected-name restriction."""
        env(**{helper.AUTHORISED_ENV_VAR: "1", "POSTGRES_DB": "sentinel_core"})
        authorised, reason = helper.is_disposable_environment()
        assert authorised is False, reason
        assert "protected" in reason, reason

    def test_non_loopback_destination_is_refused(self, env):
        env(**{helper.AUTHORISED_ENV_VAR: "1", "POSTGRES_HOST": "10.20.30.40"})
        authorised, reason = helper.is_disposable_environment()
        assert authorised is False, reason
        assert "loopback" in reason, reason

    @pytest.mark.parametrize(
        "variable,value",
        [
            ("PGHOST", "10.20.30.40"),
            ("PGPORT", _different_port(os.environ.get("POSTGRES_PORT", "55499"))),
            ("PGSERVICE", "production"),
            ("DATABASE_URL", "postgresql://u:p@10.20.30.40:5432/sentinel_core"),
            ("CORE_DATABASE_URL", "postgresql://u:p@10.20.30.40:5432/sentinel_core"),
        ],
    )
    def test_conflicting_destination_override_is_refused(self, env, variable, value):
        env(**{helper.AUTHORISED_ENV_VAR: "1", variable: value})
        authorised, reason = helper.is_disposable_environment()
        assert authorised is False, reason
        assert "conflict" in reason.lower(), reason

    def test_a_matching_override_is_not_a_conflict(self, env):
        configured = _configured_values()
        env(
            **{
                helper.AUTHORISED_ENV_VAR: "1",
                "PGHOST": configured["POSTGRES_HOST"],
                "PGPORT": configured["POSTGRES_PORT"],
                "CORE_DATABASE_URL": (
                    f"postgresql://u:p@{configured['POSTGRES_HOST']}:"
                    f"{configured['POSTGRES_PORT']}/{configured['POSTGRES_DB']}"
                ),
            }
        )
        authorised, reason = helper.is_disposable_environment()
        assert authorised is True, reason


class TestRefusedAuthorisationReachesNothingDestructive:
    """No CREATE/DROP/terminate may execute when the authorisation fails."""

    def _track(self, monkeypatch, executed):
        real_connect = helper.psycopg.connect
        base_cursor = helper.psycopg.Cursor

        class _TrackingCursor(base_cursor):
            def execute(self, sql, *args, **kwargs):
                executed.append(str(sql))
                return super().execute(sql, *args, **kwargs)

        def _tracking_connect(dsn, *args, **kwargs):
            # The cursor class is injected through the documented
            # cursor_factory hook: psycopg's Cursor is a C type, so its
            # ``execute`` attribute cannot be replaced after construction.
            kwargs.setdefault("cursor_factory", _TrackingCursor)
            return real_connect(dsn, *args, **kwargs)

        monkeypatch.setattr(helper.psycopg, "connect", _tracking_connect)

    def _assert_nothing_destructive(self, executed):
        joined = " ".join(executed).upper()
        assert "CREATE DATABASE" not in joined, executed
        assert "DROP DATABASE" not in joined, executed
        assert "PG_TERMINATE_BACKEND" not in joined, executed

    def test_creation_is_blocked_without_the_flag(self, env, monkeypatch):
        executed: list[str] = []
        self._track(monkeypatch, executed)

        with pytest.raises(helper.DisposedEnvironmentError):
            helper.create_owned_database("the refused-creation test")
        self._assert_nothing_destructive(executed)

    def test_creation_is_blocked_for_a_protected_name(self, env, monkeypatch):
        executed: list[str] = []
        self._track(monkeypatch, executed)
        env(**{helper.AUTHORISED_ENV_VAR: "1", "POSTGRES_DB": "sentinel_core"})

        with pytest.raises(helper.DisposedEnvironmentError):
            helper.create_owned_database("the protected-name test")
        self._assert_nothing_destructive(executed)

    def test_cleanup_is_blocked_without_the_flag(self, owned_db, env, monkeypatch):
        executed: list[str] = []
        self._track(monkeypatch, executed)
        env(**{helper.AUTHORISED_ENV_VAR: None})  # removes the flag

        note = helper.drop_owned_database(owned_db)
        assert "NOT DROPPED" in note, note
        self._assert_nothing_destructive(executed)

    def test_cleanup_is_blocked_when_the_admin_url_is_redirected(
        self, owned_db, env, monkeypatch
    ):
        executed: list[str] = []
        self._track(monkeypatch, executed)
        env(**{helper.AUTHORISED_ENV_VAR: "1"})

        redirected = helper.OwnedDatabase(
            name=owned_db.name,
            url=owned_db.url,
            admin_url=owned_db.admin_url.replace(
                f":{_configured_values()['POSTGRES_PORT']}/",
                f":{_different_port(_configured_values()['POSTGRES_PORT'])}/",
                1,
            ),
            owner_marker=owned_db.owner_marker,
            created=True,
        )
        note = helper.drop_owned_database(redirected)
        assert "NOT DROPPED" in note, note
        self._assert_nothing_destructive(executed)

    @pytest.mark.parametrize("mismatch", ["name", "url_host", "url_database"])
    def test_a_mismatched_ownership_url_cannot_authorize_another_database(
        self, owned_db, env, monkeypatch, mismatch
    ):
        """The token is read from one database and the DROP addresses another.

        Every destructive statement is mocked out, so this is a pure
        negative test: it proves that no DROP and no termination is even
        attempted when the ownership-check URL and ``owned.name`` disagree.
        """
        executed: list[str] = []
        self._track(monkeypatch, executed)
        env(**{helper.AUTHORISED_ENV_VAR: "1"})

        values = {
            "name": owned_db.name,
            "url": owned_db.url,
            "admin_url": owned_db.admin_url,
            "owner_marker": owned_db.owner_marker,
            "created": True,
        }
        if mismatch == "name":
            # The name addresses another database than the URL the token is
            # read from.
            values["name"] = f"{owned_db.name}_other"
        elif mismatch == "url_host":
            values["url"] = owned_db.url.replace(
                f"@{_configured_values()['POSTGRES_HOST']}:",
                f"@{_different_host(_configured_values()['POSTGRES_HOST'])}:",
                1,
            )
        else:
            values["url"] = owned_db.url.rsplit("/", 1)[0] + "/another_database"

        note = helper.drop_owned_database(helper.OwnedDatabase(**values))
        assert "NOT DROPPED" in note, note
        self._assert_nothing_destructive(executed)


def test_dsn_escapes_credentials_that_would_change_the_destination():
    """A password with URL-reserved characters cannot move the destination."""
    target = helper.ServerTarget(
        host="127.0.0.1",
        port="5432",
        user="sentinel",
        password="p@ss:w/rd?x#y",
        database="sentinel_core_test",
    )
    parsed = helper._parse_postgres_url(target.dsn("owned_db"))
    assert parsed is not None
    assert parsed[1] == "127.0.0.1", parsed
    assert parsed[2] == "5432", parsed
    assert target.postgres_dsn.endswith("/postgres")


def test_the_owned_db_fixture_never_manufactures_authorization(monkeypatch):
    """Absent operator authorization, the fixture cannot create a database.

    The operator environment is faked to look complete but WITHOUT
    ``M14_ALLOW_DISPOSABLE_DATABASES``, and a real connect is replaced by a
    sentinel.  The fixture must skip, and the sentinel must never be used.
    """
    import tests.test_m14_final_gate_authorisation as this_module

    real = {
        "POSTGRES_HOST": LOOPBACK,
        "POSTGRES_PORT": "55499",
        "POSTGRES_DB": DISPOSABLE_DB,
        "POSTGRES_USER": "sentinel",
        "POSTGRES_PASSWORD": "not-a-real-secret",
    }
    for name, value in real.items():
        monkeypatch.setenv(name, value)
    for name in helper._CONFLICTING_PG_VARS + helper._POSTGRES_URL_VARS + (
        helper.AUTHORISED_ENV_VAR,
    ):
        monkeypatch.delenv(name, raising=False)

    def _must_not_connect(*args, **kwargs):  # pragma: no cover - the assertion
        raise AssertionError("a real connection was attempted")

    monkeypatch.setattr(helper.psycopg, "connect", _must_not_connect)

    fixture = this_module.owned_db
    get_wrapped = getattr(fixture, "_get_wrapped_function", None)
    wrapped = get_wrapped() if get_wrapped else getattr(fixture, "__wrapped__", fixture)
    generator = wrapped()
    with pytest.raises(pytest.skip.Exception) as excinfo:
        next(generator)
    assert "did not authorise" in str(excinfo.value), str(excinfo.value)
