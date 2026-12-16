# M15 — 07 — Test Report

> **Milestone:** M15 (R1) — Policy Governance, Independent Approval and Controlled Activation
> **Branch:** `feature/v3.4-m15-policy-governance` (base `dev` @ `22546b1`)
> **Date:** 2026-12-16 (M15-R1 corrections)
> **Scope:** the tests that were executed for this milestone, the exact node
> ids, the environment each one ran in, and its real result.

---

## 0. Why this document was rewritten (M15-R1)

The previous version claimed T1–T20 coverage without mapping the scenarios
to executed tests. The M15-R1 review found that the PostgreSQL module had
six test functions, and that T5 could pass when **neither** activation
succeeded.

This version keeps the original acceptance meanings (POL-01 … POL-20, T1 …
T20) and maps each one to an exact node id and an environment. **An
unexecuted or incomplete test is never described as passed.**

The environments are distinguished explicitly:

| Tag | Meaning |
|---|---|
| **STATIC** | reads source or SQL text; executes no behaviour |
| **SQLITE** | the API/SQLite unit metadata through the TestClient |
| **PG-CONSTRAINT** | a real PostgreSQL database, database-level invariants |
| **PG-PRODUCTION** | a real PostgreSQL database, the production service functions on independent connections and real transactions |
| **PG-MIGRATION** | a real PostgreSQL database, the real migration file executed |
| **HTTP** | a real HTTP server |
| **BROWSER** | real Chromium through Playwright |

---

## 1. Summary of executed results (this branch, this machine)

| Layer | Command | Result |
|---|---|---|
| Backend M15 acceptance (SQLITE) | `pytest -q tests/test_m15_policy_governance.py` | **24 passed** |
| Backend M15 concurrency (PG-PRODUCTION) | `pytest -q tests/test_m15_concurrency_acceptance.py` | **24 passed** (x3 repeated, deterministic) |
| Backend M15 migration (PG-MIGRATION) | `pytest -q tests/test_m15_migration_acceptance.py` | **10 passed** |
| Backend M15 schema parity (STATIC + PG-CONSTRAINT) | `pytest -q tests/test_m15_governance_database.py` | passed |
| PostgreSQL policy CRUD reconciliation | `pytest -q tests/test_postgres_policy_crud.py` | **69 passed** |
| Protected behaviour regression | `pytest -q tests/test_detection.py tests/test_detection_regressions.py tests/test_pre_token_probe.py tests/test_pre_token_probe_hardening.py tests/test_ml.py` | **184 passed** |
| Frontend policy feature | `npx vitest run src/features/policies` | **59 passed** (4 files) |
| Frontend typecheck | `npx tsc --noEmit` | clean |

The PostgreSQL suites ran against the local disposable stack
(`POSTGRES_*` → `sentinel_legacy_test`, `M14_ALLOW_DISPOSABLE_DATABASES=1`).
The M15-R1 concurrency and migration modules create their **own** owned
disposable databases (exact per-run ownership token); they never touch the
shared bootstrap database.

---

## 2. POL-01 … POL-20 acceptance matrix

Every criterion keeps its original meaning. Node ids are in
`tests/test_m15_policy_governance.py`.

