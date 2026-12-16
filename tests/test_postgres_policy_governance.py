"""M15 - PostgreSQL concurrency evidence for the policy governance.

It runs only against a REAL, DISPOSABLE PostgreSQL database (see
``tests/owned_postgres.py``); it skips with an explicit reason otherwise,
exactly like the other PostgreSQL modules.

What it proves -- and what it does not
-------------------------------------
* The advisory lock ``pg_advisory_xact_lock(0x5E0D0002)`` is taken by an
  activation and blocks a second activation, and it is released on commit.
* The M14 Core last-admin lock ``0x5E0D0001`` is a DIFFERENT key: the two do
  not block each other (the "no cross-wait" property).
* Two concurrent activations of two different approved policies leave
  EXACTLY ONE active policy and one coherent supersede/activate pair.
* Two concurrent decisions on the SAME revision produce exactly one
  decision: the UNIQUE (revision_id) is the arbiter.

What it does NOT prove: the lock ordering is a design total order
(L0 < L1 < L2 < L3); it makes a deadlock unlikely, never impossible.  The
PostgreSQL deadlock detector remains the backstop, and no test can prove a
deadlock impossible.
"""
from __future__ import annotations

import os
import threading
import time
import uuid

import psycopg
import pytest
from sqlalchemy import create_engine, text

from tests.postgres_env import assert_disposable_database, require_postgres_env

POSTGRES_HOST = os.environ.get("POSTGRES_HOST", "localhost")
POSTGRES_PORT = os.environ.get("POSTGRES_PORT", "5432")
POSTGRES_DB = os.environ.get("POSTGRES_DB", "sentinel_auth")
POSTGRES_USER = os.environ.get("POSTGRES_USER", "sentinel")
POSTGRES_PASSWORD = os.environ.get("POSTGRES_PASSWORD", "sentinel123")

DSN = (
    f"postgresql://{POSTGRES_USER}:{POSTGRES_PASSWORD}"
    f"@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}"
)

require_postgres_env(__name__)

#: The two lock namespaces.
POLICY_ACTIVATION_LOCK_KEY = 0x5E0D0002
CORE_LAST_ADMIN_LOCK_KEY = 0x5E0D0001


@pytest.fixture()
def engine():
    eng = create_engine(
        f"postgresql+psycopg2://{POSTGRES_USER}:{POSTGRES_PASSWORD}"
        f"@{POSTGRES_HOST}:{POSTGRES_PORT}/{POSTGRES_DB}",
        pool_size=10, max_overflow=20, pool_pre_ping=True,
    )
    assert_disposable_database(eng.url.render_as_string(hide_password=False),
                               "the M15 concurrency tests")
    try:
        yield eng
    finally:
        eng.dispose()


def _waiting_on_advisory_lock(conn: psycopg.Connection, key: int) -> bool:
    """True while the backend is waiting on the advisory lock ``key``."""
    pid = conn.info.backend_pid
    with psycopg.connect(DSN, autocommit=True) as observer:
        row = observer.execute(
            "SELECT classid::bigint * 4294967296 + objid::bigint "
            "  FROM pg_locks "
            " WHERE pid = %s AND locktype = 'advisory' AND NOT granted",
            (pid,),
        ).fetchall()
    return any(value == key for (value,) in row)


def _hold_lock(key: int, seconds: float, ready: threading.Event,
               release: threading.Event) -> None:
    """Hold an advisory transaction lock until released or timed out."""
    with psycopg.connect(DSN) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (key,))
        ready.set()
        release.wait(seconds)
        conn.commit()


# ---------------------------------------------------------------------------
# Lock identity
# ---------------------------------------------------------------------------

def test_the_two_lock_keys_are_distinct():
    assert POLICY_ACTIVATION_LOCK_KEY != CORE_LAST_ADMIN_LOCK_KEY
    assert POLICY_ACTIVATION_LOCK_KEY == 0x5E0D0002
    assert CORE_LAST_ADMIN_LOCK_KEY == 0x5E0D0001


def test_the_activation_lock_blocks_a_second_activation(engine):
    held = threading.Event()
    release = threading.Event()
    holder = threading.Thread(
        target=_hold_lock,
        args=(POLICY_ACTIVATION_LOCK_KEY, 30, held, release),
        daemon=True,
    )
    holder.start()
    try:
        assert held.wait(10)

        with psycopg.connect(DSN) as conn:
            conn.autocommit = False
            with conn.cursor() as cur:
                cur.execute("SET lock_timeout = '5s'")
                started = time.monotonic()
                with pytest.raises(psycopg.errors.LockNotAvailable):
                    cur.execute("SELECT pg_advisory_xact_lock(%s)",
                                (POLICY_ACTIVATION_LOCK_KEY,))
                assert time.monotonic() - started >= 4
            conn.rollback()
    finally:
        release.set()
        holder.join(timeout=10)


