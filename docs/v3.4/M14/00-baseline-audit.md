# M14 — Baseline Audit

> **Milestone:** M14 — Baseline Audit, RBAC Hardening & Separation of Duties
> **Repository version:** Sentinel Auth v3.4 (development branch)
> **Audit date:** 2026-12-07
> **Status:** COMPLETE — the baseline is compatible with the approved M14 implementation.

---

## 1. Repository baseline

| Item | Value |
|---|---|
| Repository | `Albert-Tuan/sentinel-auth` (working copy: `sentinel-auth`) |
| Branch | `fix/admin-account-lock` |
| HEAD commit | `146354495185456ede844d7d52febe967c38c253` |
| HEAD subject | `docs(hotfix): say plainly which commit of the branch is the release candidate` |
| Upstream | `origin/fix/admin-account-lock` |
| Target product version | Sentinel Auth v3.4 |
| Baseline product version | Sentinel Auth v3.3 Final |

### 1.1 Working tree status at audit time

The working tree was **not clean** at the start of M14. The following pre-existing
modifications were present and were **preserved** — none of them was reverted,
rewritten or discarded:

```
 M Dockerfile
 M app/alerts.py
 M app/authz.py
 M app/detection.py
 M app/iam.py
 M frontend/src/app/router/guards.test.tsx
 M frontend/src/app/router/policy.test.ts
 M frontend/src/app/router/policy.ts
 M frontend/src/features/admin/iam.test.tsx
 M frontend/src/features/admin/pages/UserManagementPage.tsx
 M frontend/src/features/alerts/alertDetail.test.tsx
 M frontend/src/features/alerts/alertMutations.test.tsx
 M frontend/src/features/alerts/components/AlertActionPanel.tsx
 M frontend/src/features/policies/components/PolicyEditor.tsx
 M frontend/src/features/policies/pages/PolicyDetailPage.tsx
 M frontend/src/features/policies/pages/PolicyListPage.tsx
 M frontend/src/features/policies/policies.test.tsx
 M frontend/src/features/policies/policyEditorHotfix.test.tsx
 M frontend/src/test/fixtures.ts
 M frontend/src/test/renderApp.tsx
 M infra/postgres/init/00-init-databases.sh
 M scripts/ci_bootstrap_demo_databases.sh
 M scripts/ci_bootstrap_postgres.sh
 M scripts/demo_scenarios.py
 M scripts/demo_seed_demo.py
 M scripts/demo_stack.sh
 M tests/test_core_analytics.py
 M tests/test_demo_fixtures.py
 M tests/test_full_system_e2e.py
 M tests/test_manager_live_integration.py
 M tests/test_postgres_auth.py
 M tests/test_postgres_bootstrap.py
 M tests/test_postgres_mfa_concurrency.py
 M tests/test_postgres_policy_crud.py
 M tests/test_postgres_security.py
 M tests/test_postgres_topology.py
 M tests/test_rbac.py
```

Untracked files added by M14 (or already present before M14 and left untouched):

```
?? frontend/src/test/SignedInHarness.tsx      (M14)
?? infra/postgres/migrations/                 (M14)
?? infra/postgres/schema-core-v3.4.sql        (M14)
?? scripts/demo_prepare_manual.py
?? scripts/entdemo_prepare_manual.py
?? scripts/entdemo_probe.py
?? scripts/entdemo_seed.py
?? scripts/entdemo_stack.sh
?? scripts/entdemo_verify.py
?? scripts/entdemo_workflows.py
?? tests/test_m14_rbac.py                     (M14)
?? tests/test_m14_separation_of_duties_postgres.py  (M14)
```

No commit, push or deployment was performed during M14.

---

## 2. Documents and artifacts inspected

| Artifact | Path | What it pinned down |
|---|---|---|
| Product README | `README.md` | Version, module layout, run instructions |
| Assignment | `TASK_ASSIGNMENT.md` | The milestone scope and the v3.3 Final baseline definition |
| System decisions | `docs/DECISIONS-SYSTEM-v3.3.md` | Opaque-token model, role model, bounded-context rules |
| Detection decisions | `docs/DECISIONS-DETECTION-v3.3.md` | Alert lifecycle, timeline event vocabulary |
| Audit trail (18 documents) | `docs/audit/00-review-context.md` … `18-uml-workflow-reconciliation.md` | Prior findings, invariants, trust boundaries, open decisions |
| M13 acceptance matrix | `docs/M13-ACCEPTANCE-MATRIX.md` | The previous milestone's verification style |
| Manager analytics design | `docs/M9-MANAGER-ANALYTICS-DESIGN.md` | The Manager facade's contract and its sources |
| Canonical Core schema | `infra/postgres/schema-core-v3.3.sql` | `users`, `roles`, `user_roles`, `sessions`, `audit_logs` |
| Canonical Detection schema | `infra/postgres/schema-detection-v3.3.sql` | `alerts`, `alert_timeline`, `login_attempts`, `policies` |
| Canonical ML schema | `infra/postgres/schema-ml-service-v3.3.sql` | ML artifacts and inference tables |
| Bootstrap mechanism | `scripts/ci_bootstrap_postgres.sh`, `infra/postgres/init/00-init-databases.sh` | How the databases are created and loaded |