| ID | The criterion | Exact test node | Environment | Result |
|---|---|---|---|---|
| POL-01 | A created policy is a draft, inactive, never reviewed | `test_pol01_created_policy_is_a_draft` | SQLITE | PASS |
| POL-02 | Submit creates exactly one immutable revision | `test_pol02_submit_creates_one_immutable_revision` | SQLITE | PASS |
| POL-03 | Approve requires the exact current revision | `test_pol03_approve_requires_the_exact_current_revision` | SQLITE | PASS |
| POL-04 | Submit error matrix (422/403/404, missing or stale token) | `test_pol04_submit_error_matrix` | SQLITE | PASS |
| POL-05 | Review error matrix (403/422) | `test_pol05_review_error_matrix` | SQLITE | PASS |
| POL-06 | The author cannot approve its own policy | `test_pol06_author_cannot_approve_own_policy` | SQLITE | PASS |
| POL-07 | The submitter cannot approve, another Manager can | `test_pol07_submitter_cannot_approve` | SQLITE | PASS |
| POL-08 | Activation requires the approved revision | `test_pol08_activation_requires_approved_revision` | SQLITE | PASS |
| POL-09 | Activation supersedes the previous policy | `test_pol09_activation_supersedes_the_previous_policy` | SQLITE | PASS |
| POL-10 | A no-op edit of an APPROVED policy preserves the approval | `test_pol10_noop_edit_preserves_approval` | SQLITE | PASS |
| POL-10b | An approved policy is editable; a meaningful edit returns it to draft | `test_pol10b_approved_policy_is_editable_and_a_noop_keeps_the_approval` | SQLITE | PASS |
| POL-10c | A pending-review policy is not editable | `test_pol10c_pending_review_policy_cannot_be_edited` | SQLITE | PASS |
| POL-11 | A meaningful edit invalidates the approval and blocks activation | `test_pol11_meaningful_edit_invalidates_approval` | SQLITE | PASS |
| POL-11a | The invalidation is recorded as governance evidence | `test_pol11a_invalidation_is_recorded_as_governance_evidence` | SQLITE | PASS |
| POL-11b | The canonical hash is exact (noise is not a change) | `test_pol11b_hash_sensitivity_is_exact` | SQLITE | PASS |
| POL-12 | A legacy active policy has no review and no fabricated approval | `test_pol12_legacy_active_has_no_review` | SQLITE | PASS |
| POL-13 | Bootstrap provenance is not client-writable | `test_pol13_bootstrap_source_is_not_client_writable` | SQLITE | PASS |
| POL-14 | The approval state comes from the history, not the status | `test_pol14_approval_state_comes_from_history_not_status` | SQLITE | PASS |
| POL-15 | History is visible to all read roles | `test_pol15_history_is_visible_to_all_read_roles` | SQLITE | PASS |
| POL-16 | Reviews and revisions are never deleted | `test_pol16_reviews_are_never_deleted` | SQLITE | PASS |
| POL-17 | Scoring uses the active policy only | `test_pol17_scoring_uses_the_active_policy_only` | SQLITE | PASS |
| POL-18 | Governance does not change the scoring | `test_pol18_governance_does_not_change_scoring` | SQLITE | PASS |
| POL-19 | One decision per revision | `test_pol19_one_decision_per_revision` | SQLITE | PASS |
| POL-20 | Repeated activation does not double-supersede | `test_pol20_repeated_activation_does_not_double_supersede` | SQLITE | PASS |

**POL-10/POL-11 note (M15-R1).** The previous tests proved the no-op rule on a
`changes_requested` policy and asserted that an approved policy was
*frozen*. Both are corrected: the tests now start from a **real approved
policy**, and the invalidation is proven by the approved-edit path, not by a
changes-requested edit.

---

## 3. T1 … T20 concurrency matrix

All nodes are in `tests/test_m15_concurrency_acceptance.py` unless noted.
They run on a dedicated owned disposable PostgreSQL database, through the
production functions (`submit_policy`, `_review_policy`, `activate_policy`,
`edit_policy`), on independent sessions and real transactions, with
`threading.Barrier` rendezvous.

