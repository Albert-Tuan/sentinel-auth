# M16 — 02 — State Machine and RBAC

## 1. The seven states

```
                    ┌──────────────────────────── reopened ◄──────────────┐
                    │                                   ▲                   │
                    ▼                                   │ request           │
   open ──ack──► acknowledged ──start──► in_progress ──submit──► pending_review
                    ▲                       ▲                       │       │
                    │                       │                       │ approve
                    │                       └──── start ────────────┘       │
                    │                                                       ▼
                    │                         resolved / false_positive (terminal)
                    └── (a reopened alert is started again, not acknowledged)
```

| Transition | Actor | Endpoint | Refused when |
|---|---|---|---|
| open → acknowledged | SOC | `POST /acknowledge` | not open (409) |
| (any non-terminal) → assigned | SOC | `POST /assign` | pending_review/terminal (409), inactive analyst (422) |
| acknowledged/reopened → in_progress | assigned SOC | `POST /start-investigation` | not assigned (403), unassigned (409) |
| in_progress → pending_review | assigned SOC | `POST /submit-review` | missing mandatory evidence (422) |
| pending_review → resolved/false_positive | independent Manager | `POST /approve` | stale investigation (409), self-review (403), insufficient without residual risk (422) |
| pending_review → reopened | independent Manager | `POST /request-reinvestigation` | stale (409), self-review (403), no reason (422) |

`resolved` and `false_positive` are terminal. `reopened` is not: it continues to
`in_progress`.

## 2. Role matrix

| Capability | SOC_ANALYST | SECURITY_MANAGER | SECURITY_ADMIN | USER |
|---|---|---|---|---|
| read alerts/evidence/timeline | ✔ | ✔ | ✘ | ✘ |
| acknowledge / assign | ✔ | ✘ | ✘ | ✘ |
| start / submit investigation | ✔ (assigned) | ✘ | ✘ | ✘ |
| protective action | ✔ | ✘ | ✘ | ✘ |
| add note | ✔ | ✘ | ✘ | ✘ |
| approve / request reinvestigation | ✘ | ✔ (independent) | ✘ | ✘ |
| read investigations / reviews | ✔ | ✔ | ✘ | ✘ |

The Manager is READ/REVIEW (D01): it can read everything and decide, but it
owns no SOC mutation. `SECURITY_ADMIN` is NOT a SOC or alert-review role and
receives `403` on every alert endpoint (including `investigations` and
`reviews`), matching `app/alerts.py` and `frontend/src/app/router/policy.ts`.

## 3. Ownership

An investigation belongs to the ASSIGNED SOC analyst. Any other SOC analyst
gets a 403 from `start-investigation` and `submit-review`. Reassignment while
`pending_review` is refused (409): the submitted round is frozen.
