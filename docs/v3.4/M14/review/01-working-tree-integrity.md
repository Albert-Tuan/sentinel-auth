# M14-R1 — 01 — Working Tree Integrity

> **Milestone:** M14-R1 — Leader Review, Verification and Acceptance Gate
> **Date:** 2026-12-08
> **Scope:** Task A only
> **Verdict:** **PASS WITH EXPLICIT LIMITATION** — the M14 attribution is
> reconstructible and reliable for the M14-touched source files, but it is
> **not** reconstructible for the working tree as a whole, because the
> pre-M14 snapshot was never captured.

---

## 1. Repository baseline

| Item | Value |
|---|---|
| Repository | `Albert-Tuan/sentinel-auth` |
| Working copy | `/run/media/thaus/Lab/1_Project/sentinel-auth/sentinel-auth` |
| Branch | `fix/admin-account-lock` |
| HEAD | `146354495185456ede844d7d52febe967c38c253` |
| HEAD subject | `docs(hotfix): say plainly which commit of the branch is the release candidate` |
| Upstream | `origin/fix/admin-account-lock` (in sync — no ahead/behind) |
| Worktrees | 1 (the main one) |
| Stashes | **none** (`git stash list` empty) |
| `core.fileMode` | `false` |
| Submodules | none |

### 1.1 Other local branches (read-only observation)

```
dev                     6971c37 [origin/dev]
feature/core-analytics-provider       8a06724 [origin/...: gone]
feature/detection-analytics-provider  df2795b [origin/...: gone]
feature/secure-session-persistence    57e3ae7 [origin/dev: ahead 2, behind 30]
fix/admin-account-lock        1463544 [origin/fix/admin-account-lock]  <-- CURRENT
main                     b7b013d [origin/main]
task/r1-pr22                2a21a3a [origin/feature/m13-browser-e2e: gone]
```

**No Git integration operation was executed during M14-R1.** No commit, no
push, no merge, no rebase, no stash, no checkout, no reset. All commands
used were read-only (`status`, `log`, `show`, `diff`, `ls-files`,
`cat-file`, `stash list`, `worktree list`).

---

## 2. The reported concern, stated precisely

The M14 report (`docs/v3.4/M14/00-baseline-audit.md` §1.1) recorded a
starting working tree of **37 modified** and **14 untracked** paths, and
labelled all 37 modified paths as "pre-existing modifications … preserved".
The Leader's review questioned that attribution.

**The concern is valid, and the M14 report's attribution was wrong.**

### 2.1 The decisive evidence

The M14 implementation began at transcript line 19519 (the M14 task
prompt). The M14 audit document `docs/v3.4/M14/00-baseline-audit.md` was
**written at transcript line 19955** — that is, **after** the M14 source
edits at lines 19595–19702 had already been applied to
`app/authz.py`, `app/iam.py`, `app/alerts.py`, `app/detection.py`,
`frontend/src/app/router/policy.ts` and the other touched files.

The "working tree status at audit time" block in that document therefore
**cannot** be a pre-M14 snapshot: it already contains M14's own
modifications. The document listed `app/authz.py`, `app/iam.py`,
`app/alerts.py`, `app/detection.py` and `frontend/src/app/router/policy.ts`
as "pre-existing modifications", but those five files were in fact changed
**by M14 itself**.

### 2.2 The reconstruction

M14's complete edit inventory was recovered from the implementation
transcript: **126 distinct text substitutions** across 30 files, comprising

* 58 `StrReplace` / `Write` tool operations (with the exact `old_string`
  and `new_string` payloads),
* 13 shell heredoc `python3` scripts (parsed with `ast` to recover the
  `(old, new)` replacement triples and their target files),
* 1 `sed -i` loop over 13 files (`schema-core-v3.3.sql` →
  `schema-core-v3.4.sql`),
* 1 `sed -i` over the M14 documentation.

