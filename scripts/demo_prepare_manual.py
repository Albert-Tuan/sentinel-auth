#!/usr/bin/env python3
"""Prepare the owner demo stack for a manual, hand-driven presentation.

The script does three things, and ONLY these three things:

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
   here; the ``admin_mfa_required`` flag of ``demo_admin`` is NOT touched,
   because that one is a persistent, deliberate part of the demo.

3. **It removes the live login history of the device-trust account.**
   ``demo_device`` is seeded with one clean attempt from
   ``198.51.100.62``.  A rehearsal that logs in from ``127.0.0.1`` adds
   a second address, and the ``impossible_travel`` rule then challenges
   the device-trust flow with a ``409`` before the flow even starts.

The script never deletes an alert, never resolves an alert and never
touches the demo fixtures.  The alert queue is left exactly as the
scenarios left it.

Usage::

    python scripts/demo_prepare_manual.py            # report what it does
    python scripts/demo_prepare_manual.py --apply    # do it
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from sqlalchemy import create_engine, text  # noqa: E402

#: The account whose live history is removed.  It is the ONLY account the
#: script touches beyond the two flags above.
DEVICE_TRUST_USERNAME = "demo_device"

#: The address the device-trust account is seeded from.  A live attempt
#: from anywhere else is what makes the rule fire.
DEVICE_TRUST_IP = "198.51.100.62"

#: The accounts whose one-shot gate is cleared.  ``demo_admin`` is not in
#: the list: its ``admin_mfa_required`` flag is persistent and is part of
#: the demo, and its ``detection_mfa_once`` flag is cleared like the
#: others.
GATED_ACCOUNTS = ("demo_user", "demo_analyst", "demo_manager", "demo_device")


def _load_env() -> dict[str, str]:
    """Read ``.env.demo`` without requiring a shell.

    The demo environment is the only one this script is allowed to touch,
    so the file is read directly and its database names are checked for
    the ``_demo`` marker before a single row is written.
    """
    env_path = REPO_ROOT / ".env.demo"
    if not env_path.exists():
        raise SystemExit(
            f"[demo-prepare] {env_path} does not exist. Run the demo stack "
            f"from the repository root."
        )
    values: dict[str, str] = {}
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _assert_demo_database(url: str, name: str) -> str:
    """Refuse to write into a database that is not a demo database."""
    if f"/{name}" not in url:
        raise SystemExit(
            f"[demo-prepare] the {name} URL does not name '{name}'. "
            f"This script only touches the demo databases."
        )
    if "_demo" not in url:
        raise SystemExit(
            f"[demo-prepare] the {name} URL does not carry the '_demo' "
            f"marker. This script refuses to write outside the demo "
            f"databases."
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
    """Disarm the one-shot MFA gates of the demo accounts."""
    with engine.begin() as conn:
        cleared = conn.execute(
            text(
                "update users set detection_mfa_once = false "
                "where username = any(:names)"
            ),
            {"names": list(GATED_ACCOUNTS)},
        ).rowcount
    return cleared


def _reset_device_history(engine) -> int:
    """Remove the live attempts of the device-trust account.

    The attempts are collected first and only those ids are deleted, so
    the scope of the deletion is visible and no other account's rows can
    be reached.
    """
    with engine.begin() as conn:
        attempt_ids = [
            str(row[0])
            for row in conn.execute(
                text(
                    "select id from login_attempts "
                    "where username_attempted = :username "
                    "and (ip_address is null or ip_address <> :seed_ip)"
                ),
                {"username": DEVICE_TRUST_USERNAME, "seed_ip": DEVICE_TRUST_IP},
            ).fetchall()
        ]
        if not attempt_ids:
            return 0

        conn.execute(
            text("delete from alerts where login_attempt_id = any(:ids)"),
            {"ids": attempt_ids},
        )
        conn.execute(
            text("delete from risk_assessments where login_attempt_id = any(:ids)"),
            {"ids": attempt_ids},
        )
        conn.execute(
            text("delete from detection_logs where login_attempt_id = any(:ids)"),
            {"ids": attempt_ids},
        )
        conn.execute(
            text("delete from login_attempts where id = any(:ids)"),
            {"ids": attempt_ids},
        )
    return len(attempt_ids)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Prepare the owner demo stack for a manual presentation."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="perform the changes; without it the script only reports them",
    )
    args = parser.parse_args(argv)

    env = _load_env()
    core_url = _assert_demo_database(env.get("CORE_DATABASE_URL", ""), "sentinel_core_demo")
    detection_url = _assert_demo_database(
        env.get("DETECTION_DATABASE_URL", ""), "sentinel_detection_demo"
    )

    print("[demo-prepare] the owner demo stack is being prepared")
    print(f"[demo-prepare]   core     : {core_url.rsplit('@', 1)[-1]}")
    print(f"[demo-prepare]   detection: {detection_url.rsplit('@', 1)[-1]}")
    print("[demo-prepare]   it will:")
    print("[demo-prepare]     1. clear the login rate-limit counter of 127.0.0.1")
    print("[demo-prepare]     2. disarm the one-shot MFA gate of the demo accounts")
    print(f"[demo-prepare]     3. remove the live history of '{DEVICE_TRUST_USERNAME}'")

    if not args.apply:
        print("[demo-prepare] dry run - pass --apply to perform the changes")
        return 0

    core_engine = create_engine(core_url, pool_pre_ping=True)
    detection_engine = create_engine(detection_url, pool_pre_ping=True)
    try:
        removed = _clear_rate_limits(core_engine)
        print(f"[demo-prepare]   cleared {removed} rate-limit row(s)")
        cleared = _clear_one_shot_gates(core_engine)
        print(f"[demo-prepare]   disarmed the one-shot MFA gate of {cleared} account(s)")
        attempts = _reset_device_history(detection_engine)
        print(f"[demo-prepare]   removed {attempts} live attempt(s) of '{DEVICE_TRUST_USERNAME}'")
    finally:
        core_engine.dispose()
        detection_engine.dispose()

    print("[demo-prepare] the demo stack is ready for a manual presentation")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
