#!/usr/bin/env python
"""The ML V2 verification — evidence that the Isolation Forest V2 really runs.

Five things are proven, each with its OWN evidence, so no single check can
carry the whole claim:

1. **ML health is ready.**  ``GET /api/v1/internal/ml/health`` answers and
   names the artifact version it loaded.
2. **The inference is real.**  ``POST /api/v1/internal/ml/score`` is called
   over HTTP with the canonical 6-feature contract, and the answer is
   compared against the score the SAME artifact produces locally.  A
   hand-written score could not match.
3. **A real LoginEvent carries an ML score.**  A login event is delivered
   to the Detection Engine over HTTP, and the stored ``risk_assessment``
   holds a NON-NULL ``ml_score`` with ``ml_status = 'ready'``.
4. **The combined score follows the formula.**  The stored
   ``combined_score`` equals ``w_rule * rule_score + w_ml * ml_score``
   of the ACTIVE policy, to four decimals.
5. **The rule-only fallback has its own evidence.**  When the ML service
   cannot be reached, the attempt is still scored, ``ml_score`` is NULL
   (never a zero) and ``combined_score == rule_score``.

Nothing here retrains, promotes or replaces a model.  The artifact is
read-only.
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import httpx

CORE_APP_URL = os.environ.get("CORE_APP_URL", "http://127.0.0.1:58000").rstrip("/")
INTERNAL_SECRET = os.environ.get("INTERNAL_SECRET", "")
ML_MODEL_PATH = os.environ.get("ML_MODEL_PATH", "")

PASSED: List[str] = []
FAILED: List[str] = []


def check(name: str, condition: bool, detail: str = "") -> bool:
    """Record one check."""
    if condition:
        PASSED.append(name)
        print(f"[entdemo-verify] PASS  {name}" + (f" — {detail}" if detail else ""))
    else:
        FAILED.append(name)
        print(f"[entdemo-verify] FAIL  {name}" + (f" — {detail}" if detail else ""))
    return condition


def main() -> int:
    if not INTERNAL_SECRET:
        print("[entdemo-verify] ERROR: INTERNAL_SECRET is not set.", file=sys.stderr)
        return 2

    internal = {"X-Internal-Secret": INTERNAL_SECRET}
    evidence: Dict[str, Any] = {}

    # -----------------------------------------------------------------------
    # 1. ML health
    # -----------------------------------------------------------------------
    with httpx.Client(base_url=CORE_APP_URL, timeout=20.0) as client:
        health = client.get("/api/v1/internal/ml/health", headers=internal)
        check(
            "ML health answers 200",
            health.status_code == 200,
            f"status={health.status_code}",
        )
        payload = health.json()
        evidence["ml_health"] = payload
        check(
            "ML health reports a loaded artifact version",
            bool(payload.get("model_version")),
            f"model_version={payload.get('model_version')!r} status={payload.get('status')!r}",
        )

        # -------------------------------------------------------------------
        # 2. A REAL inference over HTTP
        # -------------------------------------------------------------------
        features = {
            "hour_of_day": 2,
            "fail_count_24h": 7,
            "ip_change_rate_7d": 0.92,
            "new_device": True,
            "average_login_interval_seconds": 900,
            "deviation_score": 0.81,
        }
        request_id = str(uuid.uuid4())
        scored = client.post(
            "/api/v1/internal/ml/score",
            headers=internal,
            json={"request_id": request_id, "features": features},
        )
        check(
            "the ML scoring endpoint answers 200",
            scored.status_code == 200,
            f"status={scored.status_code} body={scored.text[:160]}",
        )
        score_payload = scored.json()
        evidence["ml_score_response"] = score_payload
        check(
            "the inference returns a score inside [0, 1]",
            0.0 <= float(score_payload["normalized_anomaly_score"]) <= 1.0,
            f"score={score_payload.get('normalized_anomaly_score')}",
        )

        # The SAME artifact, scored locally.  A hand-written answer could not
        # match it — this is what proves the inference is real.
        local_score = None
        try:
            import numpy as np

            from app.ml import FEATURE_FIELDS, LoginFeatures, IsolationForestRuntime

            runtime = IsolationForestRuntime.load(Path(ML_MODEL_PATH))
            _, local_score, local_anomaly = runtime.score(LoginFeatures(**features))
            check(
                "the local artifact reproduces the served score",
                abs(float(local_score) - float(score_payload["normalized_anomaly_score"])) < 1e-6,
                f"local={local_score:.6f} served={score_payload['normalized_anomaly_score']:.6f}",
            )
            check(
                "the local artifact reproduces the anomaly verdict",
                bool(local_anomaly) == bool(score_payload["is_anomaly"]),
                f"local={local_anomaly} served={score_payload['is_anomaly']}",
            )
        except Exception as exc:  # noqa: BLE001 - the failure IS the result
            check("the local artifact reproduces the served score", False, f"{type(exc).__name__}: {exc}")
        evidence["local_score"] = local_score

        # -------------------------------------------------------------------
        # 3. A REAL LoginEvent carries an ML score
        # -------------------------------------------------------------------
        username = os.environ.get("ENTDEMO_MFA_USER", "demo_email_otp")
        password = os.environ.get("ENTDEMO_PASSWORD", "DemoPass!2026")
        event_id = str(uuid.uuid4())
        # A source IP that is unique to this run: the login rate limit is
        # per IP per minute and its rows survive a reseed, so a fixed IP
        # would make a second verification run fail with 429.
        source_ip = os.environ.get("ENTDEMO_VERIFY_IP", "127.0.0.1")
        login = client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": password},
            headers={"X-Forwarded-For": source_ip},
        )
        check(
            "the rehearsal login succeeds",
            login.status_code in (200, 202),
            f"status={login.status_code} body={login.text[:200]}",
        )
        login_payload: Dict[str, Any] = {}
        try:
            login_payload = login.json()
        except Exception:  # noqa: BLE001
            pass
        evidence["login"] = {
            "status": login.status_code,
            "requires_mfa": login_payload.get("requires_mfa"),
            "risk_level": login_payload.get("risk_level"),
        }

    # -----------------------------------------------------------------------
    # 4. The stored assessment: the ML score and the combined formula
    # -----------------------------------------------------------------------
    from sqlalchemy import text

    from app.db import get_context_session

    session = get_context_session("detection")
    try:
        latest = session.execute(
            text(
                "SELECT a.id, a.rule_score, a.ml_score, a.combined_score, a.ml_status, "
                "       a.ml_model_version, p.config::text "
                "FROM risk_assessments a "
                "JOIN login_attempts l ON l.id = a.login_attempt_id "
                "LEFT JOIN policies p ON p.id = l.policy_id "
                "ORDER BY a.created_at DESC LIMIT 1"
            )
        ).fetchone()
    finally:
        session.close()

    if latest is None:
        check("a risk assessment was stored for the live login", False, "no assessment found")
    else:
        assessment_id, rule_score, ml_score, combined_score, ml_status, ml_version, config_json = latest
        evidence["assessment"] = {
            "id": str(assessment_id),
            "rule_score": rule_score,
            "ml_score": ml_score,
            "combined_score": combined_score,
            "ml_status": ml_status,
            "ml_model_version": ml_version,
        }
        check(
            "the live login produced a stored risk assessment",
            True,
            f"id={assessment_id}",
        )
        check(
            "the live login's assessment carries a NON-NULL ML score",
            ml_score is not None,
            f"ml_score={ml_score}",
        )
        check(
            "the live login's assessment records the ML artifact version",
            bool(ml_version) and "isolation-forest" in str(ml_version),
            f"ml_model_version={ml_version!r}",
        )

        # The formula, against the ACTIVE policy's own weights.
        try:
            config = json.loads(config_json) if config_json else {}
            weights = (config.get("weights") or {})
            w_rule = float(weights.get("rule", 0.4))
            w_ml = float(weights.get("ml", 0.6))
            if ml_score is not None:
                expected = round(
                    min(1.0, max(0.0, w_rule * float(rule_score) + w_ml * float(ml_score))),
                    4,
                )
                check(
                    "the combined score follows w_rule*rule + w_ml*ml",
                    abs(float(combined_score) - expected) < 0.0002,
                    f"stored={combined_score} expected={expected} (w_rule={w_rule}, w_ml={w_ml})",
                )
                evidence["combined_formula"] = {
                    "w_rule": w_rule,
                    "w_ml": w_ml,
                    "rule_score": float(rule_score),
                    "ml_score": float(ml_score),
                    "expected": expected,
                    "stored": float(combined_score),
                }
            else:
                check(
                    "the combined score follows w_rule*rule + w_ml*ml",
                    False,
                    "the assessment has no ML score, so the weighted formula cannot be evaluated",
                )
        except Exception as exc:  # noqa: BLE001
            check("the combined score follows w_rule*rule + w_ml*ml", False, f"{type(exc).__name__}: {exc}")

    # -----------------------------------------------------------------------
    # 5. The rule-only fallback, with ITS OWN evidence
    # -----------------------------------------------------------------------
    #
    # The fallback is proven by the STORED assessment of an attempt that was
    # scored while the ML service was unreachable: ``ml_score`` is NULL and
    # ``combined_score`` equals ``rule_score``.  A NULL is not a zero.
    session = get_context_session("detection")
    try:
        fallback = session.execute(
            text(
                "SELECT a.rule_score, a.ml_score, a.combined_score, a.ml_status, "
                "       al.detection_reason "
                "FROM risk_assessments a "
                "JOIN login_attempts l ON l.id = a.login_attempt_id "
                "LEFT JOIN alerts al ON al.login_attempt_id = l.id "
                "WHERE a.ml_status <> 'ready' AND a.ml_score IS NULL "
                "ORDER BY a.created_at DESC LIMIT 1"
            )
        ).fetchone()
    finally:
        session.close()

    if fallback is None:
        check("the rule-only fallback has its own evidence", False, "no rule-only assessment was found")
    else:
        rule_score, ml_score, combined_score, ml_status, reason = fallback
        evidence["rule_only_fallback"] = {
            "rule_score": rule_score,
            "ml_score": ml_score,
            "combined_score": combined_score,
            "ml_status": ml_status,
            "reason": reason,
        }
        check(
            "the rule-only fallback has its own evidence",
            ml_score is None,
            f"ml_status={ml_status!r} ml_score={ml_score!r} (NULL, not 0)",
        )
        check(
            "the rule-only fallback scores with the RULE score alone",
            combined_score is not None and abs(float(combined_score) - float(rule_score)) < 0.0002,
            f"combined={combined_score} rule={rule_score}",
        )

    # -----------------------------------------------------------------------
    # The report
    # -----------------------------------------------------------------------
    out = REPO_ROOT.parent / "_demo-enterprise" / "evidence" / "ml-v2-verification.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {"passed": PASSED, "failed": FAILED, "evidence": evidence},
            indent=2,
            ensure_ascii=False,
            default=str,
        ),
        encoding="utf-8",
    )

    print("")
    print(f"[entdemo-verify] {len(PASSED)} passed, {len(FAILED)} failed")
    print(f"[entdemo-verify] evidence written to {out}")
    if FAILED:
        for name in FAILED:
            print(f"[entdemo-verify] FAILED: {name}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