Every M14 substitution was then **reversed** against the current working
tree to reconstruct the pre-M14 content. The reconstruction was verified
by SHA-256 comparison against `git show HEAD:<file>`.

---

## 3. Attribution result

### 3.1 M14-touched files whose pre-M14 content was **identical to HEAD**

For these files the entire `git diff HEAD` **is** the M14 change, and the
diff is reliable and complete. 27 files:

```
Dockerfile
app/alerts.py
app/authz.py
app/detection.py
app/iam.py
frontend/src/app/router/guards.test.tsx
frontend/src/app/router/policy.test.ts
frontend/src/app/router/policy.ts
frontend/src/features/admin/pages/UserManagementPage.tsx
frontend/src/features/alerts/components/AlertActionPanel.tsx
frontend/src/features/policies/components/PolicyEditor.tsx
frontend/src/features/policies/pages/PolicyDetailPage.tsx
frontend/src/features/policies/pages/PolicyListPage.tsx
frontend/src/test/fixtures.ts
frontend/src/test/renderApp.tsx
infra/postgres/init/00-init-databases.sh
scripts/ci_bootstrap_demo_databases.sh
scripts/ci_bootstrap_postgres.sh
tests/test_core_analytics.py
tests/test_full_system_e2e.py
tests/test_manager_live_integration.py
tests/test_postgres_auth.py
tests/test_postgres_bootstrap.py
tests/test_postgres_mfa_concurrency.py
tests/test_postgres_topology.py
```

### 3.2 M14-**created** files (new, untracked)

```
infra/postgres/schema-core-v3.4.sql
infra/postgres/migrations/v3.4/001-separation-of-duties.sql
frontend/src/test/SignedInHarness.tsx
tests/test_m14_rbac.py
tests/test_m14_separation_of_duties_postgres.py
docs/v3.4/M14/00-baseline-audit.md … 07-open-findings-and-decisions.md
```

### 3.3 Files with **both** a pre-existing change and an M14 change

For these 11 files the pre-M14 content is **recoverable** (the
reconstruction reversed cleanly and byte-exactly), but the pre-existing
change itself cannot be attributed to a specific author or intent from the
repository alone. The reconstruction is the **best available** evidence,
not a snapshot that was captured at the time.

| File | Pre-M14 vs HEAD | M14's contribution |
|---|---|---|
| `frontend/src/features/admin/iam.test.tsx` | **DIFFERS** | auth fixture + SoD conflict test |
| `frontend/src/features/alerts/alertDetail.test.tsx` | **DIFFERS** | `makeAuthApi` fixture |
| `frontend/src/features/alerts/alertMutations.test.tsx` | **DIFFERS** | `makeAuthApi` fixture |
| `frontend/src/features/policies/policies.test.tsx` | **DIFFERS** | `makeAuthApi` fixture |
| `frontend/src/features/policies/policyEditorHotfix.test.tsx` | **DIFFERS** | `makeAuthApi` fixture |
| `scripts/demo_stack.sh` | **DIFFERS** | schema filename only |
| `tests/test_rbac.py` | **DIFFERS** | 2 assertions (D01, D09) |
| `tests/test_postgres_security.py` | **DIFFERS** | 1 assertion (D09) |
| `tests/test_postgres_policy_crud.py` | **DIFFERS** | 1 assertion (D09) |
| `tests/test_detection_soc_completion.py` | **DIFFERS** | 1 assertion (Step E) |
| `tests/test_core_iam_extensions.py` | **DIFFERS** | 1 assertion (D03) |

### 3.4 Pre-existing changes **M14 did not touch** — untouched and preserved

These carry a pre-existing change and were **not** modified by M14 at
all. M14 preserved them verbatim; the review did not revert them either.

```
scripts/demo_scenarios.py
scripts/demo_seed_demo.py
tests/test_demo_fixtures.py
```

plus the five `entdemo_*` / `demo_prepare_manual.py` untracked scripts,
which predate M14.

---

## 4. What cannot be established

