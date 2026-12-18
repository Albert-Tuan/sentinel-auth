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

## 3. Operation identity

The idempotency key is `alert:{alert_id}:action:{operation_id}`, minted by the
client for one logical operation (or by the server for a fresh request).

* Replaying a COMPLETED operation is a no-op (`already_applied`).
* Reusing an id for a DIFFERENT action is a 409.
* An `unknown` (504) outcome keeps the id: the retry converges instead of
  enforcing twice.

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
