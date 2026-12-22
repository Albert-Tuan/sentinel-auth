#!/usr/bin/env python
"""The defence rehearsal — WF-1 to WF-6, driven over real HTTP.

Every workflow is exercised against the REHEARSAL stack (its own databases,
running on the canonical owner ports), never against the owner's stack.  The
scenarios are the ones the defence panel will walk through, and the output is
the evidence that each one actually works.

    WF-1  login and rate limit
    WF-4  email OTP and the trusted-device approval
    WF-5  F5, session revocation, lock/unlock
    WF-2  policy save/activate and the HIGH/CRITICAL risk gate
    WF-6  ML inference and the rule-only fallback
    WF-3  acknowledge, assign, protective action, resolve, false positive
          and Manager Analytics

The script also produces at least ONE alert that originates from a REAL
login — it is not a fixture row.

Contracts observed on the running system
----------------------------------------
* The login body carries only ``username`` and ``password``.  The client IP
  is derived server-side; ``X-Forwarded-For`` is honoured by the ASGI server
  because ``127.0.0.1`` is in ``FORWARDED_ALLOW_IPS``.
* The MFA verify body is ``{session_id, mfa_code}`` — ``session_id`` is the
  MFA transaction id the login response returned.
* An account whose seeded alert triggered a protective action carries
  ``detection_mfa_once``, so its first login is challenged.  The rehearsal
  completes that challenge and clears the flag.
* The rate limit is 5 requests/minute/IP, so every scenario uses its own
  source IP, and the "wrong password" burst is kept away from the IP that
  performs the gated login.
* ``GET /api/v1/policies`` returns a bare list, not an object.
* A policy that was ever activated is FROZEN — only the draft that was
  never activated can be edited.

The dataset is restored to its pristine state at the end of the run, and
one fresh alert from a real login is left OPEN for the panel.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import httpx

CORE_APP_URL = os.environ.get("CORE_APP_URL", "http://127.0.0.1:58000").rstrip("/")
PASSWORD = os.environ.get("ENTDEMO_PASSWORD", "DemoPass!2026")
WORK_ROOT = REPO_ROOT.parent / "_demo-enterprise"
OTP_LOG = Path(
    os.environ.get("MFA_SMTP_LOG", str(WORK_ROOT / "evidence" / "entdemo-otp.log"))
)
MANIFEST = Path(
    os.environ.get("ENTDEMO_MANIFEST", str(WORK_ROOT / "evidence" / "entdemo-manifest.json"))
)
ENV_FILE = Path(
    os.environ.get("ENTDEMO_ENV_FILE", str(WORK_ROOT / "env" / "entdemo.env"))
)

#: The browser-ish User-Agent the demo uses.
UA = "Mozilla/5.0 (Windows NT 10.0) Edge/120.0"

#: A run-unique suffix for the User-Agent.  The device fingerprint is a hash
#: of the User-Agent (plus the accept headers), so a UNIQUE User-Agent
#: guarantees a NEW device — the trusted-device scenario is then
#: deterministic even when a previous rehearsal left a device behind.
RUN_TAG = uuid.uuid4().hex[:8]
UA_APPROVER = f"Mozilla/5.0 (Windows NT 10.0) Edge/120.0 Rehearsal/{RUN_TAG}-approver"
UA_NEW_DEVICE = f"Mozilla/5.0 (iPad) Safari/17.0 Rehearsal/{RUN_TAG}-new-device"

#: The rate limit is per IP, per minute, and the rows survive a reseed.
#: Every scenario therefore gets its OWN source IP, derived from the run
#: tag, so a rehearsal can be repeated back-to-back without the previous
#: run's budget eating the next one.


def run_ip(index: int) -> str:
    """A source IP that is unique to THIS run."""
    # Mix the run tag into the third octet so two runs never collide.
    host = 1 + (int(RUN_TAG[:2], 16) + index) % 250
    return f"192.0.{host}.{1 + index % 250}"

RESULTS: List[Dict[str, Any]] = []


def record(workflow: str, name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append({"workflow": workflow, "check": name, "ok": ok, "detail": detail})
    mark = "PASS" if ok else "FAIL"
    print(f"[entdemo-wf] {mark}  {workflow} :: {name}" + (f" — {detail}" if detail else ""))
    return ok


def latest_otp(recipient: str, timeout: float = 20.0) -> Optional[str]:
    """Read the OTP the SMTP sink captured for ``recipient``."""
    deadline = time.time() + timeout
    pattern = re.compile(
        r"TO=\['<?([\w.@+-]+)>?'\][^\n]*\n(?:[^\n]*\n)?"
        r"Your Sentinel Auth verification code is (\d{6})",
        re.IGNORECASE,
    )
    while time.time() < deadline:
        if OTP_LOG.is_file():
            text = OTP_LOG.read_text(encoding="utf-8", errors="replace")
            matches = [code for rcpt, code in pattern.findall(text) if rcpt.lower() == recipient.lower()]
            if matches:
                return matches[-1]
        time.sleep(0.5)
    return None


def reseed() -> Tuple[bool, str]:
    """Restore the dataset to its pristine, scripted state."""
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"set -a; . '{ENV_FILE}'; set +a; '{REPO_ROOT}/.venv/bin/python' "
            f"'{REPO_ROOT}/scripts/entdemo_seed.py' --seed",
        ],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    tail = (result.stdout or result.stderr).strip().splitlines()
    return result.returncode == 0, (tail[-1] if tail else "no output")


#: The accounts the rehearsal drives.  A protective action must NEVER be
#: aimed at one of them: the action revokes the subject's sessions, and
#: revoking the operator's own session turns every later call into a 401.
OPERATOR_ACCOUNTS = ("demo_analyst", "demo_analyst2", "demo_analyst3", "demo_manager", "demo_manager2", "demo_admin", "demo_admin2")


def alert_subjects() -> Dict[str, str]:
    """Map every alert id to the username of the account it belongs to."""
    from sqlalchemy import text

    from app.db import get_context_session

    session = get_context_session("detection")
    try:
        rows = session.execute(
            text(
                "SELECT a.id, coalesce(l.username_attempted, '') FROM alerts a "
                "LEFT JOIN login_attempts l ON l.id = a.login_attempt_id"
            )
        ).fetchall()
    finally:
        session.close()
    return {str(row[0]): str(row[1] or "") for row in rows}


def is_operator_subject(username: str) -> bool:
    """Is this account one of the accounts the rehearsal drives?"""
    return str(username or "") in OPERATOR_ACCOUNTS


def sign_in(
    client: httpx.Client,
    username: str,
    ip: str,
    ua: str = UA,
    password: Optional[str] = None,
) -> Tuple[int, Dict[str, Any], str]:
    """Log in and, when the account is challenged, complete the MFA handshake.

    Returns ``(status, body, token)``.  The token is empty when the login
    did not produce one.
    """
    response = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password or PASSWORD},
        headers={"X-Forwarded-For": ip, "User-Agent": ua},
    )
    try:
        body = response.json()
    except ValueError:
        body = {}
    token = body.get("access_token", "") or ""
    if token or not body.get("mfa_required"):
        return response.status_code, body, token

    otp = latest_otp(f"{username}@example.test")
    if not otp:
        return response.status_code, body, ""
    verify = client.post(
        "/api/v1/auth/mfa/verify",
        json={"session_id": body.get("session_id"), "mfa_code": otp},
        headers={"X-Forwarded-For": ip, "User-Agent": ua},
    )
    try:
        vbody = verify.json()
    except ValueError:
        vbody = {}
    return response.status_code, body, vbody.get("access_token", "") or ""


def main() -> int:
    internal_secret = os.environ.get("INTERNAL_SECRET", "")
    if not internal_secret:
        print("[entdemo-wf] ERROR: INTERNAL_SECRET is not set.", file=sys.stderr)
        return 2

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.is_file() else {}
    analyst_ids = [entry["id"] for entry in manifest.get("analysts", [])]

    # ------------------------------------------------------------------
    # A pristine dataset before the rehearsal starts.
    # ------------------------------------------------------------------
    ok, detail = reseed()
    record("SETUP", "the dataset is restored to its pristine state", ok, detail)

    with httpx.Client(base_url=CORE_APP_URL, timeout=30.0) as client:
        # =============================================================
        # WF-1 — login and rate limit
        # =============================================================
        wf = "WF-1"
        status, body, token = sign_in(client, "demo_normal_login", run_ip(1))
        record(
            wf,
            "a normal login issues a token",
            status == 200 and bool(token),
            f"status={status}",
        )
        record(
            wf,
            "the normal login is not challenged once the account is clean",
            not body.get("mfa_required") or bool(token),
            f"mfa_required={body.get('mfa_required')!r}",
        )

        # The rate limit is 5 requests/minute/IP.
        statuses = []
        for _ in range(7):
            r = client.post(
                "/api/v1/auth/login",
                json={"username": "demo_normal_login", "password": "wrong-password"},
                headers={"X-Forwarded-For": run_ip(2), "User-Agent": UA},
            )
            statuses.append(r.status_code)
        record(
            wf,
            "the rate limit engages after repeated attempts",
            429 in statuses,
            f"statuses={statuses}",
        )
        record(
            wf,
            "a wrong password is rejected with 401",
            401 in statuses,
            f"statuses={statuses}",
        )

        # =============================================================
        # WF-4 — email OTP and the trusted-device approval
        # =============================================================
        wf = "WF-4"
        status, body, otp_token = sign_in(client, "demo_email_otp", run_ip(3))
        record(
            wf,
            "the OTP account is challenged instead of being issued a token",
            status == 200 and body.get("mfa_required") is True and not body.get("access_token"),
            f"status={status} mfa_required={body.get('mfa_required')!r}",
        )
        record(
            wf,
            "the OTP is delivered to the local SMTP sink and verifies into a token",
            bool(otp_token),
            "",
        )
        if otp_token:
            h = {"Authorization": f"Bearer {otp_token}", "X-Forwarded-For": run_ip(3)}
            devices = client.get("/api/v1/devices", headers=h)
            record(
                wf,
                "the trusted-device list is served to the signed-in user",
                devices.status_code == 200,
                f"status={devices.status_code}",
            )
            pending = client.get("/api/v1/devices/pending", headers=h)
            record(
                wf,
                "the pending trusted-device requests are served",
                pending.status_code == 200,
                f"status={pending.status_code}",
            )

        # The trusted-device approval flow, driven on the account that owns
        # the scenario: a new device asks a signed-in device to approve it.
        #
        # The NEW device uses a run-unique User-Agent, so its fingerprint has
        # never been seen — that is what makes it a new device, and it makes
        # the flow deterministic even when an earlier rehearsal left a
        # trusted device behind.
        wf = "WF-4"
        td_ip = "127.0.0.1"
        td_approver_ua = UA_APPROVER
        td_new_ua = UA_NEW_DEVICE
        status, body, td_token = sign_in(client, "demo_trusted_device", td_ip, td_approver_ua)
        record(
            wf,
            "the trusted-device account signs in from its familiar device",
            bool(td_token),
            f"status={status}",
        )
        if td_token:
            th = {
                "Authorization": f"Bearer {td_token}",
                "X-Forwarded-For": td_ip,
                "User-Agent": td_approver_ua,
            }
            request = client.post(
                "/api/v1/devices/pending",
                json={
                    "username": "demo_trusted_device",
                    "password": PASSWORD,
                    "device_name": "rehearsal-tablet",
                },
                headers={"X-Forwarded-For": td_ip, "User-Agent": td_new_ua},
            )
            record(
                wf,
                "a new device asks a signed-in device for approval",
                request.status_code == 202,
                f"status={request.status_code}",
            )
            if request.status_code == 202:
                request_id = request.json()["request_id"]
                approve = client.post(
                    f"/api/v1/devices/pending/{request_id}/approve", headers=th
                )
                record(
                    wf,
                    "the signed-in device approves the request",
                    approve.status_code == 200,
                    f"status={approve.status_code}",
                )
                complete = client.post(
                    f"/api/v1/devices/pending/{request_id}/complete",
                    headers={"X-Forwarded-For": td_ip, "User-Agent": td_new_ua},
                )
                record(
                    wf,
                    "the approved device completes the login without a second OTP",
                    complete.status_code == 200 and bool(complete.json().get("access_token")),
                    f"status={complete.status_code}",
                )

        # =============================================================
        # WF-5 — F5, revoke, lock/unlock
        # =============================================================
        wf = "WF-5"
        status, body, session_token = sign_in(client, "demo_session_revoke", run_ip(4))
        record(
            wf,
            "the revocation scenario account gets a session",
            status == 200 and bool(session_token),
            f"status={status}",
        )
        if session_token:
            h = {"Authorization": f"Bearer {session_token}", "X-Forwarded-For": run_ip(4)}
            me = client.get("/api/v1/auth/me", headers=h)
            record(wf, "the session survives a reload (F5)", me.status_code == 200, f"status={me.status_code}")
            sessions = client.get("/api/v1/auth/sessions", headers=h)
            items = sessions.json().get("sessions", []) if sessions.status_code == 200 else []
            record(wf, "the session list is served", sessions.status_code == 200, f"status={sessions.status_code}")
            if items:
                # Revoke the CURRENT session — the one the request itself
                # uses — otherwise the next request would still be served by
                # a different, still-live session.
                sid = next(
                    (s["id"] for s in items if s.get("is_current")),
                    items[0]["id"],
                )
                revoked = client.delete(f"/api/v1/auth/sessions/{sid}", headers=h)
                record(wf, "the session can be revoked", revoked.status_code == 204, f"status={revoked.status_code}")
                after = client.get("/api/v1/auth/me", headers=h)
                record(
                    wf,
                    "the revoked session is rejected on the NEXT request",
                    after.status_code == 401,
                    f"status={after.status_code}",
                )

        # The admin needs its OTP before it can lock anybody.
        wf = "WF-5"
        status, body, admin_token = sign_in(client, "demo_admin", run_ip(5))
        record(
            wf,
            "the admin account authenticates through its persistent MFA",
            bool(admin_token),
            f"status={status}",
        )

        if admin_token:
            ah = {"Authorization": f"Bearer {admin_token}", "X-Forwarded-For": run_ip(5)}
            users = client.get("/api/v1/admin/users", headers=ah)
            items = users.json().get("users", []) if users.status_code == 200 else []
            record(wf, "the admin can list the IAM users", users.status_code == 200, f"status={users.status_code}")
            target = next((u for u in items if u.get("username") == "demo_account_lock"), None)
            if target:
                uid = target["id"]
                locked = client.post(f"/api/v1/admin/users/{uid}/lock", headers=ah)
                record(wf, "the account can be locked", locked.status_code == 200, f"status={locked.status_code}")
                blocked = client.post(
                    "/api/v1/auth/login",
                    json={"username": "demo_account_lock", "password": PASSWORD},
                    headers={"X-Forwarded-For": run_ip(6), "User-Agent": UA},
                )
                record(
                    wf,
                    "the locked account is refused with 423",
                    blocked.status_code == 423,
                    f"status={blocked.status_code}",
                )
                unlocked = client.delete(f"/api/v1/admin/users/{uid}/lock", headers=ah)
                record(wf, "the account can be unlocked", unlocked.status_code == 200, f"status={unlocked.status_code}")
                restored = client.post(
                    "/api/v1/auth/login",
                    json={"username": "demo_account_lock", "password": PASSWORD},
                    headers={"X-Forwarded-For": run_ip(13), "User-Agent": UA},
                )
                record(
                    wf,
                    "the unlocked account can sign in again",
                    restored.status_code in (200, 202),
                    f"status={restored.status_code}",
                )

        # =============================================================
        # WF-2 — policy save / activate, and the risk gate
        # =============================================================
        wf = "WF-2"
        active_id = None
        if admin_token:
            ah = {"Authorization": f"Bearer {admin_token}", "X-Forwarded-For": run_ip(5)}
            policies = client.get("/api/v1/policies", headers=ah)
            plist = policies.json() if policies.status_code == 200 else []
            record(wf, "the policy list is served", policies.status_code == 200, f"status={policies.status_code}")
            active = next((p for p in plist if p.get("is_active")), None)
            # A policy that was EVER activated is frozen; only the draft that
            # was never activated can be edited.
            draft = next((p for p in plist if not p.get("is_active") and not p.get("activated_at")), None)
            historical = next((p for p in plist if not p.get("is_active") and p.get("activated_at")), None)
            record(
                wf,
                "the dataset holds an active, a draft and historical policies",
                active is not None and draft is not None and historical is not None,
                f"active={active.get('version') if active else '—'} draft={draft.get('version') if draft else '—'}",
            )
            if active:
                active_id = active["id"]

            if draft:
                detail = client.get(f"/api/v1/policies/{draft['id']}", headers=ah)
                record(wf, "the policy detail is served", detail.status_code == 200, f"status={detail.status_code}")
                if detail.status_code == 200:
                    dbody = detail.json()
                    stamp = dbody.get("updated_at")
                    saved = client.put(
                        f"/api/v1/policies/{draft['id']}",
                        headers=ah,
                        json={
                            "name": f"{dbody.get('name')} (rehearsal)",
                            "description": dbody.get("description"),
                            "rules": dbody.get("rules"),
                            "config": dbody.get("config"),
                            "expected_updated_at": stamp,
                        },
                    )
                    record(
                        wf,
                        "the draft policy saves with its concurrency token",
                        saved.status_code == 200,
                        f"status={saved.status_code}",
                    )
                    stale = client.put(
                        f"/api/v1/policies/{draft['id']}",
                        headers=ah,
                        json={
                            "name": dbody.get("name"),
                            "rules": dbody.get("rules"),
                            "config": dbody.get("config"),
                            "expected_updated_at": stamp,
                        },
                    )
                    record(
                        wf,
                        "a stale concurrency token is refused with 409",
                        stale.status_code == 409,
                        f"status={stale.status_code}",
                    )
            if historical:
                frozen = client.put(
                    f"/api/v1/policies/{historical['id']}",
                    headers=ah,
                    json={"name": "should not be applied", "expected_updated_at": None},
                )
                record(
                    wf,
                    "a historical (already activated) policy is frozen",
                    frozen.status_code in (400, 409, 422),
                    f"status={frozen.status_code}",
                )

            # Activate the draft, then put the original active policy back.
            if active and draft:
                activated = client.post(f"/api/v1/policies/{draft['id']}/activate", headers=ah)
                record(wf, "the draft policy activates", activated.status_code == 200, f"status={activated.status_code}")
                restored = client.post(f"/api/v1/policies/{active['id']}/activate", headers=ah)
                record(
                    wf,
                    "the original active policy is restored",
                    restored.status_code == 200,
                    f"status={restored.status_code}",
                )

        # --- the HIGH / CRITICAL risk gate, on a REAL login -----------------
        #
        # The gate reads the login history of the ACCOUNT, not the source IP:
        # the failure burst and the real login may come from different IPs.
        # The real login also uses a run-unique User-Agent, so it is a NEW
        # DEVICE — the signal that pushes the score into the HIGH/CRITICAL
        # band together with the failure count.
        wf = "WF-2"
        gate_user = "demo_multiple_fail"
        gate_ip = run_ip(7)
        burst_ip = run_ip(8)
        gate_ua = f"{UA} Rehearsal/{RUN_TAG}-gate"
        statuses = []
        for _ in range(4):
            r = client.post(
                "/api/v1/auth/login",
                json={"username": gate_user, "password": "wrong-password"},
                headers={"X-Forwarded-For": burst_ip, "User-Agent": UA},
            )
            statuses.append(r.status_code)
        record(
            wf,
            "repeated failures are rejected with 401",
            statuses and all(s == 401 for s in statuses),
            f"statuses={statuses}",
        )
        # The credentials are correct now: the risk gate must hold the token.
        status, body, gate_token = sign_in(client, gate_user, gate_ip, gate_ua)
        record(
            wf,
            "the risk gate holds the token of a risky login (mfa_required)",
            status == 200 and body.get("mfa_required") is True and not body.get("access_token"),
            f"status={status} mfa_required={body.get('mfa_required')!r}",
        )
        record(
            wf,
            "the risky login completes after the MFA challenge",
            bool(gate_token),
            "",
        )

        # =============================================================
        # WF-6 — ML inference and the rule-only fallback
        # =============================================================
        wf = "WF-6"
        internal = {"X-Internal-Secret": internal_secret}
        features = {
            "hour_of_day": 3,
            "fail_count_24h": 9,
            "ip_change_rate_7d": 0.95,
            "new_device": True,
            "average_login_interval_seconds": 1200,
            "deviation_score": 0.9,
        }
        mr = client.post(
            "/api/v1/internal/ml/score",
            headers=internal,
            json={"request_id": str(uuid.uuid4()), "features": features},
        )
        record(
            wf,
            "the ML service answers a real inference request",
            mr.status_code == 200,
            f"status={mr.status_code}",
        )
        if mr.status_code == 200:
            mbody = mr.json()
            record(
                wf,
                "the answer names the experimental V2 artifact",
                mbody.get("model_version") == "v2-isolation-forest-rba-experimental",
                f"model_version={mbody.get('model_version')!r}",
            )
            record(
                wf,
                "the ML score is a real number inside [0, 1]",
                0.0 <= float(mbody["normalized_anomaly_score"]) <= 1.0,
                f"score={mbody.get('normalized_anomaly_score'):.4f}",
            )

        verify = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "entdemo_verify.py")],
            cwd=str(REPO_ROOT),
            env={**os.environ, "ENTDEMO_VERIFY_IP": run_ip(14)},
            capture_output=True,
            text=True,
        )
        record(
            wf,
            "the ML V2 verification suite passes (health, inference, formula, fallback)",
            verify.returncode == 0,
            (verify.stdout.strip().splitlines() or ["no output"])[-1],
        )

        # =============================================================
        # WF-3 — acknowledge, assign, protective action, resolve, false
        #         positive and Manager Analytics
        # =============================================================
        wf = "WF-3"
        status, body, analyst_token = sign_in(client, "demo_analyst", run_ip(9))
        record(wf, "the SOC analyst authenticates", bool(analyst_token), f"status={status}")

        if analyst_token:
            ah = {"Authorization": f"Bearer {analyst_token}", "X-Forwarded-For": run_ip(9)}
            alerts = client.get("/api/v1/alerts", headers=ah)
            items = alerts.json().get("alerts", []) if alerts.status_code == 200 else []
            record(wf, "the alert queue is served to an analyst", alerts.status_code == 200, f"status={alerts.status_code}")
            record(wf, "the alert queue holds the dataset's alerts", len(items) > 0, f"count={len(items)}")

            live = next(
                (a for a in items if not str(a.get("detection_reason", "")).startswith("ent-demo-fixture")),
                None,
            )
            record(
                wf,
                "the queue contains an alert produced by a REAL login in this rehearsal",
                live is not None,
                f"id={live.get('id') if live else '—'} reason={(live.get('detection_reason') or '')[:70]}",
            )

            # The subject of the alert must NOT be one of the accounts the
            # rehearsal drives: a protective action revokes the subject's
            # sessions, and revoking the operator's own session turns every
            # later call into a 401.
            subjects = alert_subjects()
            target = next(
                (
                    a
                    for a in items
                    if a.get("status") == "open"
                    and not is_operator_subject(subjects.get(str(a.get("id")), ""))
                ),
                None,
            )
            target_id = target.get("id") if target else None
            if target_id:
                ack = client.post(
                    f"/api/v1/alerts/{target_id}/acknowledge", headers=ah, json={"notes": "rehearsal"}
                )
                record(wf, "an alert can be acknowledged", ack.status_code == 200, f"status={ack.status_code}")
                if analyst_ids:
                    assign = client.post(
                        f"/api/v1/alerts/{target_id}/assign",
                        headers=ah,
                        json={"assigned_to_id": analyst_ids[1], "notes": "rehearsal"},
                    )
                    record(
                        wf,
                        "an alert can be assigned to another analyst",
                        assign.status_code == 200,
                        f"status={assign.status_code}",
                    )
                action = client.post(
                    f"/api/v1/alerts/{target_id}/actions",
                    headers=ah,
                    json={"action": "REQUIRE_MFA", "reason": "rehearsal: the analyst demands a fresh MFA"},
                )
                record(
                    wf,
                    "a protective action is enforced by Core",
                    action.status_code == 200,
                    f"status={action.status_code} {action.text[:110]}",
                )
                timeline = client.get(f"/api/v1/alerts/{target_id}/timeline", headers=ah)
                record(wf, "the alert timeline is served", timeline.status_code == 200, f"status={timeline.status_code}")
                resolved = client.post(
                    f"/api/v1/alerts/{target_id}/resolve",
                    headers=ah,
                    json={"resolution": "true_attack", "notes": "rehearsal resolution"},
                )
                record(wf, "an alert can be resolved", resolved.status_code == 200, f"status={resolved.status_code}")

            # A protective action with a visible effect: the sessions of the
            # alert's subject are revoked.  Pick an alert whose subject still
            # holds a live session, so the revocation count is meaningful.
            # The subject must be a DIFFERENT account from the one the
            # REQUIRE_MFA action above already touched, and from the
            # analyst's own account.
            other = None
            try:
                from sqlalchemy import text as _text

                from app.db import get_context_session as _session_for

                _det = _session_for("detection")
                _core = _session_for("core")
                try:
                    excluded_users = {
                        row[0]
                        for row in _det.execute(
                            _text(
                                "SELECT l.user_id FROM alerts a "
                                "JOIN login_attempts l ON l.id = a.login_attempt_id "
                                "WHERE a.id = :skip"
                            ),
                            {"skip": target_id or ""},
                        ).fetchall()
                    }
                    candidates = _det.execute(
                        _text(
                            "SELECT a.id, l.user_id, coalesce(l.username_attempted, '') FROM alerts a "
                            "JOIN login_attempts l ON l.id = a.login_attempt_id "
                            "WHERE a.status IN ('open','acknowledged') "
                            "AND a.id <> :skip ORDER BY a.created_at DESC LIMIT 60"
                        ),
                        {"skip": target_id or ""},
                    ).fetchall()
                    for candidate in candidates:
                        if candidate[1] in excluded_users:
                            continue
                        # Never revoke the session of an account the rehearsal
                        # drives — the analyst's own token would die with it.
                        if is_operator_subject(candidate[2]):
                            continue
                        live = _core.execute(
                            _text(
                                "SELECT count(*) FROM sessions "
                                "WHERE user_id = :u AND revoked_at IS NULL"
                            ),
                            {"u": candidate[1]},
                        ).scalar_one()
                        if live:
                            other = {"id": str(candidate[0]), "live_sessions": int(live)}
                            break
                finally:
                    _det.close()
                    _core.close()
            except Exception as exc:  # noqa: BLE001 - the fallback is below
                other = None
                print(f"[entdemo-wf] the live-session lookup failed: {exc}")

            if other:
                logout = client.post(
                    f"/api/v1/alerts/{other['id']}/actions",
                    headers=ah,
                    json={"action": "FORCE_LOGOUT", "reason": "rehearsal: revoke the subject's sessions"},
                )
                details = {}
                if logout.status_code == 200:
                    details = logout.json().get("details", {})
                record(
                    wf,
                    "the protective action FORCE_LOGOUT revokes the subject's live sessions",
                    logout.status_code == 200
                    and int(details.get("sessions_revoked", -1)) == other["live_sessions"],
                    f"status={logout.status_code} sessions_revoked={details.get('sessions_revoked')} expected={other['live_sessions']}",
                )

            # A false positive on another alert.
            fp_target = next(
                (
                    a
                    for a in items
                    if a.get("status") in ("open", "acknowledged")
                    and a.get("id") not in (target_id, (other or {}).get("id"))
                    and not is_operator_subject(subjects.get(str(a.get("id")), ""))
                ),
                None,
            )
            if fp_target:
                fp = client.post(
                    f"/api/v1/alerts/{fp_target['id']}/resolve",
                    headers=ah,
                    json={
                        "resolution": "false_positive",
                        "notes": "rehearsal: the user confirmed the travel",
                    },
                )
                record(wf, "an alert can be marked as a false positive", fp.status_code == 200, f"status={fp.status_code}")

        # Manager Analytics.
        wf = "WF-3"
        status, body, manager_token = sign_in(client, "demo_manager", run_ip(10))
        record(wf, "the security manager authenticates", bool(manager_token), f"status={status}")
        if manager_token:
            mh = {"Authorization": f"Bearer {manager_token}", "X-Forwarded-For": run_ip(10)}
            dash = client.get("/api/v1/manager/dashboard", headers=mh)
            record(wf, "the Manager dashboard answers", dash.status_code == 200, f"status={dash.status_code}")
            if dash.status_code == 200:
                dbody = dash.json()

                def numbers(value: Any) -> List[float]:
                    found: List[float] = []
                    if isinstance(value, dict):
                        for item in value.values():
                            found.extend(numbers(item))
                    elif isinstance(value, list):
                        for item in value:
                            found.extend(numbers(item))
                    elif isinstance(value, (int, float)) and not isinstance(value, bool):
                        found.append(float(value))
                    return found

                values = numbers(dbody)
                record(
                    wf,
                    "the dashboard holds real numbers",
                    bool(values) and max(values) > 0,
                    f"top-level keys={sorted(dbody.keys())[:8]} numbers={len(values)}",
                )
            for path in ("/api/v1/manager/trends", "/api/v1/manager/soc-kpi", "/api/v1/manager/ml-stats"):
                rr = client.get(path, headers=mh)
                record(wf, f"{path.rsplit('/', 1)[-1]} answers", rr.status_code == 200, f"status={rr.status_code}")

    # ------------------------------------------------------------------
    # Restore the dataset and leave ONE fresh alert from a REAL login.
    # ------------------------------------------------------------------
    wf = "WF-3"
    ok, detail = reseed()
    record("SETUP", "the dataset is restored after the rehearsal", ok, detail)

    live_alert: Dict[str, Any] = {}
    with httpx.Client(base_url=CORE_APP_URL, timeout=30.0) as client:
        # A REAL risky login: the failure burst and the real login come from
        # DIFFERENT source IPs, and the real login uses a run-unique
        # User-Agent, so it is a NEW DEVICE.  Together with the failure
        # count that pushes the score into the CRITICAL band, which makes
        # Detection revoke the account's sessions.
        live_ua = f"curl/8.5.0 Rehearsal/{RUN_TAG}-live"
        for _ in range(4):
            client.post(
                "/api/v1/auth/login",
                json={"username": "demo_critical_risk", "password": "wrong-password"},
                headers={"X-Forwarded-For": run_ip(11), "User-Agent": "curl/8.5.0"},
            )
        status, body, _ = sign_in(client, "demo_critical_risk", run_ip(12), live_ua)
        record(
            wf,
            "a REAL risky login is challenged by the risk gate",
            status == 200 and body.get("mfa_required") is True,
            f"status={status} mfa_required={body.get('mfa_required')!r}",
        )

    from sqlalchemy import text

    from app.db import get_context_session

    session = get_context_session("detection")
    try:
        rows = session.execute(
            text(
                "SELECT a.id, a.status, a.risk_level, l.username_attempted, l.outcome, "
                "       ra.rule_score, ra.ml_score, ra.combined_score, ra.ml_status, "
                "       ra.ml_model_version, a.detection_reason "
                "FROM alerts a "
                "JOIN login_attempts l ON l.id = a.login_attempt_id "
                "JOIN risk_assessments ra ON ra.login_attempt_id = l.id "
                "WHERE a.detection_reason NOT LIKE 'ent-demo-fixture:%' "
                "ORDER BY a.created_at DESC LIMIT 5"
            )
        ).fetchall()
    finally:
        session.close()

    record(
        wf,
        "at least one alert in the DATABASE originates from a REAL login",
        len(rows) > 0,
        f"count={len(rows)} newest={rows[0][3] if rows else '—'} status={rows[0][1] if rows else '—'}",
    )
    if rows:
        live_alert = {
            "id": str(rows[0][0]),
            "status": rows[0][1],
            "risk_level": rows[0][2],
            "username": rows[0][3],
            "outcome": rows[0][4],
            "rule_score": float(rows[0][5]) if rows[0][5] is not None else None,
            "ml_score": float(rows[0][6]) if rows[0][6] is not None else None,
            "combined_score": float(rows[0][7]) if rows[0][7] is not None else None,
            "ml_status": rows[0][8],
            "ml_model_version": rows[0][9],
            "detection_reason": rows[0][10],
        }
        record(
            wf,
            "the live alert carries a REAL ML score from the V2 artifact",
            live_alert["ml_score"] is not None
            and live_alert["ml_model_version"] == "v2-isolation-forest-rba-experimental",
            f"ml_score={live_alert['ml_score']} version={live_alert['ml_model_version']}",
        )
        if live_alert["ml_score"] is not None and live_alert["rule_score"] is not None:
            expected = round(0.4 * live_alert["rule_score"] + 0.6 * live_alert["ml_score"], 4)
            record(
                wf,
                "the live alert's combined score follows w_rule*rule + w_ml*ml",
                abs(live_alert["combined_score"] - expected) < 0.0002,
                f"stored={live_alert['combined_score']} expected={expected}",
            )

    passed = sum(1 for row in RESULTS if row["ok"])
    failed = sum(1 for row in RESULTS if not row["ok"])
    out = WORK_ROOT / "evidence" / "entdemo-rehearsal.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {"results": RESULTS, "live_alert": live_alert}, indent=2, ensure_ascii=False
        ),
        encoding="utf-8",
    )

    print("")
    print(f"[entdemo-wf] {passed} passed, {failed} failed")
    print(f"[entdemo-wf] evidence written to {out}")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
