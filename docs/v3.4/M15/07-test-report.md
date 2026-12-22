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
| Backend M15 acceptance (SQLITE) | `pytest -q tests/test_m15_policy_governance.py` | **26 passed** |
| Backend M15 concurrency (PG-PRODUCTION) | `pytest -q tests/test_m15_concurrency_acceptance.py` | **24 passed** |
| Backend M15 migration (PG-MIGRATION) | `pytest -q tests/test_m15_migration_acceptance.py` | **10 passed** |
| Backend M15 transaction error boundary (PG) | `pytest -q tests/test_m15_transaction_errors.py` | **13 passed** |
| Backend M15 lock/decision evidence (PG, owned DB) | `pytest -q tests/test_postgres_policy_governance.py` | **6 passed** |
| Backend M15 schema parity (STATIC + PG-CONSTRAINT) | `pytest -q tests/test_m15_governance_database.py` | passed |
| PostgreSQL policy CRUD reconciliation | `pytest -q tests/test_postgres_policy_crud.py` | **69 passed** |
| Protected behaviour regression | `pytest -q tests/test_detection.py tests/test_detection_regressions.py tests/test_pre_token_probe.py tests/test_pre_token_probe_hardening.py tests/test_ml.py` | **184 passed** |
| Frontend policy feature | `npx vitest run src/features/policies` | **60 passed** (4 files) |
| Frontend typecheck | `npx tsc -b --force` | clean |

The PostgreSQL suites ran against the local disposable stack
(`POSTGRES_*` → `sentinel_legacy_test`, `M14_ALLOW_DISPOSABLE_DATABASES=1`).
The M15-R1 concurrency and migration modules create their **own** owned
disposable databases (exact per-run ownership token); they never touch the
shared bootstrap database.

### Residual patch (f84c5ef → this commit)

| Correction | Where | Focused evidence |
|---|---|---|
| Constraint-aware conflict classification: unique/exclusion is a 409 only for the constraint the operation expects; serialization/deadlock stay 409; everything else is a safe 5xx | `app/policy_governance.py` (`_is_expected_conflict`, `_commit_conflict`), create/submit/review/activate | `test_an_unexpected_constraint_violation_is_not_a_concurrency_conflict` |
| The create flush and the submit/activation flushes are inside the error boundary | `app/detection.py:create_policy`, `app/policy_governance.py:submit_policy`, `activate_policy` | `test_a_duplicate_version_at_create_flush_is_a_409`, `test_a_submit_flush_failure_rolls_back_without_false_evidence` |
| The create flush and the edit commit use the SAME `_commit_conflict` helper: expected unique → 409, other unique/CHECK/FK → 5xx, serialization/deadlock → 409 | `app/detection.py:create_policy`, `edit_policy` | `test_an_unexpected_create_flush_failure_is_a_safe_5xx`, `test_an_unexpected_create_unique_constraint_is_a_safe_5xx`, `test_an_edit_serialization_failure_is_a_retryable_409`, `test_an_edit_deadlock_failure_is_a_retryable_409` |
| An unexpected edit database failure is a safe 5xx | `app/detection.py:edit_policy` | `test_an_unexpected_edit_database_failure_is_a_safe_5xx` |
| Supersession keeps historical approval evidence, but never fabricates one | `app/policy_governance.py:approval_state` | `test_pol14b_supersession_preserves_historical_approval` |
| The persisted governance event id reaches the Core audit failure log for create and edit | `app/detection.py:create_policy`, `edit_policy` | `test_a_core_audit_failure_after_create_logs_the_event_id`, `test_a_core_audit_failure_after_edit_logs_the_event_id` |

---

## 2. POL-01 … POL-20 acceptance matrix (the ORIGINAL meanings)

The IDs keep the meanings of the official implementation authorization. The
`test_polNN_*` names in `tests/test_m15_policy_governance.py` are historical
and do **not** line up with these IDs; the mapping below is what matters.

