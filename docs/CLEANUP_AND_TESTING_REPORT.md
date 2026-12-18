# Codebase Cleanup, Test-Speed & E2E-Coverage Report

Date: 2026-12-17 · Scope: full-repo scan (app/ 88,453 LOC across 193 modules; tests/ 121,638 LOC),
instrumented unit run (`--durations=60`, 2514 tests, 331.75 s), integration timing sample,
e2e fixture/sleep audit, git-tracked-file audit, disk-usage audit.

---

## Part 1 — Dead weight, dead ends, unfinished implementations

**Good news first:** `app/` contains **zero** `TODO`/`FIXME`/`HACK`/`XXX` and zero
`NotImplementedError` stubs. The unfinished work is not marked in code — it hides in
unreferenced modules, shadowed routes, and stale tests (below).

### 1.A Unreferenced modules — safe to delete (verified by import-reference scan across
app/, tests/, scripts/, tools/, run.py + dynamic-import string patterns; `scratch/unused_scan.py`)

| File | LOC | Why dead | Verdict |
|---|---|---|---|
| `app/forms/entry_form.py` | 0 | **Empty file** | delete |
| `app/utils/json_encoder.py` | 16 | never imported | delete |
| `app/utils/language_choices.py` | 70 | superseded by `app/utils/comprehensive_languages.py` (which `app/forms/settings_form.py:17` imports) | delete |
| `app/utils/api_key_auth.py` | 116 | Bearer-key decorator never wired; note `tests/unit/test_api_key_auth.py` exists but does **not** import it (it tests werkzeug hashing instead — misleading name) | delete (or wire up + rename test) |
| `app/database/basex_connector_simple.py` | 216 | "simple connector without pooling", superseded by `basex_connector.py` | delete |
| `app/services/validation_cache_adapter.py` | 509 | bridge to `UnifiedValidationPipeline`, never wired | delete |
| `app/forms/enhanced_language_field.py` | 652 | superseded | delete after one manual grep |
| `app/services/data_migration.py` | 978 | one-off SQLite→PostgreSQL migration, long since applied | move to `migrations/` or delete |

Total reclaim: **~2,750 LOC**.

### 1.B Dead routes — route shadowing (same rule + overlapping methods; first-registered wins)

Found by building the app (`create_app('testing')`, 453 routes) and diffing duplicate rules
(`scratch/route_shadow_scan.py`). 43 duplicate rules total: 32 are legitimate method-splits
(GET vs POST via separate views — fine), **5 are true shadows**:

1. **`/`** — LIVE: `main.index` (`app/views.py:132-133`, renders dashboard HTML; `main_bp`
   registered `app/__init__.py:257`). DEAD: inline `@app.route("/")` JSON-status `index`
   (`app/__init__.py:628-629`). Different contract (HTML vs JSON) — whoever "fixed" `/` in
   `__init__.py` was editing dead code. → delete the `__init__.py` copy (or expose as `/status`).
2. **`/api/entries/*` (7 rules)** — `entries_bp` (`app/api/entries.py:20`) is registered
   **twice**: nested under `api_bp` (`app/api/__init__.py:20`, registered `app/__init__.py:221`
   → endpoints `api.entries.*`) **and** directly (`app/__init__.py:308` → endpoints `entries.*`).
   The nested registration wins; the direct one is fully dead. Same handler module, so no
   behavioral risk — pure redundancy. → delete the direct registration + its import.
3. **`/api/ranges`** — LIVE: `ranges.get_all_ranges` (`app/api/ranges.py:20`, registered
   `app/__init__.py:234`). DEAD: `additional_api.get_all_ranges` (`app/routes/api_routes.py:93`,
   `Blueprint('additional_api', url_prefix='/api')` registered `:270`) — a *different*
   implementation. → delete the dead copy (check whether other routes in `api_routes.py` are live first).
4. **`/api/validation/rules`** — LIVE: `validation.get_validation_rules`
   (`app/api/validation.py:444`, registered `:229`) — returns a **hardcoded minimal rules dict**.
   DEAD: `validation_service.get_validation_rules` (`app/api/validation_service.py:339`,
   registered `:297`) — the *real* `ValidationEngine`-driven rules + metadata.
   ⚠ **This is a latent bug, not just dead weight:** the richer implementation is unreachable;
   API consumers get stub-like hardcoded rules. → decide which should be live (likely
   `validation_service`), delete the other.
5. **`/browser`** — LIVE: `main.word_sketch_browser` (`app/views.py:2667-2669`). DEAD:
   `word_sketch_browser.browser` (`app/routes/word_sketch_routes.py:19`, registered `:404`) —
   identical impl (renders `word_sketch/browser.html`). → delete `word_sketch_routes.py`
   + registration (the API side `word_sketch_api` at `:382-383` is separate and live).

### 1.C Stale / placeholder e2e tests — ✅ DONE (2026-12-17, see Execution status)

- `tests/e2e/test_large_file_crud.py:326` → `page.goto(f"{base_url}/dictionary/{dictionary_id}")`
  and `:463` → `/curate/{dictionary_id}` — **these routes no longer exist** (current:
  `/projects/<id>/dictionaries`, `/workbench/worksets/<id>/curate`). The tests navigate to 404s.
  → update URLs or delete.
- `tests/e2e/test_large_file_crud.py:615` → `pytest.skip("Generation not implemented - generate externally")` — abandoned feature test. → delete the skipped test.
- `tests/e2e/test_component_flow_playwright.py` — entire class is `assert True  # Placeholder`. → delete.
- `tests/e2e/test_playwright_hello.py` — trivial smoke (`goto /` + title regex). → keep only if
  folded into a real smoke test; otherwise delete.

### 1.D Git-tracked junk (in the repo, costs clone size + confuses search)

- **`.history/`** — 185 tracked files (51 MB on disk), VS Code Local History. `.gitignore`
  lists it, but the files were committed before the ignore rule. → `git rm -r --cached .history`.
- **`scratch/`** — 21 tracked ad-hoc debug scripts (`test_pos_coherence*.py`,
  `test_debug_audit_flow*.py`, `test_full_audit*.py`, …). → `git rm -r --cached scratch`
  (keep locally) or delete.
- **4 tracked PNG screenshots at root**: `after-save`, `entry-form-state`, `home-page`,
  `search-page` (all 1050×1441). → `git rm --cached` (or move under `docs/screenshots/`).
- **16 one-off root scripts**; 14 of 16 have **zero references** anywhere:
  `analyze_lift_traits`, `check_bidirectional_relations`, `cleanup_project`,
  `find_non_standard_ids`, `fix_flask_test_server`, `fix_parser`, `generate_endpoint_doc`,
  `refactor_non_standard_ids`, `repro_ranges`, `reproduce_concurrency`, `validate_rng`,
  `test_allomorph_header_support`, `reset_basex_password`, `setup_basex_password`
  (`check_jinja` 5 refs, `migrate_project_settings` 1 ref — keep those two or move to `scripts/`).
  → move to `scratch/` (untracked) or delete.
- **Root debug artifacts**: `ipa_report_ate_expected.txt`, `ipa_report_ate_suspect.txt`,
  `ipa_report_foreign_chars.txt`, `ipa_report_unk_entries.txt` (~230 KB), `failure.log` (38 KB),
  `basex.log`, `codebuff.json`, `HELP_PREVIEW.html`. → delete or move to `scratch/`.
- **`cookies.txt`** (131 B) — contains captured HTTP cookies; **security hygiene: delete**
  and ensure it stays gitignored.
- **`reasonix.toml`** — agent-tool permission config with machine-specific absolute paths and
  stale one-shot bash allowrules. → delete or gitignore (do not track).
- **`pairs.json` (5.5 MB) + `triples.json` (10.5 MB)** — referenced only by
  `scripts/ipa_training/*`, `scripts/test_byt5_train.py`, `extract_ipa_pairs_direct.py`
  (research data). → keep but consider moving under `research_data/` or git-LFS.
- **`validation_rules.json` (17.8 KB) vs `validation_rules_v2.json` (19.8 KB)** — both
  referenced (`app/services/validation_engine.py`, `validation_rules_service.py`,
  `backup_service.py`). → determine which is canonical; delete the other or document the split.

### 1.E Untracked filesystem junk (disk hogs)

