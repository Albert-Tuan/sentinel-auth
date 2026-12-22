"""Owned, disposable PostgreSQL databases for the integration test modules.

M14-R2 (F-R2-02) — the ownership problem
-----------------------------------------
The M14-R1 fixture derived a database name from ``POSTGRES_DB`` plus a
fixed suffix and then ran ``DROP DATABASE IF EXISTS`` on it before
creating it.  Two things were wrong with that:

  1. **A name suffix is not ownership.**  ``sentinel_core_test_m14r1``
     could have been created by an earlier run, by another developer, or
     by a completely unrelated process.  Dropping it would destroy
     something the current run did not create.
  2. **The DROP preceded the CREATE.**  Even the intent to replace a
     leftover was expressed as a destructive operation.

M14 Final Gate (FG-01) — the exact-token correction
----------------------------------------------------
M14-R2 fixed the "drop before create" problem, but its ownership proof was
still only **partial**: ``ownership_marker_present()`` answered "does *some*
ownership row exist?", not "does *my* ownership row exist?".  A database
left behind by an earlier run — or one that merely happens to carry some
other owner's marker — would therefore have satisfied the check and could
have been dropped.

The exact-token rule implemented here:

  * the owner token is generated **per run** and never reused;
  * the marker row is written with that exact token;
  * the ownership check **takes the expected token as an explicit
    argument** and compares it against the stored value with a
    **parameterised** query — never with string interpolation;
  * the comparison is **exact**: a missing row, a different row, a
    different token, or a verification that cannot be completed at all
    all mean "ownership NOT proven";
  * ownership is verified **after creation** and **again immediately
    before cleanup**;
  * **connections are never terminated before ownership is established** —
    terminating sessions is a destructive act, so it happens only after
    the exact token has been confirmed;
  * a name collision with a pre-existing database is **never** resolved by
    dropping that database;
  * the generated name stays inside PostgreSQL's identifier limit
    (63 bytes);
  * every SQL identifier is safely quoted.

The missing-prerequisite rule
-----------------------------
The M14-R1 fixture caught **every** ``psycopg.Error`` from the
``CREATE DATABASE`` and reported it as "the role may not have CREATEDB".
That misclassified genuine failures — a connection refusal, a
permission error on the wrong object, a disk error — as an absent
capability.  This module instead **verifies** the prerequisite first
(``pg_roles.rolcreatedb``) and only skips when the prerequisite is
genuinely absent.  Every other failure stays a failure.

The destructive-environment rule
--------------------------------
A destructive operation (CREATE DATABASE / DROP DATABASE / terminate
sessions) is only performed against an **explicitly authorised isolated
test environment**.  Authorisation is established from the *effective*
connection settings — the resolved host, port and database — not from the
name alone, and the check is not satisfied by a suffix or by a
protected-name denylist.

M14 Final Gate follow-up (fail-closed authorisation)
----------------------------------------------------
The earlier version authorised a loopback host with a non-protected
database name even when ``M14_ALLOW_DISPOSABLE_DATABASES`` was absent.
That treated a name denylist as authorisation.  The rule is now:

  * ``M14_ALLOW_DISPOSABLE_DATABASES=1`` is REQUIRED;
  * the host must be loopback;
  * the configured database name must be non-empty and non-protected;
  * the flag never overrides the protected-name restriction;
  * conflicting connection overrides (libpq ``PG*`` variables or a
    PostgreSQL URL pointing at a different host/port) are refused, so the
    destination cannot be silently redirected.

The same resolved :class:`ServerTarget` is used for creation, ownership
verification and cleanup.
"""
from __future__ import annotations

import os
import secrets
import uuid
from dataclasses import dataclass, field
from urllib.parse import quote, urlsplit

import psycopg

#: The SCHEMA that holds the ownership marker.
#:
#: It is deliberately NOT ``public``: several test modules recreate the
#: ``public`` schema from scratch, which would destroy a marker placed
#: there and leave the cleanup step unable to prove ownership.
OWNERSHIP_SCHEMA = "m14r2_ownership"

#: The table that records who owns a disposable test database.
#:
#: A database that this module did not create does NOT have this schema,
#: so the cleanup step refuses to drop it.
OWNERSHIP_TABLE = "m14r2_test_database_ownership"

#: The owner identity written into the marker table.
OWNER_IDENTITY = "sentinel-m14r2-tests"

#: The environment variables a PostgreSQL-backed test run needs.
REQUIRED_ENV_VARS = (
    "POSTGRES_HOST",
    "POSTGRES_DB",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
)