Env tags: **SQLITE** = the API through the TestClient; **PG-PROD** =
`tests/test_m15_concurrency_acceptance.py` (real PostgreSQL, production
functions); **PG** = `tests/test_postgres_policy_crud.py` /
`test_postgres_policy_governance.py`; **MIG** =
`tests/test_m15_migration_acceptance.py`; **FE** = `frontend/src` vitest;
**E2E** = `frontend/e2e` (real Chromium, CI).

| ID | The criterion | Test node ids | Env | Result |
|---|---|---|---|---|
| POL-01 | Admin create, edit and submit | `test_pol01_created_policy_is_a_draft`, `test_pol02_submit_creates_one_immutable_revision`, `test_allows_the_editor_to_save_a_draft_policy`, E2E-11 | SQLITE, FE, E2E | PASS |
| POL-02 | Pending-review immutability | `test_pol10c_pending_review_policy_cannot_be_edited`, `test_t1_real_race_exactly_one_wins` | SQLITE, PG-PROD | PASS |
| POL-03 | Manager-only review | `test_pol05_review_error_matrix`, `test_pol03_approve_requires_the_exact_current_revision`, `test_t4_two_managers_approve_the_same_revision` | SQLITE, PG-PROD | PASS |
| POL-04 | Creator and submitter self-review refusal | `test_pol06_author_cannot_approve_own_policy`, `test_pol07_submitter_cannot_approve` | SQLITE | PASS |
| POL-05 | Manager create/edit/activate refusal | `test_pol05_review_error_matrix`, `answers 401 without a token and 403 with the wrong role` (E2E-07), `policy.test.ts` (frontend router) | SQLITE, FE, E2E | PASS |
| POL-06 | Unapproved activation refusal | `test_pol08_activation_requires_approved_revision`, `test_t7_activation_after_invalidation_is_refused` | SQLITE, PG-PROD | PASS |
| POL-07 | Meaningful edit invalidates approval; no-op preserves it | `test_pol10_noop_edit_preserves_approval`, `test_pol10b_approved_policy_is_editable_and_a_noop_keeps_the_approval`, `test_pol11_meaningful_edit_invalidates_approval`, `test_pol11a_invalidation_is_recorded_as_governance_evidence`, `test_pol11b_hash_sensitivity_is_exact` | SQLITE | PASS |
| POL-08 | Stale, mismatched and cross-policy revision refusal | `test_pol03_approve_requires_the_exact_current_revision`, `test_t6_stale_review_revision_is_409`, `test_t6b_stale_activation_revision_is_409`, `test_t17_stale_and_cross_policy_revisions` | SQLITE, PG-PROD | PASS |
| POL-09 | Immutable revision and review history through supported operations | `test_pol16_reviews_are_never_deleted`, `test_t12b_review_rounds_number_monotonically`, `test_re_execution_after_governance_data_preserves_the_history`, `test_identifiers_and_historical_references_are_preserved` | SQLITE, PG-PROD, MIG | PASS |
| POL-10 | Concurrent reviews produce one decision | `test_t3_approve_vs_request_changes_one_decision`, `test_t4_two_managers_approve_the_same_revision`, `test_the_unique_constraint_arbitrates_two_decisions` | PG-PROD, PG | PASS |
| POL-11 | Concurrent activation and supersession invariants | `test_t5_two_valid_activations_both_commit_in_order`, `test_t8_second_valid_activation_supersedes_the_first`, `test_t13_concurrent_activations_from_an_empty_slot`, `test_t20_same_policy_concurrent_activation`, `test_pol09_activation_supersedes_the_previous_policy` | PG-PROD, SQLITE | PASS |
| POL-12 | Activation rollback preserves the previous policy | `test_t9_failed_activation_rolls_back_the_whole_transaction`, `test_t11_visibility_during_replacement_and_rollback`, `test_a_failure_after_the_supersede_writes_leaves_no_false_evidence` | PG-PROD | PASS |
| POL-13 | Active/superseded immutability and reactivation refusal | `test_pol20_repeated_activation_does_not_double_supersede`, `test_an_active_policy_cannot_be_edited`, `test_a_previously_activated_policy_cannot_be_edited` | SQLITE, PG | PASS |
| POL-14 | Legacy/bootstrap never fabricate approval | `test_pol12_legacy_active_has_no_review`, `test_pol13_bootstrap_source_is_not_client_writable`, `test_pol14_approval_state_comes_from_history_not_status`, `test_pol14a_approval_state_distinguishes_pending_from_never_reviewed`, `test_no_approval_or_revision_is_fabricated` | SQLITE, MIG | PASS |
| POL-15 | Runtime uses only the active policy | `test_pol17_scoring_uses_the_active_policy_only`, `test_t18_uncommitted_activation_is_invisible`, `test_the_activated_policy_is_the_one_the_engine_uses` | SQLITE, PG-PROD, PG | PASS |
| POL-16 | Frontend role/state controls and behavior | `policies.test.tsx` (S-30/S-31/S-32), `policyGovernance.test.tsx`, `policyContentComparison.test.ts`, E2E-07, E2E-11 | FE, E2E | PASS |
| POL-17 | Actor, revision, state and correlation evidence | `test_pol11a_invalidation_is_recorded_as_governance_evidence`, `test_t5_two_valid_activations_both_commit_in_order`, `test_t16_core_audit_failure_does_not_roll_back_detection`, `test_pol15_history_is_visible_to_all_read_roles` | SQLITE, PG-PROD | PASS |
| POL-18 | Protected scoring/ML behavior | `test_pol18_governance_does_not_change_scoring`, `tests/test_detection.py`, `tests/test_detection_regressions.py`, `tests/test_ml.py`, `tests/test_pre_token_probe*.py` + the AST parity table (§5) | SQLITE + STATIC | PASS |
| POL-19 | M14 protected regression | the full `pytest` suite (CI: 1924 passed, 0 failed, 0 skipped on py3.11/3.12) | ALL | PASS |
| POL-20 | Fresh-install, migration and bootstrap consistency | `test_the_fresh_install_and_the_upgrade_have_the_same_governance_catalogue`, `test_the_single_active_index_exists_on_both`, `test_the_check_constraints_carry_the_lifecycle_and_provenance_rules`, `test_the_legacy_classification_is_correct`, `test_the_documented_rollback_removes_the_governance_schema` | MIG | PASS |

