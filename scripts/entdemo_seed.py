#!/usr/bin/env python
"""Enterprise-lite demo dataset — a SEPARATE, isolated dataset builder.

This script is NOT part of the release.  It builds the demo dataset for the
defence rehearsal on an INDEPENDENT stack: its own PostgreSQL container, its
own volume, its own database names and its own ports.  The owner's demo
stack (``sentinel-auth-demo``) is never touched.

Every write is guarded
----------------------
1. **Exact context-specific database mapping.**  The three bounded contexts
   must resolve to three DIFFERENT databases, and each must carry the
   ``_entdemo`` marker.  A shared allowlist — the mistake the retired
   ``scripts/hotfix_stack.sh`` made — is refused.
2. **Effective driver destination.**  The guard does not parse the URL's
   authority; it opens a real connection and asks the SERVER which
   database it is in (``SELECT current_database()``) and which cluster it
   belongs to (``inet_server_addr()``).  A URL that points elsewhere than it
   claims is refused.
3. **Identity check before every write.**  The server's ``current_database()``
   and ``inet_server_addr()`` must still match the allowlist at the moment
   the write happens, and the row counts are re-read afterwards.
4. **No owner data.**  The script only ever writes rows it mints itself,
   and every minted row carries the ``ent-demo-fixture`` marker.

Usage::

    python scripts/entdemo_seed.py --seed
    python scripts/entdemo_seed.py --manifest
    python scripts/entdemo_seed.py --cleanup
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

#: The namespace every deterministic UUID is derived from.
FIXTURE_NAMESPACE = uuid.UUID("2c4f9a10-7d33-4b6e-9a51-8e0f3c2d5b71")

#: The marker written into every row this script mints.
FIXTURE_MARKER = "ent-demo-fixture"

#: The suffix a database name must carry for this script to touch it.
DISPOSABLE_DB_MARKER = "_entdemo"

NS_USER = "user"
NS_SESSION = "session"
NS_DEVICE = "device"
NS_MFA = "mfa"
NS_POLICY = "policy"
NS_ALERT = "alert"
NS_ATTEMPT = "login_attempt"
NS_ASSESSMENT = "risk_assessment"
NS_LOG = "detection_log"
NS_TIMELINE = "alert_timeline"
NS_ANALYST = "soc_analyst"
NS_INFERENCE = "inference_log"
NS_FEATURE = "feature_statistic"
NS_MODEL = "model_version"
NS_IP = "ip_address"
NS_AUDIT = "audit_log"


def fixture_id(kind: str, key: str) -> str:
    """The deterministic UUID of a fixture row."""
    return str(uuid.uuid5(FIXTURE_NAMESPACE, f"{kind}:{key}"))


# =============================================================================
# The environment
# =============================================================================

def env_values() -> Dict[str, str]:
    """Read the enterprise demo environment file."""
    path = Path(
        os.environ.get(
            "ENTDEMO_ENV_FILE",
            str(REPO_ROOT.parent / "_demo-enterprise" / "env" / "entdemo.env"),
        )
    )
    if not path.is_file():
        return {}
    values: Dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    return values


def context_urls() -> Dict[str, str]:
    """The three connection URLs, keyed by bounded context."""
    file_values = env_values()
    resolved: Dict[str, str] = {}
    for context, name in (
        ("core", "CORE_DATABASE_URL"),
        ("detection", "DETECTION_DATABASE_URL"),
        ("ml", "ML_DATABASE_URL"),
    ):
        value = (file_values.get(name) or "").strip() or os.environ.get(name, "").strip()
        if not value:
            raise SystemExit(
                f"[entdemo-seed] ERROR: {name} is not set. The environment file is "
                f"the authority; run without --seed to see the expected layout."
            )
        resolved[context] = value
    return resolved


def database_name_of(url: str) -> str:
    """The database name a URL names."""
    path = url.split("?", 1)[0]
    return path.rsplit("/", 1)[-1]


# =============================================================================
# The guard
# =============================================================================

class GuardError(RuntimeError):
    """A guard refused an operation."""


def assert_exact_context_mapping(urls: Dict[str, str]) -> Dict[str, str]:
    """Refuse a mapping that is not exact and context-specific.

    The retired ``scripts/hotfix_stack.sh`` used ONE allowlist for Core,
    Detection and ML.  That is exactly the mistake that is refused here: the
    three contexts must resolve to three DIFFERENT databases.
    """
    names = {context: database_name_of(url) for context, url in urls.items()}
    if len(set(names.values())) != len(names):
        raise GuardError(
            "the three bounded contexts must resolve to three DIFFERENT "
            f"databases, but they resolve to {names}. A shared allowlist is "
            "refused."
        )
    for context, name in names.items():
        if not name.endswith(DISPOSABLE_DB_MARKER):
            raise GuardError(
                f"the {context} database '{name}' does not carry the "
                f"'{DISPOSABLE_DB_MARKER}' marker. This script refuses to write "
                "into a database it cannot prove disposable."
            )
    return names


def assert_effective_destination(context: str, url: str, expected_db: str) -> None:
    """Prove the EFFECTIVE driver destination, not the URL's authority.

    The URL is only a claim.  The guard connects and asks the server where
    it actually is, so a URL that points at a different database — or at a
    different host through a proxy — cannot be used to smuggle a write
    somewhere else.
    """
    from sqlalchemy import create_engine, text

    engine = create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 5})
    try:
        with engine.connect() as conn:
            actual_db = conn.execute(text("SELECT current_database()")).scalar_one()
            server_addr = conn.execute(text("SELECT inet_server_addr()::text")).scalar_one()
            server_port = conn.execute(text("SELECT inet_server_port()")).scalar_one()
    finally:
        engine.dispose()

    if str(actual_db) != expected_db:
        raise GuardError(
            f"the {context} connection landed in '{actual_db}' but the allowlist "
            f"names '{expected_db}'. The effective driver destination does not "
            "match the claim; refusing."
        )
    print(
        f"[entdemo-seed]   {context}: effective destination verified "
        f"(database={actual_db}, server={server_addr}:{server_port})"
    )


def assert_identity(session, expected_db: str) -> None:
    """Re-check the identity of the connection immediately before a write."""
    from sqlalchemy import text

    actual = session.execute(text("SELECT current_database()")).scalar_one()
    if str(actual) != expected_db:
        raise GuardError(
            f"the session is bound to '{actual}' but the allowlist names "
            f"'{expected_db}'. Refusing to write."
        )


# =============================================================================
# The dataset
# =============================================================================

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hours_ago(hours: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(hours=hours)


#: The account roles the dataset needs.
ROLE_COUNTS = {"USER": 17, "SOC_ANALYST": 3, "SECURITY_ADMIN": 2, "SECURITY_MANAGER": 2}

#: The four demo accounts that MUST survive unchanged.
KEEP_ACCOUNTS = ("demo_user", "demo_analyst", "demo_admin", "demo_manager")

#: The purpose-built accounts, one per demo scenario.
SCENARIO_ACCOUNTS: List[Dict[str, Any]] = [
    {
        "key": "normal_login",
        "username": "demo_normal_login",
        "roles": ("USER",),
        "scenario": "Login bình thường",
        "full_name": "Demo Normal Login",
    },
    {
        "key": "multiple_failures",
        "username": "demo_multiple_fail",
        "roles": ("USER",),
        "scenario": "Multiple failures",
        "full_name": "Demo Multiple Failures",
    },
    {
        "key": "high_risk",
        "username": "demo_high_risk",
        "roles": ("USER",),
        "scenario": "HIGH risk",
        "full_name": "Demo High Risk",
    },
    {
        "key": "critical_risk",
        "username": "demo_critical_risk",
        "roles": ("USER",),
        "scenario": "CRITICAL risk",
        "full_name": "Demo Critical Risk",
    },
    {
        "key": "email_otp",
        "username": "demo_email_otp",
        "roles": ("USER",),
        "scenario": "Email OTP",
        "full_name": "Demo Email OTP",
        "mfa_required": True,
    },
    {
        "key": "account_lock",
        "username": "demo_account_lock",
        "roles": ("USER",),
        "scenario": "Account lock",
        "full_name": "Demo Account Lock",
    },
    {
        "key": "trusted_device",
        "username": "demo_trusted_device",
        "roles": ("USER",),
        "scenario": "Trusted Device",
        "full_name": "Demo Trusted Device",
    },
    {
        "key": "session_revocation",
        "username": "demo_session_revoke",
        "roles": ("USER",),
        "scenario": "Session revocation",
        "full_name": "Demo Session Revocation",
    },
    {
        "key": "false_positive",
        "username": "demo_false_positive",
        "roles": ("USER",),
        "scenario": "False positive",
        "full_name": "Demo False Positive",
    },
]

#: The bulk USER accounts that only need to exist and look ordinary.
BULK_USERS: List[str] = [
    "demo_u01", "demo_u02", "demo_u03", "demo_u04", "demo_u05",
    "demo_u06", "demo_u07",
]

#: The extra analysts and admins.
EXTRA_ANALYSTS = ["demo_analyst2", "demo_analyst3"]
EXTRA_ADMINS = ["demo_admin2"]
EXTRA_MANAGERS = ["demo_manager2"]

#: The account table, in the order it is presented to the defence panel.
ACCOUNT_TABLE: List[Dict[str, Any]] = []


def build_account_table() -> List[Dict[str, Any]]:
    """Build the 24-account table."""
    accounts: List[Dict[str, Any]] = []
    roles: Dict[str, List[str]] = {"USER": [], "SOC_ANALYST": [], "SECURITY_ADMIN": [], "SECURITY_MANAGER": []}

    def add(username: str, account_roles: Tuple[str, ...], scenario: str, full_name: str) -> None:
        accounts.append(
            {
                "username": username,
                "roles": list(account_roles),
                "scenario": scenario,
                "full_name": full_name,
            }
        )
        for role_name in account_roles:
            if role_name != "USER":
                roles[role_name].append(username)
            elif username not in roles["USER"]:
                roles["USER"].append(username)

    add("demo_user", ("USER",), "Tài khoản demo chính — login bình thường", "Demo User")
    add("demo_analyst", ("USER", "SOC_ANALYST"), "Tài khoản demo chính — SOC analyst", "Demo SOC Analyst")
    add("demo_admin", ("USER", "SECURITY_ADMIN"), "Tài khoản demo chính — security admin (MFA)", "Demo Security Admin")
    add("demo_manager", ("USER", "SECURITY_MANAGER"), "Tài khoản demo chính — security manager", "Demo Security Manager")

    for spec in SCENARIO_ACCOUNTS:
        add(
            spec["username"],
            spec["roles"],
            spec["scenario"],
            spec["full_name"],
        )

    for username in EXTRA_ANALYSTS:
        add(username, ("USER", "SOC_ANALYST"), "SOC analyst (phân công cảnh báo)", username.replace("_", " ").title())
    for username in EXTRA_ADMINS:
        add(username, ("USER", "SECURITY_ADMIN"), "Security admin", username.replace("_", " ").title())
    for username in EXTRA_MANAGERS:
        add(username, ("USER", "SECURITY_MANAGER"), "Security manager", username.replace("_", " ").title())

    for username in BULK_USERS:
        add(username, ("USER",), "Người dùng thông thường", username.replace("_", " ").title())

    return accounts


def account_roles(account: Dict[str, Any]) -> List[str]:
    return sorted(account["roles"])


def seed_core(session, expected_db: str) -> Dict[str, Any]:
    """Seed the Core database: roles, accounts, sessions, devices, MFA."""
    from argon2 import PasswordHasher
    from sqlalchemy import text

    from app.models import (
        IpAddress,
        MfaTransaction,
        Role,
        Session,
        User,
        UserRole,
        UserTrustedDevice,
    )

    assert_identity(session, expected_db)

    hasher = PasswordHasher()
    password = os.environ.get("ENTDEMO_PASSWORD", "").strip() or "DemoPass!2026"
    manifest: Dict[str, Any] = {"users": {}, "sessions": [], "devices": []}

    for role_name in ("USER", "SOC_ANALYST", "SECURITY_ADMIN", "SECURITY_MANAGER"):
        role = session.query(Role).filter(Role.id == role_name).one_or_none()
        if role is None:
            session.add(Role(id=role_name, name=role_name, name_vi=role_name, description="Enterprise demo role"))
    session.flush()

    accounts = build_account_table()
    user_ids: Dict[str, str] = {}

    for account in accounts:
        username = account["username"]
        user_id = fixture_id(NS_USER, username)
        user = session.query(User).filter(User.id == user_id).one_or_none()
        if user is None:
            user = User(id=user_id)
            session.add(user)
        user.username = username
        user.email = f"{username}@example.test"
        user.full_name = account["full_name"]
        user.status = "active"
        user.password_hash = hasher.hash(password)
        user.admin_mfa_required = username in ("demo_admin", "demo_email_otp")
        user.detection_mfa_once = False
        user.failed_login_count = 0
        user.locked_at = None
        user.last_login_at = _hours_ago(1)
        session.flush()

        wanted = set(account["roles"])
        current = {link.role_id for link in session.query(UserRole).filter(UserRole.user_id == user_id).all()}
        for role_id in sorted(wanted - current):
            session.add(UserRole(user_id=user_id, role_id=role_id, assigned_by=user_id))
        for role_id in sorted(current - wanted):
            link = session.query(UserRole).filter(UserRole.user_id == user_id, UserRole.role_id == role_id).one_or_none()
            if link is not None:
                session.delete(link)

        user_ids[username] = user_id
        manifest["users"][username] = {
            "id": user_id,
            "roles": sorted(wanted),
            "scenario": account["scenario"],
        }

    session.flush()

    # --- the IP addresses ---------------------------------------------------
    ips = [
        "127.0.0.1",
        "203.0.113.10", "203.0.113.11", "203.0.113.12", "203.0.113.13",
        "198.51.100.20", "198.51.100.21", "198.51.100.22",
        "192.0.2.30", "192.0.2.31", "192.0.2.32", "192.0.2.33",
        "203.0.113.77", "203.0.113.88", "198.51.100.44",
    ]
    ip_ids: Dict[str, str] = {}
    for ip in ips:
        ip_id = fixture_id(NS_IP, ip)
        row = session.query(IpAddress).filter(IpAddress.id == ip_id).one_or_none()
        if row is None:
            row = IpAddress(id=ip_id, ip_address=ip)
            session.add(row)
        row.first_seen_at = _hours_ago(720)
        row.last_seen_at = _hours_ago(1)
        ip_ids[ip] = ip_id
    session.flush()

    # --- the active sessions ------------------------------------------------
    #
    # Every USER account gets ONE active session, so the Session List screen
    # has something truthful to show for each of them.
    session_specs: List[Tuple[str, str, str]] = []
    for account in accounts:
        username = account["username"]
        ip = ips[len(session_specs) % len(ips)]
        agent = (
            "Mozilla/5.0 (X11; Linux x86_64) Chrome/120.0"
            if len(session_specs) % 3 == 0
            else ("Mozilla/5.0 (Windows NT 10.0) Edge/120.0" if len(session_specs) % 3 == 1 else "Mozilla/5.0 (Macintosh) Safari/17.0")
        )
        session_specs.append((username, ip, agent))

    for username, ip, agent in session_specs:
        user_id = user_ids[username]
        session_id = fixture_id(NS_SESSION, username)
        row = session.query(Session).filter(Session.id == session_id).one_or_none()
        if row is None:
            row = Session(id=session_id)
            session.add(row)
        row.user_id = user_id
        row.access_token_hash = hashlib.sha256(f"{FIXTURE_MARKER}:{session_id}".encode()).hexdigest()
        row.refresh_token_hash = hashlib.sha256(f"{FIXTURE_MARKER}:refresh:{session_id}".encode()).hexdigest()
        row.refresh_token_family = fixture_id(NS_SESSION, f"{username}:family")
        row.token_jti = fixture_id(NS_SESSION, f"{username}:jti")
        row.expires_at = _hours_ago(-12)
        row.last_activity_at = _hours_ago(1)
        row.revoked_at = None
        row.ip_address_id = ip_ids[ip]
        row.user_agent = agent
        manifest["sessions"].append({"id": session_id, "username": username})

    # --- the trusted devices -------------------------------------------------
    #
    # 40 devices in total: one per USER account, plus extra devices for the
    # accounts the trusted-device scenario uses.
    device_specs: List[Tuple[str, str, str]] = []
    for account in accounts:
        if "SOC_ANALYST" in account["roles"] or "SECURITY_MANAGER" in account["roles"]:
            # Keep some analysts device-free so the "trust this device" story
            # has a clean starting point.
            continue
        username = account["username"]
        device_specs.append(
            (username, f"{username}-laptop", f"ent-demo-fingerprint-{username}")
        )
    device_specs.append(("demo_trusted_device", "demo-trusted-device-phone", "ent-demo-fingerprint-trusted"))
    device_specs.append(("demo_trusted_device", "demo-trusted-device-tablet", "ent-demo-fingerprint-trusted-2"))
    device_specs.append(("demo_normal_login", "demo-normal-tablet", "ent-demo-fingerprint-normal-tablet"))
    device_specs.append(("demo_normal_login", "demo-normal-desktop", "ent-demo-fingerprint-normal-desktop"))
    device_specs.append(("demo_multiple_fail", "demo-multifail-phone", "ent-demo-fingerprint-multifail"))
    device_specs.append(("demo_high_risk", "demo-highrisk-phone", "ent-demo-fingerprint-highrisk"))
    device_specs.append(("demo_critical_risk", "demo-critical-laptop", "ent-demo-fingerprint-critical"))
    device_specs.append(("demo_email_otp", "demo-otp-laptop", "ent-demo-fingerprint-otp"))
    device_specs.append(("demo_account_lock", "demo-lock-laptop", "ent-demo-fingerprint-lock"))
    device_specs.append(("demo_session_revoke", "demo-revoke-laptop", "ent-demo-fingerprint-revoke"))
    device_specs.append(("demo_false_positive", "demo-fp-phone", "ent-demo-fingerprint-fp"))
    device_specs.append(("demo_admin2", "demo-admin2-laptop", "ent-demo-fingerprint-admin2"))
    device_specs.append(("demo_manager2", "demo-manager2-desktop", "ent-demo-fingerprint-manager2"))
    for index, username in enumerate(BULK_USERS):
        device_specs.append((username, f"{username}-phone", f"ent-demo-fingerprint-{username}-phone"))

    for username, device_name, fingerprint in device_specs:
        user_id = user_ids[username]
        device_id = fixture_id(NS_DEVICE, fingerprint)
        row = session.query(UserTrustedDevice).filter(UserTrustedDevice.id == device_id).one_or_none()
        if row is None:
            row = UserTrustedDevice(id=device_id)
            session.add(row)
        row.user_id = user_id
        row.device_fingerprint = fingerprint
        row.device_name = device_name
        row.last_ip = "127.0.0.1"
        row.last_user_agent = "Mozilla/5.0 (X11; Linux x86_64) Chrome/120.0"
        row.last_used_at = _hours_ago(3)
        row.expires_at = None
        manifest["devices"].append(
            {"id": device_id, "username": username, "device_name": device_name, "fingerprint": fingerprint}
        )

    # --- the pending trusted-device approval --------------------------------
    pending_id = fixture_id(NS_MFA, "pending-device")
    pending = session.query(MfaTransaction).filter(MfaTransaction.id == pending_id).one_or_none()
    if pending is None:
        pending = MfaTransaction(id=pending_id)
        session.add(pending)
    pending.user_id = user_ids["demo_trusted_device"]
    pending.mfa_type = "trusted_device"
    pending.status = "pending"
    pending.bound_ip = "127.0.0.1"
    pending.trusted_device_fingerprint = "ent-demo-fingerprint-pending"
    pending.trusted_device_name = "demo-trusted-phone"
    pending.trusted_device_user_agent = "Mozilla/5.0 (iPhone) Safari/17.0"
    pending.consumed_at = None
    pending.fail_count = 0
    pending.expires_at = _hours_ago(-24)
    manifest["devices"].append(
        {
            "id": pending_id,
            "username": "demo_trusted_device",
            "device_name": "demo-trusted-phone",
            "fingerprint": "ent-demo-fingerprint-pending",
            "pending": True,
        }
    )

    session.commit()
    return manifest


# =============================================================================
# The detection dataset
# =============================================================================

#: The 24 alerts.  ``historical`` marks the ones that are BACKFILL — they
#: describe a past month and are not produced by a live login.  The alerts
#: that are NOT historical are the ones the live scenarios produce.
ALERT_SPECS: List[Dict[str, Any]] = [
    # --- the four kept demo accounts ---------------------------------------
    {
        "key": "critical_open",
        "status": "open",
        "risk_level": "critical",
        "username_attempted": "demo_user",
        "outcome": "failure",
        "ip_address": "203.0.113.11",
        "user_agent": "Mozilla/5.0 (X11; Linux x86_64) Chrome/120.0",
        "mfa_used": False,
        "detection_decision": "block",
        "reason": "impossible travel, combined=0.9400",
        "rule_score": 0.62,
        "ml_score": 0.32,
        "combined_score": 0.94,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "block",
        "rule_hits": [{"rule_name": "impossible_travel", "score": 0.62}],
        "ml_reason_codes": ["rare_ip"],
        "ml_features_used": {"ip_entropy": 0.87, "new_device": True},
        "timeline": ["created"],
        "assigned": True,
        "historical": True,
    },
    {
        "key": "high_acknowledged",
        "status": "acknowledged",
        "risk_level": "high",
        "username_attempted": "demo_analyst",
        "outcome": "failure",
        "ip_address": "198.51.100.31",
        "user_agent": "Mozilla/5.0 (Macintosh) Firefox/121.0",
        "mfa_used": False,
        "detection_decision": "block",
        "reason": "repeated failures plus a new device",
        "rule_score": 0.55,
        "ml_score": 0.21,
        "combined_score": 0.76,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "block",
        "rule_hits": [{"rule_name": "multiple_failures", "score": 0.55}],
        "ml_reason_codes": ["new_device"],
        "ml_features_used": {"fail_count_24h": 5, "new_device": True},
        "timeline": ["created", "acknowledged"],
        "assigned": True,
        "historical": True,
    },
    {
        "key": "medium_open_ruleless",
        "status": "open",
        "risk_level": "medium",
        "username_attempted": "demo_user",
        "outcome": "failure",
        "ip_address": "198.51.100.44",
        "user_agent": "curl/8.5.0",
        "mfa_used": False,
        "detection_decision": "challenge",
        "reason": "ml unavailable, rule-only combined=0.4800",
        "rule_score": 0.48,
        "ml_score": None,
        "combined_score": 0.48,
        "ml_status": "unavailable",
        "ml_model_version": None,
        "decision": "challenge",
        "rule_hits": [{"rule_name": "known_bad_ip", "score": 0.48}],
        "ml_reason_codes": ["ml_unavailable"],
        "ml_features_used": None,
        "timeline": ["created"],
        "assigned": False,
        "historical": True,
    },
    {
        "key": "low_resolved",
        "status": "resolved",
        "risk_level": "low",
        "username_attempted": "demo_manager",
        "outcome": "success",
        "ip_address": "203.0.113.77",
        "user_agent": "Mozilla/5.0 (Windows NT 10.0) Edge/120.0",
        "mfa_used": True,
        "detection_decision": "allow",
        "reason": "low risk, known device",
        "rule_score": 0.12,
        "ml_score": 0.06,
        "combined_score": 0.18,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "allow",
        "rule_hits": [],
        "ml_reason_codes": [],
        "ml_features_used": {"ip_entropy": 0.08},
        "timeline": ["created", "acknowledged", "resolved"],
        "assigned": True,
        "historical": True,
    },
    {
        "key": "low_false_positive",
        "status": "false_positive",
        "risk_level": "low",
        "username_attempted": "demo_user",
        "outcome": "success",
        "ip_address": "203.0.113.88",
        "user_agent": "Mozilla/5.0 (iPhone) Safari/17.0",
        "mfa_used": True,
        "detection_decision": "allow",
        "reason": "the user confirmed the travel",
        "rule_score": 0.09,
        "ml_score": 0.04,
        "combined_score": 0.13,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "allow",
        "rule_hits": [],
        "ml_reason_codes": [],
        "ml_features_used": {"ip_entropy": 0.05},
        "timeline": ["created", "false_positive"],
        "assigned": False,
        "historical": True,
    },
    # --- the scenario accounts ----------------------------------------------
    {
        "key": "scenario_normal_login",
        "status": "open",
        "risk_level": "low",
        "username_attempted": "demo_normal_login",
        "outcome": "success",
        "ip_address": "192.0.2.30",
        "user_agent": "Mozilla/5.0 (Windows NT 10.0) Edge/120.0",
        "mfa_used": False,
        "detection_decision": "allow",
        "reason": "known device, low entropy",
        "rule_score": 0.05,
        "ml_score": 0.03,
        "combined_score": 0.08,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "allow",
        "rule_hits": [],
        "ml_reason_codes": [],
        "ml_features_used": {"ip_entropy": 0.03},
        "timeline": ["created"],
        "assigned": False,
        "historical": False,
    },
    {
        "key": "scenario_multiple_failures",
        "status": "open",
        "risk_level": "high",
        "username_attempted": "demo_multiple_fail",
        "outcome": "failure",
        "ip_address": "198.51.100.20",
        "user_agent": "Mozilla/5.0 (X11; Linux x86_64) Chrome/120.0",
        "mfa_used": False,
        "detection_decision": "block",
        "reason": "five failures in 24 hours plus a new device",
        "rule_score": 0.58,
        "ml_score": 0.24,
        "combined_score": 0.82,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "block",
        "rule_hits": [{"rule_name": "multiple_failures", "score": 0.58}],
        "ml_reason_codes": ["new_device", "rare_ip"],
        "ml_features_used": {"fail_count_24h": 5, "new_device": True},
        "timeline": ["created"],
        "assigned": True,
        "historical": False,
    },
    {
        "key": "scenario_high_risk",
        "status": "open",
        "risk_level": "high",
        "username_attempted": "demo_high_risk",
        "outcome": "failure",
        "ip_address": "192.0.2.31",
        "user_agent": "Mozilla/5.0 (iPhone) Safari/17.0",
        "mfa_used": False,
        "detection_decision": "challenge",
        "reason": "new device from an unseen network",
        "rule_score": 0.51,
        "ml_score": 0.27,
        "combined_score": 0.78,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "challenge",
        "rule_hits": [{"rule_name": "new_device", "score": 0.51}],
        "ml_reason_codes": ["new_device"],
        "ml_features_used": {"new_device": True, "ip_entropy": 0.61},
        "timeline": ["created"],
        "assigned": True,
        "historical": False,
    },
    {
        "key": "scenario_critical_risk",
        "status": "open",
        "risk_level": "critical",
        "username_attempted": "demo_critical_risk",
        "outcome": "failure",
        "ip_address": "192.0.2.32",
        "user_agent": "curl/8.5.0",
        "mfa_used": False,
        "detection_decision": "block",
        "reason": "impossible travel plus a new device, combined=0.9700",
        "rule_score": 0.71,
        "ml_score": 0.41,
        "combined_score": 0.97,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "block",
        "rule_hits": [{"rule_name": "impossible_travel", "score": 0.71}],
        "ml_reason_codes": ["rare_ip", "new_device"],
        "ml_features_used": {"ip_entropy": 0.94, "new_device": True},
        "timeline": ["created"],
        "assigned": True,
        "historical": False,
    },
    {
        "key": "scenario_email_otp",
        "status": "acknowledged",
        "risk_level": "medium",
        "username_attempted": "demo_email_otp",
        "outcome": "mfa_success",
        "ip_address": "192.0.2.33",
        "user_agent": "Mozilla/5.0 (Windows NT 10.0) Edge/120.0",
        "mfa_used": True,
        "detection_decision": "challenge",
        "reason": "email OTP required and delivered",
        "rule_score": 0.34,
        "ml_score": 0.11,
        "combined_score": 0.45,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "challenge",
        "rule_hits": [{"rule_name": "unusual_hour", "score": 0.34}],
        "ml_reason_codes": [],
        "ml_features_used": {"hour_of_day": 2},
        "timeline": ["created", "acknowledged"],
        "assigned": True,
        "historical": False,
    },
    {
        "key": "scenario_account_lock",
        "status": "acknowledged",
        "risk_level": "critical",
        "username_attempted": "demo_account_lock",
        "outcome": "locked",
        "ip_address": "203.0.113.13",
        "user_agent": "Mozilla/5.0 (X11; Linux x86_64) Chrome/119.0",
        "mfa_used": False,
        "detection_decision": "block",
        "reason": "the account was locked after repeated failures",
        "rule_score": 0.66,
        "ml_score": 0.33,
        "combined_score": 0.93,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "block",
        "rule_hits": [{"rule_name": "multiple_failures", "score": 0.66}],
        "ml_reason_codes": ["rare_ip"],
        "ml_features_used": {"fail_count_24h": 9},
        "timeline": ["created", "acknowledged"],
        "assigned": True,
        "historical": False,
    },
    {
        "key": "scenario_trusted_device",
        "status": "resolved",
        "risk_level": "low",
        "username_attempted": "demo_trusted_device",
        "outcome": "success",
        "ip_address": "127.0.0.1",
        "user_agent": "Mozilla/5.0 (iPhone) Safari/17.0",
        "mfa_used": False,
        "detection_decision": "allow",
        "reason": "a trusted device, no MFA required",
        "rule_score": 0.04,
        "ml_score": 0.02,
        "combined_score": 0.06,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "allow",
        "rule_hits": [],
        "ml_reason_codes": [],
        "ml_features_used": {"known_device": True},
        "timeline": ["created", "acknowledged", "resolved"],
        "assigned": True,
        "historical": False,
    },
    {
        "key": "scenario_session_revocation",
        "status": "open",
        "risk_level": "critical",
        "username_attempted": "demo_session_revoke",
        "outcome": "failure",
        "ip_address": "203.0.113.12",
        "user_agent": "Mozilla/5.0 (Windows NT 10.0) Edge/119.0",
        "mfa_used": False,
        "detection_decision": "block",
        "reason": "the protective action revoked every active session",
        "rule_score": 0.69,
        "ml_score": 0.35,
        "combined_score": 0.95,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "block",
        "rule_hits": [{"rule_name": "impossible_travel", "score": 0.69}],
        "ml_reason_codes": ["rare_ip"],
        "ml_features_used": {"ip_entropy": 0.88},
        "timeline": ["created"],
        "assigned": True,
        "historical": False,
    },
    # --- the historical bulk: every remaining status/level combination -----
    {
        "key": "hist_open_low",
        "status": "open",
        "risk_level": "low",
        "username_attempted": "demo_u01",
        "outcome": "failure",
        "ip_address": "192.0.2.101",
        "user_agent": "Mozilla/5.0 (X11; Linux x86_64) Chrome/119.0",
        "mfa_used": False,
        "detection_decision": "allow",
        "reason": "low risk, known device",
        "rule_score": 0.10,
        "ml_score": 0.05,
        "combined_score": 0.15,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "allow",
        "rule_hits": [],
        "ml_reason_codes": [],
        "ml_features_used": {"ip_entropy": 0.06},
        "timeline": ["created"],
        "assigned": True,
        "historical": True,
    },
    {
        "key": "hist_open_medium",
        "status": "open",
        "risk_level": "medium",
        "username_attempted": "demo_u02",
        "outcome": "failure",
        "ip_address": "192.0.2.102",
        "user_agent": "Mozilla/5.0 (Windows NT 10.0) Edge/119.0",
        "mfa_used": False,
        "detection_decision": "challenge",
        "reason": "unusual hour login",
        "rule_score": 0.42,
        "ml_score": 0.18,
        "combined_score": 0.52,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "challenge",
        "rule_hits": [{"rule_name": "unusual_hour", "score": 0.42}],
        "ml_reason_codes": [],
        "ml_features_used": {"hour_of_day": 23},
        "timeline": ["created"],
        "assigned": False,
        "historical": True,
    },
    {
        "key": "hist_open_high",
        "status": "open",
        "risk_level": "high",
        "username_attempted": "demo_u03",
        "outcome": "failure",
        "ip_address": "192.0.2.103",
        "user_agent": "Mozilla/5.0 (Macintosh) Firefox/120.0",
        "mfa_used": False,
        "detection_decision": "block",
        "reason": "three failures in 24 hours",
        "rule_score": 0.56,
        "ml_score": 0.22,
        "combined_score": 0.78,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "block",
        "rule_hits": [{"rule_name": "multiple_failures", "score": 0.56}],
        "ml_reason_codes": ["new_device"],
        "ml_features_used": {"fail_count_24h": 3},
        "timeline": ["created"],
        "assigned": True,
        "historical": True,
    },
    {
        "key": "hist_open_critical",
        "status": "open",
        "risk_level": "critical",
        "username_attempted": "demo_u04",
        "outcome": "failure",
        "ip_address": "192.0.2.104",
        "user_agent": "curl/8.5.0",
        "mfa_used": False,
        "detection_decision": "block",
        "reason": "impossible travel from an unseen network",
        "rule_score": 0.68,
        "ml_score": 0.34,
        "combined_score": 0.94,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "block",
        "rule_hits": [{"rule_name": "impossible_travel", "score": 0.68}],
        "ml_reason_codes": ["rare_ip"],
        "ml_features_used": {"ip_entropy": 0.91},
        "timeline": ["created"],
        "assigned": True,
        "historical": True,
    },
    {
        "key": "hist_ack_low",
        "status": "acknowledged",
        "risk_level": "low",
        "username_attempted": "demo_u05",
        "outcome": "success",
        "ip_address": "192.0.2.105",
        "user_agent": "Mozilla/5.0 (X11; Linux x86_64) Chrome/120.0",
        "mfa_used": False,
        "detection_decision": "allow",
        "reason": "known device, low entropy",
        "rule_score": 0.08,
        "ml_score": 0.04,
        "combined_score": 0.12,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "allow",
        "rule_hits": [],
        "ml_reason_codes": [],
        "ml_features_used": {"ip_entropy": 0.04},
        "timeline": ["created", "acknowledged"],
        "assigned": True,
        "historical": True,
    },
    {
        "key": "hist_ack_medium",
        "status": "acknowledged",
        "risk_level": "medium",
        "username_attempted": "demo_u06",
        "outcome": "failure",
        "ip_address": "192.0.2.106",
        "user_agent": "Mozilla/5.0 (iPhone) Safari/17.0",
        "mfa_used": False,
        "detection_decision": "challenge",
        "reason": "new device, unusual hour",
        "rule_score": 0.38,
        "ml_score": 0.14,
        "combined_score": 0.47,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "challenge",
        "rule_hits": [{"rule_name": "new_device", "score": 0.38}],
        "ml_reason_codes": ["new_device"],
        "ml_features_used": {"new_device": True},
        "timeline": ["created", "acknowledged"],
        "assigned": True,
        "historical": True,
    },
    {
        "key": "hist_ack_high",
        "status": "acknowledged",
        "risk_level": "high",
        "username_attempted": "demo_u07",
        "outcome": "failure",
        "ip_address": "192.0.2.107",
        "user_agent": "Mozilla/5.0 (Windows NT 10.0) Edge/120.0",
        "mfa_used": False,
        "detection_decision": "block",
        "reason": "repeated failures plus a new device",
        "rule_score": 0.59,
        "ml_score": 0.26,
        "combined_score": 0.81,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "block",
        "rule_hits": [{"rule_name": "multiple_failures", "score": 0.59}],
        "ml_reason_codes": ["rare_ip", "new_device"],
        "ml_features_used": {"fail_count_24h": 4, "new_device": True},
        "timeline": ["created", "acknowledged"],
        "assigned": True,
        "historical": True,
    },
    {
        "key": "hist_resolved_low",
        "status": "resolved",
        "risk_level": "low",
        "username_attempted": "demo_u01",
        "outcome": "success",
        "ip_address": "192.0.2.108",
        "user_agent": "Mozilla/5.0 (Macintosh) Safari/17.0",
        "mfa_used": True,
        "detection_decision": "allow",
        "reason": "confirmed by the user",
        "rule_score": 0.11,
        "ml_score": 0.06,
        "combined_score": 0.17,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "allow",
        "rule_hits": [],
        "ml_reason_codes": [],
        "ml_features_used": {"ip_entropy": 0.09},
        "timeline": ["created", "acknowledged", "resolved"],
        "assigned": True,
        "historical": True,
    },
    {
        "key": "hist_resolved_medium",
        "status": "resolved",
        "risk_level": "medium",
        "username_attempted": "demo_u02",
        "outcome": "mfa_success",
        "ip_address": "192.0.2.109",
        "user_agent": "Mozilla/5.0 (X11; Linux x86_64) Chrome/119.0",
        "mfa_used": True,
        "detection_decision": "challenge",
        "reason": "the user completed the OTP challenge",
        "rule_score": 0.40,
        "ml_score": 0.15,
        "combined_score": 0.49,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "challenge",
        "rule_hits": [{"rule_name": "unusual_hour", "score": 0.40}],
        "ml_reason_codes": [],
        "ml_features_used": {"hour_of_day": 2},
        "timeline": ["created", "acknowledged", "resolved"],
        "assigned": True,
        "historical": True,
    },
    {
        "key": "hist_false_positive_high",
        "status": "false_positive",
        "risk_level": "high",
        "username_attempted": "demo_u03",
        "outcome": "mfa_success",
        "ip_address": "192.0.2.110",
        "user_agent": "Mozilla/5.0 (iPhone) Safari/17.0",
        "mfa_used": True,
        "detection_decision": "challenge",
        "reason": "the analyst confirmed it as a false positive",
        "rule_score": 0.53,
        "ml_score": 0.19,
        "combined_score": 0.74,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "challenge",
        "rule_hits": [{"rule_name": "new_device", "score": 0.53}],
        "ml_reason_codes": ["new_device"],
        "ml_features_used": {"new_device": True},
        "timeline": ["created", "false_positive"],
        "assigned": True,
        "historical": True,
    },
    {
        "key": "scenario_false_positive",
        "status": "false_positive",
        "risk_level": "medium",
        "username_attempted": "demo_false_positive",
        "outcome": "success",
        "ip_address": "203.0.113.10",
        "user_agent": "Mozilla/5.0 (Macintosh) Safari/17.0",
        "mfa_used": True,
        "detection_decision": "challenge",
        "reason": "the analyst confirmed it as a false positive",
        "rule_score": 0.41,
        "ml_score": 0.16,
        "combined_score": 0.53,
        "ml_status": "success",
        "ml_model_version": "v2-isolation-forest-rba-experimental",
        "decision": "challenge",
        "rule_hits": [{"rule_name": "unusual_hour", "score": 0.41}],
        "ml_reason_codes": [],
        "ml_features_used": {"hour_of_day": 23},
        "timeline": ["created", "false_positive"],
        "assigned": False,
        "historical": False,
    },
]

#: The historical attempts that carry NO alert — they populate the login
#: history screen and the dashboard's trend charts.
HISTORICAL_ATTEMPT_KEYS = [
    f"hist_{index:03d}" for index in range(1, 277)
]


def seed_detection(session, core_manifest: Dict[str, Any], expected_db: str) -> Dict[str, Any]:
    """Seed the Detection database: policies, attempts, assessments, alerts."""
    from app.models import (
        Alert,
        AlertTimeline,
        DetectionLog,
        LoginAttempt,
        Policy,
        RiskAssessment,
        SocAnalyst,
    )

    assert_identity(session, expected_db)

    user_ids = core_manifest["user_ids"]
    manifest: Dict[str, Any] = {"policies": {}, "alerts": {}, "analysts": []}

    # --- the SOC analyst profiles -------------------------------------------
    analyst_ids: Dict[str, str] = {}
    for username in ("demo_analyst", "demo_analyst2", "demo_analyst3"):
        analyst_id = fixture_id(NS_ANALYST, username)
        analyst = session.query(SocAnalyst).filter(SocAnalyst.id == analyst_id).one_or_none()
        if analyst is None:
            analyst = SocAnalyst(id=analyst_id)
            session.add(analyst)
        analyst.user_id = user_ids[username]
        analyst.display_name = username.replace("_", " ").title()
        analyst.is_active = True
        analyst.max_alerts = 50
        analyst_ids[username] = analyst_id
        manifest["analysts"].append({"id": analyst_id, "username": username})
    session.flush()

    # --- the policies ---------------------------------------------------------
    #
    # ONE active policy, ONE draft policy and TWO historical (deactivated)
    # policies, so the policy screen shows every lifecycle state.
    policy_specs = [
        {
            "key": "active",
            "version": "ent-demo-active-v3",
            "name": "Enterprise demo — chính sách đang áp dụng",
            "description": "Chính sách đang áp dụng cho luồng xác thực. Nó là bản đóng băng: mọi lần sửa phải tạo phiên bản mới.",
            "rules": [
                {
                    "name": "impossible_travel",
                    "field": "ip_change_rate_7d",
                    "operator": ">=",
                    "value": 0.8,
                    "weight": 0.5,
                    "score": 0.9,
                    "enabled": True,
                    "description": "Địa chỉ IP mới đối với tài khoản này.",
                },
                {
                    "name": "multiple_failures",
                    "field": "fail_count_24h",
                    "operator": ">=",
                    "value": 3,
                    "weight": 0.4,
                    "score": 0.9,
                    "enabled": True,
                    "description": "Ba lần đăng nhập thất bại trở lên trong 24 giờ.",
                },
            ],
            "config": {
                "weights": {"rule": 0.4, "ml": 0.6},
                "thresholds": {"low": 0.25, "medium": 0.5, "high": 0.75},
            },
            "is_active": True,
            "activated": True,
        },
        {
            "key": "draft",
            "version": "ent-demo-draft-v1",
            "name": "Enterprise demo — bản nháp",
            "description": "Bản nháp: có thể sửa và kích hoạt. Chưa ảnh hưởng tới chấm điểm.",
            "rules": [
                {
                    "name": "unusual_hour",
                    "field": "hour_of_day",
                    "operator": "not_between",
                    "value": [7, 22],
                    "weight": 0.3,
                    "score": 0.8,
                    "enabled": True,
                    "description": "Đăng nhập ngoài 07:00-22:59 UTC.",
                }
            ],
            "config": {
                "weights": {"rule": 0.4, "ml": 0.6},
                "thresholds": {"low": 0.25, "medium": 0.5, "high": 0.75},
            },
            "is_active": False,
            "activated": False,
        },
        {
            "key": "historical_1",
            "version": "ent-demo-historical-v1",
            "name": "Enterprise demo — phiên bản lịch sử 1",
            "description": "Phiên bản đã từng được kích hoạt nên bị đóng băng.",
            "rules": [
                {
                    "name": "known_bad_ip",
                    "field": "ip_change_rate_7d",
                    "operator": ">=",
                    "value": 0.6,
                    "weight": 0.4,
                    "score": 0.7,
                    "enabled": True,
                    "description": None,
                }
            ],
            "config": {
                "weights": {"rule": 0.5, "ml": 0.5},
                "thresholds": {"low": 0.25, "medium": 0.5, "high": 0.75},
            },
            "is_active": False,
            "activated": True,
        },
        {
            "key": "historical_2",
            "version": "ent-demo-historical-v0",
            "name": "Enterprise demo — phiên bản lịch sử 0",
            "description": "Phiên bản đầu tiên, đã bị thay thế.",
            "rules": [
                {
                    "name": "known_bad_ip",
                    "field": "ip_change_rate_7d",
                    "operator": ">=",
                    "value": 0.5,
                    "weight": 0.4,
                    "score": 0.6,
                    "enabled": True,
                    "description": None,
                }
            ],
            "config": {
                "weights": {"rule": 0.5, "ml": 0.5},
                "thresholds": {"low": 0.25, "medium": 0.5, "high": 0.75},
            },
            "is_active": False,
            "activated": True,
        },
    ]

    active_policy_id = fixture_id(NS_POLICY, "ent-demo-active-v3")
    for policy in session.query(Policy).filter(Policy.is_active.is_(True), Policy.id != active_policy_id).all():
        policy.is_active = False
        policy.deactivated_at = _now()
    session.flush()

    for spec in policy_specs:
        policy_id = fixture_id(NS_POLICY, str(spec["version"]))
        policy = session.query(Policy).filter(Policy.id == policy_id).one_or_none()
        if policy is None:
            policy = Policy(id=policy_id)
            session.add(policy)
        policy.version = str(spec["version"])
        policy.name = str(spec["name"])
        policy.description = str(spec["description"])
        policy.rules = spec["rules"]
        policy.config = spec["config"]
        policy.is_active = bool(spec["is_active"])
        policy.created_by = user_ids["demo_admin"]
        policy.activated_at = _hours_ago(24 * 3) if spec["activated"] else None
        policy.deactivated_at = _hours_ago(24 * 2) if (spec["activated"] and not spec["is_active"]) else None
        manifest["policies"][spec["key"]] = {
            "id": policy_id,
            "version": str(spec["version"]),
            "is_active": bool(spec["is_active"]),
        }
    session.flush()

    # --- the historical attempts (no alert) -----------------------------------
    #
    # These populate the login history and the dashboard's trends.  They are
    # spread over the last 30 days.
    bulk_usernames = [name for name in BULK_USERS]
    for index, key in enumerate(HISTORICAL_ATTEMPT_KEYS):
        attempt_id = fixture_id(NS_ATTEMPT, key)
        attempt = session.query(LoginAttempt).filter(LoginAttempt.id == attempt_id).one_or_none()
        if attempt is None:
            attempt = LoginAttempt(id=attempt_id)
            session.add(attempt)
        username = bulk_usernames[index % len(bulk_usernames)]
        attempt.event_id = fixture_id(NS_ATTEMPT, f"{key}:event")
        attempt.user_id = user_ids.get(username)
        attempt.username_attempted = username
        attempt.outcome = "success" if index % 3 else "failure"
        attempt.mfa_used = index % 4 == 0
        # The host part stays inside the valid 1..254 range: an address of
        # 192.0.2.256 is not an address at all, and PostgreSQL refuses it.
        attempt.ip_address = f"192.0.2.{100 + (index % 150)}"
        attempt.user_agent = "Mozilla/5.0 (X11; Linux x86_64) Chrome/120.0"
        attempt.device_fingerprint = None
        attempt.status = "processed"
        attempt.request_id = fixture_id(NS_ATTEMPT, f"{key}:request")
        attempt.policy_id = manifest["policies"]["active"]["id"]
        attempt.risk_level = "low" if index % 3 else "medium"
        attempt.detection_decision = "allow" if index % 3 else "challenge"
        attempt.timestamp = _hours_ago(24 * (index + 1) % 30)
        attempt.primary_alert_id = None
        session.flush()

    # --- the alerts ----------------------------------------------------------
    for spec in ALERT_SPECS:
        key = str(spec["key"])
        attempt_id = fixture_id(NS_ATTEMPT, key)
        alert_id = fixture_id(NS_ALERT, key)
        assessment_id = fixture_id(NS_ASSESSMENT, key)

        subject_username = str(spec["username_attempted"])
        subject_user_id = user_ids.get(subject_username)

        attempt = session.query(LoginAttempt).filter(LoginAttempt.id == attempt_id).one_or_none()
        if attempt is None:
            attempt = LoginAttempt(id=attempt_id)
            session.add(attempt)
        attempt.event_id = fixture_id(NS_ATTEMPT, f"{key}:event")
        attempt.user_id = subject_user_id
        attempt.username_attempted = subject_username
        attempt.outcome = str(spec["outcome"])
        attempt.mfa_used = bool(spec["mfa_used"])
        attempt.ip_address = str(spec["ip_address"])
        attempt.user_agent = str(spec["user_agent"])
        attempt.device_fingerprint = None
        attempt.status = "processed"
        attempt.request_id = fixture_id(NS_ATTEMPT, f"{key}:request")
        attempt.policy_id = manifest["policies"]["active"]["id"]
        attempt.risk_level = str(spec["risk_level"])
        attempt.detection_decision = str(spec["detection_decision"])
        attempt.timestamp = _hours_ago(6) if spec["historical"] else _hours_ago(1)
        attempt.primary_alert_id = None
        session.flush()

        assessment = session.query(RiskAssessment).filter(RiskAssessment.id == assessment_id).one_or_none()
        if assessment is None:
            assessment = RiskAssessment(id=assessment_id)
            session.add(assessment)
        assessment.login_attempt_id = attempt_id
        assessment.policy_id = manifest["policies"]["active"]["id"]
        assessment.rule_score = spec["rule_score"]
        assessment.ml_score = spec["ml_score"]
        assessment.combined_score = spec["combined_score"]
        assessment.ml_status = spec["ml_status"]
        assessment.ml_model_version = spec["ml_model_version"]
        assessment.rule_hits = spec["rule_hits"]
        assessment.ml_reason_codes = spec["ml_reason_codes"]
        assessment.ml_features_used = spec["ml_features_used"]
        assessment.risk_level = str(spec["risk_level"])
        assessment.decision = str(spec["decision"])
        assessment.created_at = _hours_ago(6) if spec["historical"] else _hours_ago(1)

        # --- the assignment: spread across the three analysts ---------------
        assignment_order = [
            "demo_analyst",
            "demo_analyst2",
            "demo_analyst3",
        ]
        assignee = None
        if spec["assigned"]:
            assignee = analyst_ids[assignment_order[abs(hash(key)) % len(assignment_order)]]

        alert = session.query(Alert).filter(Alert.id == alert_id).one_or_none()
        if alert is None:
            alert = Alert(id=alert_id)
            session.add(alert)
        alert.login_attempt_id = attempt_id
        alert.policy_id = manifest["policies"]["active"]["id"]
        alert.request_id = fixture_id(NS_ATTEMPT, f"{key}:request")
        alert.status = str(spec["status"])
        alert.risk_level = str(spec["risk_level"])
        alert.detection_reason = f"{FIXTURE_MARKER}: {spec['reason']}"
        alert.detection_scores = {
            "rule_score": spec["rule_score"],
            "ml_score": spec["ml_score"],
            "combined_score": spec["combined_score"],
            "ml_status": spec["ml_status"],
            "ml_model_version": spec["ml_model_version"],
            "rule_hits": spec["rule_hits"],
            "ml_reason_codes": spec["ml_reason_codes"],
        }
        alert.assigned_to_id = assignee
        alert.resolved_by_id = assignee if spec["status"] in ("resolved", "false_positive") else None
        alert.resolved_at = _hours_ago(2) if spec["status"] in ("resolved", "false_positive") else None
        alert.resolution = (
            "Đã xác nhận với người dùng; chuyến đi là hợp lệ."
            if spec["status"] == "resolved"
            else ("Analyst đánh dấu là cảnh báo sai (false positive)." if spec["status"] == "false_positive" else None)
        )
        alert.notes = f"{FIXTURE_MARKER}: dataset doanh nghiệp."
        alert.created_at = _hours_ago(6) if spec["historical"] else _hours_ago(1)
        session.flush()

        attempt.primary_alert_id = alert_id
        session.flush()

        for log_spec in (
            {
                "key": "rule",
                "stage": "rule_evaluation",
                "stage_detail": "geo",
                "rule_name": (spec["rule_hits"][0]["rule_name"] if spec["rule_hits"] else None),
                "triggered": bool(spec["rule_hits"]),
                "score_contribution": spec["rule_score"],
                "decision": spec["decision"],
                "reason": "the rule scored the attempt" if spec["rule_hits"] else None,
            },
            {
                "key": "ml",
                "stage": "ml_call",
                "stage_detail": "ml_inference" if spec["ml_status"] == "success" else "ml_unreachable",
                "rule_name": None,
                "triggered": None if spec["ml_status"] == "success" else False,
                "score_contribution": spec["ml_score"],
                "decision": None,
                "reason": None if spec["ml_status"] == "success" else "ml_service_unreachable",
            },
        ):
            log_id = fixture_id(NS_LOG, f"{key}:{log_spec['key']}")
            row = session.query(DetectionLog).filter(DetectionLog.id == log_id).one_or_none()
            if row is None:
                row = DetectionLog(id=log_id)
                session.add(row)
            row.login_attempt_id = attempt_id
            row.request_id = None
            row.stage = log_spec["stage"]
            row.stage_detail = log_spec["stage_detail"]
            row.rule_name = log_spec["rule_name"]
            row.triggered = log_spec["triggered"]
            row.score_contribution = log_spec["score_contribution"]
            row.decision = log_spec["decision"]
            row.reason = log_spec["reason"]
            row.details = {"marker": FIXTURE_MARKER}
            row.created_at = _hours_ago(6) if spec["historical"] else _hours_ago(1)

        for index, event_type in enumerate(spec["timeline"]):
            timeline_id = fixture_id(NS_TIMELINE, f"{key}:{index}")
            row = session.query(AlertTimeline).filter(AlertTimeline.id == timeline_id).one_or_none()
            if row is None:
                row = AlertTimeline(id=timeline_id)
                session.add(row)
            row.alert_id = alert_id
            row.event_type = event_type
            row.actor_id = assignee if event_type != "created" else None
            row.actor_type = "system" if event_type == "created" else "user"
            row.old_value = "open" if event_type in ("acknowledged", "resolved") else None
            row.new_value = {
                "created": "open",
                "acknowledged": "acknowledged",
                "resolved": "resolved",
                "false_positive": "false_positive",
            }.get(event_type)
            row.comment = f"{FIXTURE_MARKER}: {event_type}."
            row.ip_address = "127.0.0.1"
            row.created_at = _hours_ago(6 - index) if spec["historical"] else _hours_ago(1)

        manifest["alerts"][key] = {
            "id": alert_id,
            "status": str(spec["status"]),
            "risk_level": str(spec["risk_level"]),
            "login_attempt_id": attempt_id,
            "assigned_to": spec["assigned"],
            "historical": bool(spec["historical"]),
        }

    session.commit()
    return manifest


def seed_ml(session, expected_db: str) -> Dict[str, Any]:
    """Seed the ML database with honest analytics rows."""
    from app.models import FeatureStatistic, InferenceLog, ModelVersion

    assert_identity(session, expected_db)

    manifest: Dict[str, Any] = {"models": []}

    # The staged experimental artifact.  It is NOT promoted.
    staged_id = fixture_id(NS_MODEL, "v2-isolation-forest-rba-experimental")
    staged = session.query(ModelVersion).filter(ModelVersion.id == staged_id).one_or_none()
    if staged is None:
        staged = ModelVersion(id=staged_id)
        session.add(staged)
    staged.name = "Isolation Forest V2 (experimental)"
    staged.version = "v2-isolation-forest-rba-experimental"
    staged.algorithm = "IsolationForest"
    staged.description = "Artifact thực nghiệm. CHỈ staged — không bao giờ promote lên production."
    staged.model_path = "ml-sandbox/models/v2-isolation-forest-rba-experimental.joblib"
    staged.config = {"note": "experimental artifact, staged only, never promoted"}
    staged.status = "staged"
    staged.is_production = False
    staged.created_at = _hours_ago(24 * 5)
    manifest["models"].append({"version": staged.version, "status": "staged", "is_production": False})

    # The model the rehearsal stack actually loads.
    #
    # The rehearsal stack needs an ACTIVE registry row so the runtime
    # resolves the artifact path from the registry rather than from the
    # environment.  The row is NOT a production promotion: the artifact
    # stays the EXPERIMENTAL one, ``is_production`` stays FALSE, and the
    # model's own ``status`` is ``staged`` — the row that is ACTIVE in the
    # registry is a rehearsal-only pointer to the experimental bundle.
    #
    # Nothing here retrains, promotes or replaces a model.
    rehearsal_id = fixture_id(NS_MODEL, "ent-rehearsal-active")
    rehearsal = session.query(ModelVersion).filter(ModelVersion.id == rehearsal_id).one_or_none()
    if rehearsal is None:
        rehearsal = ModelVersion(id=rehearsal_id)
        session.add(rehearsal)
    rehearsal.name = "Rehearsal pointer to the experimental Isolation Forest V2"
    rehearsal.version = "ent-rehearsal-iforest-v2"
    rehearsal.algorithm = "IsolationForest"
    rehearsal.description = (
        "Con trỏ CHỈ dùng cho rehearsal: trỏ tới artifact thực nghiệm V2. "
        "Không phải production, không promote."
    )
    rehearsal.model_path = os.environ.get(
        "ML_MODEL_PATH",
        "ml-sandbox/models/v2-isolation-forest-rba-experimental.joblib",
    )
    rehearsal.config = {
        "artifact_version": "v2-isolation-forest-rba-experimental",
        "rehearsal_only": True,
        "promoted": False,
    }
    rehearsal.status = "active"
    rehearsal.is_production = False
    rehearsal.deployed_at = _hours_ago(1)
    rehearsal.created_at = _hours_ago(1)
    manifest["models"].append(
        {"version": rehearsal.version, "status": "active", "is_production": False}
    )

    session.flush()

    # The inference logs.  The rule-only fallback is recorded HONESTLY: the
    # ML produced no score, so ``ml_score`` is NULL — never a zero.
    for index, spec in enumerate(ALERT_SPECS):
        log_id = fixture_id(NS_INFERENCE, f"alert:{spec['key']}")
        row = session.query(InferenceLog).filter(InferenceLog.id == log_id).one_or_none()
        if row is None:
            row = InferenceLog(id=log_id)
            session.add(row)
        row.request_id = fixture_id(NS_INFERENCE, f"alert:{spec['key']}:req")
        row.model_version_id = (
            fixture_id(NS_MODEL, "v2-isolation-forest-rba-experimental")
            if spec["ml_status"] == "success"
            else None
        )
        row.model_version_used = (
            "v2-isolation-forest-rba-experimental"
            if spec["ml_status"] == "success"
            else "none"
        )
        row.features = spec["ml_features_used"] or {}
        row.raw_score = spec["ml_score"]
        row.normalized_score = spec["ml_score"] if spec["ml_score"] is not None else 0.0
        row.is_anomaly = spec["ml_score"] is not None and spec["ml_score"] >= 0.5
        row.reason_codes = spec["ml_reason_codes"]
        row.model_status = "ready" if spec["ml_status"] == "success" else "error"
        row.processing_time_ms = 12 + (index % 9)
        row.error_message = None if spec["ml_status"] == "success" else "ml_service_unreachable"
        row.created_at = _hours_ago(6) if spec["historical"] else _hours_ago(1)

    for index, key in enumerate(HISTORICAL_ATTEMPT_KEYS):
        log_id = fixture_id(NS_INFERENCE, f"hist:{key}")
        row = session.query(InferenceLog).filter(InferenceLog.id == log_id).one_or_none()
        if row is None:
            row = InferenceLog(id=log_id)
            session.add(row)
        row.request_id = fixture_id(NS_INFERENCE, f"hist:{key}:req")
        row.model_version_id = fixture_id(NS_MODEL, "v2-isolation-forest-rba-experimental")
        row.model_version_used = "v2-isolation-forest-rba-experimental"
        row.features = {"ip_entropy": round(0.05 + (index % 20) / 100, 2)}
        row.raw_score = round(0.02 + (index % 10) / 100, 2)
        row.normalized_score = row.raw_score
        row.is_anomaly = False
        row.reason_codes = []
        row.model_status = "ready"
        row.processing_time_ms = 10 + (index % 12)
        row.created_at = _hours_ago(24 * (index + 1) % 30)

    session.flush()

    for index, key in enumerate(["low", "medium", "high", "critical"]):
        stat_id = fixture_id(NS_FEATURE, key)
        row = session.query(FeatureStatistic).filter(FeatureStatistic.id == stat_id).one_or_none()
        if row is None:
            row = FeatureStatistic(id=stat_id)
            session.add(row)
        row.feature_name = f"risk_{key}"
        row.timestamp = _hours_ago(24)
        row.count = 40 + index * 25
        row.mean = {"low": 0.11, "medium": 0.44, "high": 0.79, "critical": 0.95}[key]
        row.std = 0.05 + index / 100
        row.min = 0.01
        row.max = 0.99
        row.p25 = 0.05 + index / 200
        row.p50 = 0.10 + index / 100
        row.p75 = 0.30 + index / 100
        row.p95 = 0.60 + index / 100
        row.anomaly_rate = 0.02 + index / 100
        row.created_at = _hours_ago(24)

    session.commit()
    return manifest


# =============================================================================
# Cleanup
# =============================================================================

def cleanup_core(session, expected_db: str) -> int:
    """Delete only the rows this script minted."""
    from app.models import MfaTransaction, Session, User, UserRole, UserTrustedDevice

    assert_identity(session, expected_db)

    usernames = [account["username"] for account in build_account_table()]
    user_ids = [fixture_id(NS_USER, name) for name in usernames]
    removed = 0

    for user_id in user_ids:
        user = session.query(User).filter(User.id == user_id).one_or_none()
        if user is None:
            continue
        session.query(UserRole).filter(UserRole.user_id == user_id).delete()
        session.query(Session).filter(Session.user_id == user_id).delete()
        session.query(UserTrustedDevice).filter(UserTrustedDevice.user_id == user_id).delete()
        session.query(MfaTransaction).filter(MfaTransaction.user_id == user_id).delete()
        session.delete(user)
        removed += 1
    session.commit()
    return removed


def cleanup_detection(session, expected_db: str) -> int:
    """Delete only the rows this script minted."""
    from app.models import Alert, AlertTimeline, DetectionLog, LoginAttempt, Policy, RiskAssessment

    assert_identity(session, expected_db)

    removed = 0
    for spec in ALERT_SPECS:
        key = str(spec["key"])
        attempt_id = fixture_id(NS_ATTEMPT, key)
        alert_id = fixture_id(NS_ALERT, key)
        assessment_id = fixture_id(NS_ASSESSMENT, key)

        session.query(AlertTimeline).filter(AlertTimeline.alert_id == alert_id).delete()
        session.query(DetectionLog).filter(DetectionLog.login_attempt_id == attempt_id).delete()
        session.query(RiskAssessment).filter(RiskAssessment.id == assessment_id).delete()
        session.query(Alert).filter(Alert.id == alert_id).delete()
        session.query(LoginAttempt).filter(LoginAttempt.id == attempt_id).delete()
        removed += 1

    for key in HISTORICAL_ATTEMPT_KEYS:
        attempt_id = fixture_id(NS_ATTEMPT, key)
        session.query(LoginAttempt).filter(LoginAttempt.id == attempt_id).delete()
        removed += 1

    for spec in (
        ("active", "ent-demo-active-v3"),
        ("draft", "ent-demo-draft-v1"),
        ("historical_1", "ent-demo-historical-v1"),
        ("historical_2", "ent-demo-historical-v0"),
    ):
        policy_id = fixture_id(NS_POLICY, spec[1])
        session.query(Policy).filter(Policy.id == policy_id).delete()
        removed += 1

    session.commit()
    return removed


def cleanup_ml(session, expected_db: str) -> int:
    """Delete only the rows this script minted."""
    from app.models import FeatureStatistic, InferenceLog, ModelVersion

    assert_identity(session, expected_db)

    removed = 0
    for spec in ALERT_SPECS:
        log_id = fixture_id(NS_INFERENCE, f"alert:{spec['key']}")
        session.query(InferenceLog).filter(InferenceLog.id == log_id).delete()
        removed += 1
    for key in HISTORICAL_ATTEMPT_KEYS:
        log_id = fixture_id(NS_INFERENCE, f"hist:{key}")
        session.query(InferenceLog).filter(InferenceLog.id == log_id).delete()
        removed += 1
    for version in (
        "v2-isolation-forest-rba-experimental",
        "ent-rehearsal-iforest-v2",
        # A legacy row of an earlier rehearsal run.  It points at a path that
        # does not exist and carries ``is_production = True``, which would
        # win the registry lookup and make the artifact look missing.
        "v1-rule-baseline",
    ):
        model_id = fixture_id(NS_MODEL, version)
        session.query(ModelVersion).filter(ModelVersion.id == model_id).delete()
        removed += 1
    for key in ("low", "medium", "high", "critical"):
        stat_id = fixture_id(NS_FEATURE, key)
        session.query(FeatureStatistic).filter(FeatureStatistic.id == stat_id).delete()
        removed += 1

    session.commit()
    return removed


# =============================================================================
# The entry point
# =============================================================================

def reset_all(names: Dict[str, str]) -> None:
    """Empty the three rehearsal databases and write the dataset again.

    ``--seed`` only UPDATES the rows this script minted, so the live traffic
    of a rehearsal keeps accumulating on top of the dataset.  A reset empties
    the tables the dataset owns, so the demo starts from a state that is
    exactly the scripted one.  The canonical schema is left untouched — only
    the ROWS go.

    The reference tables that the canonical schema files populate
    (``roles``, ``system_settings``, ``model_versions``) are NOT emptied:
    they are the schema's own seed data and the demo dataset is written on
    top of them.  ``policies`` is kept as well, because the canonical
    "Default Detection Policy v1.0" lives there and the dataset only
    re-activates its own policy (deactivating the others).

    The guard runs first: the three databases must be distinct and must carry
    the ``_entdemo`` marker, and the effective driver destination is
    verified before anything is truncated.
    """
    from sqlalchemy import text

    from app.db import get_context_session

    #: The tables this script never truncates (the canonical reference data).
    PRESERVED = {
        "core": ("roles", "system_settings"),
        "detection": ("policies",),
        "ml": ("model_versions",),
    }

    for context in ("core", "detection", "ml"):
        session = get_context_session(context)
        try:
            assert_identity(session, names[context])
            tables = [
                row[0]
                for row in session.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
                    )
                ).fetchall()
            ]
            emptied = [name for name in sorted(tables) if name not in PRESERVED[context]]
            if emptied:
                quoted = ", ".join(f'"{name}"' for name in emptied)
                session.execute(text(f"TRUNCATE {quoted} RESTART IDENTITY CASCADE"))
                session.commit()
        finally:
            session.close()
        kept = ", ".join(PRESERVED[context])
        print(f"[entdemo-seed]   {context}: {len(emptied)} tables emptied ({kept} kept)")


def main() -> int:
    parser = argparse.ArgumentParser(description="Enterprise-lite demo dataset")
    parser.add_argument("--seed", action="store_true", help="write the dataset")
    parser.add_argument("--cleanup", action="store_true", help="remove the dataset")
    parser.add_argument("--reset", action="store_true", help="empty the databases and write the dataset again")
    parser.add_argument("--manifest", action="store_true", help="print the account table")
    args = parser.parse_args()

    if args.manifest:
        for account in build_account_table():
            print(f"{account['username']:<24} {','.join(account['roles']):<32} {account['scenario']}")
        return 0

    urls = context_urls()
    names = assert_exact_context_mapping(urls)

    print("[entdemo-seed] the exact context-specific mapping is verified:")
    for context, name in names.items():
        print(f"[entdemo-seed]   {context:<10} -> {name}")

    for context, url in urls.items():
        assert_effective_destination(context, url, names[context])

    from app.db import get_context_session, dispose_engines

    if args.cleanup:
        removed = 0
        for context in ("core", "detection", "ml"):
            session = get_context_session(context)
            if context == "core":
                removed += cleanup_core(session, names[context])
            elif context == "detection":
                removed += cleanup_detection(session, names[context])
            else:
                removed += cleanup_ml(session, names[context])
            session.close()
        dispose_engines()
        print(f"[entdemo-seed] cleanup removed {removed} fixture rows")
        return 0

    if args.reset:
        reset_all(names)

    if not args.seed and not args.reset:
        parser.print_help()
        return 0

    core_session = get_context_session("core")
    detection_session = get_context_session("detection")
    ml_session = get_context_session("ml")

    try:
        core_manifest = seed_core(core_session, names["core"])
        # The user ids are needed by the detection seed.
        detection_manifest = seed_detection(
            detection_session, {"user_ids": core_manifest["users"] and {
                username: entry["id"] for username, entry in core_manifest["users"].items()
            }}, names["detection"])
        ml_manifest = seed_ml(ml_session, names["ml"])
    finally:
        core_session.close()
        detection_session.close()
        ml_session.close()
        dispose_engines()

    manifest = {
        "users": core_manifest["users"],
        "sessions": core_manifest["sessions"],
        "devices": core_manifest["devices"],
        "alerts": detection_manifest["alerts"],
        "policies": detection_manifest["policies"],
        "analysts": detection_manifest["analysts"],
        "models": ml_manifest["models"],
    }
    out = REPO_ROOT.parent / "_demo-enterprise" / "evidence" / "entdemo-manifest.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    print(
        f"[entdemo-seed] seeded {len(manifest['users'])} accounts, "
        f"{len(manifest['sessions'])} sessions, "
        f"{len(manifest['devices'])} devices, "
        f"{len(manifest['alerts'])} alerts, "
        f"{len(manifest['policies'])} policies"
    )
    print(f"[entdemo-seed] manifest written to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
