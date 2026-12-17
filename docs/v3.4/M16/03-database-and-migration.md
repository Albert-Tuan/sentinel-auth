# M16 — 03 — Database and Migration

## 1. New tables (Detection schema)

### `alert_investigations`

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `alert_id` | UUID NOT NULL FK → `alerts.id` ON DELETE CASCADE | |
| `round_number` | INT NOT NULL CHECK > 0 | `UNIQUE (alert_id, round_number)` |
| `soc_analyst_id` | UUID NOT NULL | the investigating SOC (a users.id reference) |
| `assigned_soc_id` | UUID NOT NULL | the assignee at submission time |
| `submitted_by_user_id` | UUID NOT NULL | the authentic submitter |
| `subject_user_id` | UUID NULL | the account the alert is about |
| `subject_username` | TEXT NULL | snapshot |
| `summary` | TEXT NOT NULL CHECK `length(trim(summary)) > 0` | |
| `reasoning` | TEXT NOT NULL CHECK `length(trim(reasoning)) > 0` | |
| `evidence_snapshot` | JSONB | frozen at submission |
| `actions_taken` | JSONB | frozen at submission |
| `no_action_rationale` | TEXT NULL | required when no action was taken |
| `proposed_conclusion` | TEXT NOT NULL CHECK IN (confirmed_attack, false_positive, insufficient_evidence) | |
| `submitted_at` | TIMESTAMPTZ NOT NULL | |
| `created_at` | TIMESTAMPTZ NOT NULL | |

### `alert_reviews`

| Column | Type | Notes |
|---|---|---|
| `id` | UUID PK | |
| `investigation_id` | UUID NOT NULL FK → `alert_investigations.id` | `UNIQUE` (one review per investigation) |
| `alert_id` | UUID NOT NULL FK → `alerts.id` | |
| `reviewed_by_user_id` | UUID NOT NULL | the Manager |
| `decision` | TEXT NOT NULL CHECK IN (approved, request_reinvestigation) | |
| `approved_conclusion` | TEXT NULL | set on approval |
| `review_comment` | TEXT NULL | the Manager's reason |
| `residual_risk_accepted` | BOOLEAN NOT NULL DEFAULT FALSE | required for insufficient_evidence |
| `reviewed_at` | TIMESTAMPTZ NOT NULL | |
| `created_at` | TIMESTAMPTZ NOT NULL | |

## 2. Altered tables

`alerts` gains `current_investigation_id` (FK), `investigation_round`,
`closed_by_manager_id`, `closed_at`.

`alert_timeline` gains `investigation_id`, `review_id`, `operation_id`, and the
event types `investigation_started`, `investigation_submitted`,
`investigation_approved`, `reinvestigation_requested`, `action_attempted`,
`action_applied`, `action_refused`, `action_unknown`.

## 3. Migration

`infra/postgres/migrations/v3.4/003-alert-investigation-governance.sql`

* idempotent (`IF NOT EXISTS`, guarded constraint replacement);
* renames the historical default-named CHECKs to the canonical `chk_*` names so
  an upgraded database equals a fresh install;
* pre-flight and post-flight verification blocks;
* a documented rollback that is only safe once no governed alert exists.

## 4. Immutability

Immutability of a submitted investigation is enforced by the SERVICE layer (no
update route; the review path never rewrites the record) and by the
`UNIQUE (investigation_id)` review constraint. No database trigger is installed:
the application never issues an UPDATE against the investigation tables, and the
acceptance suite proves the submitted snapshot is frozen.