- **`app/instance/` — 1.2 GB LEGACY.** The live instance dir is **`/home/milek/flask-app/instance`**
  (root) — verified empirically: `create_app('testing').instance_path` →
  `/home/milek/flask-app/instance` (Flask 2.3.3 `auto_find_instance_path()` puts it *next to*
  the `app/` package). Live proof: root `instance/backups` has 718 entries incl. files modified
  minutes ago; `instance/debug.log`, `instance/prompt_templates.json`,
  `instance/operation_history.json` all current.
  `app/instance/` contains: `backups/` (190 files, 11 MB, last touched **2025-12-19** — orphaned
  `badvr_db_backup_*`, `debug_db_backup_*`, `dictionary_backup_*.zip`) and `ipa_models/`
  (1.2 GB, Jul 10; the root copy is 2.3 GB, Jul 12).
  → **archive the 11 MB of old backups elsewhere, verify the root `instance/ipa_models` is a
  superset, then delete `app/instance/` entirely.** (Do not delete before checking the old
  backups aren't the only copy of something.)
- **Misquoted-shell-command dirs at root**: `'` (contains `tmp/exp_existing_3558cp1n'`,
  `tmp/ext_backups__1j21b0b`, `tmp/ext_backups_pn0zrgyz` — copies of /tmp probe backups),
  `'a5_probe_backup_20260810_202545.lift.export_tmp'`, `exp2_backup_20260810_120000_abc123.lift.export_tmp`.
  → delete (contents are duplicates of /tmp exports).
- **`venv/` (4.6 MB) + `tmp_venv/` (19 MB)** — `.venv/` is canonical. → delete both.
- **`htmlcov/` (7.7 MB), `coverage/` (3.8 MB), `compiled/` (56 KB), `tmp/`, `e2e_test_logs/`** —
  runtime artifacts, all gitignored. → safe to delete anytime; add to a `make clean`.
- **`tests/` is 258 MB** — mostly fixture LIFT files; `minimal/` (3.7 MB) **is** referenced
  (`tests/integration/test_ui_ranges_phase4.py`, `scripts/trim_lift_ranges.py`) — keep.
  Audit the biggest fixture dirs separately before touching.
- Keep: `BaseXClient/` (live package — `import BaseXClient` resolves to it), `sample-lift-file/`,
  `sample-list/`, `sample_2/`, `sample_3/` (referenced by tests), `specs/`, `migrations/`
  (19 one-off scripts — consider consolidating), `sql/`, `tools/`.

### 1.F Structural anti-patterns spotted while scanning (fix-worthy, not dead weight)

1. **CWD-relative model paths** — ✅ FIXED (2026-12-17, see Execution status):
   `app/services/ipa_byt5_service.py:67,76` and
   `app/services/ipa_anomaly_service.py:125,134` use `os.path.join("instance", "ipa_models")`
   — resolves differently depending on the process CWD (root vs `app/`). This is very likely how
   `app/instance/` came to exist. `IPA_MODEL_DIR` env override exists. → use
   `current_app.instance_path` instead.
2. **`test-summary.sh`** runs `pytest tests/integration/ -m integration` but only **180 of 228**
   integration files carry the marker → the "summary" silently runs a subset. → drop `-m` or
   add markers consistently.
3. **CI is off**: `.github/workflows/ci-cd.yml` — "Automatic triggers disabled to avoid
   expensive runs"; only `workflow_dispatch`. Nothing gates regressions automatically. → see
   Part 2/3 recommendations (with xdist + sleep removal, CI becomes affordable again).
4. **`docs/`**: 64 files, 19 of them plans/summaries/reports for completed work
   (e.g. `BACKUP_UI_IMPLEMENTATION_PLAN.md`). → archive completed plans under `docs/archive/`.
5. `app/api/validation_service.py:469` carries a NOTE that batch validation is implemented
   elsewhere — consistent with the shadowing mess in 1.B.4; clean up while fixing routes.

---

## Part 2 — Test speed

### Measured baseline

| Suite | Size | Time | Notes |
|---|---|---|---|
| unit | 2,514 tests | **331.75 s (5:31)** | `--durations=60` run; top-60 ≈ 280 s of it — the tail (2,449 tests) is cheap |
| integration | 1,547 tests | **~45–60 min (extrapolated)** | sample: `test_account_lifecycle.py` = 13 tests / 24.7 s; per-test *setup* alone 1.05–3.81 s |
| e2e | 14 files via `run_e2e_tests.sh` | sequential, `timeout 180`/file | 286 `wait_for_timeout` calls ≈ **154 s** + 60 `time.sleep` ≈ **33 s** of pure sleeping; 11 files use `networkidle` |

### Unit-suite fixes (ranked, with measured savings)

1. **Kill the real-time retry sleeps — saves ~95 s (29% of the suite).**
   `tests/unit/test_drop_sessions_logging.py::test_drop_logs_sessions` (47.4 s) and
   `tests/unit/test_import_lift_drop_retry.py::test_import_lift_replace_drop_fails` (47.1 s,
   plus `…retries_drop` 3.3 s and `…initialize_database_retries_drop` 2.0 s) exercise
   `_drop_db_with_retry` (`app/services/dictionary_service.py:111-168`). On each locked-DB
   failure the code does a **real `time.sleep`**; the `_import_lift_replace_with_ranges` caller
   (`:4777`) passes `max_retries=8, sleep_seconds=1.0, backoff=True` → 1+2+4+8+8+8+8 = **39 s of
   sleeping** plus session-kill overhead. The tests correctly verify retry *logic* (attempt
   counts, session killing) — they just pay wall-clock for it.
   **Fix (one line per test):** `monkeypatch.setattr("app.services.dictionary_service.time.sleep", lambda s: None)`.
   No production change; retry semantics still covered.
2. **Cache the WordNet corpus — saves ~40–50 s (and speeds production).**
   `WordNetProvider.to_clsf()` (`app/services/coverage_check/providers/wordnet_provider.py:63+`)
   iterates `wn.all_synsets()` (**~117 k synsets**) and rebuilds the entries dict on **every
   call**. Each test that triggers it pays 6–7 s: 4 × `TestWordNetProvider` (6.45+6.76+7.27+4.61 s),
   `test_coverage_api.py::TestSenseAlignmentAPI::test_alignment_no_dict` (**11.7 s** — the
   no-dictionary path still builds provider data), `test_alignment_single_word`,
   `test_service.py::test_check_sense_alignment` (6.3 s), `test_wordnet_word_bank` (3.4 s).
   **Fix:** `functools.lru_cache` (module-level, keyed by language/target_language) around the
   corpus build, or build once per provider instance and memoize; tests can additionally share a
   module-scoped fixture. If the API constructs providers per request, production pays the same
   6 s today — this is a real inefficiency, not just test debt.
3. **Rescope the `db_app` fixture — saves ~60–100 s.**
   `tests/unit/conftest.py:55` is **function-scoped**: full `create_app('testing')` +
   `db.create_all()` + `db.drop_all()` per test; 13 unit files use it. CSS tests show setups of
   0.7–4.3 s each (`test_css_mapping_baseline.py` 4.27 s + 3.47 s; ~15 `test_css_render_entry_*`
   setups at 0.7–1.1 s).
   **Fix:** session-scoped app with a safe per-test reset (delete rows created by the test, or
   transaction rollback) — migrate file-by-file, keeping `drop_all/create_all` only where a file
   truly needs schema isolation.
4. **Consolidate Jest subprocess calls — saves ~20 s.**
   `tests/unit/test_js_integration.py` + `test_js_test_integration.py` spawn
   `npx jest --version` per availability check (`tests/js_test_runner.py:55-70`, ~0.7 s × ~6
   call sites) and full jest runs (4.1–4.9 s × ~4) + `node --check` sweeps.
   **Fix:** session-scoped runner with cached availability; one jest invocation for all patterns;
   or move behind `@pytest.mark.js` and run as a separate (non-default) job.
5. **Install `pytest-xdist` and parallelize — 4–8× on top of the above.**
   Not currently installed. Unit tests are mock-isolated (`mock_external_dependencies`,
   `isolate_cache`) → `pytest -n auto --dist loadscope` is safe for unit; keep integration/e2e
   serial (shared BaseX) or give workers their own DBs (see below). Estimated: unit 5:31 → **<1:30**
   combined with fixes 1–4 (which remove the serial bottlenecks that load-balancing can't fix).

### Integration-suite fixes

- **The per-test tax is `ensure_clean_basex_db`** (`tests/integration/conftest.py:654`,
  autouse, function-scoped): disconnects connectors, clears operation history,
  `delete_all_lift_entries`, then **re-seeds 3 entries via real BaseX round-trips — for every
  one of 1,547 tests** (~1.5–2 s each ≈ **40+ min**). Plus autouse `reset_database_connections`,
  `app_context`, `reset_ranges_service_parser`, etc.
  **Fixes, in order of value:**
  1. *Surgical cleanup*: most integration tests create uniquely-IDed entries; track created IDs
     per test and delete only those in teardown; full wipe only for tests marked
     `@pytest.mark.needs_clean_db` (destructive flows: drop/replace/merge).
  2. *Snapshot-swap instead of wipe*: e2e already discovered this —
     `tests/basex_test_utils.py:350 reset_basex_database` swaps XQuery resources and its
     docstring calls it "the main e2e slowness fix". Port that mechanism to integration.
  3. *Parallelize*: test DB names are already timestamped per session
     (`test_20261217_0103_session_8d4f94`); add a per-xdist-worker suffix and run
     `--dist loadfile -n 4` → ~4× on a multi-core box.
- `test-summary.sh`: drop `-m integration` (see 1.F.2) so it actually summarizes the suite.

### E2E-suite fixes

1. **Replace fixed sleeps with condition waits — removes up to ~187 s of pure sleeping.**
   286 `wait_for_timeout` calls (154.2 s total) + 60 `time.sleep` (32.9 s). Heaviest files:
   `test_validation_rules_admin_playwright.py` (44 waits), `test_multisense_entry_e2e.py` (39),
   `test_ranges_editor_playwright.py` (31), `test_examples_e2e.py` (31),
   `test_semantic_domains_e2e.py` (29). Mechanical conversion to
   `expect(locator).to_be_visible()` / `wait_for_selector` — typically 5–10× faster *and*
   removes flake (fixed sleeps are both too slow on fast machines and too short on slow ones).
2. **Drop `networkidle`** (11 files) — unreliable with polling/long-polling apps and forces
   full quiet periods; wait for the specific DOM state instead.
3. **Parallelize `run_e2e_tests.sh`**: it runs 14 files *sequentially* with `timeout 180` each.
   pytest-playwright + xdist (`-n 4 --dist loadfile`) with the session browser shared and
   per-test contexts (already the fixture design: session `browser`/`storage_state`,
   function `page`) parallelizes well as long as tests don't share mutable DB rows — pair with
   per-worker test databases.
4. Fixture hygiene is already good (session-scoped servers/browser, function-scoped
   `test_database` reset via resource swap). No change needed.

---

## Part 3 — E2E coverage gaps & proposed tests

### Currently covered (by URL reach)

`/entries` CRUD + add/edit (~128+50 hits), `/settings` (29), `/ranges-editor` (21),
`/workbench/query-builder` (20), `/workbench/bulk-operations` (15), `/validation-rules-admin`
(15), `/activity-log` (14), `/workbench/worksets` (+curation) (11+3),
`/projects/<id>/dictionaries` (10), `/` (9), `/coverage` (6), `/backup/management` (5),
`/auth/profile` (4), `/search` (2), `/export/markdown` (2), `/auth/login|logout` (2+1),
`/validation` (1), `/import/lift` (1).

### Gaps — core functionality with **zero** e2e coverage (proposals in priority order)

| # | Gap | Routes | Proposed test & core scenario |
|---|---|---|---|
| 1 | **Merge/Split** (highest data-loss risk) | `/api/merge-split/*` (9 routes) | `test_merge_split_e2e.py`: create 2 entries w/ distinct senses → merge → assert merged senses present, no data loss (sense counts), redirect correct → undo via operation history → assert original entries restored. Destructive-marked. |
| 2 | **Auth: register + password reset** | `/auth/register`, `/auth/forgot-password`, `/auth/reset-password`, `/auth/change-password` | `test_auth_password_flow_e2e.py`: register → login → change password → logout → login w/ new password. Forgot-password with mocked SMTP (capture reset link) → token works once → second use rejected → expired token rejected. |
| 3 | **Import pipelines** | `/import/csv`, `/import/list-xml` (FieldWorks), `/import/shoebox`, `/import/mappings`, `/settings/import-lift-replace` | `test_import_pipelines_e2e.py`: upload small fixtures (`sample-lift-file/`, `minimal/` exist) per format → assert entry counts + spot-check one field per format. Lift-replace: assert backup-confirmation prompt appears before destructive drop. |
| 4 | **User management UI** | `/api/users/*` (~11 routes) + admin pages | `test_user_management_e2e.py`: create user → assign role → deactivate → assert deactivated user blocked at login gate. |
| 5 | **Export pipelines** | `/export/lift`, `/export/html`, `/export/download` | `test_export_roundtrip_e2e.py`: export a workset as LIFT → download → assert archive contains expected entry IDs → (optionally) re-import and diff. |
| 6 | **Settings: API keys + projects** | `/settings/api-keys`, `/settings/projects/create\|delete\|field-visibility`, `/settings/drop-database` | `test_api_keys_settings_e2e.py`: create key → copy shown once → key authenticates an API call → revoke → call rejected. Project create → add dictionary → delete project (destructive: confirm dialog asserted). |
| 7 | **Word sketch browser** | `/browser`, `/api/word-sketch/*` (~10 routes) | `test_word_sketch_browser_e2e.py`: load page → search lemma → collocation grid renders → POS filter narrows results. (Note: `/browser` currently served by the views.py copy — see 1.B.5.) |
| 8 | **Tools hub** | `/tools`, `/tools/batch-edit`, `/tools/bulk-edit`, `/tools/pronunciation`, `/tools/clear-cache`, `/tools/validation` | `test_tools_pages_e2e.py`: each page loads + one core action (batch-edit 2 entries; clear-cache shows feedback; pronunciation panel renders w/ mocked TTS). |
| 9 | **Spreadsheet / analytics / data-quality** | `/workbench/spreadsheet`, `/workbench/analytics`, `/data-quality`, `/corpus-management` | `test_analytics_spreadsheet_e2e.py`: inline-edit a cell in spreadsheet → persists after reload; analytics renders charts with seeded data; data-quality shows seeded issues. |
| 10 | **Display profiles / CSS UI** | `/display-profiles` UI | `test_display_profiles_e2e.py`: create profile → assign to entry → entry rendering changes (ties into the CSS-mapping unit layer). |
| 11 | **Setup wizard** | `/setup` | `test_setup_wizard_e2e.py` (destructive, fresh DB): run wizard to completion → redirects to dashboard → DB initialized. |
| 12 | **Help / static** | `/help` | fold into smoke test (low value; optional). |

Cross-cutting additions: assert the **401/403 gate** on every new API-touching flow (patterns
exist in `test_auth_gate.py`); add a **backup restore** e2e if `/backup/management` coverage
doesn't already exercise restore-with-confirmation (verify before building).

### CI recommendation (ties Parts 2+3 together)

Re-enable triggers in `.github/workflows/ci-cd.yml` once the cheap wins land:
per-PR = unit (xdist, ~1–2 min after fixes 1–5) + integration (xdist loadfile, ~10–15 min);
nightly/manual = full e2e (parallel workers). With fixes 1–4 in Part 2, the unit suite drops
from 5:31 serial to well under 2:00 — affordable to gate every PR again.

---

## Suggested execution order

1. ✅ **DONE — Zero-risk quick wins**: deleted `app/forms/entry_form.py` + 7 other dead
   modules (also `app/database/basex_connector_simple.py`, `app/forms/enhanced_language_field.py`,
   `app/services/validation_cache_adapter.py`, `app/utils/api_key_auth.py`);
   removed shadowed route registrations (dead inline JSON `/` index, duplicate `entries_bp`
   registration — now exactly once, nested under `api_bp`; deleted `app/routes/word_sketch_routes.py`;
   `app/api/validation.py` stub removed); fixed `test-summary.sh` (dropped `-m integration`);
   deleted root junk + `cookies.txt` + `reasonix.toml` + `HELP_PREVIEW.html` + 14 one-off scripts;
   `git rm` .history (231 files) + scratch; screenshots moved to `docs/screenshots/`;
   `app/services/data_migration.py` → `migrations/data_migration.py`.
2. ✅ **DONE (except `db_app` rescope — deliberately deferred, see status below):** sleep
   patching, WordNet cache, jest consolidation, xdist. Re-measured with `--durations`.
3. ✅ **DONE — real rules live** (user decision 2026-12-17): `validation_service_bp` serves
   `/api/validation/rules`; stub deleted; JSON-safety fix included (see status).
4. ⬜ **Integration teardown redesign** (1–2 days): surgical cleanup + snapshot-swap + per-worker DBs.
5. ⬜ **E2E sleep conversion + parallel runner** (1–2 days), then the new coverage tests (Part 3),
   merge-split first.
6. ⬜ **Disk cleanup** (after verifying old backups in `app/instance/backups` are superseded):
   remove `app/instance/`, misquoted dirs, duplicate venvs. *Destructive — needs explicit OK.*

---

## Execution status (2026-12-17)

### Unit-suite speed: 331.75 s → 189.38 s serial → **64.30 s parallel** (−81%)

| Run | Time | Notes |
|---|---|---|
| Baseline (before fixes) | 331.75 s | 2,514 tests |
| After fixes 1, 2, 4 + xdist install | 189.38 s serial | 2,506 passed / 6 skipped |
| `pytest tests/unit -q -n auto --dist loadscope` (22 cores) | 96.33 s | all pass |
| `pytest tests/unit -q -n 8 --dist loadscope` | **64.30 s** | **recommended** — best on this box |
| `pytest tests/unit -q -n 8` (default load) | 86.00 s | all pass |

- **Fix 1 (retry sleeps)**: tests monkeypatch `app.services.dictionary_service.time.sleep` —
  ~95 s of real sleeping eliminated (part of the 331.75→189.38 s drop).
- **Fix 2 (WordNet)**: `lru_cache` around the ~117 k-synset corpus build in
  `wordnet_provider.py` — removes 6–7 s per test from ~8 tests; also speeds production
  if providers are constructed per request.
- **Fix 4 (Jest)**: `tests/js_test_runner.py` now caches availability probes
  (`_probe_command` with `lru_cache`) and full jest runs (`_JEST_RUN_CACHE` keyed by
  `(realpath(project_root), cmd)`; `clear_jest_run_cache()` exposed for tests);
  `test_javascript_syntax_validation` compiles all files with `vm.Script` in a **single**
  `node -e` process instead of ~75 `node --check` spawns (1.78 s → 0.05 s).
  The two JS test files: 44.26 s → 15.46 s.
- **Fix 5 (xdist)**: `pytest-xdist==3.9.0` added to `requirements.txt`.
  **Caveat**: keep integration/e2e serial until per-worker test DBs exist — the session
  `basex_server` fixture (`tests/conftest.py:68` → `basex_test_utils.basex_server_context`)
  reuses an already-running server safely, but when none is running, N workers race the
  orphan-killer (`_cleanup_orphaned_test_servers`) and the port bind.

### `db_app` rescope — evaluated, deferred (deliberate)

Measured: 12 files / 296 tests use `db_app`; 70.69 s total in isolation, per-test setup
0.4–0.66 s (BaseX/Redis/ET are autouse-mocked, so `create_app('testing')` is cheap under
pytest — the 5.4 s cost only appears with a real BaseX round-trip). Rescoping to
session scope would save at most ~30–50 s, but `BaseXConnector.__init__`
(`app/database/basex_connector.py:29`) **instantiates `BaseXSession` eagerly and stores it**
(`self.session`) — a session-scoped app would pin the *first test's* mock session for the
whole suite, recreating exactly the singleton-leak pathology documented in the
`isolate_cache` fixture docstring (`tests/unit/conftest.py:28-31`). A safe rescope is a
file-by-file migration (connector rebuild per test) — ~1 day of work for diminishing
returns now that xdist delivers 64 s. **Decision: keep `db_app` function-scoped; revisit
only if the unit suite grows past ~5 min parallel.**

### Validation rules swap (item 3) — done + serialization bug fixed

- Stub `GET /api/validation/rules` removed from `app/api/validation.py` (NOTE at :438 points
  to the real provider); `validation_service_bp.get_validation_rules`
  (`app/api/validation_service.py:333`) is now the live endpoint.
- **Bug found while swapping**: `ValidationEngine._load_rules` injects pre-compiled
  `re.Pattern` objects (`compiled_pattern`/`compiled_not_pattern`) into each rule config —
  not JSON-serializable, and the engine caches configs at class level. Fixed with
  `_sanitize_rule_for_json` (`app/api/validation_service.py:19`): rebuilds dicts/lists and
  stringifies patterns (`v.pattern`) **without mutating the class-level cache**; applied at
  :385 (list endpoint) and :459 (single-rule endpoint). Categories are sorted and
  None-filtered instead of serializing null entries.
- `client-validation-engine.js:37` (`rulesData.rules || rulesData`) already handles the real
  shape; `tests/integration/test_api_comprehensive.py::test_validation_rules_success` updated
  to assert `{rules, categories, priorities}` — verified passing, plus
  `test_form_state_management_requirements.py` 7/7.

### Regression verification after all changes

- Full unit suite: 2,506 passed / 6 skipped — serial **and** under `-n 8 --dist loadscope`.
- Integration smoke: `tests/integration/test_backup_api.py` 17/17 (30.57 s).
- Validation-rules endpoint tests: 1 + 7 passed.

### Backup fidelity fix + dead-weight cleanup (round 2, 2026-12-17) — done

**Validation-rules backup/restore was silently broken (both directions)** in
`app/services/basex_backup_manager.py`:

- **Backup bug**: `_write_validation_rules_sidecar` looked for `app/validation_rules.json`
  (`Path(__file__).parent.parent` = `app/`) — a file that never exists there — so every
  backup captured the **fabricated 3-rule minimal fallback** instead of the live rule set.
  Fixed: source resolution now mirrors `ValidationEngine._load_rules` — repo-root
  `validation_rules_v2.json` → repo-root `validation_rules.json` → instance → minimal
  fallback, each validated for non-empty `rules`.
- **Restore bug**: restore copied the sidecar only to `instance/validation_rules.json`,
  which the engine never reads (it resolves against the repo root) → **restore no-op**.
  Fixed via new `_restore_validation_rules`: validates sidecar content, keeps a timestamped
  `.pre-restore-<stamp>.bak` of the live canonical file, writes the canonical repo-root
  file (v2 when present, else v1), always refreshes the instance copy, and invalidates
  `ValidationEngine._rules_cache`/`_custom_functions_cache`/`_rules_file_loaded` + the
  `ValidationRulesService` singleton cache so a running server picks the rules up without
  restart. **Guarded by `TESTING`** — integration tests exercise the real restore endpoint
  (`tests/integration/test_backup_api.py::test_restore_endpoint_applies_settings_and_profiles`)
  and must not clobber the repo.
- Verified: `test_backup_api.py` 17/17 (22.68 s); sidecar sanity check now captures **37
  rules, byte-identical to repo-root v2** (was 3 fabricated); repo-root rule files untouched
  by testing-mode restores (mtimes unchanged).

**1.C e2e cleanup** — deleted `tests/e2e/test_component_flow_playwright.py` (entire class
was `assert True  # Placeholder`). In `tests/e2e/test_large_file_crud.py` (911 → 747 lines)
removed: `EditorPage` class (never instantiated; navigated dead route `/curate/<id>`),
`TestFileGeneration` (always-skipped, commented-out body), `small_test_file` fixture (only
consumer was that class), `generate_test_file_from_source` utility (referenced only by a
commented line). `DictionaryPage` kept — instantiated at :658/:705 (now :494/:541).
No cross-file references to any removed symbol; file collects 10 tests cleanly.

**1.F.1 IPA model-dir split-brain** — `_resolve_model_dir` in both
`app/services/ipa_byt5_service.py` and `app/services/ipa_anomaly_service.py` now checks
`current_app.instance_path` (`ipa_models`, `ipa_model`) **first** when inside an app
context; CWD-relative candidates remain as fallback for scripts without app context;
`IPA_MODEL_DIR` env still wins. Verified: from `app/` CWD with a real instance path both
resolvers return `/home/milek/flask-app/instance/ipa_models` (previously `app/instance/...`
depending on CWD); no-app-context behavior unchanged; the four IPA unit test files 22/22.
The legacy `app/instance/` (1.2 GB) is now orphaned — removal is item 6 (destructive, needs OK).

---

## Round 3 (2026-12-17): Items 4 & 5 — integration teardown, test-DB purge, e2e waits

### Item 4 — integration-suite teardown redesign ✅

**Root cause of the per-test cost.** The autouse `ensure_clean_basex_db` fixture
(`tests/integration/conftest.py`) ran a two-session purge+re-seed per test:
`reset_database_connections` teardown purged in one connector, then the setup
re-seeded through a *second* connector session plus two temp-file `ADD`s —
1.05–3.81 s per test, extrapolating to 45–60 min for the 1,547-test suite.

**What changed:**

1. **Consolidated reset.** `ensure_clean_basex_db` now purges and re-seeds in ONE
   connector session via `tests.basex_test_utils.reset_basex_database` (drops every
   resource, then socket-uploads the pristine ones — no temp files, no server-side
   file reads). Net per-test state identical; one full connect/DROP/re-add round-trip
   saved per test.
2. **`reset_basex_database` existence check**: full `db:list()` enumeration
   (~350 ms with 29k DBs) replaced with targeted `db:exists('<name>')` (~3 ms).
3. **Timestamped DB names everywhere.** The unparseable `test_{uuid4().hex[:8]}`
   fallbacks (root `tests/integration/conftest.py` import block, `test_db_name`
   fixture, `ensure_basex_test_database`) replaced with
   `generate_safe_db_name('integration'|'session'|'e2e')` →
   `test_YYYYMMDD_HHMM_type_suffix`. A killed session now leaves a *sweepable*
   DB name instead of a permanent leak.
4. **Leak root cause fixed.** Every pytest run leaked one session DB: the
   import-time block in root `tests/conftest.py` creates
   `generate_safe_db_name('session')` but never dropped it. `basex_server`
   session fixture now registers a finalizer dropping the import-time DB
   (double-drop with integration teardown is harmless/best-effort).
5. **Self-healing sweeper.** New `cleanup_stale_test_dbs(max_age_hours=12.0)` in
   `tests/basex_test_utils.py`, hooked into the *reuse* branch of
   `basex_server_context` (a freshly started ramdisk server has nothing stale).
   Conservative by design: only `test_`-prefixed names; embedded timestamp must
   parse AND be older than the cutoff (unparseable/legacy names are never
   auto-dropped); `PROTECTED_DATABASES` never touched; a concurrent session's DB
   is always younger than 12 h. Env override `TEST_DB_SWEEP_MAX_AGE_HOURS`
   (used by tests as `0` to force-sweep deterministically).
6. **Option C — seeded `ranges.lift-ranges` in the reset.** The gold fixture DB
   now ships the recommended ranges resource, so per-test `install_recommended`
   idempotency checks short-circuit instead of running full installs. Idempotency
   early-return shape verified compatible with
   `test_install_recommended_when_ranges_exist` (`{'installed': True, ...}`) and
   the mock-patch install-loop tests.

**One-time purge of the accumulated backlog** — `scripts/purge_leaked_test_dbs.py`
(timestamp-parseable `test_*` names only, `--dry-run` default-safe, shardable
`--shards N/M` for parallel drops):

| | before | after |
|---|---|---|
| databases on dev BaseX | **25,597** | **282** |
| dropped | 25,317 (0 failures, ~13 min, 6 shards) | — |
| kept | 218 unparseable + 52 fresh (<12 h) + protected | app DBs `dictionary`/`lexicon` verified intact |

Note: the stale *gold fixture* DB (`test_20261216_gold_session_77a79e`) was
regenerable test data and was purged too; `tests/e2e/conftest.py` recreates it
on demand. BaseX memory after purge: ~950 MB.

**Measured effect** (`tests/integration/test_account_lifecycle.py -m integration`):

| stage | suite time | per-test setup |
|---|---|---|
| original baseline | 45.01 s | 1.05–3.81 s |
| after reset consolidation | 24.70 s | 1.05–3.81 s |
| after Item 4 + clean server | **12.41 s (−72 %)** | 0.60–0.75 s |

Regression: `tests/integration/test_backup_api.py` **17/17 (24.49 s)** on the
rewritten fixtures. Extrapolation: full 1,547-test integration suite should drop
from ~45–60 min to roughly **20–30 min** (setup was ~half the per-test cost).

### Item 5 — e2e hardcoded waits ✅

**Inventory:** 346 fixed-wait calls across `tests/e2e/` — 33 s of `time.sleep()`
plus 154 s of `wait_for_timeout()` (worst files: `test_examples_e2e.py` 11.9 s,
`test_validation_rules_admin_playwright.py` 11.4 s, `test_form_submission_e2e.py`
10.6 s, `test_all_ranges_dropdowns_playwright.py` 9.0 s,
`test_multisense_entry_e2e.py` 8.8 s).

**Doctrine** — fixed waits are replaced, never merely shortened:

* *Redirect / navigation* → `page.wait_for_url(predicate, timeout=5000)` —
  polls on network idle transitions; exact-match predicates anchor with `re.compile`
  (`==` semantics) so `/entries` never matches `/entries/new`.
* *DOM mutation after a click* → the wait is **deleted** when the following
  interaction already polls (Playwright actionability checks + `expect`
  auto-retrying assertions subsume it).
* *Genuine external settle* (server-side flush, modal fade-in) → kept, or
  converted to an element-state wait where one exists.

**New helper module** `tests/e2e/wait_helpers.py`:
`wait_for_url(page, url_or_predicate, timeout=5000)` and
`expect_url(page, url_or_predicate, timeout=5000)` — both accept a plain URL
(substring) or a compiled regex/callable predicate; shared by all converted files.

**Converted files (9):** `test_examples_e2e.py` (9 sites),
`test_form_submission_e2e.py` (5), `test_multisense_entry_e2e.py` (7 removed),
`test_gloss_field_e2e.py` (4+5), `test_validation_rules_admin_playwright.py`
(waft-heavy), `test_sense_deletion.py`, plus smaller passes. Full e2e suite
collects **454 tests** cleanly after conversion; all touched files compile.

**Spot-check verification (post-purge, clean server):**

* `test_form_submission_e2e.py` — **5/5 in 20.79 s** (wait_for_url conversions
  detect redirects correctly).
* `test_multisense_entry_e2e.py` + `test_gloss_field_e2e.py` — **13/13 in
  50.39 s**. One first-run flake (`test_edit_individual_senses`) passed in
  isolation (11.85 s) and on batch re-run — environmental, not conversion-induced
  (conversions only remove waits subsumed by the polling that follows them).

### Remaining open items

* **Item 6 (destructive, needs OK):** legacy `app/instance/` (1.2 GB, orphaned
  since the 1.F.1 fix), `.history` remnants, `venv`/`tmp_venv`, `htmlcov/`,
  tracked junk files (`reasonix.toml`, one-off scripts, `cookies.txt`, logs,
  root PNGs).
* Optional follow-ups from the report's ranked list: session-scoped `db_app`
  fixture, WordNet corpus `lru_cache`, jest-runner caching, pytest-xdist for the
  unit suite.

### Item 6 — destructive disk cleanup ✅ (executed 2026-12-17)

**Deleted (≈46 MB, all regenerable/orphaned; zero app references — `git grep` clean):**

| path | size | rationale |
|---|---|---|
| `venv/`, `tmp_venv/` | 23.6 MB | stale virtualenvs; `.venv` is the active one |
| `htmlcov/`, `coverage/`, `.coverage` | 11.6 MB | coverage HTML/sqlite artifacts, regenerate on demand |
| `compiled/` | 56 KB | Schematron-compiled XSLs; `validation_engine.py:2299` recompiles when missing (`mkdir(parents=True, exist_ok=True)` + mtime check) |
| `app/instance/backups/` | 11 MB | 190 backup files frozen 2025-12-19 (legacy split-brain dir) |
| `'`, `'instance`, `'a5_probe_…export_tmp'`, `'exp2_backup_…export_tmp'` | ~120 KB | shell-quoting artifacts from Aug-2025 probe scripts (literal dirs named with a `'`) |

**Already handled in earlier rounds** (git index shows staged deletions/renames):
`.history/` (185 files, 51 MB), 8 dead app modules (~2,750 LOC), `scratch/` one-offs,
tracked junk (`reasonix.toml`, `codebuff.json`, `HELP_PREVIEW.html`, root scripts),
4 root PNGs → renamed to `docs/screenshots/`. `cookies.txt`/`basex.log`/`failure.log`/
`ipa_report_*.txt` were already gone from disk.

**Deleted after explicit user confirmation (1.2 GB):** `app/instance/ipa_models/`
(and the now-empty `app/instance/`). Checksum comparison had shown it is NOT a
duplicate of the canonical `instance/ipa_models/` but an older *intermediate
checkpoint*: transformers-5.0.0-era `generation_config.json`, generic `"task": "g2p"`,
`dtype: float32`, no `special_tokens_map.json`, extra `training_args.bin`; canonical
(Jul 12, transformers 4.45.2, descriptive task string) has different
`model.safetensors` weights. Post-deletion: app imports OK, IPA service tests 10/10
pass against the canonical dir — nothing referenced the orphan.

**Post-cleanup verification:** `from app import create_app` imports OK; IPA service
unit tests 10/10 pass against the canonical model dir; `.venv` and `instance/`
untouched; disk free unchanged at 735 G (artifacts were small relative to FS).

---

## Round 4 — performance follow-ups (post-commit, verified)

Follow-ups to Part 2, executed after commit `d34c62dd`:

| # | Follow-up | Status | Result |
|---|-----------|--------|--------|
| 1 | WordNet corpus `lru_cache` | **already implemented** | `_build_wordnet_clsf` `@lru_cache(maxsize=2)` + `clear_wordnet_clsf_cache()` in `app/services/coverage_check/providers/wordnet_provider.py` |
| 2 | Jest runner caching | **already implemented** | `tests/js_test_runner.py`: `lru_cache` version probe + cached runs + `clear_jest_run_cache()` |
| 3 | Session-scoped `db_app` | **done this round** | `tests/unit/conftest.py`: new `_db_app_session` (session scope, app built once) + function-scoped `db_app` wrapper (fresh ctx + `drop_all`/`create_all` per test). 12 consumer files, 296 tests: **72.80 s → 17.20 s (4.2×)**; max per-test setup 3.59 s → 0.50 s |
| 4 | pytest-xdist | **done this round** | Already declared `requirements.txt:21` (`pytest-xdist==3.9.0`) but missing from `.venv` — installed. Full unit suite `-n 8 --dist loadscope`: **2506 passed, 6 skipped in 48.15 s** (serial ≈ 5–6 min) |

### Bug found & fixed during xdist verification — unit tests touching the real BaseX backup path

`test_ranges_add_on_import.py::test_import_lift_adds_ranges` failed only under
parallel runs (passed serially and alone under xdist). Root cause: the tests are
fully mocked, but `import_lift(mode='replace')` runs the A5 service-layer safety
backup `_safety_backup_for_replace` (`app/services/dictionary_service.py:4611`),
which probes `OPEN dictionary` through the fake connector, succeeds, then builds a
**real** `BaseXBackupManager` and tries to export the production `dictionary`
database. Under xdist, two workers trigger the backup in the same second →
identical `dictionary_backup_<YYYYmmdd_HHMMSS>.lift.part` filenames → one
`os.rename` gets `ENOENT` → `DatabaseError` aborts the import → test fails.
The same leak also polluted `instance/backups/` with `fail*.meta.json` sidecars
from earlier serial runs (3 observed: 01:00, 07:37, 14:47 UTC — all removed).

**Fix:** autouse `_no_real_safety_backup` fixture (no-ops
`DictionaryService._safety_backup_for_replace`) added to the five leaking unit
test files: `test_ranges_add_on_import.py`, `test_import_with_ranges_param.py`,
`test_import_export_integrity.py`, `test_import_lift_drop_retry.py`,
`test_drop_sessions_logging.py`. The dedicated A5 tests in
`test_export_import_safety_fixes.py` already patch the manager themselves and
were left untouched. Post-fix: 40/40 in the six affected files (1.37 s), full
suite green with **0** fail sidecars before and after.

**Usage:** `pytest tests/unit -n 8 --dist loadscope` (unit suite is mock-isolated
and now parallel-safe). Integration/e2e suites stay serial (shared gold BaseX DB
and per-test purge fixtures).

---

## Round 5 — item 6 destructive cleanup execution (verified)

**Deleted (~1.9 GB of test artifacts; all untracked/ignored or committed as deletions):**

| Path | Size | Why safe |
|------|------|----------|
| `instance/backups/test_*` (6,571 `test_db_backup_*` + ~2,700 `test_*_backup_*` incl. `.lift.media/` dirs) | 1.8 GB | Backups of *test* BaseX DBs from a year of test runs (2025-12-19 → 2026-12-17), polluting the production backup dir because `BaseXBackupManager` defaults to CWD-relative `instance/backups` |
| `tests/instance/exports/` (317 files) | 106 MB | Stale test export artifacts (June 2025), regenerable |
| `tests/e2e/logs/` (6 tracked files deleted+committed; rest untracked) | 6.5 MB | Old e2e run logs/failure artifacts |
| `instance/tmp6_23jx_d.tmp`, `instance/operation_history_test.json` | 8 KB | Test-run artifacts in the live instance dir |

Backup dir after cleanup: **1,469 entries / 267 MB** — remaining: 1,365
`dictionary_backup_*` (real production backups, kept), 8 `media_db_backup_*`,
24 `dictionary_test_*_backup_*` (small, kept).

**Kept deliberately:**
- `tests/e2e/test_data/large_files/` (117 MB) — still referenced by surviving
  `test_large_file_crud.py` tests (`LARGE_TEST_FILES_DIR`, skip-if-missing).
- `instance/exports/` (752 MB, 387 files, oldest 2025-06-27, 4 files tracked) —
  app export dir; user data, needs owner decision.
- `byt5_ipa_model/` (3.4 GB) — referenced as repo-checkout fallback by
  `app/services/ipa_byt5_service.py:85`; `checkpoint-4852/` (1.2 GB) is a
  training-resume artifact; `ipa_byt5_seh-fonipa/` (2.3 GB) is **md5-identical**
  to the canonical `instance/ipa_models/ipa_byt5_seh-fonipa` (redundant copy).
  Needs owner decision.
- `sample_3/` (116 MB, untracked, zero code references; one LIFT dump) — owner decision.
- `node_modules/` (jest), tracked sample dirs (`sample_2`, `minimal`,
  `sample-list`, `sample-lift-file`, `basex`, `tools`, `config`).

**Root-cause fixes proposed (not yet applied — behavior changes):**
1. `BaseXBackupManager.__init__(backup_directory="instance/backups")`
   (`app/services/basex_backup_manager.py:31`) is **CWD-relative** — the same
   anti-pattern as the IPA split-brain fixed in round 2. Resolve from
   `current_app.instance_path` when inside an app context.
2. No backup **retention policy** — `dictionary_backup_*` grows unbounded
   (1,365 files/year); suggest a prune script + periodic retention.
3. Testing config does not redirect the instance path to `tests/instance`, so
   test runs write backups/exports into the production `instance/`.
4. Backup filename timestamps have **1-second resolution** — concurrent backups
   of the same DB collide on `.part` (root cause of the round-4 xdist flake;
   now also prevented by the unit-test no-op fixture).

### Round 6 — applied (backup/export accumulation + root-cause fixes)

Approved by owner 2026-12-17 ("exports are test accumulation; we don't need the
checkpoint nor the model copy; the sample was used to check parsing, keep it just
for testing. Change the behavior as suggested.").

**Deletions (~4.3 GB):**
- `instance/exports/` (752 MB, 387 files incl. 4 tracked kindle_export files) — test accumulation; `sample_3/` kept per owner.
- `byt5_ipa_model/checkpoint-4852/` (1.2 GB) — training-resume artifact, no longer needed.
- `byt5_ipa_model/ipa_byt5_seh-fonipa/` (2.3 GB) — md5-identical duplicate of the canonical `instance/ipa_models/` copy.
- Tree 16 GB → 11 GB.

**Code fixes (the four root causes from the proposal above):**
1. **Instance-path split-brain** — new `app/utils/instance_paths.py`
   (`resolve_instance_subdir(sub, app=None)`): resolves from `current_app.instance_path`
   inside an app context, falls back to CWD-relative `instance/<sub>` for scripts.
   Under `TESTING` (and not `E2E_TESTING`) it redirects to `<repo>/tests/instance/<sub>`,
   so test runs can no longer write backups/exports into the production tree.
2. **`BaseXBackupManager` default directory** (`app/services/basex_backup_manager.py:44-56`)
   now resolves via the helper (was CWD-relative `"instance/backups"` — the production
   leak source used by `dictionary_service.py:4662`); `app/__init__.py:682` passes
   `resolve_instance_subdir("backups", app=app)` explicitly.
3. **Export API defaults** (`app/api/export.py:83,125`) use
   `resolve_instance_subdir("exports")` instead of CWD-relative defaults.
   Dead `EXPORT_PATH` config key removed (`config.py`).
4. **Unique `.part` temp names** (`app/services/basex_backup_manager.py`) —
   `f"{filepath.name}.{uuid4().hex[:8]}.part"` per attempt; the except-cleanup now
   removes only the path this attempt actually created (was a deterministic name →
   `FileNotFoundError` masking the real error under xdist, round-4 flake root cause).
   Final filename pattern `{db}_backup_{ts}.lift` unchanged (`get_backup_by_id`
   timestamp inference depends on it).

**Retention tooling** — new `scripts/prune_backups.py`: directory-wide age-based
prune, dry-run by default (`--apply` to delete), `--keep-last N` per database,
`--older-than-days`, `--recent-seconds` in-flight guard, sidecar-aware
(`.meta.json`, `.lift.media/`, `*.part`). Complements the existing per-DB
`BaseXBackupManager.cleanup_old_backups()`. Dry-run verified on the live tree:
161/212 deletable under `--keep-last 5 --older-than-days 30` (18.6 MB).

**Tests** — new `tests/unit/test_instance_paths.py` (10 tests): resolver fallback /
explicit-app / testing-redirect (+prod tree not created) / E2E exemption /
manager defaults / filename-pattern + `.part`-cleanup regression.
Verification: unit pair 41/41; `tests/integration/test_backup_api.py` 17/17;
full unit suite with xdist `-n 8`: **2515 passed, 6 skipped, 56.4s**.

### Round 7 — E2E coverage proposals #1–#3 + three app bugs found and fixed

**Proposal #1 — merge/split e2e** (`tests/e2e/test_merge_split_e2e.py`, commit
`3f550a31`, 12 tests): split moves senses & preserves content, merge full/partial
(source deleted when empty), sense-merge strategies, validation 400s, unknown 404s,
operation history + transfer records. 12/12 pass (~27 s).

**Proposal #2 — auth registration/password-reset e2e**
(`tests/e2e/test_auth_registration_reset_e2e.py`, commit `0435b132`, 10 tests):
register auto-login, mismatched confirm, weak password, duplicate username,
change-password round trip, forgot-password anti-enumeration (identical flash for
unknown+known email), reset completion, single-use token (replay rejected), weak
reset password rejected. Reset token is read from the `User.reset_token` DB column
(no SMTP in tests). **App bug found:** `GET /auth/change-password` 500'd —
template `auth/change_password.html` never existed in git history; created it
modeled on `reset_password.html`.

**Proposal #3 — import pipelines e2e** (`tests/e2e/test_import_pipelines_e2e.py`,
11 tests): LIFT merge via UI + ranges sidecar visible via `GET /api/ranges` +
wrong-extension danger flash + empty-submit guard; LIFT replace admin-gate
(non-admin overwrite refused, gold DB intact) + admin replace via settings API
(safety backup on disk, old entry 404, new entry live); CSV import missing-mapping
flash + happy path (mapping created via service, entries imported); smoke loads of
`/import/list-xml`, `/import/shoebox`, `/import/mappings`.

**App bugs exposed by the new e2e coverage (all fixed):**

1. **Silent scalar-relationship degradation (systemic, SQLAlchemy 2.0.45).** With
   `from __future__ import annotations` + `__allow_unmapped__ = True` + an
   UNQUOTED `List[Class]` annotation on a relationship attribute, the one-to-many
   silently configures as `uselist=False` (scalar): the attribute reads as `None`
   instead of `[]` and `.append()` raises `AttributeError`. Isolated repro matrix:
   quoted `List["Class"]` or no annotation → `uselist=True`. Registry-wide audit:
   exactly 3 degraded relationships — `ImportMapping.field_mappings`,
   `ImportMapping.language_mappings`, `Workset.entries` (`pos_mappings` was healthy:
   its annotation was already quoted). Impact: `ImportMappingService.create()`
   crashed → `/import/mappings/new` 500 for every user;
   `workset_service.py:381` `enumerate(workset.entries)` TypeError;
   `import_mappings.html:40` `m.field_mappings|length` crash. Fix: quoted the
   forward refs in `app/models/import_mapping.py` + `app/models/workset_models.py`
   with regression-prevention comments. Guard:
   `tests/unit/test_annotation_relationship_regression.py` (9 tests).

2. **Ranges-sidecar hijack (data-integrity vector).** `find_ranges_file` strategy
   3b accepted ANY staged /tmp file whose name contained "ranges" — a non-LIFT
   file hijacked the replace import → BaseX prolog parse error → the replace flow
   had already DROPPED the database, and post-drop ranges failures leave the DB
   half-replaced with no automatic restore from the A3 safety backup (backup
   exists; restore is manual). Filter tightened to `*.lift-ranges` or
   `*.xml` containing "ranges" (`app/services/dictionary_service.py`). Regression
   tests: `tests/unit/test_lift_import_fixes.py` (+2). **Open recommendation:**
   auto-restore from the safety backup on post-drop failure (owner decision —
   behavior change).

3. **NULL-description template crash.** `import_mappings.html:41` had
   `{{ m.description|truncate(60) or '' }}` — the fallback applies AFTER the
   filter, so `len(None)` → TypeError → `/import/mappings` 500 for any mapping
   with a NULL description. Fixed to `{{ (m.description or '')|truncate(60) }}`.
   Grep-verified as the only instance of this pattern in all templates.

**Verification:** import-pipelines e2e **11/11** (17.7 s); regression pair
(annotation + lift-import fixes + workset) **60 passed / 1 skipped**; full unit
suite xdist: **2526 passed, 6 skipped, 59.5 s**.

### Round 8 — E2E coverage proposals #4–#6 + the e2e auth-infra pattern (future test authors: read this)

**Proposal #4 — user management e2e** (`tests/e2e/test_user_management_e2e.py`,
commit `fc22a412`, 19 tests): list anon 401 / non-admin 403 / admin shape;
detail self vs redacted-other vs 404; update self-persists / cross-user 403;
deactivation blocks fresh login, reactivate restores; search validation;
per-user projects admin-any/other-403/anon-401.

