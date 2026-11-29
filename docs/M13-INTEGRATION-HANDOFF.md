# M13 — Integration Handoff

> Sentinel Auth v3.3 · Milestone M13
> The integration plan for the two stacked pull requests, the evidence
> behind it, and the exact sequence to execute once the OWNER allows the
> merges.

This document is a **handoff note**, not a decision. Nothing in it has
been executed on the remote: neither PR has been merged, neither base has
been changed, and neither `dev` nor `main` has been touched.

---

## 1. The snapshot this plan was built on

| Ref | SHA | Notes |
|---|---|---|
| `origin/dev` | `377e8c88a2b68f619c5ddc7512bdb398c66ee6f1` | `Merge PR #20: Stitch-first M12 frontend integration` |
| PR #21 head | `dd352791807bcd1b9586220269d6b369b24840a3` | `feature/m13-demo-foundation` → `dev` |
| PR #22 head | `d3bb2c0368ca2583b084cbe9fb8f88cbfec3091b` | `feature/m13-browser-e2e` → `feature/m13-demo-foundation` |
| code SHA (F1–F4 closed) | `0e4147d` | inside PR #22 |
| docs SHA | `a0976f9` | inside PR #22, acceptance matrix only |
| rehearsal fix SHA | `b53c197` | inside PR #22 — the three operating-instruction defects the rehearsal found, plus the handoff document |
| current PR #22 head | `d3bb2c0` | inside PR #22 — the current head; only the handoff document and the acceptance matrix changed after the rehearsal fix |

**Reference CI runs:**

| Run | Head | Result |
|---|---|---|
| `46155280710` | `a0976f9` | 5/5 jobs green — the F1–F4 baseline |
| `46159379858` | `b53c197` | 5/5 jobs green — the code and the rehearsal fixes |
| **`46159807240`** | **`d3bb2c0`** | **5/5 jobs green — the CURRENT head of PR #22; this is the run to quote** |

A commit that changes **only the documentation** carries the same code
tree, so the regression evidence above applies to it unchanged.  The
CI run for the exact head is the one to quote when the merge happens:
`gh run list --branch feature/m13-browser-e2e --limit 1`.

### 1.1 The ancestry

```
377e8c8  origin/dev  (Merge PR #20)
   │
   └─ dd35279  PR #21 head  (13 commits on top of dev)
         │
         └─ d3bb2c0  PR #22 head  (26 commits on top of PR #21)
```

* `git merge-base --is-ancestor origin/dev origin/feature/m13-demo-foundation` → **yes**.
* `git merge-base --is-ancestor origin/feature/m13-demo-foundation origin/feature/m13-browser-e2e` → **yes**.

The stack is clean: PR #21 sits directly on `dev`, and PR #22 sits
directly on PR #21. There is no divergence and no competing ancestor.

### 1.2 The repository settings

| Setting | Value |
|---|---|
| `allow_merge_commit` | `true` |
| `allow_squash_merge` | `true` |
| `allow_rebase_merge` | `true` |
| `allow_auto_merge` | `false` |
| Branch protection on `dev` | **none** (`404 Branch not protected`) |
| Required checks | **UNKNOWN** — no protection rule, so no required-check list exists to read |

### 1.3 The review state

| PR | Mergeable | Merge state | Reviews | Blocking comments |
|---|---|---|---|---|
| #21 | `MERGEABLE` | `CLEAN` | 2 × `COMMENTED` | none |
| #22 | `MERGEABLE` | `CLEAN` | 2 × `COMMENTED` | none |

`reviewDecision` is empty on both — no approval has been requested or
given, and nothing blocks the merge.

---

## 2. The integration plan

### 2.1 The recommended method: `--no-ff` merge commit

**Merge PR #21 into `dev` as a merge commit, then retarget PR #22's base
to `dev` on GitHub and merge it as a merge commit as well.**

Why this method:

* It **preserves the ancestry**. PR #22's 26 commits stay on top of PR
  #21's 13 commits, exactly as they are today, so the history reads the
  way the work was actually done.