#: Database names that must never be the CONFIGURED target of this module.
PROTECTED_DATABASE_NAMES = frozenset({
    "sentinel",
    "sentinel_auth",
    "sentinel_core",
    "sentinel_detection",
    "sentinel_ml",
})

#: PostgreSQL truncates identifiers longer than ``NAMEDATALEN - 1`` bytes.
#:
#: The generated name must fit inside that limit, together with the
#: per-run token and the module's own infix.
POSTGRES_MAX_IDENTIFIER_BYTES = 63

#: The prefix every database this module creates carries.
#:
#: The prefix is a *label*, never a proof of ownership.  Ownership is
#: established by the exact owner token, and nothing else.
OWNED_DATABASE_PREFIX = "_m14r2_owned_"

#: The environment variable that explicitly authorises destructive
#: operations against the configured server.
#:
#: When it is set to ``1``, the operator has stated that the configured
#: PostgreSQL server is an isolated, disposable test instance and that
#: creating and dropping databases on it is allowed.
AUTHORISED_ENV_VAR = "M14_ALLOW_DISPOSABLE_DATABASES"

#: Hosts that are considered *loopback* — i.e. physically incapable of
#: being a shared production instance.
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "localhost.localdomain"})


class DisposedEnvironmentError(RuntimeError):
    """Raised when the environment is not authorised for destructive work."""


class OwnershipNotEstablishedError(RuntimeError):
    """Raised when ownership of a database cannot be proven."""


def missing_env_vars() -> list[str]:
    """Return the names of the required environment variables that are absent."""
    return [name for name in REQUIRED_ENV_VARS if not os.environ.get(name)]


def quote_identifier(name: str) -> str:
    """Safely quote a PostgreSQL identifier.

    The name is validated against a conservative character class first, so
    the result can never contain a quote that escapes the quoting.  The
    double-quote doubling is still applied for defence in depth.
    """
    if not name:
        raise ValueError("Refusing to quote an empty identifier")
    allowed = set(
        "abcdefghijklmnopqrstuvwxyz"
        "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        "0123456789_"
    )
    if not set(name).issubset(allowed):
        raise ValueError(f"Refusing to quote an unsafe identifier: {name!r}")
    return '"' + name.replace('"', '""') + '"'


def identifier_byte_length(name: str) -> int:
    """The length of ``name`` in bytes, which is what PostgreSQL truncates."""
    return len(name.encode("utf-8"))


@dataclass
class OwnedDatabase:
    """A disposable database that this run created and therefore owns."""

    name: str
    url: str
    admin_url: str
    owner_marker: str
    created: bool = False
    #: Set once the exact owner token has been read back and confirmed.
    ownership_verified: bool = False
    _notes: list[str] = field(default_factory=list)

    def note(self, message: str) -> None:
        """Record an operational note for the test report."""
        self._notes.append(message)

    @property
    def notes(self) -> list[str]:
        return list(self._notes)


def _server_config() -> dict[str, str]:
    return {
        "host": os.environ["POSTGRES_HOST"],
        "port": os.environ.get("POSTGRES_PORT", "5432"),
        "user": os.environ["POSTGRES_USER"],
        "password": os.environ["POSTGRES_PASSWORD"],
    }


#: libpq environment variables that can silently redirect a connection.
#:
#: They are respected by libpq and by the PostgreSQL drivers even when an
#: explicit DSN is passed for some fields, so a conflicting value must be
#: refused rather than trusted to lose.  ``service`` is included because a
#: service file can define all of the others.
_CONFLICTING_PG_VARS = (
    "PGHOST",
    "PGHOSTADDR",
    "PGPORT",
    "PGDATABASE",
    "PGSERVICE",
    "PGSERVICEFILE",
)

#: PostgreSQL URL variables that point at a database destination.
_POSTGRES_URL_VARS = (
    "DATABASE_URL",
    "POSTGRES_URL",
    "CORE_DATABASE_URL",
    "DETECTION_DATABASE_URL",
    "ML_DATABASE_URL",
    "CORE_DETECTION_TEST_URL",
    "CORE_ANALYTICS_TEST_URL",
    "DETECTION_TEST_URL",
    "ML_TEST_URL",
)


