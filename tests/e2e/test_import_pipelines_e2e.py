"""End-to-end tests for the import pipelines (cleanup report, Part 3, proposal #3).

Covers the four import surfaces plus the destructive replace pipeline:

* ``/import/lift``  — LIFT merge import through the real form (UI flash +
  redirect + API spot-check of an imported entry), the ranges sidecar, and the
  two server-side rejection paths (wrong extension, empty submit).
* ``/settings/import-lift-replace`` — the destructive replace API: asserts the
  automatic pre-import safety backup artifact exists, the gold entry is gone
  (replaced) and the imported entry is retrievable.
* Admin-only guard on ``overwrite_existing``: a non-admin gets a danger flash
  and the database is left untouched.
* ``/import/csv`` — mapping-required rejection and the happy path with an
  in-process created CSV mapping.
* Smoke: ``/import/list-xml``, ``/import/shoebox``, ``/import/mappings`` render.

Notes
-----
* The app under test resets its BaseX database from the gold master before
  every test (``configured_flask_app`` -> ``test_database``), so the
  destructive tests here cannot leak state into other tests.
* ``authenticated_requests`` (autouse, conftest) injects the admin session
  into bare ``requests.*`` calls; the replace API is therefore reachable with
  admin cookies without an explicit login. CSRF is disabled under
  ``TestingConfig``.
* CSV entry ids are server-generated (uuid4), so the CSV happy path asserts on
  the success flash rather than fetching an entry by id.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
import requests
from playwright.sync_api import Page, expect

pytestmark = [pytest.mark.e2e, pytest.mark.playwright]

# The navbar in base.html renders a search form *before* page content, so a
# bare button[type="submit"] selector hits that instead of the real form.
# Every submit selector here is scoped to a form containing a known input.
LOGIN_SUBMIT = 'form:has(input[name="password"]) button[type="submit"]'
LIFT_SUBMIT = 'form:has(#lift_file) button[type="submit"]'
CSV_SUBMIT = 'form:has(#csv_file) button[type="submit"]'

NONADMIN_PASSWORD = "E2e-nonadmin-pass1"


def _unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _lift_xml(uid: str) -> str:
    """Two-entry LIFT document with unique ids (mirrors pristine fixture shape)."""
    def entry(n: int) -> str:
        entry_id = f"e2e-import-{uid}-{n}"
        return f'''    <entry id="{entry_id}" guid="{uuid.uuid4()}" dateCreated="2025-01-01T00:00:00Z" dateModified="2025-01-01T00:00:00Z">
        <lexical-unit>
            <form lang="en"><text>e2eword{n}-{uid}</text></form>
        </lexical-unit>
        <sense id="{entry_id}-s1">
            <definition>
                <form lang="en"><text>e2egloss{n}-{uid}</text></form>
            </definition>
        </sense>
    </entry>'''

    return f'''<?xml version="1.0" encoding="UTF-8"?>
<lift version="0.13">
{entry(1)}
{entry(2)}
</lift>
'''


def _ranges_xml(uid: str) -> str:
    """Small .lift-ranges sidecar with a run-unique range type (same shape as
    the pristine_ranges_data gold master)."""
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<lift-ranges version="0.13">
    <range id="e2e-range-{uid}">
        <range-element id="E2EElement" guid="{uuid.uuid4()}">
            <label>
                <form lang="en"><text>E2E Element</text></form>
            </label>
            <abbrev>
                <form lang="en"><text>e2e</text></form>
            </abbrev>
        </range-element>
    </range>
</lift-ranges>
'''


def _csv_content(uid: str) -> str:
    return f"word,gloss\nzebra-{uid}-a,striped horse one\nzebra-{uid}-b,striped horse two\n"


def _write(tmp_path: Path, name: str, content: str) -> Path:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    return path


# --------------------------------------------------------------------------- #
# /import/lift — merge mode
# --------------------------------------------------------------------------- #

class TestLiftMergeImport:
    def test_merge_import_via_ui(self, page: Page, app_url: str, tmp_path: Path) -> None:
        uid = _unique("e2eli")
        lift = _write(tmp_path, f"{uid}.lift", _lift_xml(uid))

        page.goto(f"{app_url}/import/lift", wait_until="domcontentloaded")
        page.set_input_files("#lift_file", str(lift))
        page.click(LIFT_SUBMIT)

        expect(page.locator(".alert-success")).to_contain_text(
            "Successfully imported 2 entries", timeout=20000
        )
        assert "entries" in page.url

        # Spot-check one imported entry through the entries API.
        resp = requests.get(f"{app_url}/api/entries/e2e-import-{uid}-1")
        assert resp.status_code == 200, resp.text
        assert f"e2eword1-{uid}" in resp.text
        assert f"e2egloss1-{uid}" in resp.text

    def test_merge_import_with_ranges_sidecar(
        self, page: Page, app_url: str, tmp_path: Path
    ) -> None:
        uid = _unique("e2elr")
        lift = _write(tmp_path, f"{uid}.lift", _lift_xml(uid))
        ranges = _write(tmp_path, f"{uid}.lift-ranges", _ranges_xml(uid))

        page.goto(f"{app_url}/import/lift", wait_until="domcontentloaded")
        page.set_input_files("#lift_file", str(lift))
        page.set_input_files("#ranges_file", str(ranges))
        page.click(LIFT_SUBMIT)

        expect(page.locator(".alert-success")).to_contain_text(
            "Successfully imported 2 entries", timeout=20000
        )

        # The uploaded range type must be served afterwards.
        resp = requests.get(f"{app_url}/api/ranges")
        assert resp.status_code == 200, resp.text
        assert f"e2e-range-{uid}" in resp.text

    def test_rejects_wrong_extension(self, page: Page, app_url: str, tmp_path: Path) -> None:
        bad = _write(tmp_path, "not_lift.txt", "hello world")

        page.goto(f"{app_url}/import/lift", wait_until="domcontentloaded")
        page.set_input_files("#lift_file", str(bad))
        page.click(LIFT_SUBMIT)

        expect(page.locator(".alert-danger")).to_contain_text(
            "Invalid file type. Please upload a .lift file.", timeout=15000
        )
        # Stayed on the import page — nothing was imported.
        assert "/import/lift" in page.url

    def test_requires_a_file(self, page: Page, app_url: str) -> None:
        page.goto(f"{app_url}/import/lift", wait_until="domcontentloaded")
        # Defensive: the browser would otherwise block submit client-side.
        page.eval_on_selector("#lift_file", "el => el.removeAttribute('required')")
        page.click(LIFT_SUBMIT)

        expect(page.locator(".alert-danger")).to_contain_text(
            "No LIFT file selected", timeout=15000
        )


# --------------------------------------------------------------------------- #
# Destructive replace pipeline
# --------------------------------------------------------------------------- #

class TestLiftReplace:
    def test_overwrite_requires_admin(
        self, page: Page, app_url: str, configured_flask_app, browser, tmp_path: Path
    ) -> None:
        app, _ = configured_flask_app
        uid = _unique("e2ena")
        lift = _write(tmp_path, f"{uid}.lift", _lift_xml(uid))

        # Create a non-admin user through the app's own models/session.
        from app.models.project_settings import User
        from app.models.workset_models import db
        from app.services.auth_service import AuthenticationService

        with app.app_context():
            nonadmin = User(
                username=f"e2e-nonadmin-{uid}", email=f"e2e-nonadmin-{uid}@example.test"
            )
            nonadmin.password_hash = AuthenticationService.hash_password(NONADMIN_PASSWORD)
            nonadmin.is_active = True
            nonadmin.is_admin = False
            db.session.add(nonadmin)
            db.session.commit()

        context = browser.new_context()
        try:
            anon = context.new_page()
            anon.set_default_timeout(15000)
            anon.goto(f"{app_url}/auth/login", wait_until="domcontentloaded")
            anon.fill('input[name="username"]', f"e2e-nonadmin-{uid}")
            anon.fill('input[name="password"]', NONADMIN_PASSWORD)
            anon.click(LOGIN_SUBMIT)
            anon.wait_for_load_state("load")

            anon.goto(f"{app_url}/import/lift", wait_until="domcontentloaded")
            anon.set_input_files("#lift_file", str(lift))
            anon.check("#overwrite_existing")
            anon.click(LIFT_SUBMIT)

            expect(anon.locator(".alert-danger")).to_contain_text(
                "Replacing the database requires an administrator account.", timeout=15000
            )
        finally:
            context.close()

        # Gold master untouched (admin cookie injected by authenticated_requests).
        resp = requests.get(f"{app_url}/api/entries/test_entry_1")
        assert resp.status_code == 200, "gold entry was modified by a non-admin replace attempt"

    def test_settings_api_replaces_and_backs_up(
        self, configured_flask_app, app_url: str, tmp_path: Path
    ) -> None:
        uid = _unique("e2elx")
        lift_path = _write(tmp_path, f"{uid}.lift", _lift_xml(uid))
        lift_bytes = lift_path.read_bytes()

        resp = requests.post(
            f"{app_url}/settings/import-lift-replace",
            files={"file": (f"{uid}.lift", lift_bytes, "application/octet-stream")},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["success"] is True, body
        assert body["count"] == 2, body

        # The automatic pre-import safety backup artifact must exist on disk.
        backup_path = body.get("safety_backup")
        assert backup_path, f"response did not report a safety backup: {body}"
        assert os.path.exists(backup_path), f"backup file missing: {backup_path}"

        # Replace semantics: the gold entry is gone, the imported entry is there.
        assert requests.get(f"{app_url}/api/entries/test_entry_1").status_code == 404
        spot = requests.get(f"{app_url}/api/entries/e2e-import-{uid}-1")
        assert spot.status_code == 200, spot.text
        assert f"e2eword1-{uid}" in spot.text


# --------------------------------------------------------------------------- #
# /import/csv
# --------------------------------------------------------------------------- #

class TestCsvImport:
    def test_requires_a_mapping(self, page: Page, app_url: str, tmp_path: Path) -> None:
        uid = _unique("e2ecv")
        csv_path = _write(tmp_path, f"{uid}.csv", _csv_content(uid))

        page.goto(f"{app_url}/import/csv", wait_until="domcontentloaded")
        page.set_input_files("#csv_file", str(csv_path))
        page.eval_on_selector("#mapping_id", "el => el.removeAttribute('required')")
        page.click(CSV_SUBMIT)

        expect(page.locator(".alert-danger")).to_contain_text(
            "Please select a column mapping.", timeout=15000
        )

    def test_happy_path_with_created_mapping(
        self, page: Page, app_url: str, configured_flask_app, tmp_path: Path
    ) -> None:
        app, _ = configured_flask_app
        uid = _unique("e2ecp")
        csv_path = _write(tmp_path, f"{uid}.csv", _csv_content(uid))

        from app.services.import_mapping_service import ImportMappingService

        with app.app_context():
            service = ImportMappingService()
            mapping = service.create(
                name=f"e2e-csv-{uid}",
                file_type="csv",
                field_mappings=[
                    {
                        "field_marker": "word",
                        "lift_element": "lexical-unit",
                        "level": "entry",
                        "lang": "en",
                        "is_key": True,
                        "field_type": "normal",
                    },
                    {
                        "field_marker": "gloss",
                        "lift_element": "gloss",
                        "level": "sense",
                        "lang": "en",
                        "is_key": False,
                        "field_type": "normal",
                    },
                ],
                language_mappings=[{"source_lang": "en", "target_lang": "en"}],
            )
            mapping_id = mapping.id

        page.goto(f"{app_url}/import/csv", wait_until="domcontentloaded")
        page.set_input_files("#csv_file", str(csv_path))
        page.select_option("#mapping_id", value=str(mapping_id))
        page.click(CSV_SUBMIT)

        expect(page.locator(".alert-success")).to_contain_text(
            "Imported 2 entries from CSV file", timeout=20000
        )
        assert "entries" in page.url


# --------------------------------------------------------------------------- #
# Smoke: remaining import surfaces render
# --------------------------------------------------------------------------- #

class TestImportPagesLoad:
    @pytest.mark.parametrize(
        "path",
        ["/import/list-xml", "/import/shoebox", "/import/mappings"],
    )
    def test_page_renders(self, page: Page, app_url: str, path: str) -> None:
        resp = page.goto(f"{app_url}{path}", wait_until="domcontentloaded")
        assert resp is not None and resp.status == 200, f"{path} did not render"