* It keeps the tree of the integration **identical to the tree CI has
  already verified** — see section 2.2.
* A merge commit on `dev` records the fact that two PRs were integrated,
  which a squash would erase.

The repository allows merge commits (`allow_merge_commit: true`), so
this method is available.

> **"Retarget the base" is NOT "git rebase".**  Step 3 of section 6 is
> `gh pr edit 22 --base dev` — a GitHub-side operation that changes
> which branch PR #22 is *compared against*.  It does **not** rewrite
> any commit, does **not** change any SHA, and does **not** require the
> contributor's branch to be pushed again.  The word "rebase" must not
> appear as a description of this step; the two operations are not
> interchangeable and the distinction is what makes the CI evidence
> in section 2.2 valid.  A literal `git rebase` is examined — and
> rejected — in section 2.3.

### 2.2 The evidence: the candidate tree is the verified tree

The integration was simulated on a throw-away branch (`sim/verify`, in a
temporary worktree, `origin/dev` as its base). The simulation ran **on
the local machine only** — no remote ref was changed, no PR was merged,
and the branch was never pushed.

```
git fetch origin
git worktree add /tmp/m13-sim-verify -b sim/verify origin/dev
cd /tmp/m13-sim-verify
git merge --no-ff --no-edit origin/feature/m13-demo-foundation   # PR #21
git merge --no-ff --no-edit origin/feature/m13-browser-e2e       # PR #22
```

**Result: no conflict in either merge.**

| Tree | SHA |
|---|---|
| integration candidate (`sim/verify`) | `9dc15c4fae306eecec49d86b3ea3496d3ede55b3` |
| PR #22 head (`d3bb2c0`) | `9dc15c4fae306eecec49d86b3ea3496d3ede55b3` |

> The two trees are equal **by construction**: merging PR #21 and then
> PR #22 into `dev` cannot change PR #22's own files, and `dev` is
> PR #21's ancestor, so the merge contributes nothing either. The
> property to re-check after any new commit is the equality itself:
>
> ```bash
> git rev-parse HEAD^{tree}                      # the candidate
> git rev-parse origin/feature/m13-browser-e2e^{tree}   # the PR head
> ```

```
git diff --stat origin/feature/m13-browser-e2e HEAD
# (no output — the trees are identical)
```

**The candidate tree is byte-for-byte the tree that CI run `46159807240`
verified** — that run's head IS the current PR #22 head `d3bb2c0`, and
its tree is the tree above. The integration introduces no change of its
own, so there is nothing new to regress and no reason to re-run the
full regression suite. The regression evidence already on record
applies unchanged:

| Suite | Result | Provenance |
|---|---|---|
| Backend (pytest) | 1586 passed, 0 skipped | CI run `46159807240` (head `d3bb2c0`) |
| Frontend unit / integration | 265 / 50 | CI run `46159807240` (head `d3bb2c0`) |
| Browser E2E (Chromium) | 18 passed | CI run `46159807240` (head `d3bb2c0`) |
| Pre-token probe | 13 checks passed | CI run `46159807240` (head `d3bb2c0`) |
| HTTP smoke | 79 checks | CI run `46159807240` (head `d3bb2c0`) |

### 2.3 The alternatives, and why they are worse

**Squash PR #21, then merge PR #22.** Simulated on a separate
throw-away branch:

```
git merge --squash dd352791807bcd1b9586220269d6b369b24840a3 && git commit
git merge --no-ff --no-edit origin/feature/m13-browser-e2e
```

Result: **three `add/add` conflicts** — `docs/M13-ACCEPTANCE-MATRIX.md`,
`docs/M13-FULLSTACK-DEPLOYMENT.md` and `scripts/demo_stack.sh`.

The reason is structural, not accidental. Squashing PR #21 replaces its
tip SHA with a new commit, so the merge base between the squashed `dev`
and PR #22 falls back to `377e8c8` — the point where all three files did
not exist yet. Both sides now "add" the same path, and git cannot decide
which one wins. The conflict would have to be resolved by hand, and the
resolution would be a **judgement about three substantive files** — not a
mechanical merge.

