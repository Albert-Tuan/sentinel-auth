#!/usr/bin/env python
"""Probe the rehearsal stack's real behaviour before writing the rehearsal.

This is a throwaway exploration helper: it logs in as each demo account and
prints what actually happens, so the rehearsal script can be written against
OBSERVED behaviour instead of an assumption.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

BASE = "http://127.0.0.1:58000"
PASSWORD = "DemoPass!2026"


def probe(client: httpx.Client, username: str) -> None:
    r = client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": PASSWORD},
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Edge/120.0"},
    )
    print(f"--- {username}: HTTP {r.status_code} :: {r.text[:220]}")
    body = r.json() if r.status_code in (200, 202) else {}
    token = body.get("access_token")
    if not token:
        return
    h = {"Authorization": f"Bearer {token}"}
    me = client.get("/api/v1/auth/me", headers=h)
    print(f"    me: {me.status_code} {me.text[:160]}")
    for path in ("/api/v1/auth/sessions", "/api/v1/devices", "/api/v1/alerts",
                 "/api/v1/policies", "/api/v1/manager/dashboard",
                 "/api/v1/admin/users", "/api/v1/login-attempts"):
        rr = client.get(path, headers=h)
        print(f"    {path}: {rr.status_code} {rr.text[:120]}")


def main() -> int:
    with httpx.Client(base_url=BASE, timeout=30.0) as client:
        for username in (
            "demo_user",
            "demo_analyst",
            "demo_admin",
            "demo_manager",
            "demo_normal_login",
            "demo_session_revoke",
            "demo_high_risk",
            "demo_multiple_fail",
            "demo_trusted_device",
            "demo_false_positive",
            "demo_account_lock",
            "demo_email_otp",
        ):
            probe(client, username)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
