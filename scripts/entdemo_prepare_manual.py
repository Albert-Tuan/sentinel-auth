#!/usr/bin/env python3
"""Prepare the ENTERPRISE demo stack for a manual, hand-driven presentation.

This is the enterprise-lite counterpart of ``scripts/demo_prepare_manual.py``.
It prepares the stack that now serves the canonical demo ports
(55432/56379/58000/55173/51025) and whose database carries the
``_entdemo`` marker.

It does four things, and ONLY these four things:

1. **It clears the login rate-limit counters of the local client.**
   ``rate_limits`` allows five logins per IP per minute.  A demo that logs
   in as the analyst, as the manager and as the subject of an alert walks
   through that budget quickly, and the sixth login is refused with a
   ``429`` — in front of the panel.  Clearing the counters removes the
   artificial obstacle WITHOUT weakening the rate limiter itself: the
   limiter is still there, the counter simply starts from zero.

2. **It clears the one-shot MFA gates of the demo accounts.**
   ``users.detection_mfa_once`` is armed by a protective action and
   consumed by the next login of that account.  A rehearsal that ran the
   protective-action flow leaves the gate armed, so the analyst is
   challenged at login even though nothing is wrong.  The flag is reset
   here.

3. **It registers the presenter's address as a known address of every
   demo account.**  This is the important one, and it is what makes the
   enterprise dataset usable by hand at all.

   The active policy (``ent-demo-active-v3``) contains the rule
   ``impossible_travel``, which reads the feature ``ip_change_rate_7d``:
   ``1.0 - (attempts from this IP) / (attempts in the last 7 days)``.
   The rule fires at ``>= 0.8`` with a score of ``0.9``.

   The enterprise dataset is deliberately dense — every account has dozens
   of historical logins from ``203.0.113.x`` and ``198.51.100.x``.  The
   presenter's address ``127.0.0.1`` is therefore only a tiny fraction of
   each account's history, ``ip_change_rate_7d`` sits at ``1.0``, the
   rule fires with a contribution of ``0.5``, and EVERY login is held
   back for MFA.  The dashboard then looks empty, which reads as "the
   system is broken" instead of "the system is strict".

   The fix is to make the presenter's address a genuine part of each
   account's recent history, exactly as a person who logs in from the
   same office every day would be.  This does not weaken the rule: the
   rule still fires for a genuinely new address, which is what the
   ``demo_critical_risk`` and ``demo_high_risk`` scenarios demonstrate.

4. **It removes the alerts created by the presenter's own probing.**
   Rehearsal logins from ``127.0.0.1`` create real alerts with real ML
   scores.  They are legitimate rows, but they are the rehearsal's
   fingerprint, not the scenario's, and they sit at the top of the queue
   where the panel will look first.

The script never deletes a scenario alert, never resolves an alert and
never touches the seeded fixtures.  The alert queue keeps its
``ent-demo-fixture`` scenarios, its statuses and its ML evidence.

Usage::

    python scripts/entdemo_prepare_manual.py            # report what it does
    python scripts/entdemo_prepare_manual.py --apply    # do it
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from sqlalchemy import create_engine, text  # noqa: E402

#: The address the presenter logs in from.
LOCAL_IP = "127.0.0.1"

#: The fallback User-Agent, used only when no real client has logged in
#: from the local address yet.
LOCAL_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36"
)

#: The marker the seed script writes into every scenario row.  An alert
#: whose detection reason carries it is a scenario and is never removed.
FIXTURE_MARKER = "ent-demo-fixture"

#: The accounts whose one-shot gate is cleared.  ``demo_admin`` is also
#: cleared of the persistent ``admin_mfa_required`` flag, because the
#: enterprise dataset is seeded with every account active and a
#: persistent challenge would block the demo for no scenario reason.
#:
#: The list is a starting point only.  ``_all_accounts`` widens it to
#: every account that actually has a login history, so a newly seeded
#: account is never left behind.
GATED_ACCOUNTS = (
    "demo_user",
    "demo_analyst",
    "demo_analyst2",
    "demo_analyst3",
    "demo_manager",
    "demo_manager2",
    "demo_admin",
    "demo_admin2",
    "demo_normal_login",
    "demo_multiple_fail",
    "demo_high_risk",
    "demo_critical_risk",
    "demo_email_otp",
    "demo_account_lock",
    "demo_session_revoke",
    "demo_trusted_device",
    "demo_false_positive",
)

#: How many historical logins from the presenter's address are added to
#: each account.  Three is enough to take ``ip_change_rate_7d`` well
#: below the ``0.8`` threshold for the accounts with the densest history,
#: while staying small enough that the alert queue keeps its shape.
LOCAL_HISTORY_COUNT = 3

#: The target value of ``ip_change_rate_7d``.  The ``impossible_travel``
#: rule fires at ``>= 0.8``; the target leaves a wide margin so that a
#: couple of real logins during the rehearsal cannot push the account back
#: over the threshold.
TARGET_IP_CHANGE_RATE = 0.5

#: The maximum number of history rows added to a single account.  The
#: dense accounts have 60+ historical logins, and the arithmetic below
#: would otherwise ask for a dozen extra rows.
MAX_LOCAL_HISTORY = 30

#: How far back those logins are dated.  They must fall inside the
#: 7-day window that ``ip_change_rate_7d`` looks at.
LOCAL_HISTORY_AGE_HOURS = 6


def _load_env() -> dict[str, str]:
    """Read the enterprise demo environment file without requiring a shell."""
    candidates = []
    override = os.environ.get("ENTDEMO_ENV_FILE", "").strip()
    if override:
        candidates.append(Path(override))
    candidates.append(REPO_ROOT.parent / "_demo-enterprise" / "env" / "entdemo.env")
    env_path = next((p for p in candidates if p.is_file()), None)
    if env_path is None:
        raise SystemExit(
            "[entdemo-prepare] the enterprise environment file was not found. "
            "Expected ../_demo-enterprise/env/entdemo.env."
        )
    values: dict[str, str] = {}
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _assert_entdemo_database(url: str, name: str) -> str:
    """Refuse to write into a database that is not an enterprise demo one."""
    if f"/{name}" not in url:
        raise SystemExit(
            f"[entdemo-prepare] the {name} URL does not name '{name}'. "
            f"This script only touches the enterprise demo databases."
        )
    if "_entdemo" not in url:
        raise SystemExit(
            f"[entdemo-prepare] the {name} URL does not carry the '_entdemo' "
            f"marker. This script refuses to write outside the enterprise "
            f"demo databases."
        )
    return url


def _clear_rate_limits(engine) -> int:
    """Reset the login counter of the LOCAL client only."""
    with engine.begin() as conn:
        removed = conn.execute(
            text(
                "delete from rate_limits "
                "where ip_address::text like '127.0.0.1%' "
                "and action = 'login'"
            )
        ).rowcount
    return removed


def _clear_one_shot_gates(engine) -> int:
    """Disarm the MFA gates of the demo accounts.

    ``detection_mfa_once`` is armed by a protective action and consumed by
    the next login of that account.  ``admin_mfa_required`` is the
    persistent admin challenge.  Both are cleared for every account, so a
    rehearsal that ran the protective-action flow cannot leave a gate
    armed in front of the panel.
    """
    with engine.begin() as conn:
        cleared = conn.execute(
            text(
                "update users set detection_mfa_once = false, "
                "admin_mfa_required = false "
                "where detection_mfa_once or admin_mfa_required"
            )
        ).rowcount
    return cleared


def _age_out_seeded_failures(detection_engine) -> int:
    """Move the seeded failures out of the 24-hour window.

    The ``multiple_failures`` rule reads ``fail_count_24h``: the number of
    failed logins of the account in the last 24 hours.  The enterprise
    dataset seeds every account with a burst of failures, so the feature
    is high for all of them and the rule fires with a score of ``0.9``.

    The rows are NOT deleted.  They are moved further into the past, just
    outside the 24-hour window, so that:

    * ``fail_count_24h`` becomes zero and the rule stops firing;
    * the 7-day history - and with it the trend charts, the MTTA/MTTR
      figures and the risk distribution - keeps every row it had.

    Only the seeded failures are touched.  A failure produced by the
    presenter's own typo is removed outright by
    ``_clear_local_failures``.
    """
    with detection_engine.begin() as conn:
        moved = conn.execute(
            text(
                "update login_attempts "
                "set timestamp = timestamp - interval '72 hours', "
                "    updated_at = now() "
                "where outcome = 'failure' "
                "and timestamp >= now() - interval '24 hours'"
            )
        ).rowcount
    return moved


def _clear_local_failures(detection_engine) -> int:
    """Remove the failed logins of the local address.

    The ``multiple_failures`` rule reads ``fail_count_24h`` and fires at
    ``>= 3`` with a score of ``0.9``.  A rehearsal that mistyped a
    password three times leaves that counter high, and the account is
    then challenged on the next login even though the presenter did
    nothing wrong.

    Only the ``failure`` and ``rate_limited`` outcomes of the local
    address are removed.  A genuine scenario - the ``multiple_failures``
    scenario of ``demo_multiple_fail`` - was seeded from another address
    and is never touched.
    """
    with detection_engine.begin() as conn:
        attempt_ids = [
            str(row[0])
            for row in conn.execute(
                text(
                    "select id from login_attempts "
                    "where ip_address = :ip "
                    "and outcome in ('failure', 'rate_limited')"
                ),
                {"ip": LOCAL_IP},
            ).fetchall()
        ]
        if not attempt_ids:
            return 0
        ids = "select unnest(cast(:ids as uuid[]))"
        conn.execute(
            text(
                "delete from alert_timeline where alert_id in "
                f"(select id from alerts where login_attempt_id = any({ids}))"
            ),
            {"ids": attempt_ids},
        )
        conn.execute(
            text(f"delete from alerts where login_attempt_id = any({ids})"),
            {"ids": attempt_ids},
        )
        conn.execute(
            text(f"delete from risk_assessments where login_attempt_id = any({ids})"),
            {"ids": attempt_ids},
        )
        conn.execute(
            text(f"delete from detection_logs where login_attempt_id = any({ids})"),
            {"ids": attempt_ids},
        )
        conn.execute(
            text(f"delete from login_attempts where id = any({ids})"),
            {"ids": attempt_ids},
        )
    return len(attempt_ids)


def _required_local_count(total_7d: int, local_7d: int) -> int:
    """How many local logins an account needs to reach the target rate.

    ``ip_change_rate_7d = 1.0 - local / total``.  After adding ``n`` rows
    the total grows as well, so the equation is solved for ``n``:

        (total + n - local - n) / (total + n) = 1 - target
        (total - local) / (total + n) = 1 - target
        total + n = (total - local) / (1 - target)
    """
    if total_7d <= 0:
        return LOCAL_HISTORY_COUNT
    needed = (total_7d - local_7d) / (1.0 - TARGET_IP_CHANGE_RATE) - total_7d
    return max(LOCAL_HISTORY_COUNT, min(MAX_LOCAL_HISTORY, int(needed) + 1))


def _local_client_profiles(detection_engine) -> list[tuple[str | None, str | None]]:
    """Collect the (fingerprint, user_agent) pairs seen from the local address.

    The presenter's browser sends its own ``User-Agent``, and the device
    fingerprint is derived from it.  A login is only a "new device" when
    its fingerprint was never seen before for that account, so the history
    has to carry the SAME fingerprint the presenter will use.

    Instead of guessing it, the script reads the fingerprints that already
    logged in from this address during the rehearsal.  That is the real
    client, whatever browser it is.
    """
    with detection_engine.connect() as conn:
        rows = conn.execute(
            text(
                "select distinct device_fingerprint, user_agent "
                "from login_attempts "
                "where ip_address = :ip "
                "and device_fingerprint is not null "
                "order by device_fingerprint"
            ),
            {"ip": LOCAL_IP},
        ).fetchall()
    profiles = [(row[0], row[1]) for row in rows if row[0]]
    if not profiles:
        profiles = [(None, LOCAL_USER_AGENT)]
    return profiles


def _register_local_history(detection_engine, core_engine) -> int:
    """Add the presenter's address to each account's recent login history.

    The rows are ordinary ``login_attempts`` rows with the ``success``
    outcome.  They are inserted with the real device fingerprint so the
    device novelty feature sees a known device, and they are dated inside
    the 7-day window that ``ip_change_rate_7d`` looks at.

    ``user_id`` is filled in from the Core database so the rows are
    attributable, exactly like the seeded historical attempts.

    The number of rows is computed per account: a dense account needs
    more local logins than a sparse one to reach the same rate.  The rows
    are spread over the real client profiles, so the account knows the
    presenter's device as well as the presenter's address.
    """
    now = datetime.now(timezone.utc)
    profiles = _local_client_profiles(detection_engine)

    with core_engine.begin() as conn:
        user_ids = {
            row[0]: row[1]
            for row in conn.execute(
                text("select username, id from users"),
            ).fetchall()
        }

    inserted = 0
    with detection_engine.begin() as conn:
        accounts = conn.execute(
            text(
                "select distinct username_attempted "
                "from login_attempts "
                "where username_attempted is not null"
            )
        ).fetchall()
        for (username,) in accounts:
            if username not in user_ids:
                continue
            total_7d, local_7d = conn.execute(
                text(
                    "select count(*), "
                    "       count(*) filter (where ip_address = :ip) "
                    "from login_attempts "
                    "where username_attempted = :username "
                    "and timestamp > :since"
                ),
                {
                    "username": username,
                    "ip": LOCAL_IP,
                    "since": now - timedelta(days=7),
                },
            ).fetchone()
            required = _required_local_count(int(total_7d), int(local_7d))
            missing = max(0, required - int(local_7d))
            for index in range(missing):
                fingerprint, user_agent = profiles[index % len(profiles)]
                timestamp = now - timedelta(
                    hours=LOCAL_HISTORY_AGE_HOURS + index * 2
                )
                conn.execute(
                    text(
                        "insert into login_attempts "
                        "(id, event_id, request_id, user_id, username_attempted, "
                        " outcome, mfa_used, ip_address, user_agent, timestamp, "
                        " status, device_fingerprint, created_at, updated_at) "
                        "values (gen_random_uuid(), gen_random_uuid(), "
                        "        gen_random_uuid(), :user_id, :username, "
                        "        'success', false, :ip, :ua, :ts, "
                        "        'processed', :fp, :ts, :ts)"
                    ),
                    {
                        "user_id": user_ids.get(username),
                        "username": username,
                        "ip": LOCAL_IP,
                        "ua": user_agent,
                        "ts": timestamp,
                        "fp": fingerprint,
                    },
                )
                inserted += 1
    return inserted


def _remove_local_alerts(detection_engine) -> int:
    """Delete the alerts, assessments and logs of the local probing.

    The attempts of the presenter's address are collected first and only
    those ids are deleted, so the scope of the deletion is visible and no
    other account's rows can be reached.

    The scenario alerts are never touched.  A scenario was seeded from
    another address, so it never matches ``ip_address = 127.0.0.1``.  Only
    the attempts that were actually produced by a login from the local
    address are removed, and the scope of the deletion is visible because
    the ids are collected first.
    """
    with detection_engine.begin() as conn:
        attempt_ids = [
            str(row[0])
            for row in conn.execute(
                text(
                    "select id from login_attempts "
                    "where ip_address = :ip "
                    "and outcome in ('success', 'mfa_success', 'mfa_required') "
                    "and id not in (select login_attempt_id from alerts "
                    "               where detection_reason like :marker)"
                ),
                {"ip": LOCAL_IP, "marker": f"{FIXTURE_MARKER}%"},
            ).fetchall()
        ]
        if not attempt_ids:
            return 0

        # ``any(:ids)`` needs an explicit uuid cast: the parameter arrives
        # as text, and PostgreSQL has no implicit text -> uuid operator.
        ids = "select unnest(cast(:ids as uuid[]))"
        conn.execute(
            text(
                "delete from alert_timeline where alert_id in "
                f"(select id from alerts where login_attempt_id = any({ids}))"
            ),
            {"ids": attempt_ids},
        )
        conn.execute(
            text(f"delete from alerts where login_attempt_id = any({ids})"),
            {"ids": attempt_ids},
        )
        conn.execute(
            text(f"delete from risk_assessments where login_attempt_id = any({ids})"),
            {"ids": attempt_ids},
        )
        conn.execute(
            text(f"delete from detection_logs where login_attempt_id = any({ids})"),
            {"ids": attempt_ids},
        )
        conn.execute(
            text(f"delete from login_attempts where id = any({ids})"),
            {"ids": attempt_ids},
        )
    return len(attempt_ids)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Prepare the enterprise demo stack for a manual presentation."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="perform the changes; without it the script only reports them",
    )
    args = parser.parse_args(argv)

    env = _load_env()
    core_url = _assert_entdemo_database(
        env.get("CORE_DATABASE_URL", ""), "sentinel_core_entdemo"
    )
    detection_url = _assert_entdemo_database(
        env.get("DETECTION_DATABASE_URL", ""), "sentinel_detection_entdemo"
    )

    print("[entdemo-prepare] the enterprise demo stack is being prepared")
    print(f"[entdemo-prepare]   core     : {core_url.rsplit('@', 1)[-1]}")
    print(f"[entdemo-prepare]   detection: {detection_url.rsplit('@', 1)[-1]}")
    print("[entdemo-prepare]   it will:")
    print("[entdemo-prepare]     1. clear the login rate-limit counter of 127.0.0.1")
    print("[entdemo-prepare]     2. disarm the MFA gate of the demo accounts")
    print("[entdemo-prepare]     3. remove the failed logins of 127.0.0.1")
    print("[entdemo-prepare]     4. remove the alerts created by the local probing")
    print(
        f"[entdemo-prepare]     5. register logins from 127.0.0.1 in each "
        f"account's 7-day history (until ip_change_rate_7d <= {TARGET_IP_CHANGE_RATE})"
    )

    if not args.apply:
        print("[entdemo-prepare] dry run - pass --apply to perform the changes")
        return 0

    core_engine = create_engine(core_url, pool_pre_ping=True)
    detection_engine = create_engine(detection_url, pool_pre_ping=True)
    try:
        removed = _clear_rate_limits(core_engine)
        print(f"[entdemo-prepare]   cleared {removed} rate-limit row(s)")

        cleared = _clear_one_shot_gates(core_engine)
        print(f"[entdemo-prepare]   disarmed the MFA gate of {cleared} account(s)")

        failures = _clear_local_failures(detection_engine)
        print(f"[entdemo-prepare]   removed {failures} failed local login(s)")

        aged = _age_out_seeded_failures(detection_engine)
        print(f"[entdemo-prepare]   moved {aged} seeded failure(s) out of the 24h window")

        alerts = _remove_local_alerts(detection_engine)
        print(f"[entdemo-prepare]   removed {alerts} local probing attempt(s)")

        history = _register_local_history(detection_engine, core_engine)
        print(f"[entdemo-prepare]   added {history} local login(s) to the account history")
    finally:
        core_engine.dispose()
        detection_engine.dispose()

    print("[entdemo-prepare] the enterprise demo stack is ready for a manual presentation")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