> **The exact pre-M14 working-tree snapshot was never captured.**
> `git stash list` is empty; there is no `git stash`, no dangling commit,
> no second worktree and no patch file that records the state of the
> working tree at the moment the M14 task began.

Consequences, stated plainly:

1. **A clean "M14-only" diff for the whole repository cannot be
   produced from the repository's own history.** For the 27 files in
   §3.1 the M14 diff *is* `git diff HEAD`; for the 11 files in §3.3 the
   M14 diff had to be recovered by reversing the transcript's edit
   operations; for the 3 files in §3.4 no M14 diff exists because M14
   made no change.
2. **The pre-existing changes in §3.3 and §3.4 cannot be attributed to
   an author, a ticket or a milestone** from the repository alone. Their
   origin is visible only in the implementation transcript, which shows
   them originating in the M12/M13 frontend work, the demo-stack work and
   the admin-account-lock hotfix branch.
3. **No fabrication was performed.** This report does not present a
   synthesised "M14-only patch" for the whole tree. It presents the
   verified reconstruction for the affected files and marks the
   attribution limitation on every one of them.

---

## 5. The M14 audit document's status block — corrected

`docs/v3.4/M14/00-baseline-audit.md` §1.1 currently labels all 37
modified paths as "pre-existing". That label is **incorrect** for the 27
files in §3.1 and the 11 files in §3.3, which M14 itself modified.