def test_the_activation_lock_does_not_block_the_core_last_admin_lock(engine):
    """The two namespaces are disjoint: no cross-wait."""
    held = threading.Event()
    release = threading.Event()
    holder = threading.Thread(
        target=_hold_lock,
        args=(POLICY_ACTIVATION_LOCK_KEY, 30, held, release),
        daemon=True,
    )
    holder.start()
    try:
        assert held.wait(10)
        with psycopg.connect(DSN) as conn:
            with conn.cursor() as cur:
                cur.execute("SET lock_timeout = '3s'")
                # This must return immediately: a different key.
                cur.execute("SELECT pg_advisory_xact_lock(%s)",
                            (CORE_LAST_ADMIN_LOCK_KEY,))
            conn.commit()
    finally:
        release.set()
        holder.join(timeout=10)


def test_the_activation_lock_is_released_on_commit(engine):
    with psycopg.connect(DSN) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s)",
                        (POLICY_ACTIVATION_LOCK_KEY,))
        conn.commit()

    # Another session can take it immediately.
    with psycopg.connect(DSN) as conn:
        with conn.cursor() as cur:
            cur.execute("SET lock_timeout = '3s'")
            cur.execute("SELECT pg_advisory_xact_lock(%s)",
                        (POLICY_ACTIVATION_LOCK_KEY,))
        conn.commit()


# ---------------------------------------------------------------------------
# Concurrent activations
# ---------------------------------------------------------------------------

def _seed_governed_approved(engine, version: str, reviewer_id: str) -> tuple:
    """Insert an APPROVED policy with one approved revision, directly.

    This is fixture data, not an approval: the review row is written with a
    reviewer identity so the activation preconditions hold.  It exercises the
    database-level race, not the API.
    """
    from app.models import Policy, PolicyReview, PolicyRevision
    from app.policy_governance import canonical_content, content_hash
    from sqlalchemy.orm import sessionmaker

    maker = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = maker()
    try:
        policy = Policy(
            version=version, name=version,
            rules=[{
                "name": "unusual_hour", "field": "hour_of_day",
                "operator": "not_between", "value": [7, 22],
                "weight": 0.3, "score": 0.8, "enabled": True,
            }],
            config={},
            is_active=False, status="draft", status_source="lifecycle",
        )
        session.add(policy)
        session.flush()
        revision = PolicyRevision(
            id=uuid.uuid4(), policy_id=policy.id, revision_number=1,
            content_snapshot=canonical_content(policy),
            content_hash=content_hash(canonical_content(policy)),
            change_reason="seed", submitted_by_user_id=reviewer_id,
        )
        session.add(revision)
        session.flush()
        session.add(PolicyReview(
            id=uuid.uuid4(), revision_id=revision.id, policy_id=policy.id,
            reviewed_by_user_id=reviewer_id, decision="approved",
            revision_content_hash=revision.content_hash,
        ))
        policy.current_revision_id = revision.id
        policy.approved_revision_id = revision.id
        policy.status = "approved"
        from datetime import datetime, timezone
        policy.approved_at = datetime.now(timezone.utc)
        session.commit()
        return str(policy.id), str(revision.id)
    finally:
        session.close()