| ID | The scenario | Exact test node | Result |
|---|---|---|---|
| T1 | edit vs submit, both orderings + a real race | `test_t1_edit_and_submit_exactly_one_succeeds`, `test_t1_real_race_exactly_one_wins` | PASS |
| T2 | edit vs activation: exactly one succeeds, a valid serial outcome | `test_t2_edit_vs_activation_exactly_one_succeeds` | PASS |
| T3 | approve vs request-changes: one decision, one final state | `test_t3_approve_vs_request_changes_one_decision` | PASS |
| T4 | two Managers approve the same revision: one 409 | `test_t4_two_managers_approve_the_same_revision` | PASS |
| T5 | two valid activations of different policies: both commit, in order, with attributable events | `test_t5_two_valid_activations_both_commit_in_order` | PASS |
| T6 | stale approval revision → 404/409, cross-policy revision → 409 | `test_t6_stale_review_revision_is_409` | PASS |
| T6b | stale activation revision → 409, the valid one still activates | `test_t6b_stale_activation_revision_is_409` | PASS |
| T7 | activation after the approval was invalidated → 409, previous policy still active | `test_t7_activation_after_invalidation_is_refused` | PASS |
| T8 | a second valid activation supersedes the first | `test_t8_second_valid_activation_supersedes_the_first` | PASS |
| T9 | an activation failure rolls back the whole transaction, no superseded event | `test_t9_failed_activation_rolls_back_the_whole_transaction` | PASS |
| T10 | the partial unique index refuses a second active row | `test_t10_the_partial_unique_index_refuses_a_second_active` | PASS |
| T11 | visibility during replacement AND rollback, from an independent connection | `test_t11_visibility_during_replacement_and_rollback` | PASS |
| T12-A | two submissions of the same draft: one success, one 409, one revision | `test_t12a_two_submissions_of_one_draft_exactly_one_wins` | PASS |
| T12-B | review rounds number monotonically, without duplicates | `test_t12b_review_rounds_number_monotonically` | PASS |
| T13 | activation from an EMPTY active slot (serial and concurrent) | `test_t13_activation_from_an_empty_slot`, `test_t13_concurrent_activations_from_an_empty_slot` | PASS |
| T14 | a waiter proceeds after the preceding transaction rolls back | `test_t14_waiter_proceeds_after_rollback` | PASS |
| T15 | no stale ORM state after the lock is acquired | `test_t15_populate_existing_sees_the_concurrent_commit` | PASS |
| T16 | a Core audit failure does not roll back Detection, and is logged with the correlation id | `test_t16_core_audit_failure_does_not_roll_back_detection` | PASS |
| T17 | stale AND cross-policy revision rejection | `test_t17_stale_and_cross_policy_revisions` | PASS |
| T18 | an uncommitted activation is invisible to an independent read | `test_t18_uncommitted_activation_is_invisible` | PASS |
| T19 | the activated content is exactly the reviewed content | `test_t19_activated_content_is_exactly_the_reviewed_content` | PASS |
| T20 | concurrent activations of the SAME approved policy: one activates, one 409 | `test_t20_same_policy_concurrent_activation` | PASS |

**T5 note (M15-R1).** The previous test accepted "one active row remains",
which the unique index guarantees even when one request failed. T5 now
requires both activations to return success, both threads to finish, the
final active policy to be the last committer, the superseded history to be
consistent, and each activate/supersede pair to share its own correlation
id. An unexpected error or an unfinished thread fails the test.

The earlier raw-SQL review test
(`tests/test_postgres_policy_governance.py::test_the_unique_constraint_arbitrates_two_decisions`)
remains, as **PG-CONSTRAINT** evidence for the database uniqueness only.

---

## 4. Migration execution and catalogue comparison

`tests/test_m15_migration_acceptance.py` (PG-MIGRATION, dedicated owned
databases):

| The evidence | Exact test node | Result |
|---|---|---|
| Fresh install vs upgraded M14 catalogue, compared by NORMALISED DEFINITION (columns, constraint definitions, index definitions, table set) | `test_the_fresh_install_and_the_upgrade_have_the_same_governance_catalogue` | PASS |
| The single-active partial unique index exists on both | `test_the_single_active_index_exists_on_both` | PASS |
| No immutability trigger (B-04) | `test_no_immutability_trigger_is_installed` | PASS |
| The lifecycle/provenance CHECK constraints | `test_the_check_constraints_carry_the_lifecycle_and_provenance_rules` | PASS |
| The legacy classification (active / superseded / draft) | `test_the_legacy_classification_is_correct` | PASS |
| No fabricated revision, reviewer or approval | `test_no_approval_or_revision_is_fabricated` | PASS |
| Identifiers and historical references preserved | `test_identifiers_and_historical_references_are_preserved` | PASS |
| Re-execution after governance data does not destroy or reclassify history | `test_re_execution_after_governance_data_preserves_the_history` | PASS |
| Incompatible legacy data: the real migration (via `psql -v ON_ERROR_STOP=1`) fails, nothing changed | `test_incompatible_legacy_data_fails_transactionally` | PASS |
| The documented rollback (destructive downgrade, disposable data only) and the forward recovery | `test_the_documented_rollback_removes_the_governance_schema` | PASS |

