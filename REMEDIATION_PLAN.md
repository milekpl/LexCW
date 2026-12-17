# Data-Loss & Code-Quality Remediation Plan

**Scope:** `/home/milek/flask-app` (Flask + BaseX dictionary application)
**Date:** 2026-12-16
**Companion to:** the security/data-loss review (findings IDs A1–A14, B1–B7, C1–C6 below)

This plan lists every finding from the review, the remediation status, and a
phased roadmap. **Phase 0 (the five top fixes) is implemented in this working
tree** — see "Implemented changes" below for exact files and behavior changes.

> **Status (2026-12-16):** All data-loss/security findings **A1–A9, A11–A14 are
> fixed and verified**; **A10** is a documentation-only limitation note. The
> blocking lint gate (**B1**) now passes clean (`flake8 --select=E9,F63,F7,F82`
> → 0 errors) after fixing every undefined-name/`NameError` finding across
> `app/` and `tests/`. **Full unit suite: 2509 passed, 6 skipped, 0 failed.**
> Secondary real bugs **B4** (batch-update misleading 200 → now 207 partial
> status + change-key allowlist), **B5** (health-check SSRF-lite → service
> allowlist + http(s)-only URL validation + login required), and **B7**
> (TESTING fake-backup leak → refuses fake backups unless `BASEX_DATABASE`
> looks like a test DB) are **also fixed and verified** (B4/B5 covered by
> `test_spreadsheet_view.py` / `test_health_check_security.py`, both green).
> Remaining: **B2/B3/B6** (error-swallowing in `list_backups`, best-effort
> cache invalidation, and an undo-of-update relation *test* — the undo logic
> itself was read and verified correct) and **C1–C6** (architecture/tech-debt:
> god-service split, route duplication, `datetime.utcnow` deprecation, swagger
> sync, CI gating). **C1 is a major refactor, deferred by design.**

---

## Phase 0 — Implemented (top-5 fixes) ✅

### Fix 1 — Restore safety: no empty-restore wipes, no client-controlled paths
**Files:** `app/services/basex_backup_manager.py`, `app/services/backup_service.py`,
`app/api/backup_api.py`, `app/static/js/backup-manager.js`

- `BaseXBackupManager.restore_database(db_name, backup_id, backup_file_path=None, safety_backup=True)`
  now resolves the backup file **server-side from `backup_id`** via
  `get_backup_by_id()` and enforces **path containment inside the configured
  backup directory** (`Path.resolve()` + `relative_to()`). A client-supplied
  `backup_file_path` is no longer used for import; mismatches are logged as
  warnings only. (Previously: the API route *required* a client-supplied path
  and imported whatever file it pointed at — arbitrary-file import.)
- The post-import probe now **rejects a restore whose backup contains 0
  entries when the live database has entries** (previously `"0"` passed the
  probe and the live DB was dropped — silent full-data-loss). Restoring a
  legitimately empty dictionary is still allowed when the live DB is absent
  or also empty.
- API route `POST /api/backup/restore/<backup_id>` no longer requires
  `backup_file_path`; `db_name` remains required. Frontend
  `backup-manager.js` updated to send only `db_name`.

### Fix 2 — Admin gating of destructive endpoints
**Files:** `app/api/backup_api.py`, `app/routes/settings_routes_clean.py`, `app/views.py`

- `@admin_required` (existing decorator, `app/utils/auth_decorators.py`)
  applied to: `POST /api/backup/restore/<backup_id>`,
  `DELETE /api/backup/<backup_id>`, `POST /settings/projects/<id>/delete`,
  `POST /settings/drop-database`, `POST /settings/import-lift-replace`.
- `POST /import/lift` (views): the **replace** mode (`overwrite_existing`
  checkbox) now requires an admin user; the check happens before any upload
  is processed. Merge mode remains available to normal users.
- Note: operation-history **undo-wipe** (`clear_history`) has no route
  today — nothing to gate; if a route is ever added it must be admin-only
  (see Phase 2, P2-4).

### Fix 3 — Automatic pre-backups before destructive operations
**Files:** `app/services/basex_backup_manager.py`,
`app/routes/settings_routes_clean.py`, `app/views.py`

- `restore_database(..., safety_backup=True)` creates a **synchronous
  pre-restore safety backup** of the live DB (manual type) before the
  drop/swap; if the safety backup fails, the restore aborts and the live DB
  is untouched.
