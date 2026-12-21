# M16 — 09 — Open Findings and Decisions

## Findings

| ID | Finding | Severity | Disposition |
|---|---|---|---|
| G-1 | No endpoint lists SOC analysts, so assignment needs a UUID typed by hand. | low | pre-existing gap, unchanged by M16 |
| G-9 | No dedicated note route; a note is a `note_added` timeline event. | low | pre-existing gap, unchanged |
| F-1 | `alertQueue` navigation test fails on the untouched baseline (`AbortSignal` under the Node test environment). | low | pre-existing, not introduced by M16 |
| F-2 | The Manager backlog counters treat only `open` as "open" (documented semantics). | info | kept: `acknowledged`/`in_progress`/`pending_review` are work in progress, not untriaged backlog; changing it would alter a documented contract |
| F-3 | The evidence snapshot is required to be frozen, not cryptographically signed. | info | tamper-evidence comes from the immutable record and the server-owned timeline; a signature is out of M16 scope |

## Decisions taken during implementation

| ID | Decision | Rationale |
|---|---|---|
| MD-1 | `POST /resolve` answers 410 rather than being deleted. | an old client gets an explanatory answer, and the route's removal stays visible in the audit trail |
| MD-2 | An `insufficient_evidence` conclusion requires `residual_risk_accepted`. | it closes an alert without asserting an attack or a benign cause; the Manager must say so explicitly |
| MD-3 | No DB trigger for immutability. | the application never updates the record, and a trigger would add a hidden failure mode; the acceptance suite proves the freeze |
| MD-4 | A unique review per investigation is a database constraint, not a service check. | it survives concurrency and any future code path |
| MD-5 | Protective-action execution leases live in `alert_action_operations` with monotonic `claim_token` fencing (Detection: 12 → 13 tables, legacy: 28 → 29). | keeps `alert_timeline` strictly append-only while guaranteeing atomic CAS takeover and stale-worker fencing |

## Rollback

The migration's documented rollback restores the 4-state CHECK and drops
`alert_action_operations` / `alert_reviews` / `alert_investigations`. It is only safe when no governed
alert exists (every closed alert would otherwise lose its review history). The
additive columns on `alerts` are intentionally left in place: dropping them
would destroy an audit trail.