**Recommendation for the Leader (not executed — a documentation
correction requires the Leader's approval):** the §1.1 block should be
annotated as *post-M14 state*, and the *pre-M14* state should be taken
from `docs/v3.4/M14/review/01-working-tree-integrity.md` §3.

The M14-R1 review did **not** modify that file: the M14-R1 scope is a
review, and rewriting the M14 report would destroy the evidence of what
the M14 report actually said.

---

## 6. The mode anomaly (recorded, no action taken)

All **480** tracked files in the working tree carry the executable bit
(`0777`), while the index records `100644`. `core.fileMode` is `false`,
so Git ignores the difference and it does **not** pollute the diff.

* **Not an M14 artifact** — it is repository-wide and predates M14.
* **Not a security issue** — the files are read by the interpreter, not
  executed; the containers run as a non-root user.
* **Not corrected by M14-R1** — changing 480 file modes is a repository-wide
  change and is outside the M14 scope. It is recorded here so the Leader
  can decide.

---

## 7. Current working tree state (at the end of M14-R1)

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
 M tests/test_core_iam_extensions.py
 M tests/test_demo_fixtures.py
 M tests/test_detection_soc_completion.py
 M tests/test_full_system_e2e.py
 M tests/test_manager_live_integration.py
 M tests/test_postgres_auth.py
 M tests/test_postgres_bootstrap.py
 M tests/test_mfa_concurrency.py   (unchanged name: tests/test_postgres_mfa_concurrency.py)
 M tests/test_postgres_policy_crud.py
 M tests/test_postgres_security.py
 M tests/test_postgres_topology.py
 M tests/test_rbac.py
?? docs/v3.4/
?? frontend/src/test/SignedInHarness.tsx
?? infra/postgres/migrations/
?? infra/postgres/schema-core-v3.4.sql
?? scripts/demo_prepare_manual.py
?? scripts/entdemo_prepare_manual.py
?? scripts/entdemo_probe.py
?? scripts/entdemo_seed.py
?? scripts/entdemo_stack.sh
?? scripts/entdemo_verify.py
?? scripts/entdemo_workflows.py
?? tests/test_m14_rbac.py
?? tests/test_m14_separation_of_duties_postgres.py
?? tests/test_m14r1_concurrency_migration_postgres.py   <-- added by M14-R1
```

**Nothing is staged** (`git diff --cached` is empty).

---

## 8. Recommended Git integration strategy (proposal only — NOT executed)

The Leader asked for a safe recommendation for preserving the current work
and establishing a future v3.4 baseline. **No Git operation was performed.**

### 8.1 Step 1 — preserve everything, without touching the branch

```bash
# A full snapshot INCLUDING untracked files, as a bundle.
git bundle create ../m14-worktree-snapshot.bundle --all
# A patch of every tracked change.
git diff HEAD > ../m14-worktree-tracked.patch
# The untracked files, copied verbatim (no git operation).
tar czf ../m14-untracked-$(date +%Y%m%d).tar.gz \
    docs/v3.4/ frontend/src/test/SignedInHarness.tsx \
    infra/postgres/migrations/ infra/postgres/schema-core-v3.4.sql \
    scripts/demo_prepare_manual.py scripts/entdemo_*.py scripts/entdemo_stack.sh \
    tests/test_m14_rbac.py tests/test_m14_separation_of_duties_postgres.py \
    tests/test_m14r1_concurrency_migration_postgres.py
```

A `git bundle` is the right tool because it is **read-only on the working
tree**: it does not alter the index, the branch or any file. `git stash`
would be **wrong** here — it mutates the working tree and would destroy
the attribution evidence this report is based on.

### 8.2 Step 2 — establish the v3.4 baseline as a **new branch**, not a rewrite

The correct shape is to keep `fix/admin-account-lock` frozen as the
historical v3.3 release candidate and put v3.4 on top of it:

```bash
git switch -c feature/v3.4-m14-baseline      # from the CURRENT working tree
git add -A                                     # stage everything, including untracked
git commit -m "chore(v3.4): the M14 baseline — RBAC hardening and Separation of Duties"
```

This **preserves** every pre-existing change inside the baseline commit
rather than pretending it did not exist. The commit is honest: it is the
state of the tree that M14 produced, including the changes it inherited.

### 8.3 Step 3 — make the M14 work reviewable as a separate commit

Because the M14 attribution is now reconstructed (§3), the M14-only patch
can be applied on top of a commit that holds the *pre-M14* state. The
Leader can therefore choose between:

* **(a) One honest baseline commit** containing everything, with the M14
  patch attached for review — simplest, safest, no rewriting; or
* **(b) Two commits** — first the pre-M14 state (reconstructed), then the
  M14 patch on top — best for reviewability, but it *rewrites* the
  reconstructed pre-M14 content into history and is therefore higher
  risk and needs the Leader's explicit approval.

**M14-R1 recommends (a).** The M14 patch is delivered in the review bundle
either way, so the Leader gets the reviewability of (b) without the
history-rewriting risk.

### 8.4 What M14-R1 explicitly did **not** do

| Operation | Executed? |
|---|---|
| `git commit` | **No** |
| `git push` | **No** |
| `git merge` / `git rebase` | **No** |
| `git stash` (push/pop/drop) | **No** |
| `git checkout` / `git switch` | **No** |
| `git reset` | **No** |
| `git clean` | **No** |
| Any revert of a pre-existing change | **No** |

---

## 9. Task A verdict

| Item | Result |
|---|---|
| Current branch and HEAD | **PASS** — `fix/admin-account-lock` @ `1463544` |
| Current working tree status | **PASS** — recorded in §7 |
| Tracked modified files | **PASS** — 39 |
| Staged changes | **PASS** — none |
| Relevant untracked files | **PASS** — 15 |
| M14-created files | **PASS** — §3.2 |
| M14-modified files | **PASS** — §3.1 (27) + §3.3 (11) |
| Pre-existing changes | **PASS** — §3.4, preserved |
| Files with both pre-existing and M14 changes | **PASS** — §3.3 (11), attribution marked |
| Use of the actual M14 baseline records | **PASS** — the transcript's edit inventory is the baseline record |
| `git diff HEAD` treated as M14-only | **REFUSED** — §4; only §3.1 may be read that way |
| Exact pre-M14 attribution reconstructed reliably | **PARTIAL** — §3.1 exact; §3.3 reconstructed & verified; §3.4 no M14 change |
| No pre-existing change reverted | **PASS** |
| Git integration executed | **NONE** — §8.4 |