**Squash PR #22 onto PR #21.** The same conflict, in the same three
files.

**Rebase PR #22 onto PR #21.** Simulated; it **succeeded cleanly** and
produced the tree `5d1192f0` — the tree of the rehearsal-fix commit
`b53c197`. It rewrites all 26 commits though, so every commit gets a
new SHA and the comparison against the already-verified CI run becomes
a diff between two histories rather than a comparison between two trees.
The merge-commit method reaches the same tree with no rewrite and no
ambiguity. This is why the recommended step 6.3 is **retargeting the
base**, not rebasing the branch.

**Merge PR #22 directly onto `dev` without merging PR #21 first.**
Simulated; it also produced the tree `5d1192f0`. It is *not*
recommended: it would put PR #22's changes on `dev` while leaving PR #21
unmerged, so `dev` would carry the browser suite and the probe without
the demo foundation they are written against. It also leaves PR #21
behind, still open, with a base that is now already contained in `dev`.

**Recommendation: the `--no-ff` merge commit, PR #21 first, then PR #22
merged with a merge commit into the new `dev` — with PR #22's base
retargeted to `dev` in between (a GitHub-side operation, not a
`git rebase`).**

---

## 3. The clean-checkout rehearsal

### 3.1 What was done

A **separate worktree** was created from the integration candidate, at
`/tmp/m13-rehearsal-clean`, checked out detached at the candidate commit
`9bce86d` (the integration candidate at the time of the rehearsal —
its tree is `5d1192f0`). Nothing was copied into it from the working
environment: no `.env`, no virtualenv, no `node_modules`, no
configuration file.

The environment was created from the **template**, as the documentation
prescribes:

```bash
cp .env.demo.example .env.demo
# then: fresh POSTGRES_PASSWORD and INTERNAL_SECRET from `secrets.token_urlsafe`
# and the rehearsal's own ports / database names
```

The rehearsal used **its own compose project** (`sentinel-auth-m13-rehearsal`),
**its own ports** and **its own database names**:

| Component | Rehearsal | The operator's stack |
|---|---|---|
| PostgreSQL | `55460` | `55432` |
| Redis | `56390` | `56379` |
| API | `58010` | `58000` |
| Frontend | `55185` | `55173` |
| SMTP sink | `51035` | `51025` |
| Compose project | `sentinel-auth-m13-rehearsal` | `sentinel-auth-demo` |

The database names carried the `_demo` marker and the allowlist of
`scripts/e2e_fixtures_guard.py` was honoured
(`sentinel_core_demo`, `sentinel_detection_demo`, `sentinel_ml_demo`).

**The operator's running stack was not stopped, modified or reset.** The
operator's own PostgreSQL (`55432`) and Redis (`56379`) were already down
when the rehearsal started, and the rehearsal never touched them.

### 3.2 What was verified

| Step | Command | Result |
|---|---|---|
| start the stack | `scripts/demo_stack.sh start` | PostgreSQL healthy, three-database topology verified (13/7/3 tables), SMTP sink listening, API ready, frontend serving |
| seed | `scripts/demo_seed_demo.py --seed` | 4 users, 3 sessions, 3 device records; 5 alerts, 2 policies; 7 inference logs, 6 feature statistics |
| demo scenarios | `scripts/demo_scenarios.py --all` | **55 of 55 checks passed** |
| browser E2E | `scripts/e2e_run.sh --no-start` | **18 of 18 scenarios passed**, 0 skipped |
| pre-token probe | `scripts/demo_pre_token_probe.py` | **13 of 13 checks passed** |
| restart | `scripts/demo_stack.sh restart` | the stack came back up; the row counts were unchanged (`users=4 sessions=44 devices=4 alerts=14 attempts=70`) |
| acceptance command | `scripts/demo_stack.sh verify` | **55 of 55 checks passed** |

### 3.2a The final verification pass (integration preparation)