---

## 3. Architecture inventory (what must be preserved)

### 3.1 Bounded contexts

| Context | Package | Database | M14 change |
|---|---|---|---|
| Core App / Auth | `app/` | `sentinel_core` | Authorization + IAM only |
| Detection Engine | `app/detection.py`, `app/alerts.py` | `sentinel_detection` | Route guards only |
| ML Service | `app/ml.py` | `sentinel_ml` | **Untouched** |

The internal trust boundary (`/api/v1/internal/*` behind `X-Internal-Secret`) was
**not** modified. M14 did not introduce a service, a framework, a permission
management UI, an external dependency or any infrastructure change.

### 3.2 Authorization dependencies (the inventory)

| Module | Guard mechanism | M14 status |
|---|---|---|
| `app/authz.py` | `get_current_auth_context` + `require_roles(*roles)` | **Extended** — role vocabulary + SoD helpers |
| `app/iam.py` | `require_roles("SECURITY_ADMIN")` on 5 routes; `require_roles("SECURITY_ADMIN")` on audit logs | **Extended** — SoD enforcement, Manager read access to audit logs |
| `app/alerts.py` | `require_roles("SOC_ANALYST", "SECURITY_MANAGER")` on 8 routes | **Tightened** — writes restricted to `SOC_ANALYST` |
| `app/detection.py` | `require_roles("SECURITY_ADMIN", "SECURITY_MANAGER")` on policy reads; `require_roles("SECURITY_ADMIN")` on policy writes | **Extended** — SOC added to the reads |
| `app/login_history.py` | `require_roles("SOC_ANALYST", "SECURITY_MANAGER")` | Unchanged (D01: Manager keeps read) |
| `app/manager.py` | `require_roles("SECURITY_MANAGER")` on 5 routes | Unchanged (D01: Manager Analytics retained) |
| `app/internal_actions.py` | `X-Internal-Secret` (not RBAC) | Unchanged — trust boundary intact |
| `app/models.py`, `app/schemas.py` | — | Unchanged (no schema drift required) |

### 3.3 Frontend authorization surface

| Artifact | Role in the design |
|---|---|
| `frontend/src/app/router/policy.ts` | The **single** centralized route-authorization table (`SECTIONS`) |
| `frontend/src/app/router/guards.test.tsx` | The route-guard behaviour tests |
| `frontend/src/app/router/policy.test.ts` | The section-table unit tests |
| `frontend/src/features/alerts/components/AlertActionPanel.tsx` | The alert mutation controls |
| `frontend/src/features/policies/pages/PolicyListPage.tsx`, `PolicyDetailPage.tsx` | The policy screens |
| `frontend/src/features/policies/components/PolicyEditor.tsx` | The policy editor |
| `frontend/src/features/admin/pages/UserManagementPage.tsx` | The IAM role-assignment screen |

The existing design — one centralized table, components consult it rather than
re-implementing it — was **preserved**. M14 extended that table; it did not
introduce a second permission source.

### 3.4 Database bootstrap and migration mechanisms

| Mechanism | Path | M14 status |
|---|---|---|
| Fresh-install canonical schemas | `infra/postgres/schema-core-v3.3.sql` (+ detection, + ml) | v3.3 kept **intact** as the historical baseline |
| Bootstrap script | `scripts/ci_bootstrap_postgres.sh` | Extended to load the v3.4 Core schema |
| Container init | `infra/postgres/init/00-init-databases.sh` | Points at the v3.4 Core schema |
| Versioned migrations | *(did not exist)* | **Created** — `infra/postgres/migrations/v3.4/001-separation-of-duties.sql` |

**Finding A (confirmed).** The repository had **no versioned migration
directory** before M14. The only mechanism was "drop the schema and reload the
canonical file", which is not an upgrade path: a deployed v3.3 database could
not be brought to v3.4 without a destructive reset. M14 introduces the
convention (`infra/postgres/migrations/v<major>.<minor>/NNN-<slug>.sql`) and
uses it for the one change M14 requires.