**Proposal #5 — export pipelines e2e** (`tests/e2e/test_export_api_e2e.py`,
commit `ca31650e`, 15 tests): LIFT export → download → archive contains entry
IDs; HTML export; export info endpoints; 404 + path-traversal rejection;
search-results export (json/csv/validation); `/export` UI flows.

**Proposal #6 — API keys + project management e2e**
(`tests/e2e/test_api_keys_projects_e2e.py`, 18 tests): scope catalogue
(`GET /api/keys/scopes` lists the enforced `profiles:read/write`); key CRUD
(201 shape `raw_key`/`key_prefix==raw_key[:11]`, validation 400s, unknown
project 404, non-admin 403 `Not authorized for this project`); list never
leaks `raw_key`/`key_hash`; revoke → `is_active:false` → reactivate; Bearer
auth matrix (scoped 200, wrong scope 403 `insufficient_scope`, invalid key
401 `invalid_api_key`, no credentials 401 `authentication_required`,
revoked→401→reactivate→200); project create (validation 400) → select
(302 `/`) → delete roundtrip w/ DB-level cleanup assertion; delete 404;
non-admin delete denied; members shape; check-access gate.

**E2E auth-infra pattern (applies to every requests-based e2e file):**
`tests/e2e/conftest.py:607` autouse fixture `authenticated_requests`
monkeypatches `requests.Session.request` and injects the admin `e2e_tester`
cookies into **every** call to the app unless the caller passes an explicit
`cookies=` kwarg. Consequences, all hit while building #6:
1. "Anonymous" tests must pass `cookies={}` per the fixture's documented
   escape hatch (here: an `_AnonSession` wrapper).