**POL-07 note.** The earlier report proved the no-op rule on a
`changes_requested` policy and asserted that an approved policy was frozen.
Both were corrected: the tests now start from a real approved policy.

**POL-12 / POL-15 notes (final gate).** The rollback case now also covers a
failure *after* the supersede writes, and the T18 runtime read is the
production `get_active_policy`, executed from an independent session while
the activation is uncommitted (paused deterministically, see §3).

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
requires both activations to return success, both threads to finish, and
the final active policy to be the LAST COMMITTER as derived from the
committed governance events (not from worker completion order). The
supersession is attributed to the policy it replaced, shares the second
activation's correlation id, and the two activations have distinct ids.

**Final-gate corrections.**
- **T5** derives the serialized order from `policy_governance_events.created_at`
  and the committed active row, with event-to-policy attribution.
- **T6 / T6b / T17** use REAL historical revisions of the SAME policy (two
  legitimate review rounds): a stale same-policy revision is 409, a
  cross-policy revision is 409, a nonexistent revision is 404, and the
  valid current revision remains usable.
- **T14** proves the waiter is blocked on `L0` by polling `pg_locks` for the
  worker's own backend (granted = false) -- not an elapsed sleep.
- **T18** reuses the deterministic T11 pause and runs the production
  `get_active_policy` on an independent session: the old policy is visible
  while the replacement is uncommitted, the new one after the commit, and the
  old one again after a confirmed rollback.
- **T16** drives the production `submit_policy` with an injected Core audit
  failure, and asserts that the ACTUAL persisted event id and correlation id
  appear in the structured log.

The raw-SQL review test
(`tests/test_postgres_policy_governance.py::test_the_unique_constraint_arbitrates_two_decisions`)
remains, as **PG-CONSTRAINT** evidence for the database uniqueness only; the
module now runs on its own owned database.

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