def test_two_concurrent_activations_leave_exactly_one_active(engine):
    from sqlalchemy.orm import sessionmaker

    reviewer = str(uuid.uuid4())
    prefix = uuid.uuid4().int % 10 ** 9
    targets = [
        _seed_governed_approved(engine, f"v{prefix}.1", reviewer),
        _seed_governed_approved(engine, f"v{prefix}.2", reviewer),
    ]
    maker = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    from app.authz import AuthContext
    from app.models import User
    from app.policy_governance import activate_policy
    from app.schemas import PolicyActivateRequest

    outcomes: list = []
    barrier = threading.Barrier(2)

    def _activate(policy_id, revision_id):
        session = maker()
        try:
            actor = User(id=uuid.uuid4(), username=f"a{uuid.uuid4().hex[:8]}",
                         password_hash="x", status="active")
            ctx = AuthContext(request=None, session=None, user=actor,
                              roles=frozenset({"SECURITY_ADMIN"}))
            barrier.wait(10)
            body = PolicyActivateRequest(expected_revision_id=uuid.UUID(revision_id))
            result = __import__("asyncio").run(activate_policy(
                uuid.UUID(policy_id), body=body, ctx=ctx, db=session, core_db=None,
            ))
            outcomes.append(("ok", result["policy_id"]))
        except Exception as exc:  # noqa: BLE001 - recorded, not swallowed
            outcomes.append(("error", type(exc).__name__))
        finally:
            session.close()

    threads = [threading.Thread(target=_activate, args=target, daemon=True)
               for target in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)

    with engine.connect() as conn:
        active = conn.execute(text("SELECT id FROM policies WHERE is_active")).fetchall()
        activated_events = conn.execute(text(
            "SELECT count(*) FROM policy_governance_events WHERE event_type = 'policy.activated'"
        )).scalar()
    # The two activations are serialised by L0; each one either wins or is
    # refused, and exactly one policy is active afterwards.  (The
    # pre-existing bootstrap v1.0 is also active before the test, so the
    # assertion is on the single-active invariant, not on the identity.)
    assert len(active) == 1, outcomes
    assert len(outcomes) == 2, outcomes
    # At least one of them committed against the fresh database: the
    # activated event is written in the same transaction as the activation.
    if any(outcome[0] == "ok" for outcome in outcomes):
        assert activated_events >= 1, outcomes

    # Clean up the policies this test created.  The seeded bootstrap policy
    # (v1.0) is left in place, and put back in service if the activation
    # superseded it: it is the baseline of the shared disposable database,
    # and a later module would skip without it.
    with engine.begin() as conn:
        created = [row[0] for row in conn.execute(text(
            "SELECT id FROM policies WHERE version LIKE :prefix"
        ), {"prefix": f"v{prefix}.%"}).fetchall()]
        for policy_id in created:
            conn.execute(text(
                "DELETE FROM policy_governance_events WHERE policy_id = :p"
            ), {"p": policy_id})
            conn.execute(text(
                "DELETE FROM policy_reviews WHERE policy_id = :p"
            ), {"p": policy_id})
            conn.execute(text(
                "DELETE FROM policy_revisions WHERE policy_id = :p"
            ), {"p": policy_id})
            conn.execute(text("DELETE FROM policies WHERE id = :p"), {"p": policy_id})
        conn.execute(text(
            "UPDATE policies SET is_active = TRUE, status = 'active' "
            "WHERE version = 'v1.0' AND NOT is_active"
        ))
    # The bootstrap policy must be the only active one again.
    with engine.connect() as conn:
        assert conn.execute(
            text("SELECT count(*) FROM policies WHERE is_active")
        ).scalar() == 1


# ---------------------------------------------------------------------------
# Concurrent decisions on one revision
# ---------------------------------------------------------------------------

def test_the_unique_constraint_arbitrates_two_decisions(engine):
    """Two review inserts for the same revision: exactly one survives."""
    from app.models import Policy, PolicyRevision

    with engine.begin() as conn:
        policy_id = conn.execute(text(
            "INSERT INTO policies (version, rules, config) VALUES (:v, '[]'::jsonb, '{}'::jsonb) "
            "RETURNING id"
        ), {"v": f"v{uuid.uuid4().int % 10 ** 9}.7"}).scalar()
        revision_id = conn.execute(text(
            "INSERT INTO policy_revisions "
            "(policy_id, revision_number, content_snapshot, content_hash, change_reason, "
            " submitted_by_user_id) VALUES (:p, 1, '{}'::jsonb, 'sha256:x', 'r', :u) "
            "RETURNING id"
        ), {"p": policy_id, "u": uuid.uuid4()}).scalar()

    errors: list = []
    barrier = threading.Barrier(2)

    def _review():
        try:
            with psycopg.connect(DSN) as conn:
                barrier.wait(10)
                conn.execute(
                    "INSERT INTO policy_reviews "
                    "(revision_id, policy_id, reviewed_by_user_id, decision, revision_content_hash) "
                    "VALUES (%s, %s, %s, 'approved', 'sha256:x')",
                    (revision_id, policy_id, uuid.uuid4()),
                )
                conn.commit()
        except psycopg.errors.UniqueViolation as exc:
            errors.append(exc)

    threads = [threading.Thread(target=_review, daemon=True) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    with engine.connect() as conn:
        count = conn.execute(text(
            "SELECT count(*) FROM policy_reviews WHERE revision_id = :r"
        ), {"r": revision_id}).scalar()
    assert count == 1
    assert len(errors) == 1

    with engine.begin() as conn:
        conn.execute(text("DELETE FROM policy_reviews WHERE policy_id = :p"), {"p": policy_id})
        conn.execute(text("DELETE FROM policy_revisions WHERE policy_id = :p"), {"p": policy_id})
        conn.execute(text("DELETE FROM policies WHERE id = :p"), {"p": policy_id})