2. "Non-admin user" tests are silently **admin** through the funnel — the
   assertion call must bypass it (`session.send(session.prepare_request(...),
   allow_redirects=False)`; following redirects lands on the login page and
   masks the real outcome).
3. The e2e app runs the auth gate (`app/auth_gate.py:72`) with
   `ALLOW_REGISTRATION` **off** (fail-closed default): an anonymous
   `/auth/register` POST is bounced to `/auth/login?next=…`. To create a
   throwaway non-admin user, monkeypatch `ALLOW_REGISTRATION=True` (pattern:
   `test_auth_registration_reset_e2e.py:46`) and register through the _raw
   bypass — the register route redirects already-logged-in visitors
   (`auth_routes.py:103`) without creating a user.
4. The global 404 handler (`app/__init__.py:479`) returns
   `{"error": "Not found"}` — URL literals like `999_999_999` fail the
   `<int:…>` converter and produce that generic 404 instead of the handler's
   own `Project not found` / `API key not found` JSON.
5. CSRF is inert in the e2e config (unprotected POSTs reach the routes), so
   form/API POSTs need no token plumbing here.

**Verification:** #6 18/18 (9.5 s, real server + BaseX); #4 19/19; #5 15/15.

### Round 9 — E2E coverage proposal #7 + two word-sketch browser bugs found and fixed

