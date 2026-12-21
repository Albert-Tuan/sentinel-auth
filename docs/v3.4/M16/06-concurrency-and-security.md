# M16 — 06 — Concurrency and Security

## 1. Transaction boundaries

Every lifecycle mutation takes a row lock on the alert first
(`SELECT … FOR UPDATE` via `lock_alert`), then validates the CURRENT state,
writes, and commits. Two competing requests are therefore serialized: the
loser re-reads the committed state and is refused (409) instead of overwriting.

A protective action is the deliberate exception: the Detection row lock is
**not** held across the Core HTTP call, so a slow Core cannot block the
lifecycle. The action's idempotency is carried by `operation_id`, not by the
lock.

## 2. The concurrency matrix (`tests/test_m16_concurrency_acceptance.py`)

Real PostgreSQL, real service functions, two connections, a barrier for
deterministic interleaving:

| Scenario | Expected |
|---|---|
| two competing assignments | one final assignee, no lost update |
| reassignment vs submission | either the submission wins (reassign refused) or the reassignment wins (submit refused); never invalid ownership |
| duplicate concurrent submission | exactly one investigation, one `pending_review` |
| approval vs request-reinvestigation | exactly one review, one terminal decision |
| two concurrent Manager approvals | one review row |
| stale investigation after reopening | 409 |
| failure during submission | no partial investigation, status unchanged |
| failure during closure | no false review, status `pending_review` |
| history across rounds | round 1 unchanged when round 2 is submitted |

## 3. Operation identity, lease & fencing token (M16-R3)

Mutable claim ownership lives in `alert_action_operations` (Detection DB),
separating execution leases from the append-only `alert_timeline` audit trail:

1. **Phase 1 (Atomic Claim):** inserts `(alert_id, operation_id)` with
   `state = 'in_progress'`, `claim_token = 1`, `owner_id`, and
   `lease_expires_at` (TTL). For `unknown` or expired `in_progress` leases,
   acquires ownership via Compare-And-Swap (`UPDATE ... SET claim_token =
   claim_token + 1 ... WHERE state = 'unknown' OR (state = 'in_progress' AND
   lease_expires_at <= now)`). Only SQLSTATE `23505` on the exact unique
   constraints (`uq_alert_action_operations_key` /
   `uq_alert_timeline_operation`) is treated as a duplicate registration; any
   other `IntegrityError` rolls back, writes no attempt, skips Core, and returns
   a safe 500. Phase 1 commits and releases all DB locks before Phase 2.
2. **Phase 2 (Core HTTP Call):** calls Core with
   `idempotency_key = alert:{alert_id}:action:{operation_id}` and NO Detection
   row lock held.
3. **Phase 3 (Fenced Finalize):** updates conditionally
   `WHERE claim_token = :token AND owner_id = :owner AND state = 'in_progress'`.
   If `rowcount == 0` (stale/zombie worker whose lease expired and was taken
   over), it writes NO timeline event, never regresses a terminal state back to
   `unknown`, and returns the authoritative state.

* Replaying a COMPLETED operation is a no-op (`already_applied`, `deduplicated`).
* Reusing an id for a DIFFERENT action/target is a `409 operation_conflict`.
* Replaying a REFUSED operation returns `409 refused` and preserves
  `X-Sentinel-Refusal-Reason` (e.g. `LAST_ACTIVE_ADMIN`).
* An active lease returns `409 in_progress`; a lost response (`504 unknown`)
  keeps the id so the retry converges instead of enforcing twice.

## 4. Enforcement outcomes

`ActionOutcome` never collapses uncertainty into failure:

* `applied` — Core confirmed;
* `refused` — Core's definitive business refusal (409, e.g. D11);
* `failed` — a definitive failure (502);
* `unknown` — transport error or timeout (504): Core may have applied it.

## 5. Self-review

`_review_guard` refuses when the reviewer is the submitter OR the assignee,
using durable account UUIDs. It is enforced in the service, not only in the UI.

## 6. D11

The last-active-admin refusal is Core's. Detection propagates the 409 with the
refusal reason header and records an `action_refused` event; it never records
an `action_applied`.
