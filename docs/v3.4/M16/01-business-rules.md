# M16 — 01 — Business Rules (D01–D11)

| Rule | Statement | Where it is enforced |
|---|---|---|
| **D01** | The Manager is a READ/REVIEW role. It performs no SOC operation. | `require_roles` on every SOC route; frontend renders no SOC control for the Manager |
| **D02** | Alert lifecycle is explicit and typed. | `chk_alerts_status`, `app/alert_governance.py` transitions |
| **D03** | Separation of duties with independent actor identities (UUIDs). | `_review_guard` refuses submitter/assignee; unique `investigation_id` on reviews |
| **D04** | Every NEW alert closure requires a Manager review. | `POST /resolve` answers 410; only `approve` closes |
| **D05** | Protective actions remain IMMEDIATE (REQUIRE_MFA, REVOKE_SESSIONS, FORCE_LOGOUT, LOCK_USER). They are never blocked by a pending review. | `request_security_action` has no lifecycle gate; proved in INV-17 |
| **D06** | Investigation records are immutable and per-round. | `uq_alert_investigations_round`; no update route |
| **D07** | A reinvestigation requires a reason and a NEW round. | `request_reinvestigation(reason=…)`; 422 without one |
| **D08** | Enforcement has explicit, typed outcomes; a timeout is never "not enforced". | `ActionOutcome` (`applied/refused/failed/unknown`) |
| **D09** | Existing read permissions are unchanged. | read routes keep `SOC_ANALYST` + `SECURITY_MANAGER` |
| **D10** | Every governance event is written to the timeline by the server. | `_timeline` with the authenticated actor |
| **D11** | The Last Active Admin protection remains enforced. | Core refusal propagates as a 409, never as success |

## The separation of duties, precisely

The Manager who reviews an investigation must be a DIFFERENT person from:

* the SOC analyst who submitted it (`submitted_by_user_id`);
* the SOC analyst who owned it (`assigned_soc_id`).

The comparison uses durable ACCOUNT identities, not role names: a user who was
the submitter and later gained `SECURITY_MANAGER` is still refused.

## The re-entry rule

`reopened` is NOT a resumption of the old investigation. It requires a new
`start-investigation`, which creates round `n+1`. The old record stays exactly
as submitted, and approving it afterwards is a 409 (stale).