The static SQL assertions remain useful and are kept
(`tests/test_m15_governance_database.py`), but they are labelled **STATIC**
and are not evidence of migration parity.

---

## 5. Protected behaviour (Task 7)

Attributable baseline (`22546b1`) → head differences:

| Protected behaviour | Evidence | Result |
|---|---|---|
| ML model loading and integration | `git diff --quiet 22546b1..HEAD -- app/ml.py` | **app/ml.py IDENTICAL** |
| Rule evaluation | AST source comparison of `evaluate_rules` | **IDENTICAL** |
| Threshold resolution | AST source comparison of `resolve_config` | **IDENTICAL** |
| Feature extraction | AST source comparison of `build_features` | **IDENTICAL** |
| Active-policy selection / no-active fallback | AST source comparison of `get_active_policy` | **IDENTICAL** |
| Every other changed function in `app/detection.py` | AST comparison | only `_policy_detail`, `create_policy`, `edit_policy`, `get_policy`, `list_policies` (governance/API) |
| Executed regression | the 184 tests above | PASS |

Source parity is distinguished from behavioural regression (the executed
suite) and from model-artifact parity (the model files are not modified by
this milestone). No scoring or ML code was modified to satisfy a test.

---

## 6. Previously recorded failures, honestly preserved

- The 17 frontend unit failures in §3 of the previous report
  (`homeRedirect`, `authPages`, `alertQueue`) are an environment
  `AbortSignal` defect under Node v24.22.1 + jsdom, not an M15 regression;
  the M15 policy suite passes on the same runtime. CI runs on Node 22.23.1.
- The full backend run on this machine reported 3 failures in
  `tests/test_e2e_fixture_target_guard.py::TestTheValidDemoUrlsAreAccepted`
  (`assert 'localhost' == '127.0.0.1'`). They are environmental: that file
  is unchanged since the baseline and its fixtures derive the host from
  `POSTGRES_HOST`, which is `localhost` locally. With the canonical
  `POSTGRES_HOST=127.0.0.1` the file is **110 passed, 1 skipped**. They are
  not M15 regressions.
- The one transient backend teardown error
  (`test_m14r1_concurrency_migration_postgres.py::TestMigE07PreflightRoleIdentifiers`,
  autovacuum-worker termination privilege) did not reproduce in isolation.
  It is not an M15 test.

---

## 7. What was NOT run in this local session

- Browser E2E (Playwright): **RUN BY CI**, PASS on head `85caa57` (real
  Chromium, 27 tests including the E2E-07 RBAC probes and the E2E-11 policy
  lifecycle), workflow
  `49803567756`.
- The one transient backend teardown error
- A full `pytest -q` run was executed on this machine: **1904 passed, 17
  skipped, 3 failed** — and the 3 failures are the environmental
  target-guard failures explained in §6, which pass with the canonical
  `POSTGRES_HOST=127.0.0.1`.

---

## 8. Reproduction

```bash
# backend M15 (the PostgreSQL suites need the disposable stack)
export POSTGRES_HOST=localhost POSTGRES_PORT=5432 POSTGRES_USER=... \
       POSTGRES_PASSWORD=... POSTGRES_DB=sentinel_legacy_test \
       M14_ALLOW_DISPOSABLE_DATABASES=1
pytest -q tests/test_m15_policy_governance.py
pytest -q tests/test_m15_concurrency_acceptance.py
pytest -q tests/test_m15_migration_acceptance.py
pytest -q tests/test_m15_governance_database.py

# frontend
cd frontend && npx tsc --noEmit && npx vitest run src/features/policies
```