**Proposal #7 — word-sketch browser e2e** (`tests/e2e/test_word_sketch_browser_e2e.py`,
18 tests, 12.6 s; 36/36 when run together with #6): the real backing service is an
external Lucene app (`LUCENE_WORD_SKETCH_URL`), so the tests inject a duck-typed
fake via the documented injection points (`get_ws_client()` prefers
`current_app.word_sketch_client`; `get_enrichment_service()` prefers
`current_app.enrichment_service`). Coverage: `/status`, `/relations` (available +
503 unavailable), `/sketch/<lemma>` (relation grouping, logDice 2-dp rounding,
`examples[:2]` truncation vs full `total_examples`, POS filter, limit clamping
to 100, garbage numerics → 400, blank lemma → 400, unavailable → 503),
`POST /sketch/query` (validation, garbage numerics, 503), `/enrich/<lemma>/examples`
(shape + limit 400), anonymous gate (401 API / redirect `/browser`), and the UI:
badge "Service Available", search renders the collocation grid (tabs + items +
stats line), POS filter narrows to 2 of 4, unavailable state, custom-query panel.

**App bugs exposed by the new coverage (both fixed):**

1. **Custom query button was dead (JS/route mismatch).**
   `app/static/js/word-sketch-browser.js:219` POSTed to `/api/word-sketch/query`,
   but the backend route is `POST /api/word-sketch/sketch/query`
   (`app/api/word_sketch_api.py:454`) → every custom query 404'd. Fixed the URL.