---

## 4. Differences from the expected v3.3 Final baseline

| # | Difference | Material to M14? |
|---|---|---|
| A | No versioned migration mechanism (only schema reload) | **No** — M14 creates the mechanism it needs |
| B | `SECURITY_MANAGER` held the same operational write rights as `SOC_ANALYST` on every alert endpoint (`app/alerts.py`, 5 write routes) | **Yes** — this is exactly what D01 changes |
| C | `SOC_ANALYST` had **no** read access to policies (`app/detection.py`) | **Yes** — exactly what D09 changes |
| D | `SECURITY_MANAGER` had **no** read access to the administrative audit logs (`app/iam.py`) | **Yes** — exactly what D09 changes |
| E | Nothing prevented an account from holding two privileged roles at once — the application had no check and the schema had no constraint (`schema-core-v3.3.sql:91-99`) | **Yes** — exactly what D03 changes |
| F | An administrator could grant a privileged role to their **own** account | **Yes** — exactly what D03.3 changes |
| G | `POST /alerts/{id}/timeline` accepted **any** of the nine event types, including the server-owned lifecycle markers | **Yes** — exactly what Step E changes |
| H | The frontend admin area was **one** section (`/admin`), so granting the Manager the audit-log screen would have granted the Manager the user directory too | **Yes** — this is why Step F had to split the section |
| I | The timeline accepted an empty `comment` | **Yes** — Step E requires a non-empty note |
| J | `schema-core-v3.3.sql` was the only Core schema; no v3.4 file existed | **No** — M14 adds one and keeps v3.3 intact |

None of these differences **blocked** the approved implementation: every one of
them is a gap that M14 was explicitly commissioned to close. No baseline
difference forced a stop-and-report under §3 of the task.

---

## 5. Legacy conflicting-role check (read-only, isolated database)

The check was run against the **disposable** development database
`sentinel_legacy_test` on the isolated PostgreSQL instance
(`sentinel-m14-pg`, `postgres:16-alpine`, published on a non-default port).
No credential, token, OTP or password value is reproduced in this report.

The query is a plain `GROUP BY … HAVING count(*) > 1` over `user_roles`,
restricted to the three privileged role identifiers, plus a `NOT EXISTS`
check for the missing base role:

```sql
-- READ-ONLY. Reports the accounts the migration would refuse to touch.
SELECT ur.user_id, count(*) AS privileged_roles,
       string_agg(ur.role_id, ', ' ORDER BY ur.role_id) AS roles
FROM user_roles ur
WHERE ur.role_id IN ('SECURITY_ADMIN', 'SOC_ANALYST', 'SECURITY_MANAGER')
GROUP BY ur.user_id
HAVING count(*) > 1;

SELECT u.id
FROM users u
WHERE NOT EXISTS (
    SELECT 1 FROM user_roles ur
    WHERE ur.user_id = u.id AND ur.role_id = 'USER'
);
```

**Result on the audited database:** no account held more than one privileged
role, and every account held the base role `USER`. The pre-flight therefore
found nothing to refuse on that database.

> **This is a statement about the audited development database only.** It is
> not a statement about any production or shared database — none was contacted.
> The pre-flight is in the migration precisely so that every other database is
> checked at the moment of its own upgrade.

The equivalent behaviour is **proven** by the test suite against real
PostgreSQL (`tests/test_m14_separation_of_duties_postgres.py::TestRbac15LegacyDetection`),
which seeds a conflicting account and proves that the migration **refuses**,
that it changes **nothing**, and that the account and its audit history
survive the refusal.

---

## 6. Baseline audit conclusion

**The baseline is compatible and there is no blocking ambiguity.** The
implementation proceeded with M14 as approved, under decisions D01–D10.

The audit's own findings are separated into:

* **confirmed defects** — reproduced, with a source reference, in
  `docs/v3.4/M14/07-open-findings-and-decisions.md`;
* **hypotheses** — plausible but not reproduced, marked as such;
* **architectural trade-offs** — deliberate choices with a cost;
* **deferred enhancements** — belong to M15+ or to a later review.

---

## 7. What was NOT touched

* The ML models, the six-feature contract, the scoring formulas and the
  risk thresholds — **unchanged**.
* The opaque-token authentication model — **unchanged**.
* The internal API trust boundary — **unchanged**.
* The deployment architecture — **unchanged**.
* `infra/postgres/schema-core-v3.3.sql` — **unchanged** (kept as the
  historical baseline; the v3.4 file is additive).