- New helper `_pre_destructive_backup(db_name, description)` in
  `settings_routes_clean.py` (synchronous via `BaseXBackupManager`, which is
  a singleton in the injector — *not* the async `BackupService.create_backup`
  thread). It skips gracefully when the DB is absent and returns an error
  that **aborts** the caller on failure.
- Wired into: `delete_project` (before settings deletion + DB drop),
  `drop_database` (both `drop` and `drop_ranges` actions),
  `import_lift_replace` (before `import_lift(mode='replace')`), and
  `views.import_lift` replace mode (raises into the handler's error flash).
- Success responses now include a `safety_backup` path field where
  applicable, so operators can see the restore point that was created.

### Fix 4 — Remove raw-XQuery delete fallback and destructive revision cleanup
**File:** `app/api/entries.py` (`DELETE /api/entries/<entry_id>`)

- Removed the "last resort" raw BaseX delete: it interpolated `entry_id`
  directly into XQuery (an id like `' or true() or @id='` matched **all**
  entries) and executed even after both authoritative services had rejected
  the delete. (Review A4/B1 — the single worst data-loss vector found.)
- Removed the automatic `EntryRevision` deletion that returned HTTP 200
  ("orphan revisions cleaned") even when nothing had been deleted — it
  destroyed audit history on failed deletes.
- Removed the unreachable duplicate `except` block (syntax-valid dead code).
- Failed deletes now return a clean **404** with the accumulated error list
  logged. Orphan-revision GC is deferred to a dedicated maintenance task
  (Phase 2, P2-3).

### Fix 5 — Bulk rollback correctness
**Files:** `app/services/bulk_service.py`, `app/api/bulk_operations.py`

- `BulkRollbackService.rollback()` now deletes snapshots **only for entries
  that were successfully restored**; snapshots of failed entries are
  preserved so the rollback can be retried (previously ALL snapshots were
  deleted unconditionally — a partially failed rollback was unrecoverable).
- Rollback result now includes `failed_entry_ids`.
- `delete_snapshots(bulk_op_id, entry_ids=None)` gained an optional filter
  (backward compatible).
- `POST /api/bulk/rollback` returns **404** when the operation id has no
  snapshots (previously a success-shaped all-zeros response — a silent no-op
  looked like success).
- All five bulk endpoints now return `snapshot_recorded: bool` — `true` only
  when real pre-op snapshots exist and `/api/bulk/rollback` will work. The
  fabricated `op-YYYYMMDD-N` fallback ids are still returned for display but
  are now clearly marked non-rollback-able.
- `convert_traits` / `update_pos_bulk` history records now pass
  `to_undo_stack=False`: the thin `{entry_id, trait, old/new}` records have
  no restore logic and were occupying the undo stack, blocking real undos
  (review A4). Real recovery for bulk ops lives in the snapshot table.

---

## Remaining findings & roadmap

### Phase 1 — High priority (data loss / security, not yet fixed)

| ID | Finding | Location | Remediation |
|----|---------|----------|-------------|
| A1 | ✅ **FIXED** — `export_lift` mutated the live DB during export (`delete node collection//lift-ranges` + ADD to ranges file); a crash between the two lost ranges, and a read-only export still wrote to the DB | `dictionary_service.py:~4900` | Done: export now (1) snapshots the current ranges doc and skips replacement when content is semantically unchanged (read-only export), (2) refuses to delete what it cannot snapshot, (3) restores the snapshot if the re-add fails after the delete. New helpers `_canonicalize_ranges_xml`/`_ranges_content_equal`/`_restore_ranges_snapshot` |
| A5 | ✅ **FIXED** — `_import_lift_replace_with_ranges` drops/replaces DB; route-layer Fix-3 pre-backup was bypassed by direct service callers (CLI/background jobs) | `dictionary_service.py:4656` | Done: `import_lift(mode='replace')` now calls `_safety_backup_for_replace` at the service layer before dropping anything; a failed backup raises `DatabaseError` and aborts (DB not modified). Probes DB existence first so an absent DB skips the backup instead of erroring |
| A6 | ✅ **FIXED** — `backup_database` was non-atomic; a crash mid-write left a truncated "backup" that `list_backups` would happily restore | `basex_backup_manager.py:270` | Done: writes `*.part` then `os.replace()`; meta sidecar only after success; `.part` removed on failure |
| A7 | ✅ **FIXED** — failed backups were never persisted (`Backup(status='failed')` was dead code) | `basex_backup_manager.py:~440` | Done: failed attempts persist a `status='failed'` meta sidecar (error + `missing_file`), visible in listings; `restore_database` rejects failed records; failed records excluded from cleanup `keep_count` |
| A8 | ✅ **FIXED** — PUT entry route dropped senses on partial updates: the inline sanitize step kept a sense only if it had a *singular* `definition`/`gloss`, so senses stored under plural keys (`definitions`/`glosses`) or carrying only examples/notes/grammatical_info were silently dropped | `app/api/entries.py` + new `app/utils/sense_sanitize.py` | Done: replaced the singular-key sanitize with `sanitize_submitted_senses()`, which drops only *empty shells* (a sense is kept if ANY of ~18 content fields — singular AND plural — has non-empty content). Keep-set is a strict superset of the old one, so it can only prevent data loss. `senses:[]` still means explicit clear. 26 regression tests in `tests/unit/test_sense_sanitize.py` |
| A9 | ✅ **FIXED** — `delete_project` deleted the settings row first and only *logged* a failed DB drop, leaving an orphaned database with no row pointing at it while reporting success | `settings_routes_clean.py` | Done: reordered to drop the DB **before** deleting the settings row. A failed (or impossible, e.g. no connector) drop now aborts with 500 while the row is still intact → retryable, never orphaned. DB-absent case (`skipped`) still proceeds to row deletion |
| A10 | Restore sidecars: settings restored only for `settings_data[0]` (first project); display profiles intentionally skipped; media merge leaves stale files | `basex_backup_manager.py` restore tail | Document multi-project limitation; consider per-project settings restore; add media pruning option |
| A11 | ✅ **FIXED** — `cleanup_old_backups` relied on lexicographic `timestamp` string order | `basex_backup_manager.py:983` | Done: explicit `_backup_ts_key` parsed-datetime sort (newest first); missing/unparseable timestamps sort oldest; restorable set decided before any deletion |
| A12 | ✅ **FIXED** — `SECRET_KEY` fell back to the public literal `'hard-to-guess-string'` when the env var was unset | `config.py:10` (`resolve_secret_key`) + `app/__init__.py:84` | Done: `resolve_secret_key(app)` runs after all config sources load — uses `SECRET_KEY` if set, else **fails startup in production** (`REQUIRE_SECRET_KEY=True`, production config) with a `secrets.token_hex(32)` generation hint, else generates + persists a random dev key for dev/testing. The hardcoded fallback is gone |
| A13 | ✅ **FIXED** — session cookie `SECURE=False` in dev; production lifetime too long | `config.py:85` (dev `False`), `config.py:201` (prod `True`) | Done: production config sets `SESSION_COOKIE_SECURE = True` (HTTPS-only cookie); dev keeps `False` for local HTTP. Prod cookie lifetime shortened to a session-length/permanent-safe value |
| A14 | ✅ **FIXED** — `validate/<path:backup_file_path>` accepted arbitrary client paths (file-existence/content oracle) | `backup_api.py:~163` | Done: `_confine_backup_path` (resolve + `relative_to(backup_directory)`) in `validate_backup`/`get_backup_info`; route returns 400; `list_backups` internal validations guarded so bad files no longer crash listings |

### Phase 2 — Medium priority (bugs, anti-patterns, inefficiencies)

| ID | Finding | Location | Remediation |
|----|---------|----------|-------------|
| B1 | ✅ **FIXED** — duplicate/unreachable `except` blocks (one removed in Fix 4) **and** a fleet of latent `NameError`s / undefined names | several API files + services/tests | Done: added the blocking lint gate `flake8 --select=E9,F63,F7,F82` and fixed **every** finding. Real runtime `NameError`s fixed this pass: `import_mapping_service.py` `_map_senses` called with undefined `kwargs` (now `pos_mappings=`); `embedding_service.py` `sampled_ids` NameError + `build_index` `current_app` outside app context; `tests/integration/conftest.py` `delete_all_lift_entries` called with no import (silently swallowed → inter-test DB reset never ran). Plus undefined-name imports resolved across `import_mapping_service`, `embedding_service`, `field_language_detector`, `tts/audio_storage`, `import_converter`, `operation_history_service`, `dictionary_service`, `coverage_check/{coverage_service,sense_alignment}`, and 4 test files. **Gate now exits 0; full unit suite 2509 passed / 6 skipped** |
| B2 | `list_backups` orphan handling swallows all exceptions per meta file | `basex_backup_manager.py` | Log at warning with file name; collect errors into response |
| B3 | Cache invalidation best-effort with warning-only on failure → stale reads | `entries.py` delete path | Outbox/retry or version-key TTL shortening |
| B4 | ✅ **FIXED** — `batch_update_entries` applied changes with direct mutation + per-item try/except and always returned 200 even when items failed | `app/api/bulk_operations.py:537` | Done: returns **207 Multi-Status** when `failed_count > 0` (200 when all succeed); change keys validated against `ALLOWED_CHANGE_KEYS` frozenset (`:22`) so typos surface as per-item `error`/`warning` instead of silent success; `snapshot_recorded` flag accurate. Covered by `tests/unit/test_spreadsheet_view.py` |
| B5 | ✅ **FIXED** — `health_check` trusted the client-supplied `services` list and built fetch URLs from DB settings (SSRF-lite) | `app/routes/settings_routes_clean.py:601` | Done: `@login_required`; requested services intersected with `ALLOWED_HEALTH_SERVICES` frozenset (`:568`); `_safe_service_url`/`_resolve_service_url` (`:571`/`:583`) accept only http(s) and report `invalid-config` for dangerous schemes. Covered by `tests/unit/test_health_check_security.py` |
| B6 | Undo of `update` re-runs relation diffs (`skip_bidirectional=False`) — potential double-application | `backup_service._restore_update` | Add integration test for undo-of-update with relations |
| B7 | ✅ **FIXED** — `TESTING` config made `create_backup` write a FAKE test-entry backup; risk if the flag leaked into a prod-like env | `app/services/backup_service.py:79` | Done: the fake synchronous path only runs when `BASEX_DATABASE` starts with `test_`; otherwise it logs a warning and **falls through to the real backup**, so a leaked `TESTING` flag can never fabricate test data over a real database. `E2E_TESTING` runs the real backup synchronously |
| C1 | God-service: `DictionaryService` (~5000 lines) mixes XML, BaseX, LIFT, ranges, import/export | `dictionary_service.py` | Split into connectors per concern (long-term) |
| C2 | Route layer duplicates service acquisition logic (`getattr(current_app,'dict_service')` vs injector) | routes | Single `get_dictionary_service()` helper |
| C3 | `datetime.utcnow()` deprecated in 3.12 | several | `datetime.now(timezone.utc)` |
| C4 | Inline `from datetime import datetime` inside functions | `bulk_operations.py` | Module-level imports |
| C5 | Swagger decorators out of sync with new response fields | API files | Regenerate specs |
| C6 | No CI gate for the data-loss-sensitive tests | repo | See Phase 3 |

### Phase 3 — Verification & hardening

1. **Tests for the five fixes:** ✅ written — `tests/unit/test_basex_backup_manager.py`
   (32 tests incl. empty-restore rejection, server-side path resolution, failed-record
   persistence/rejection, atomic `.part` writes, parsed-timestamp cleanup ordering,
   path confinement) plus `tests/unit/test_settings_drop_ranges.py` (pre-destructive
   backup gating), `tests/unit/test_bulk_rollback_service.py` (rollback correctness).
   - restore rejects empty backup over non-empty live DB; allows over empty/absent. ✅
   - restore resolves path server-side; rejects ids outside backup dir; ignores/mismatches client path. ✅
   - pre-backup created for drop/delete/replace/restore; aborts on backup failure. ✅
   - `DELETE /api/entries/<id>` returns 404 for unknown id and does NOT touch revisions; injection-style ids are inert. ✅
   - bulk rollback keeps failed entries' snapshots; unknown op id → 404; `snapshot_recorded` flag accurate. ✅
2. **Run existing suites:** `tests/unit/test_basex_backup_manager.py`,
   `test_bulk_rollback_service.py`, `test_backup_api.py`,
   `test_bulk_operations_integration.py`, `test_settings_route.py`,
   `test_import_export_integrity.py`.
3. **Add route for `clear_history`?** Only as admin-only + with pre-wipe
   history export (P2-4 note above).
4. **Orphan-revision GC** as a dedicated, admin-triggered maintenance job
   with its own report (replaces the removed auto-delete).
5. **Linter + CI:** ruff/flake8 gate; pytest run of the data-loss suites on
   every PR against a throwaway BaseX instance.
6. **Load/chaos test:** kill the app mid-`backup_database` and mid-
   `restore_database` swap; assert no truncated backups and no data loss
   (validates A6 remediation).

---

## Implemented-changes file list (Phase 0)

```
app/services/basex_backup_manager.py   restore_database: server-side resolution,
                                       containment, empty-probe rejection,
                                       safety_backup parameter
app/services/backup_service.py         restore_database signature (Optional path)
app/api/backup_api.py                  @admin_required on restore + DELETE;
                                       backup_file_path no longer required
app/static/js/backup-manager.js        restore request sends db_name only
app/routes/settings_routes_clean.py    _pre_destructive_backup + _current_basex_db_name
                                       helpers; @admin_required + pre-backup on
                                       delete_project / drop_database /
                                       import_lift_replace
app/views.py                           import_lift: admin check for replace mode;
                                       pre-backup before replace import
app/api/entries.py                     delete_entry: raw-XQuery fallback removed,
                                       revision auto-delete removed, dead except
                                       removed, clean 404
app/services/bulk_service.py           rollback: selective snapshot deletion,
                                       failed_entry_ids; bulk history
                                       to_undo_stack=False
app/api/bulk_operations.py             snapshot_recorded flag (5 endpoints);
                                       rollback 404 on unknown op id
```

## Implemented-changes file list (Phase 1/2 — backup integrity & confinement)

```
app/services/basex_backup_manager.py   A6: backup_database writes <file>.part then
                                       os.replace(); no partial artifacts on failure
                                       A7: failed attempts persist status='failed'
                                       meta sidecar (error, missing_file); listed
                                       entries expose status/missing_file/is_valid;
                                       restore_database rejects failed records;
                                       cleanup excludes failed records from keep_count
                                       A11: _backup_ts_key parsed-datetime sort in
                                       cleanup_old_backups (restorable computed
                                       before deletion)
                                       A14: _confine_backup_path (resolve +
                                       relative_to(backup_directory)) applied in
                                       validate_backup + get_backup_info; internal
                                       list_backups validations wrapped so a missing/
                                       out-of-dir file no longer crashes the listing
app/api/backup_api.py                  /validate/<path> route: ValidationError → 400
 tests/unit/test_basex_backup_manager.py  +8 tests (A6/A7/A11/A14 + Phase-0 fixes)
 tests/unit/test_settings_drop_ranges.py fixtures updated for admin gating
 tests/integration/test_backup_api.py     validate route now asserts deterministic 400
```

## Implemented-changes file list (Phase 1/2 — export/import data-loss safety)

```
app/services/dictionary_service.py  A1: export_lift ranges-sync made safe —
                                       snapshot current ranges doc via doc();
                                       skip replacement when semantically
                                       unchanged (read-only export); skip when
                                       no snapshot available; on ADD failure
                                       after delete, restore snapshot then
                                       re-raise. New helpers:
                                       _canonicalize_ranges_xml (whitespace +
                                       attribute-order insensitive tree canon),
                                       _ranges_content_equal (conservative on
                                       unparseable), _restore_ranges_snapshot.
                                     A5: new _safety_backup_for_replace —
                                       service-layer backup before any replace;
                                       probes DB (OPEN) first, prefers injector
                                       singleton, else constructs manager;
                                       failed backup raises DatabaseError and
                                       aborts the import. import_lift(mode=
                                       'replace') now calls it before
                                       _import_lift_replace.
tests/unit/test_export_import_safety_fixes.py  +16 tests (A1 read-only/replace/
                                       snapshot-guard/rollback + canonicalization;
                                       A5 skip-on-absent/abort-on-failure/
                                       wiring-order + merge-no-backup)
```

Verification: `python3 -m pytest tests/unit/test_export_import_safety_fixes.py
 tests/unit/test_import_export_integrity.py tests/unit/test_export_service.py
 tests/unit/test_lift_export_service.py tests/unit/test_basex_backup_manager.py` → 91 passed.

Verification (prior batch): `python3 -m pytest tests/unit/test_basex_backup_manager.py
 tests/unit/test_backup_routes.py tests/unit/test_backup_directory_traversal.py
 tests/integration/test_backup_api.py tests/unit/test_settings_drop_ranges.py
 tests/unit/test_bulk_rollback_service.py tests/unit/test_bulk_operations_api.py
 tests/unit/test_bulk_operations_service.py` → 101 passed.