After the rehearsal, a further verification pass was run against the
**current** refs (`dev` `377e8c8`, PR #21 `dd35279`, PR #22 `d3bb2c0`).
It used a **disposable PostgreSQL on its own port** (`55470`), with the
three disposable CI demo databases and the four disposable test
databases provisioned by the repository's own bootstrap scripts. The
operator's databases and the operator's stack were not touched.

| Check | Command | Result |
|---|---|---|
| fixture guard + target guard + demo fixture + INET parity | `pytest tests/test_e2e_fixture_guards.py tests/test_e2e_fixture_target_guard.py tests/test_demo_fixtures.py tests/test_inet_driver_parity.py` | **199 passed, 0 skipped** — every DB-backed test ran; none was skipped |
| CORS origin validation | `pytest tests/test_cors_origin_validation.py` | passed |
| pre-token probe + hardening | `pytest tests/test_pre_token_probe.py tests/test_pre_token_probe_hardening.py` | passed |
| the whole backend suite | `pytest` with the disposable databases | **1582 passed, 0 skipped, 4 failed** |
| frontend unit | `npm test -- --run` | **265 passed** (18 files) |
| frontend lint | `npm run lint` | clean |
| frontend typecheck | `npm run typecheck` | clean |
| frontend build | `npm run build` | built in 1.80 s |

**The four backend failures are pre-existing and date-dependent — they
are NOT caused by either PR.** They are the four `TestMlSource` cases in
`tests/test_manager_analytics.py` (`test_ml_stats_lists_every_version_with_its_window_count`,
`test_ml_stats_inference_aggregate`, `test_ml_stats_by_status_is_zero_filled`,
`test_ml_stats_reason_codes_are_top_n_descending`).

The cause is a **fixed calendar date in the fixture**. The fixture writes
inference logs at `2026-10-30 10:00Z` and `2026-10-31 10:00Z`; the
`ml-stats` endpoint's **default** window is 30 days ending at
`utc_now()`. From `2026-11-29 10:00Z` onwards the earlier day falls out
of that window, the aggregate sees 2 inferences instead of 4, and the
assertions fail.

Three independent pieces of evidence:

1. **The same four tests fail identically on the untouched baseline.**
   `origin/dev` (`377e8c8`) was checked out into a separate worktree and
   the same suite was run against the same disposable databases:
   **4 failed, 1021 passed, 31 skipped** — the same four failures, with
   none of PR #21's or PR #22's code present.
2. **Neither PR touches the code involved.** `git log origin/dev..origin/feature/m13-browser-e2e`
   reports **0 commits** for `tests/test_manager_analytics.py` and
   **0 commits** for `app/manager.py`. The failing assertion and the
   window logic are exactly as they were before M13.
3. **The data and the endpoint are correct; only the window anchor
   moved.** Calling the *same* endpoint with an *explicit*
   `from=2026-10-01T00:00:00Z&to=2026-11-30T00:00:00Z` — a window that
   covers the fixture dates — reproduces the test's expected values
   **exactly**: `total=4`, `anomalies=1`, `errors=1`, `degraded=1`,
   `avg_processing_ms=7.0`, `by_status={ready: 2, degraded: 1, error: 1}`
   and the reason codes in the asserted order
   (`high_fail_count`, `new_device`, `unusual_hour`). The default
   window on the same data returns 2 of 4. Nothing about the fixture or
   the endpoint changed — only the anchor.

Why CI is green: run `46159807240` executed on **2026-11-28**, when the
fixture dates were still inside the default 30-day window. **This is a
latent time bomb in the M9 manager-analytics suite, not a defect of
M13.** It will start failing on `dev` — and on any branch that carries
the M9 code — on any run dated on or after `2026-11-29`. It is recorded
in section 5.2 as a known limitation and it is **out of scope for this
handoff**: fixing it means making the fixture relative to "now" (or
pinning the window in the request), which is a change to a suite that
neither PR touches.

### 3.3 What was verified, and how

Three tiers, kept apart on purpose:

* **Automated** — the seed, the 55 demo scenario checks, the 18 browser
  E2E scenarios, the 13 pre-token probe checks, the restart-and-compare.
  Every number in the table above comes from a command that ran.
* **Manual** — the defence script in `docs/M13-DEFENSE-SCRIPT.md` is a
  10–15 minute **walk-through with a human narrating it**. It was
  **not** performed as a narrated live presentation in this rehearsal;
  the individual checks it depends on were run and passed
  individually. No claim is made here that a live, narrated
  presentation took place.
* **Read only** — `docs/M13-DEFENSE-SCRIPT.md` section 6 (the manual
  browser walk-through) and the questions reserved for the defence were
  read, not executed end to end.

### 3.4 The rehearsal found three real defects

The rehearsal was worth running: it surfaced three defects that the CI
suite does not cover, all of them in the **operating instructions**, not
in the product logic. All three are fixed in this round.

**Defect 1 — `scripts/demo_stack.sh verify` called a script that does not
exist.**

```python
python3 scripts/demo_verify.py
```

`scripts/demo_verify.py` was never committed to the repository. The
command was documented in `docs/M13-FULLSTACK-DEPLOYMENT.md` §3 and in
the script's own usage text, and it failed with
`No such file or directory`. **Fixed:** `verify` now runs the demo
scenarios, which *are* the demo's acceptance checks, and it exports the
environment the scenarios need.

**Defect 2 — `scripts/demo_scenarios.py` hard-coded the API port
`58000`.**

A rehearsal on non-default ports sent the scenarios to **another
stack's API** — in this case the operator's, which answered `500` for
every login. The scenario script also read `CORE_DATABASE_URL`,
`DETECTION_DATABASE_URL` and `INTERNAL_SECRET` from the **shell**, so a
stale exported variable could redirect its database writes and its
internal-boundary calls.

**Fixed:** the scenario script now reads `.env.demo` itself, and **the
file wins over the shell**. The API address comes from `CORE_APP_URL`
(and from `APP_HOST`/`APP_PORT`), so it can no longer drift onto a
hard-coded port.

**Defect 3 — `scripts/demo_seed_demo.py` read the database URLs from the
shell.**

With a stale `CORE_DATABASE_URL` still exported, the seed wrote its
fixtures into a **different stack's** databases than the ones the demo
was serving. The seed prints the targets it is about to write to, and
that line is what exposed it.

**Fixed:** the seed reads `.env.demo` itself, and the file wins over the
shell. The same rule now applies to the scenario script and to the
internal secret.

The documentation was corrected alongside the code:

* `docs/M13-FULLSTACK-DEPLOYMENT.md` §2.1 now installs the frontend
  dependencies **before** the first start — without them the start
  fails with
  `setsid: failed to execute ./node_modules/.bin/vite: No such file or directory`.
* §2.2 states that the environment **file** is the authority and that
  no `export`/`source` is needed.
* §2.4, §2.5 and the new §2.6 say the same for the seed, the scenarios
  and `verify`.
* §10.6 and §11 record the three symptoms with their fixes.

---

## 4. The product scope that is being handed over

| Workflow | Evidence that exists | Rehearsal result | Limits |
|---|---|---|---|
| Login / MFA / session / refresh / logout | 1586 backend tests; E2E-08 (4 race scenarios) | scenarios A, E2E-08 green | local demo stack only |
| Trusted device | 1586 backend tests; E2E-03 | scenario B green | one device per account in the fixtures |
| RBAC | 1586 backend tests; E2E-07 (3 scenarios) | scenario set green | four roles, no tenancy |
| Detection by rule | 1586 backend tests; probe | probe 13/13 green | rules are the demo's own; `critical` is reachable |
| Pre-token gate | probe; `scripts/demo_pre_token_probe.py` | RUN 1 `token=HELD`, RUN 2 `token=ISSUED` | two real logins per run |
| SOC investigation | 1586 backend tests; E2E-02, E2E-03, E2E-04 | scenarios C, D green | seeded alerts plus the ones the probe raises |
| Protective actions | 1586 backend tests; E2E-04 | scenario D 9/9 green | `REVOKE_SESSIONS` and `REQUIRE_MFA` |
| Policy lifecycle | 1586 backend tests; E2E-05 | scenario E green | one active policy at a time |
| Manager analytics / degraded behaviour | 1586 backend tests; E2E-06 (3 scenarios) | scenario F green | the ML source is degraded by design |

### 4.1 What is seeded, and what is real

**Seeded** — written by `scripts/demo_seed_demo.py`, deterministic and
idempotent:

* 4 users (`demo_user`, `demo_analyst`, `demo_admin`, `demo_manager`)
  with their roles, 3 sessions and 3 trusted-device records;
* 5 alerts and 2 policies in the detection context;
* 7 inference logs and 6 feature statistics in the ML context.

**Real** — produced by the run, not written by a fixture:

* every login, every MFA challenge and every session refresh;
* the two login attempts the pre-token probe makes, and the DETECTION
  scoring they trigger (`impossible_travel` + `multiple_failures`);
* the protective action that follows from the `critical` risk level;
* the alerts the pipeline raises for those attempts.

**The probe can create a `critical` alert and revoke the demo account's
sessions — and that is a legitimate protective action, not a leak.** The
Detection context asks Core to enforce `REVOKE_SESSIONS` through the
internal boundary; the revocation is the system working. The probe
restores the one-time MFA flag it found, and reports exactly what it
leaves behind.

**The ML model has not been promoted.** `ML_MODEL_PATH` is empty by
design, the analytics endpoints answer in degraded mode, and the
dashboard says `active_model_version=None`. No claim is made that any
model has reached a quality threshold.

**The scope is a local demo stack, and the browser is Chromium.** The
18 browser scenarios were exercised against Chromium only; no other
browser engine has been run.

**The rubric has not been checked against the original.** There is no
rubric document anywhere in the repository that states a scoring scheme
for the defence. This plan therefore does not add one, and it does not
add a public-deployment, load-test or ML requirement that the repository
does not already contain.

---

## 5. The known limitations, kept apart from the blockers

### 5.1 Blockers

**None.** There is no identified blocker to the integration.

### 5.2 Known limitations

| Limitation | What it means |
|---|---|
| **A date-dependent test in the M9 manager-analytics suite now fails** | The four `TestMlSource` cases in `tests/test_manager_analytics.py` write inference logs at fixed dates (`2026-10-30`, `2026-10-31`) and read them through `ml-stats`, whose **default** window is 30 days ending at `utc_now()`. From **2026-11-29 10:00Z** the earlier date falls out of that window and the assertions fail. This is **pre-existing** — it fails identically on the untouched `origin/dev` (`377e8c8`), and **neither PR #21 nor PR #22 touches `tests/test_manager_analytics.py` or `app/manager.py`**. The endpoint itself is correct: with an explicit window covering the fixture dates the aggregate matches the assertions exactly. CI run `46159807240` was green because it ran on **2026-11-28**, before the date rolled over. It is a latent failure in the M9 suite, **not an M13 defect**, and it is **out of scope here** — fixing it means making that fixture relative to "now". |
| The event-loop test is intermittent | `test_the_endpoint_does_not_block_the_event_loop_while_locked` failed in one CI run and passed on rerun; it also passed locally, ten times in a row. The root cause is **not confirmed**. The test and its threshold are unchanged. This is **not** a fixed bug, and the cause is **not** attributed to runner load — there is no evidence for that. |
| The browser suite is Chromium-only | no other engine has been exercised |
| The demo is local-only | no public deployment, no production data, no real users |
| The ML source is degraded | no promoted model; the analytics answer with the degraded envelope by design |
| The pre-token probe leaves real traffic behind | sessions, refresh tokens, MFA transactions and the two login attempts **remain**. The probe reports them; it does not hide them. |
| `verify` and the scenarios need the demo stack running | they are not standalone checks |
| The rehearsal used Podman, the CI used Docker | the container runtime differs; the compose overlay and the schema staging handle both |

---

## 6. The sequence to execute once the OWNER allows the merge

> This section is an **instruction for a future run**. None of it has
> been executed. No PR has been merged, no base has been changed, and
> `dev` and `main` are untouched.

**1. Verify that the refs have not moved.**

```bash
git fetch origin
git rev-parse origin/dev
git rev-parse origin/feature/m13-demo-foundation
git rev-parse origin/feature/m13-browser-e2e
```

Compare against §1. If any SHA differs, **stop** and re-run the
simulation of section 2.2 against the new tips before going on. The
simulation is cheap — it is two merges in a throw-away worktree — and
it is the check that proves the candidate tree still equals the
CI-verified tree.

**2. Merge PR #21 with a merge commit.**

```bash
gh pr merge 21 --merge --repo Albert-Tuan/sentinel-auth
```

**3. Move PR #22's base to `dev`.**

```bash
gh pr edit 22 --base dev --repo Albert-Tuan/sentinel-auth
```

This is a **GitHub-side retarget**, not a `git rebase`: it changes which
branch PR #22 is compared against. No commit is rewritten, no SHA
changes, and the contributor's branch is not pushed again.

**4. Check the diff, the conflicts and the checks in the new state.**

```bash
gh pr view 22 --json baseRefName,mergeable,mergeStateStatus,statusCheckRollup
gh pr diff 22 --repo Albert-Tuan/sentinel-auth --name-only
```

The diff of PR #22 against the new `dev` must contain only PR #22's own
files — the browser suite, the probe, the fixture guards and the M13
documentation. Anything from PR #21 appearing in that diff would mean
the base did not move as intended.

The expected file list was checked against the simulation of section 2.2
and is exactly **51 files**: **33 added** (`frontend/e2e/**`,
`frontend/playwright.config.ts`, `frontend/tsconfig.e2e.json`,
`scripts/cors_origins.sh`, `scripts/demo_pre_token_probe.py`,
`scripts/e2e_fixtures*.py`, `scripts/e2e_run.sh`, **six** new
`tests/test_*` modules and the three M13 documents) and **18 modified**.
None of the modified files was touched by PR #21 — each was changed by
PR #22 alone, so none of PR #21's own work can leak into this diff.

The simulation also proved that the retarget does not change the diff:
the file list of the simulated retargeted PR (#22 against the new `dev`)
is **byte-identical** to the file list of PR #22 against its current
base. Retargeting the base therefore cannot introduce a file that was
not already reviewed.

**5. Merge PR #22 only if every condition holds.**

* `mergeable` is `MERGEABLE`;
* `mergeStateStatus` is `CLEAN`;
* every status check is `SUCCESS`;
* the diff looks as described in step 4.

```bash
gh pr merge 22 --merge --repo Albert-Tuan/sentinel-auth
```

**6. Confirm the CI on `dev` and record the final integration SHA.**

```bash
gh run list --branch dev --limit 5
git rev-parse origin/dev
```

The final integration SHA — the commit `dev` points at after both merges
— is the SHA to record in the acceptance matrix.

**7. The checks to run after EACH merge, not only at the end.**

After **step 2** (PR #21 merged, PR #22 still stacked):

```bash
gh pr view 22 --json baseRefName,mergeable,mergeStateStatus
gh run list --branch dev --limit 3
```

Expect: PR #22's base is still `feature/m13-demo-foundation`, the state
is still `CLEAN` / `MERGEABLE`, and `dev`'s CI has run on the merge
commit.

After **step 3** (base retargeted):

```bash
gh pr view 22 --json baseRefName,mergeable,mergeStateStatus
gh pr diff 22 --name-only | wc -l   # must be 51
```

Expect: the base is `dev`, the state is still `CLEAN`, and the diff is
exactly the 51 files listed in step 4.

After **step 5** (PR #22 merged):

```bash
gh run list --branch dev --limit 3
git rev-parse origin/dev^{tree}
```

Expect: `dev`'s CI is green, and `origin/dev^{tree}` equals
`9dc15c4fae306eecec49d86b3ea3496d3ede55b3` — the tree of PR #22's head.
If it does not, the integration did not land the tree CI verified, and
the merge must be investigated before anything else is done.

**The local simulation in section 2.2 is not evidence that GitHub has
merged anything, and it is not evidence that the target branch's CI has
run.** Those are established by steps 2 to 6 and by nothing else.