2. **"0 matches found" on success.** `renderCustomResults` read `data.count`,
   but the handler returns `total` (`word_sketch_api.py` custom_query response)
   → the stats line always showed 0 matches. Fixed to `data.total`.

**Robustness fix (same area):** `min_logdice`/`limit` query params and JSON body
fields were parsed with bare `float()`/`int()` — garbage input (e.g.
`?limit=xyz`, `{"limit": "abc"}`, explicit `null`) raised unhandled
ValueError/TypeError → 500. All three parse sites (`/sketch/<lemma>`,
`POST /sketch/query`, `/enrich/<lemma>/examples`) now return 400
`json_error(...)` on bad numerics. Regression-tested in the new file.

**Verification:** #7 18/18; #6+#7 combined 36/36 (17.9 s, no fixture
interference); no Jest coverage touches the changed JS file.

---

## Round 10 — e2e proposal #8: tools hub (COMMITTED)

**Proposal #8 — tools hub + standalone tool pages e2e**
(`tests/e2e/test_tools_pages_e2e.py`, **16 tests, all passing in 7.1 s**).

Coverage: hub page loads and links every tool; `/tools/bulk-edit` and the legacy
`/tools/batch-edit` both 302 → `/workbench/bulk-operations` (target renders);
`/tools/validation` 302 → `/validation` (renders); `/tools/clear-cache` core
action (302 back to hub + success/unavailable flash — backend-dependent);
`/tools/pronunciation` panel renders; API: `POST /api/pronunciation/compress`
expands parenthesised optional sounds (`kæt(s)` → `['kæt','kæts']`, verified
against `app.services.ipa_service.process_and_split`) and rejects a body without
`entries` (400); `POST /api/pronunciation/deduplicate` flags exact duplicates
for the SAME lexeme (type `exact`) and does NOT flag different lexemes sharing
an IPA; `POST /api/bulk/preview` gates (empty JSON → 400 `No JSON data provided`;
no matched/provided ids → 400 `No entries matched or provided`) — destructive
bulk endpoints (`/pipeline`, `/rollback`) intentionally not exercised; auth gate
(anon HTML → 302 login w/ `next=`, anon API → 401). UI tests use the
authenticated `page` fixture: hub list-group links visible; Compress tab flow
(fill `#compressInput` → click → `#compressResults` renders both variants).

**App bug exposed and fixed (3rd production bug found by the e2e series):**

3. **`{% block scripts %}` missing from `app/templates/base.html` — silent
   script drop.** `base.html` defined `title`/`extra_css`/`content`/`extra_js`
   but never a `scripts` block, while `app/templates/tools/pronunciation.html`
   and `app/templates/import_mapping_form.html` both put ALL their inline JS in
   `{% block scripts %}`. Jinja silently discards child blocks with no base
   counterpart → the pronunciation page's Analyze/Compress/Deduplicate buttons
   were dead in production (`PAGEERROR: runCompress is not defined`, probe
   evidence), as was the import-mapping form's JS. Fixed by adding
   `{% block scripts %}{% endblock %}` after `extra_js` (with a warning
   comment). Verified: probe renders the full results table post-fix;
   `tests/integration/test_tools_page.py` +
   `test_pronunciation_and_dynamic_ranges.py` 6/6 pass.

Notes: the gate test needed `allow_redirects=False` (requests follows the 302
to the login page, masking the raw status); the hub UI test scopes link
assertions to `.list-group` because the nav dropdown links to the same tools
(strict-mode violation otherwise).

## Round 11 — e2e proposal #9: spreadsheet, analytics, data quality (COMMITTED)