def _parse_postgres_url(url: str):
    """Return ``(scheme, host, port)`` of a PostgreSQL URL, or ``None``."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    scheme = (parts.scheme or "").split("+", 1)[0].lower()
    if scheme not in {"postgres", "postgresql"}:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    return scheme, (parts.hostname or "").lower(), str(port or 5432)


@dataclass(frozen=True)
class ServerTarget:
    """The ONE resolved destination used for every connection.

    Creation, ownership verification and cleanup all take their connection
    strings from this object, so they cannot disagree about which server
    they address.
    """

    host: str
    port: str
    user: str
    password: str = field(repr=False)
    database: str = ""
    reason: str = ""

    @property
    def postgres_dsn(self) -> str:
        return self.dsn("postgres")

    def dsn(self, dbname: str) -> str:
        """A connection URL built with proper escaping.

        The credentials and the database name are percent-encoded, so a
        password containing ``@``, ``/``, ``:`` or ``?`` cannot change which
        host, port or database the URL addresses.
        """
        user = quote(self.user, safe="")
        password = quote(self.password, safe="")
        database = quote(dbname, safe="")
        host = self.host
        if ":" in host:  # an IPv6 literal
            host = f"[{host}]"
        return f"postgresql://{user}:{password}@{host}:{self.port}/{database}"


def _conflicting_overrides(host: str, port: str) -> list[str]:
    """Return a description of every override that disagrees with ``host``/``port``."""
    conflicts: list[str] = []
    for var in _CONFLICTING_PG_VARS:
        value = os.environ.get(var, "").strip()
        if not value:
            continue
        if var in {"PGHOST", "PGHOSTADDR"}:
            if value.lower() != host:
                conflicts.append(f"{var}={value!r} (host is {host!r})")
        elif var == "PGPORT":
            if value != port:
                conflicts.append(f"{var}={value!r} (port is {port!r})")
        else:
            # A service file or a database name override can redefine the
            # whole destination, so it conflicts with an explicit target.
            conflicts.append(f"{var}={value!r}")

    for var in _POSTGRES_URL_VARS:
        value = os.environ.get(var, "").strip()
        if not value:
            continue
        parsed = _parse_postgres_url(value)
        if parsed is None:
            continue
        _scheme, url_host, url_port = parsed
        if url_host and (url_host != host or url_port != port):
            conflicts.append(
                f"{var} points at {url_host}:{url_port} (target is {host}:{port})"
            )
    return conflicts


def resolve_server_target() -> ServerTarget:
    """Resolve and validate the effective destination ONCE.

    Raises:
        DisposedEnvironmentError: when the destination is not authorised.
    """
    cfg = _server_config()
    host = cfg["host"].strip().lower()
    port = cfg["port"].strip()
    database = os.environ["POSTGRES_DB"].strip()

    if host not in LOOPBACK_HOSTS:
        raise DisposedEnvironmentError(
            f"the configured PostgreSQL host {cfg['host']!r} is not a loopback "
            f"address, so it cannot be an isolated disposable test instance"
        )

    if os.environ.get(AUTHORISED_ENV_VAR, "").strip() != "1":
        raise DisposedEnvironmentError(
            f"{AUTHORISED_ENV_VAR}=1 is required; a loopback address and a "
            f"non-protected database name are NOT authorisation by themselves"
        )

    if not database:
        raise DisposedEnvironmentError("no database is configured")

    if database.lower() in PROTECTED_DATABASE_NAMES:
        raise DisposedEnvironmentError(
            f"the configured database {database!r} is a protected production "
            f"database name; {AUTHORISED_ENV_VAR} does not override this"
        )

    conflicts = _conflicting_overrides(host, port)
    if conflicts:
        raise DisposedEnvironmentError(
            "conflicting PostgreSQL connection overrides: " + "; ".join(conflicts)
        )

    return ServerTarget(
        host=host,
        port=port,
        user=cfg["user"],
        password=cfg["password"],
        database=database,
        reason=(
            f"{AUTHORISED_ENV_VAR}=1, the host {host!r} is loopback and the "
            f"configured database {database!r} is not protected"
        ),
    )


def _dsn(dbname: str) -> str:
    return resolve_server_target().dsn(dbname)


def dsn_for(dbname: str) -> str:
    """The connection URL of a database on the configured server.

    Public helper so the tests can address a sibling disposable database
    without re-deriving the URL by string surgery.
    """
    return _dsn(dbname)


def effective_server_settings() -> dict[str, str]:
    """The *effective* destination of every connection this module makes.

    The settings are resolved from the environment **once**, so a caller
    cannot be surprised by a half-changed environment between the
    authorisation check and the destructive operation.

    ``postgres_dsn`` is the administrative database the module connects to
    in order to create and drop databases.
    """
    target = resolve_server_target()
    return {
        "host": target.host,
        "port": target.port,
        "user": target.user,
        "database": target.database,
        "postgres_dsn": target.postgres_dsn,
    }


def is_disposable_environment() -> tuple[bool, str]:
    """Decide whether the configured server may be used destructively.

    Returns ``(authorised, reason)``.  The decision is made from the
    **effective connection settings** and is fail-closed: every one of the
    following must hold.

    1. ``M14_ALLOW_DISPOSABLE_DATABASES=1`` is set explicitly;
    2. the server is a **loopback** instance;
    3. the configured database name is non-empty and **not** protected;
    4. no conflicting connection override redirects the destination.

    The authorisation flag does **not** override the protected-name rule,
    and a name suffix or a denylist is never treated as authorisation.
    """
    try:
        target = resolve_server_target()
    except DisposedEnvironmentError as exc:
        return False, str(exc)
    return True, target.reason


def require_disposable_environment(label: str) -> str:
    """Refuse to continue unless the environment may be used destructively.

    Raises:
        DisposedEnvironmentError: when the environment is not authorised.
    """
    authorised, reason = is_disposable_environment()
    if not authorised:
        raise DisposedEnvironmentError(
            f"Refusing to run {label}: {reason}. Destructive database "
            f"operations are restricted to an explicitly authorised isolated "
            f"PostgreSQL environment. Point POSTGRES_HOST at a loopback "
            f"instance, make sure no connection override redirects it, and set "
            f"{AUTHORISED_ENV_VAR}=1 only if the operator confirms that "
            f"instance is disposable."
        )
    return reason


def _has_createdb_privilege(admin_dsn: str) -> bool:
    """Return True when the connected role may create databases.

    This is the **verified prerequisite**.  It is queried explicitly so a
    skip can be attributed to a genuinely absent capability rather than to
    an unrelated error that happened to surface as a ``psycopg.Error``.
    """
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT rolcreatedb OR rolsuper FROM pg_roles "
                "WHERE rolname = current_user"
            )
            row = cur.fetchone()
    return bool(row and row[0])


def _database_exists(admin_dsn: str, name: str) -> bool:
    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,))
            return cur.fetchone() is not None


def ownership_marker_matches(dsn: str, expected_marker: str) -> bool:
    """Return True when the database carries **exactly** ``expected_marker``.

    This is the FG-01 correction.  The M14-R2 version asked "does any
    ownership row exist?"; this one asks "is the stored owner token the
    token *this run* generated?".

    The comparison is done with a **parameterised** query, so the expected
    token can never be interpreted as SQL.

    Every failure mode returns ``False`` — a missing table, a missing row,
    a different row, an unreadable table, a connection error.  "Ownership
    cannot be proven" and "ownership is proven" must never be confused.
    """
    if not expected_marker:
        return False
    try:
        with psycopg.connect(dsn, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM information_schema.tables "
                    "WHERE table_schema = %s AND table_name = %s",
                    (OWNERSHIP_SCHEMA, OWNERSHIP_TABLE),
                )
                if cur.fetchone() is None:
                    return False
                cur.execute(
                    f"SELECT owner FROM "
                    f"{quote_identifier(OWNERSHIP_SCHEMA)}."
                    f"{quote_identifier(OWNERSHIP_TABLE)} "
                    f"WHERE owner = %s",
                    (expected_marker,),
                )
                return cur.fetchone() is not None
    except psycopg.Error:
        # The ownership could not be established.  That is NOT proof of
        # ownership, so it is reported as "not owned".
        return False


def ownership_marker_present(dsn: str) -> bool:
    """Return True when the database carries the ownership marker table.

    Retained for compatibility with the M14-R2 callers.  It answers a
    **weaker** question than :func:`ownership_marker_matches` and must
    **not** be used to justify a destructive operation.
    """
    try:
        with psycopg.connect(dsn, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM information_schema.tables "
                    "WHERE table_schema = %s AND table_name = %s",
                    (OWNERSHIP_SCHEMA, OWNERSHIP_TABLE),
                )
                if cur.fetchone() is None:
                    return False
                cur.execute(
                    f"SELECT 1 FROM {quote_identifier(OWNERSHIP_SCHEMA)}."
                    f"{quote_identifier(OWNERSHIP_TABLE)} LIMIT 1"
                )
                return cur.fetchone() is not None
    except psycopg.Error:
        return False


def build_owned_database_name(base: str, token: str) -> str:
    """Build a per-run database name that fits PostgreSQL's identifier limit.

    The name is ``<prefix><base>_<token>``, truncated so the whole name
    fits into ``POSTGRES_MAX_IDENTIFIER_BYTES`` bytes.  The token always
    survives the truncation — it is the part that makes the name unique.
    """
    suffix = f"_m14r2_{token}"
    budget = POSTGRES_MAX_IDENTIFIER_BYTES - len(suffix.encode("utf-8"))
    head = base
    if len(head.encode("utf-8")) > budget:
        head = head.encode("utf-8")[:budget].decode("utf-8", "ignore")
    name = f"{head}{suffix}"
    if identifier_byte_length(name) > POSTGRES_MAX_IDENTIFIER_BYTES:
        raise ValueError(
            f"the generated database name {name!r} is longer than "
            f"{POSTGRES_MAX_IDENTIFIER_BYTES} bytes"
        )
    return name


def create_owned_database(label: str) -> OwnedDatabase:
    """Create a uniquely named disposable database that this run owns.

    The name carries a random token, so it cannot collide with a database
    that already exists.  The database is **created** — it is never
    dropped first.

    Raises:
        pytest.skip.Exception: only when the CREATEDB prerequisite is
            verified to be absent.
        DisposedEnvironmentError: when the environment is not authorised
            for destructive operations.
        psycopg.Error: for every other failure, so an unexpected problem
            stays visible as a failure.
    """
    import pytest

    missing = missing_env_vars()
    if missing:
        pytest.skip(
            f"NOT RUN - PostgreSQL is not configured, so {label} was skipped. "
            f"Missing environment variable(s): {', '.join(missing)}.",
            allow_module_level=True,
        )

    # The destructive environment is authorised BEFORE anything is created.
    # The SAME resolved target is reused for creation, ownership
    # verification and cleanup.
    require_disposable_environment(label)

    target = resolve_server_target()
    admin_dsn = target.postgres_dsn
    base = target.database

    # A unique per-run name.  The token makes a collision with a
    # pre-existing database a cryptographic impossibility rather than a
    # convention that happens to hold today.
    token = secrets.token_hex(6)
    name = build_owned_database_name(base, token)
    marker = f"{OWNER_IDENTITY}:{uuid.uuid4()}"

    # --- the prerequisite is VERIFIED, not assumed -------------------------
    if not _has_createdb_privilege(admin_dsn):
        pytest.skip(
            f"NOT RUN - the PostgreSQL role {os.environ['POSTGRES_USER']!r} does not "
            f"have the CREATEDB privilege, so the disposable database for {label} "
            f"cannot be created. The prerequisite was verified by querying "
            f"pg_roles.rolcreatedb; the configured database is never modified."
        )

    # --- the name must not already exist ----------------------------------
    if _database_exists(admin_dsn, name):
        # Astronomically unlikely, but it MUST NOT be resolved by dropping
        # the database: that would destroy something this run did not create.
        raise RuntimeError(
            f"Refusing to proceed: the disposable database {name!r} already "
            f"exists. It was NOT created by this run, so it will not be "
            f"dropped. Re-run the tests to obtain a fresh unique name."
        )

    with psycopg.connect(admin_dsn, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(f"CREATE DATABASE {quote_identifier(name)}")

    owned = OwnedDatabase(
        name=name,
        url=target.dsn(name),
        admin_url=admin_dsn,
        owner_marker=marker,
        created=True,
    )

    # --- the ownership is RECORDED and then VERIFIED EXACTLY --------------
    #
    # If the marker cannot be written or read back, the database is
    # already created but NOT provably owned.  The database is then
    # dropped here — the token was written by this run and the write is
    # in the same control flow, so this is the one place where a drop of
    # a just-created database is legitimate.  If even that fails, the
    # orphan is reported truthfully instead of being silently ignored.
    try:
        with psycopg.connect(owned.url, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"CREATE SCHEMA IF NOT EXISTS "
                    f"{quote_identifier(OWNERSHIP_SCHEMA)}"
                )
                cur.execute(
                    f"CREATE TABLE IF NOT EXISTS "
                    f"{quote_identifier(OWNERSHIP_SCHEMA)}."
                    f"{quote_identifier(OWNERSHIP_TABLE)} ("
                    f"owner TEXT PRIMARY KEY, "
                    f"created_at TIMESTAMPTZ NOT NULL DEFAULT NOW())"
                )
                cur.execute(
                    f"INSERT INTO {quote_identifier(OWNERSHIP_SCHEMA)}."
                    f"{quote_identifier(OWNERSHIP_TABLE)} (owner) VALUES (%s)",
                    (marker,),
                )
    except (psycopg.OperationalError, psycopg.DatabaseError) as exc:
        orphan_report = (
            f"ORPHANED - the disposable database {name!r} was created by this "
            f"run but its ownership marker could not be written ({exc}). "
            f"The database was NOT dropped, because dropping it requires a "
            f"proven owner token. It must be removed manually."
        )
        owned.note(orphan_report)
        raise OwnershipNotEstablishedError(orphan_report) from exc

    # The exact token must be read back from the database.  A marker that
    # merely *exists* is not proof of ownership by THIS run.
    if not ownership_marker_matches(owned.url, marker):
        orphan_report = (
            f"ORPHANED - the ownership token of the disposable database "
            f"{name!r} could not be verified after creation. The database was "
            f"NOT dropped, because dropping it requires a proven owner token. "
            f"It must be removed manually."
        )
        owned.note(orphan_report)
        raise OwnershipNotEstablishedError(orphan_report)

    owned.ownership_verified = True
    owned.note(
        f"Created disposable database {name!r} with ownership marker {marker!r}."
    )
    return owned


def drop_owned_database(owned: OwnedDatabase) -> str:
    """Drop a database that this run demonstrably created.

    The **exact** owner token is verified immediately before the drop.  A
    database whose marker is missing, whose marker carries a different
    token, or whose ownership cannot be verified at all is **never**
    dropped — and its connections are **never** terminated either, because
    terminating sessions is itself a destructive act.

    Returns a short human-readable note about what happened.
    """
    if not owned.created:
        return f"NOT DROPPED - {owned.name!r} was not created by this run."

    # --- the destination is re-authorised, and it must be the SAME one ----
    #
    # The cleanup is destructive, so it repeats the authorisation check.
    # It also refuses when the administrative connection is not the one the
    # authorised environment resolves to: a caller may not redirect the
    # cleanup at another server by handing over a different URL.
    try:
        target = resolve_server_target()
    except DisposedEnvironmentError as exc:
        return (
            f"NOT DROPPED - {owned.name!r}: the environment is not authorised "
            f"({exc}). Its connections were NOT terminated and it was left "
            f"untouched."
        )
    if owned.admin_url != target.postgres_dsn:
        return (
            f"NOT DROPPED - {owned.name!r}: the administrative connection does "
            f"not match the authorised target. Its connections were NOT "
            f"terminated and it was left untouched."
        )

    # --- every URL must identify the SAME authorised database -------------
    #
    # ``owned.name`` is what the DROP will address, ``owned.admin_url`` is
    # where the destructive statements run, and ``owned.url`` is where the
    # ownership token is read.  If any of them disagrees, a token read from
    # one database could authorise the deletion of another one.
    expected_url = target.dsn(owned.name)
    if owned.url != expected_url:
        return (
            f"NOT DROPPED - {owned.name!r}: the ownership-check connection "
            f"does not address the authorised database. Its connections were "
            f"NOT terminated and it was left untouched."
        )
    parsed = _parse_postgres_url(owned.url)
    if (
        parsed is None
        or parsed[1] != target.host
        or parsed[2] != target.port
    ):
        return (
            f"NOT DROPPED - {owned.name!r}: the ownership-check connection is "
            f"not on the authorised server. Its connections were NOT "
            f"terminated and it was left untouched."
        )

    # --- the exact ownership is verified BEFORE anything destructive -----
    if not ownership_marker_matches(owned.url, owned.owner_marker):
        return (
            f"NOT DROPPED - {owned.name!r} does not carry this run's exact "
            f"ownership token, so ownership could not be proven. Its "
            f"connections were NOT terminated and it was left untouched."
        )

    with psycopg.connect(owned.admin_url, autocommit=True) as conn:
        with conn.cursor() as cur:
            # Terminate the remaining sessions so the drop cannot be
            # blocked by an idle connection.  This happens ONLY after the
            # ownership above has been proven.
            cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = %s AND pid <> pg_backend_pid()",
                (owned.name,),
            )
            cur.execute(f"DROP DATABASE IF EXISTS {quote_identifier(owned.name)}")
    owned.created = False
    owned.ownership_verified = False
    return f"DROPPED - {owned.name!r} was created by this run and carried its marker."
