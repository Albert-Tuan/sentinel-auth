"""
Shared internal-service HTTP client.

The Detection context calls back into the Core context over the canonical
service boundary documented in
``docs/assignments/CONTRACT_CORE_DETECTION.md`` section C:

    POST /api/v1/internal/actions

Detection must NOT reach into the Core database directly.  ``login_attempts``
and ``alerts`` live in ``sentinel_detection``; the enforced state
(``users.detection_mfa_once``, ``users.status``, revoked ``sessions``) lives
in ``sentinel_core``.  When the monolith runs both contexts in one process
it is still tempting to shortcut the boundary with a second database
session - that would reintroduce exactly the cross-database coupling this
architecture is built to prevent, and it would break the moment Detection is
split into its own service.

This module is the single place where that call is made, so the timeout,
error handling and payload shape are defined once.

Error semantics (preserved from the previous in-module implementation)
----------------------------------------------------------------------
* A missing/unconfigured internal secret -> the action is NOT enforced and
  the failure is logged.
* A transport error (Core unreachable) -> the action is NOT enforced and
  the failure is logged.  M16 distinguishes a request that was never
  delivered (definitive failure) from one that may have been committed but
  whose answer was lost (unknown outcome).
* A rejected action (HTTP >= 400) -> the action is NOT enforced and the
  rejection is logged.
* A successful call -> the action IS enforced.

In every failure case the caller is told the action was not enforced, so it
can record that fact instead of pretending the enforcement happened.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Any, Dict, Optional
from uuid import UUID

import httpx

from app.internal_auth import get_internal_secret, InternalAuthConfigurationError

logger = logging.getLogger(__name__)

#: Callback into Core App to enforce a protective action. Kept short: the
#: scoring endpoint must not be held open waiting on an auth service.
ACTION_ENFORCE_TIMEOUT_SECONDS = 3.0

#: The response header Core sets on a business refusal.
#:
#: It carries the stable, machine-readable reason — for example
#: ``LAST_ACTIVE_ADMIN``.
REFUSAL_REASON_HEADER = "X-Sentinel-Refusal-Reason"


def _read_refusal_detail(response) -> Optional[str]:
    """Read the human-readable refusal message out of a Core error body.

    Only a plain string ``detail`` is used, and only when it is short
    enough to be a message rather than a payload.  Anything else is
    discarded: the refusal reason travels in the header, and the detail is
    only there so the SOC analyst is told what happened.
    """
    try:
        body = response.json()
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    detail = body.get("detail")
    if isinstance(detail, str) and 0 < len(detail) <= 200:
        return detail
    return None


class ActionOutcome:
    """The full result of a Core action call.

    ``response`` holds the decoded Core body when the action WAS enforced.
    ``error`` describes why it was not, and is ``None`` on success.  The
    boolean ``enforced`` is the single question callers usually need.

    M14 Final Gate (FG-02, D11): a Core **refusal** — an HTTP 409 caused by
    the Last Active Admin guard — is a *definitive business answer*, not an
    unknown outcome.  It is therefore distinguished from a transport
    failure:

    * ``refused`` is True and ``refusal_reason`` carries the stable reason
      (for example ``LAST_ACTIVE_ADMIN``);
    * ``enforced`` stays False, because the action was NOT applied.
    """

    def __init__(
        self,
        response: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
        status_code: Optional[int] = None,
        refusal_reason: Optional[str] = None,
        refusal_detail: Optional[str] = None,
        uncertain: bool = False,
    ):
        self.response = response
        self.error = error
        self.status_code = status_code
        self.refusal_reason = refusal_reason
        self.refusal_detail = refusal_detail
        self._uncertain = uncertain

    @property
    def enforced(self) -> bool:
        """True when Core accepted and applied the action."""
        return self.response is not None

    @property
    def refused(self) -> bool:
        """True when Core answered with a DEFINITIVE business refusal.

        A refusal is not an unknown outcome: Core understood the request and
        rejected it on business grounds.  The caller must report it as a
        refusal — never as "applied", and never as a network failure.
        """
        return self.refusal_reason is not None

    @property
    def unknown(self) -> bool:
        """True when the enforcement outcome could NOT be established.

        M16: a timeout (or a connection dropped mid-flight) does not prove
        that Core failed to apply the action — the request may have been
        received and committed.  The caller records it as UNKNOWN and keeps
        the operation identity so a retry converges.
        """
        return self._uncertain and not self.enforced and not self.refused

    def __bool__(self) -> bool:
        return self.enforced


def core_app_url() -> str:
    """Base URL of the Core App, without trailing slash.

    The Detection Engine calls back into Core App to enforce protective
    actions; the address is not hardcoded so tests and deployments can
    point it elsewhere.
    """
    return os.getenv("CORE_APP_URL", "http://localhost:8000").rstrip("/")


async def enforce_action_in_core_detailed(
    action: str,
    target_user_id: UUID,
    reason: str,
    *,
    idempotency_key: Optional[str] = None,
    alert_id: Optional[UUID] = None,
    severity: Optional[str] = None,
    detected_at: Optional[datetime] = None,
    timeout: float = ACTION_ENFORCE_TIMEOUT_SECONDS,
) -> ActionOutcome:
    """Ask the Core context to enforce a protective action.

    Returns an :class:`ActionOutcome` that says whether the action was
    enforced and, when it was not, why.

    The idempotency key is what makes a retry safe: Core records it in its
    audit log, so re-delivering the same key reports ``already_applied``
    instead of executing the action twice.
    """
    payload: Dict[str, Any] = {
        "action": action,
        "target_user_id": str(target_user_id),
        "reason": reason,
    }
    if idempotency_key is not None:
        payload["idempotency_key"] = idempotency_key
    if alert_id is not None:
        payload["alert_id"] = str(alert_id)
    if severity is not None:
        payload["severity"] = severity
    if detected_at is not None:
        payload["detected_at"] = detected_at.isoformat()

    try:
        headers = {"X-Internal-Secret": get_internal_secret()}
    except InternalAuthConfigurationError:
        logger.warning(
            "internal secret not configured, action %s not enforced for user %s",
            action, target_user_id,
        )
        return ActionOutcome(error="internal_auth_not_configured")

    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                f"{core_app_url()}/api/v1/internal/actions",
                json=payload,
                headers=headers,
            )
    except httpx.HTTPError as exc:
        # M16: distinguish "never delivered" from "delivered, answer lost".
        # A connect error means the request never reached Core, so the action
        # was definitively not applied.  A timeout / read error after the
        # request was sent does NOT prove that: Core may have committed it.
        uncertain = isinstance(
            exc, (httpx.TimeoutException, httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError)
        ) and not isinstance(exc, httpx.ConnectTimeout)
        logger.warning(
            "core-app unreachable (%s), action %s for user %s: outcome %s: %s",
            exc.__class__.__name__, action, target_user_id,
            "unknown" if uncertain else "not applied", exc,
        )
        return ActionOutcome(
            error=f"core_unreachable:{exc.__class__.__name__}",
            uncertain=uncertain,
        )

    if response.status_code >= 400:
        # M14 Final Gate (FG-02, D11): a 409 from Core is a DEFINITIVE
        # business refusal, not an unknown outcome.  It must be reported as
        # a refusal — never as "applied", never as "already applied", and
        # never conflated with a timeout or a connection failure.
        #
        # The refusal reason is read from the header Core sets on a
        # Last Active Admin refusal, and the human-readable detail is read
        # from the body so the SOC analyst is told WHY the request was
        # turned down.
        refusal_reason = response.headers.get(REFUSAL_REASON_HEADER)
        refusal_detail = _read_refusal_detail(response)
        if refusal_reason is not None:
            logger.warning(
                "core-app refused action %s for user %s: HTTP %s (%s)",
                action, target_user_id, response.status_code, refusal_reason,
            )
            return ActionOutcome(
                error=f"core_refused_{refusal_reason}",
                status_code=response.status_code,
                refusal_reason=refusal_reason,
                refusal_detail=refusal_detail,
            )

        logger.warning(
            "core-app rejected action %s for user %s: HTTP %s",
            action, target_user_id, response.status_code,
        )
        return ActionOutcome(
            error=f"core_http_{response.status_code}",
            status_code=response.status_code,
        )

    try:
        body = response.json()
    except ValueError:
        body = {}

    if not isinstance(body, dict):
        body = {}

    logger.info("enforced %s in core-app for user %s", action, target_user_id)
    return ActionOutcome(response=body, status_code=response.status_code)


async def enforce_action_in_core(
    action: str,
    target_user_id: UUID,
    reason: str,
    *,
    idempotency_key: Optional[str] = None,
    alert_id: Optional[UUID] = None,
    severity: Optional[str] = None,
    detected_at: Optional[datetime] = None,
    timeout: float = ACTION_ENFORCE_TIMEOUT_SECONDS,
) -> Optional[Dict[str, Any]]:
    """Ask the Core context to enforce a protective action.

    Returns the decoded Core response on success, or ``None`` when the
    action was not enforced (secret missing, Core unreachable, or Core
    rejected the request).
    """
    outcome = await enforce_action_in_core_detailed(
        action,
        target_user_id,
        reason,
        idempotency_key=idempotency_key,
        alert_id=alert_id,
        severity=severity,
        detected_at=detected_at,
        timeout=timeout,
    )
    return outcome.response