New file `tests/e2e/test_analytics_spreadsheet_e2e.py` — **18 tests, 18/18
pass in ~15.6s** against the live server + gold BaseX DB (3 entries:
cat/dog/run). Coverage:

- `GET /api/entries` (`additional_api.list_entries`, app/routes/api_routes.py)
  — envelope keys (`entries`/`total`/`total_count`/`limit`/`offset`), documented
  defaults (limit=10, offset=0), explicit `limit`/`offset` honoured (offset past
  end → empty page, total unchanged), `filter_text` narrows to the matching
  entry, `sort_by=lexical_unit&sort_order=desc` reorders run→dog→cat.
- `POST /api/bulk/batch-update` (the spreadsheet's save path) — a cell edit
  **persists to BaseX** (re-read through the API shows the new headword only);
  empty payloads → 400 (`Missing required updates payload` /
  `Updates list cannot be empty`); typo'd change key → per-item
  `No recognized change fields` error with the entry untouched (the B4
  allowlist guard); unknown entry id → `Entry ... not found` item error.
  Partial failures correctly answer **207 Multi-Status** (documented B4
  contract, app/api/bulk_operations.py:717-721) — tests assert it.
- Spreadsheet UI (authenticated `page` fixture) — grid renders the 3 gold
  entries; the grid fetch uses the backend's parameter names (regression for
  bug #4 below); the debounced search box filters the grid to 1 row; and the
  headline flow — dblclick cell → type → Enter → Save → **full page reload** —
  the edit survives (proves the write reached BaseX).
- `GET /api/revisions/stats` — full envelope (`timespan`, `total_revisions`,
  `unique_entries_touched`, `unique_users`, `by_field`, `timeline`,
  `top_edited_entries`, `top_editors`); the analytics page replaces its "—"
  stat placeholders once the fetch resolves.
- `/data-quality` — metrics render from the gold DB (no "Could not load
  quality metrics" flash; totals card shows 3 entries).
- `/corpus-management` — renders with the Lucene service absent (defaults).
- Auth gate — anon HTML → 302 login (all four pages); anon API → 401.

**App bug exposed and fixed (4th production bug found by the e2e series):**

4. **Spreadsheet grid sent `page`/`per_page`; backend reads `limit`/`offset` —
   grid silently capped at 10 rows, pagination dead.**
   `app/static/js/spreadsheet-editor.js` (`loadGridData`) fetched
   `/api/entries?page=N&per_page=50&...`, but the real handler
   (`additional_api.list_entries`) reads `limit` (default **10**) / `offset`
   (default 0) / `sort_by` / `sort_order` / `filter_text`. Every fetch
   therefore returned the first 10 entries regardless of page, while the JS
   computed `totalPages` from `ceil(total/50)` — with a large dictionary the
   grid showed only 10 rows and every page click re-fetched page 1. Fixed in
   the JS (the backend contract is older and documented): the fetch now sends
   `limit=50&offset=(currentPage-1)*50`. Also mapped the POS column's
   `sort_by=pos` → the backend whitelist name `part_of_speech` (unknown fields
   silently fall back to lexical_unit server-side). Regression test
   `test_grid_fetches_with_backend_param_names` captures the actual request URL
   via `page.expect_request` and asserts `limit=50`/`offset=0` and no
   `per_page`.

Observations (no code change): backend `filter_text` is headword-oriented, not
a naive substring (filtering "cat" does not match "domesticated" in another
entry's gloss); snapshotting an unknown entry logs and skips (no crash), and
`snapshot_recorded` is true only when real pre-op snapshots exist (rollback-able).

Test-side lessons: naive substring matching in assertions hit the
"domesti**cat**ed" trap — use word-boundary regexes; partial-failure batch
paths must assert 207, not 200.

## Round 12 — e2e proposal #10: display profiles (COMMITTED)

New file `tests/e2e/test_display_profiles_e2e.py` — **24 tests, 24/24 pass in
~14s** (live server + gold BaseX DB). Coverage: profile CRUD
(`POST/GET/DELETE /api/profiles`, unique-name 400, list envelope
`{profiles, count}`), default-profile flow (set/unset/restore, 404 when none),
export→import round trip with fresh id, `POST /api/profiles/preview`
rendering the gold entry (html contains the headword, no
`entry-render-error`) and rendering **genuinely changing with profile
config** (custom CSS embedded verbatim; different configs → different html),
unknown-entry fallback to the built-in sample, stored-profile entry preview
regressions (missing param → 400, unknown profile → 404, non-integer id →
graceful 404, unknown entry → 404), `/api/display-profiles` create
consistency, the `/display-profiles` UI (page renders; API-created profile
appears in `#userProfilesList`), and the auth gate (anon HTML → 302 login,
anon API → 401). Profiles are created with uuid-suffixed names and deleted
by a cleanup fixture because the SQL profile store is NOT reset between runs.

**App bugs exposed and fixed (5th production bug cluster, all in
`app/api/display.py`):**

5a. **Stored-profile entry preview 404'd for EVERY API-created profile —
   two disconnected profile stores.** `GET
   /api/display-profiles/entries/<id>/preview?profile_id=…` resolved profiles
   via `CSSMappingService.get_profile` — a JSON-file store that is explicitly
   a "placeholder implementation for test compatibility"
   (`css_mapping_service.py:3-5`) and that **no API endpoint ever writes to**
   (both create endpoints delegate to `DisplayProfileService`, which writes
   the `display_profiles` SQL table). The documented "preview an entry with
   a stored profile" flow was therefore dead end-to-end. Fixed with a DB
   fallback: file-store miss → `int(profile_id)` → `DisplayProfileService`
   lookup → 404 only when both stores miss.
5b. **`POST /api/display-profiles` 500'd on duplicate names and non-JSON
   bodies.** The handler used `request.json` (raises on missing content type)
   and let the service's duplicate-name `ValueError` propagate. Fixed to
   match the `/api/profiles` twin's contract: `get_json(silent=True)` +
   `400 Request body is required` + `try/except ValueError → 400`.
5c. **Unknown entry in the stored-profile preview 500'd instead of 404.**
   `DictionaryService.get_entry` RAISES `NotFoundError` for missing entries
   (it never returns None); the `if not entry` guard was unreachable and the
   broad `except Exception` returned a generic 500 — contradicting the
   endpoint's own swagger ("404: Entry or profile not found"). Fixed by
   catching `NotFoundError` → `404 {"error": "Entry not found"}`.

Observations (no code change): the API surface is duplicated —
`/api/profiles` (int ids, DB) vs `/api/display-profiles` (swagger documents
string profile_ids; stale). `api_response_handler` wraps bare payload
returns as `{'success': True, 'data': …}` (tests must read `data.id`).
`CSSMappingService`'s file-store CRUD is dead code (`_save_profiles` calls
`profile.dict()`, which the SQLAlchemy model does not have); only its
`render_entry` is real and it is shared with the HTML/Markdown exporters —
which is why the export flows still work.

Regression check: `pytest tests/unit tests/integration -k "display or
profile"` → 252 passed, 2 skipped, 0 failed after the `display.py` changes.

## Round 13 — e2e proposals #11 + #12: setup wizard, help & docs (COMMITTED)

New file `tests/e2e/test_setup_wizard_e2e.py` — **15 tests, 15/15 pass in
~8.5s**. Proposal #12 was specified as "fold into smoke test (optional)",
so the `/help` + `/docs` smoke checks live in the same file. Coverage:

- **Wizard UI** — `/setup` renders with the project-name input pre-filled
  from the current project; completing the wizard (Save settings, ranges
  unchecked) redirects to the dashboard `/`; "Skip and continue" lands on
  `/`. The completing test pins the first `ProjectSettings` row via a
  snapshot/restore fixture, because the wizard **renames and overwrites**
  that row (`ConfigManager.update_current_settings`,
  app/config_manager.py:76) and later tests expect the seeded 'Test Project'.
- **Wizard API** — anonymous `POST /api/setup` → 401 (auth gate), anonymous
  `GET /setup` → 302 login; admin with empty body → 201
  `{'success': True}` **and the documented defaults actually persist** (first
  row renamed to 'Default Project', source language 'en' — verified through
  an app-context read); explicit values keep the project name; repeated runs
  are idempotent; `install_recommended_ranges: true` → 201 (ranges land in
  the per-test BaseX DB, restored by the autouse `test_database` fixture).
- **Help/docs** — `/help` renders (contains LIFT documentation); anonymous
  → 302 login. `GET /docs/CLEANUP_AND_TESTING_REPORT.md` serves real
  markdown (`text/markdown`, correct first line); unknown `.md` → 404;
  non-`.md` suffix → 404; **URL-encoded path traversal**
  (`/docs/..%2f..%2fREADME.md`) → 404 and the repo-root README must not
  leak — a regression test for the `startswith(docs_root)` guard in
  `docs_page` (app/views.py), which the docstring already claims.

**App bugs exposed and fixed (6th production bug cluster):**

6a. **`/setup` 500'd for EVERY user** — `setup.html:14` referenced
`current_app`, which is not available in the Jinja template context
(`jinja2.exceptions.UndefinedError: 'current_app' is undefined`). The
initial-setup wizard was completely unusable. Fixed by passing the first
project's name explicitly from `setup_wizard()` (which also fixes a second
latent problem: `PROJECT_SETTINGS` is a list of `settings_json` dicts
(app/__init__.py:730) that doesn't even carry `project_name`, so the old
expression could never have prefilled correctly).
6b. **Latent `current_app` misuse in `entry_form.html:108-109`** — the
`source_lang`/`target_lang` sets began with `if current_app and …`; an
undefined `current_app` is falsy in Jinja, so the condition silently fell
through to `'en'` every time (no crash, but project languages were never
read), and the expressions treated `PROJECT_SETTINGS` as an object instead
of a list of dicts. Rewritten to read `config.PROJECT_SETTINGS[0]`
defensively with the same `'en'` fallback.

Regression check: `pytest tests/unit tests/integration -k "entry_form or
setup or wizard or help or docs"` → 81 passed, 3 skipped. The only 2
failures (`test_ui_enhancements.py::TestJavaScriptFileUploadHandlers`)
are **pre-existing** (reproduced with all changes stashed): they assert
`.upload-audio-btn` / generate handlers inside `entry-form.js` that the
file no longer contains — stale test debt, unrelated to this round.

## Round 14 — final e2e verification: BaseX pool semaphore over-release (root cause of the sporadic e2e failures) + test fixes (COMMITTED cd6f929b)

**Root cause of the non-deterministic e2e failures** (`Semaphore released
too many times` → `DatabaseError` → Playwright `net::ERR_ABORTED` /
failed XHR assertions; present in the pre-fix full-suite runs, absent from
the old baseline): `BaseXConnector.disconnect()`
(app/database/basex_connector.py) closed *n* idle pooled connections and
then released *n* semaphore slots a **second** time. Idle connections
already returned their slot in `_release()`, so every `disconnect()`
over-released the `BoundedSemaphore(pool_size)`. Two failure modes:

- When no thread held a slot, the first extra `release()` raised
  `RuntimeError('Semaphore released too many times')` — the old code only
  caught `ValueError`, so it propagated out of `disconnect()`, which is
  reachable from `__del__` (GC at arbitrary time), `__exit__`, and ~10
  `dictionary_service` call sites (one of them inside a `finally`, where it
  masked the original exception).
- When another thread **did** hold a slot, the spurious release silently
  succeeded (value returned to full) and the innocent in-flight request's
  own `_release()` then raised — the 500s seen at
  `dictionary_service.py:1019` (`get_entry`), `:6365`
  (`get_entry_for_editing`) and `views.py:407`, surfacing in the browser as
  aborted navigations. This explained why the same test passed in the old
  baseline and failed later: it is a race, not a regression.

**Fixes (all in `app/database/basex_connector.py`):**

- `disconnect()` now only closes idle connections; it releases no permits
  (docstring explains the accounting).
- `execute_query()` connection-loss branch: the discarded connection is
  detached (`conn = None`) before the re-acquire, and the outer `finally`
  is guarded (`if conn is not None`) — previously a failing re-acquire
  caused the finally to double-release the already-discarded conn.
- `_discard()` returns the pool slot in a `finally`, so a `close()` that
  raises on a dead socket can no longer leak a permit (repeat leaks would
  have produced bogus "pool exhausted" errors).

**Regression tests:** `tests/unit/test_basex_pool_accounting.py` — 7 tests
exercising the **real** `BoundedSemaphore` accounting (only
`_make_connection` is mocked): disconnect with idle pool doesn't
over-release and the connector stays usable; disconnect with a checked-out
conn is safe for the holder; disconnect survives close errors; discard
returns the slot even when `close()` raises; `execute_query` conn-loss with
failing re-acquire raises the real `DatabaseError` (old code: `RuntimeError`
from the finally) with correct final accounting; conn-loss with successful
re-acquire releases the new conn exactly once.

**Test-side fixes in the same commit:**

- `app/database/workset_db.py`: `CREATE`/`ALTER TABLE worksets` now include
  the raw-SQL columns the pipelines API uses (`type`, `pipeline_config`).
- `tests/e2e/test_bulk_operations_e2e.py`: removed a `select_option("")`
  that could never match — `renderStepCard()` in `bulk-editor.js` renders
  the 7 action options with `set` preselected and no `value=""`
  placeholder (timed out on every run).
- `tests/e2e/test_entry_relations_playwright.py`: the complex-entry save
  dispatched a synthetic `submit` event **and** called `requestSubmit()` —
  a double submission that created two entries milliseconds apart; the
  search fallback found one while the browser navigated for the other, and
  the duplicate handler's delayed `window.location` raced the Act-2
  `goto(.../edit)` → `ERR_ABORTED` (the server had actually returned 200).
  Now a single `requestSubmit()` + `wait_for_url("**/entries/**status=saved*")`,
  the same doctrine `create_simple_entry` already documented.
- `tests/e2e/test_variant_deletion_e2e.py`: relation shape uses
  `_component-lexeme` + a `variant-type` trait — the shape
  `Entry.get_variant_relations` actually filters on.

**Verification:** pool-accounting + retry + basic unit tests 30/30;
`test_entry_relations_playwright.py` 2 consecutive full passes (~53s
each); `test_bulk_operations_e2e.py` 19/19; `test_variant_deletion_e2e.py`
5/5; full unit suite (xdist) **2533 passed, 6 skipped in 58s**. Full e2e
suite re-run: **630 passed, 1 failed in 1158s (19:18)** — the sole failure
was `test_entry_creation_from_search_e2e.py::test_create_entry_from_relation_search`.

**Flake triage (relation_search):** passed in isolation (9.8s) and in every
prior full-suite run → context-dependent race. `_relations.html` is included
unconditionally (`entry_form.html:138`) and its Alpine `addItem()` does not
depend on ranges — the `FODC0002 Resource 'ranges.lift-ranges' not found`
errors in the captured log were incidental noise, later root-caused (a
`doc('ranges.lift-ranges')` probe in `dictionary_service.py` throws FODC0002
whenever the optional dedicated ranges document is absent, and the connector
misread that server-reported error as a lost connection — discarding a
healthy connection and retrying. Caught server-side, page rendered fine, so
not the failure cause; fixed separately with a `doc-available()` probe and
marker-based connection-loss classification in `execute_query`). The
failing branch was a **silent no-op click**: the test clicked
`#add-relation-btn` as soon as `#entry-form` appeared in the server-rendered
DOM — before Alpine bound `@click` — and under full-suite load hydration
lagged the click. Fix: `wait_for_function` on `Alpine.$data` of the
`[x-data^="entryRelations"]` component before clicking (same idiom as
`test_entry_meta_e2e.py`), then `wait_for_selector('.relation-item')`
instead of a fixed 500ms sleep; dropped the `if count > 0` guard that had
masked the button-absent failure mode.

**Final verification:** `test_entry_creation_from_search_e2e.py` 6/6;
full e2e suite re-run: **631 passed, 0 failed in 1079s (17:59)** — green.

---

## Round 15 — Repository cleanup run (2026-12-18)

User-directed sweep: remove debug/test scripts, suite debris, and outdated docs.
Two commits: `1c3baf71` + `90c9ff5f` — **88 tracked paths removed/untracked**.

### Removed (tracked)
- **scripts/** (21): `debug_parse_sample_ranges.py`, `debug_ranges.py`, `inspect_ranges.py`, `overwrite_test_file.py`, `check_import_app.py`, `test_basex.py`, `test_basex_simple.py`, `test_xquery_{basic,crud,direct,operations}.py`, `benchmark_xml_performance.py`, `audit_serialization.py`, `extract_xml_patterns.py`, `add_missing_lift_elements.py`, `add_sense_to_profiles.py`, `test_byt5_train.py`, `extract_ipa_pairs_direct.py`, `trim_lift_ranges.py`, `clean_pycache.{sh,ps1}` (newest cleaner `clean_pyc.py` kept).
- **docs/** (39): stale implementation plans/summaries/snapshots (BACKUP_SYSTEM/UI_IMPLEMENTATION_PLAN, BULK_EDIT ×3, CENTRALIZED_VALIDATION_STATUS, VALIDATION_REQUIREMENTS_SUMMARY, CSS_DISPLAY_API_COMPLETION_SUMMARY, PHASE_4_FINAL_COMPLETION, FORM_SERIALIZER_COMPLETION_SUMMARY, HELP_SYSTEM_SUMMARY, ENHANCED_LANGUAGE_SYSTEM_SUMMARY, DISPLAY_PROFILES_FIXES_APPLIED, namespace_ ×2, multilingual_implementation_summary, CONCURRENT_TEST_INVESTIGATION, E2E_SPEED_OPTIMIZATION_PLAN, real_integration_testing_strategy, ENTRY_FORM_REVISION_IMPLEMENTATION_PLAN, MERGE_SPLIT ×4, VALIDATION_SCHEMA_IMPLEMENTATION, LIFT_RANGES_SETUP_PLAN, XML_DIRECT_MANIPULATION_PLAN, UNDEFINED_RANGES_SPECIFICATION, word-sketch-lucene-migration (migration done per its own note), CODE_REVIEW_dictionary_service, CODEBASE_ANALYSIS, audit_report, TODO, ci_cd_improvements, json-inventory, XQUERY_TEST_RESULTS, validation_rules (pre-implementation spec; live = validation_rules_v2.json + schemas/lift_validation.sch), VALIDATION_RULE_EDITOR ×2 — feature confirmed shipped via `app/views.py:78` + `app/static/js/validation-rule-editor.js`).
- **root** (6): `TODO-list-xml-integration.md`, `USER_MANAGEMENT_IMPLEMENTATION.md`, `endpoint_definitions.json` (stale: 109 endpoints, 0 api/keys; docs/CLAUDE.md line removed), `triples.json` + `triples.ambiguous.json` (regenerate via `scripts/ipa_training/export_ipa_triples.py`), `basexserver` launcher (needs absent `$MAIN/BaseX120.jar`; `start-basex.sh` uses the installed binary).
- **tmp/** (5), **tests debris** (4): `tests/integration/tmp_debug_ranges_test.py` (print-only probe), `failures_summary.txt`, `integration_failures_report.txt`, `integration_failures_summary.md`.
- **8b**: `minimal/` fixtures (4 files, zero refs), `uploads/` untracked (8 test-era `seh-fonipa.{aff,dic}` copies; code reads `instance/uploads` only; disk copies kept), `e2e_test_logs/validation_add_page.png` (regenerated by `tests/e2e/test_validation_playwright.py:16`).

### Removed (untracked, on disk)
`scratch/`, `sample_3/` (116 MB), `.history/` (51 MB), `.reasonix/`, `.worktrees/` (199 MB, not in `git worktree list`), `app/app/` (1.3 MB double-nested backups), `debug_variant_container.png`, `e2e_run_final.log`, root `audit_report.md`, `tests/failures_only.log`, `tests/full_test_run.log`, `tests/unit/{instance,logs}/`, session logs in `/tmp`.

### Kept (evidence-flipped)
`check_jinja.py` + its docs (executed by `tests/unit/test_jinja_templates.py:19`), `validate_xml_compatibility.py` (README tool table), `clean_test_databases.py` (prescribed by TESTING_SAFETY.md), `tools/` (schematron XSL is runtime-critical per `validation_engine.py:2283,2368`; ai_quality_control.py executed by e2e), `ipynb/` (Colab workflow documented in IPA_ANOMALY_DETECTION.md), `specs/`, `REmediation plan` registry, 8 debug-named test files with real assertions, all `test-basex.sh`/service scripts/Docker files.

### Deliberately untouched
- `app/static/backup/` (33 test-era files, Dec 2025) — backup material is data-loss-sensitive; note the duplicate-location question (`config_manager.py:299,307` defaults backups to `app/static/backup/` while `app/instance/backups/` also exists).
- Two stashes ("suite-generated png artifact" ×2) — `git stash drop` blocked by local safety net; drop manually if unwanted.
- `__pycache__`/`.pytest_cache`/`.ruff_cache` sweep blocked by safety net (all gitignored; regenerated per run anyway).

### Verification
- `pytest --collect-only` over unit+integration+e2e: **4720 tests collected**, no broken imports.
- Unit suite (xdist, loadfile): **2537 passed, 6 skipped** in 126 s.
- Working tree clean after both commits.
