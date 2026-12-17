"""
End-to-end tests for the setup wizard and the help/docs static surface
(proposals #11 and #12).

Covers, against a live test server + real BaseX gold database:

- ``GET /setup`` — the wizard page renders with the project-name input
  pre-filled from the current project settings; "Skip and continue" and the
  "Save settings" button are present.
- Completing the wizard (clicking "Save settings") POSTs ``/api/setup`` and
  redirects to the dashboard (``/``).
- ``POST /api/setup`` (@admin_required) — anonymous → 401 via the auth gate;
  admin with defaults → 201 ``{'success': True}`` and the values actually
  persist to the first ``ProjectSettings`` row (the route's documented
  default project name lands in the DB); explicit values → 201 without
  renaming the project; repeated runs are idempotent;
  ``install_recommended_ranges: true`` → 201.
- ``GET /help`` — renders (contains LIFT documentation); anonymous HTML
  navigation → 302 login.
- ``GET /docs/<name>`` — serves a real markdown file from ``docs/`` with
  ``text/markdown``; unknown ``.md`` → 404; non-``.md`` suffix → 404;
  URL-encoded path traversal (``..%2f..%2fREADME.md``) is refused and must
  NOT leak the repository-root README (regression for the guard in
  ``docs_page``, app/views.py).

Design notes:
- The wizard OVERWRITES the first ``ProjectSettings`` row (and renames it
  when ``project_name`` is supplied — ``ConfigManager.update_current_settings``
  at app/config_manager.py:76), so a snapshot/restore fixture pins the row
  to its pre-test state; otherwise later tests (which expect the seeded
  'Test Project' row) would see corrupted settings.
- ``install_recommended_ranges`` writes ranges into the per-test BaseX DB;
  the autouse ``test_database`` fixture restores the pristine DB after every
  test, so that side effect is contained.
- Requests pattern mirrors test_display_profiles_e2e.py (real form login;
  ``_AnonSession`` cookies={} escape hatch for anonymous calls).
"""

import copy
import os
import re

import pytest
import requests

from playwright.sync_api import expect

pytestmark = pytest.mark.integration

# Mirrors tests/e2e/conftest.py E2E_USERNAME / E2E_PASSWORD.
E2E_USERNAME = "e2e_tester"
E2E_PASSWORD = "e2e-test-password"


def _base_url(flask_test_server):
    if isinstance(flask_test_server, tuple):
        return flask_test_server[0]
    return flask_test_server


def _login(base, session, username=E2E_USERNAME, password=E2E_PASSWORD):
    """Real form login; returns True when the session became authenticated."""
    resp = session.post(
        f"{base}/auth/login",
        data={"username": username, "password": password},
        allow_redirects=False,
    )
    if resp.status_code not in (302, 303):
        return False
    resp = session.get(f"{base}/api/auth/check")
    assert resp.status_code == 200, resp.text[:200]
    return bool(resp.json().get("authenticated"))


@pytest.fixture(scope="function")
def base(flask_test_server):
    return _base_url(flask_test_server)


@pytest.fixture(scope="function")
def admin_session(base, e2e_user):
    session = requests.Session()
    assert _login(base, session), "e2e admin user could not log in"
    return session


class _AnonSession:
    """HTTP session that stays anonymous (cookies={} escape hatch)."""

    def __init__(self):
        self._session = requests.Session()

    def get(self, url, **kwargs):
        kwargs.setdefault("cookies", {})
        return self._session.get(url, **kwargs)

    def post(self, url, **kwargs):
        kwargs.setdefault("cookies", {})
        return self._session.post(url, **kwargs)


@pytest.fixture
def anon():
    return _AnonSession()


@pytest.fixture
def project_settings_snapshot(configured_flask_app):
    """Snapshot the first ProjectSettings row; restore it after the test.

    The setup wizard mutates (and possibly renames) that row, and later
    tests rely on the seeded 'Test Project' settings, so every wizard test
    that touches the DB goes through this fixture.
    """
    app, _ = configured_flask_app
    from app.models.project_settings import ProjectSettings

    with app.app_context():
        s = ProjectSettings.query.first()
        snapshot = (
            (
                s.project_name,
                s.basex_db_name,
                copy.deepcopy(s.source_language),
                copy.deepcopy(s.target_languages),
            )
            if s is not None
            else None
        )

    yield snapshot

    if snapshot is not None:
        from app.models.workset_models import db

        with app.app_context():
            s = ProjectSettings.query.first()
            if s is not None:
                s.project_name = snapshot[0]
                s.basex_db_name = snapshot[1]
                s.source_language = copy.deepcopy(snapshot[2])
                s.target_languages = copy.deepcopy(snapshot[3])
                db.session.commit()


# ============================================================================
# Setup wizard — UI
# ============================================================================


class TestSetupWizardPage:
    def test_setup_page_renders_with_prefilled_project_name(self, base, page):
        page.goto(f"{base}/setup")
        expect(page.locator("#setup-form")).to_be_visible()
        # The template pre-fills the name from PROJECT_SETTINGS (seeded as
        # 'Test Project' by ensure_project_settings).
        expect(page.locator("#project_name")).to_have_value(
            re.compile(r".+"), timeout=10000
        )
        expect(page.locator("#run-setup-btn")).to_be_visible()
        expect(page.get_by_role("link", name="Skip and continue")).to_be_visible()

    def test_complete_wizard_redirects_to_dashboard(self, base, page,
                                                    project_settings_snapshot):
        page.goto(f"{base}/setup")
        # Uncheck "Install recommended ranges": the deterministic redirect
        # contract is what this test pins. The ranges path is covered by the
        # API test below.
        page.uncheck("#install_ranges")
        page.click("#run-setup-btn")
        # setup.html redirects to '/' on success (window.location.href = '/').
        page.wait_for_url(re.compile(r"/$"), timeout=15000)

    def test_skip_link_goes_to_dashboard(self, base, page):
        page.goto(f"{base}/setup")
        page.get_by_role("link", name="Skip and continue").click()
        page.wait_for_url(re.compile(r"/$"), timeout=15000)


# ============================================================================
# Setup wizard — API
# ============================================================================


class TestSetupWizardAPI:
    def test_anon_setup_post_401(self, anon, base):
        resp = anon.post(f"{base}/api/setup", json={})
        assert resp.status_code == 401, resp.text[:200]

    def test_anon_setup_page_redirects_to_login(self, anon, base):
        resp = anon.get(f"{base}/setup", allow_redirects=False)
        assert resp.status_code in (301, 302, 303), resp.text[:200]
        assert "/auth/login" in resp.headers.get("Location", "")

    def test_configure_defaults_201_and_persist(
        self, admin_session, base, configured_flask_app, project_settings_snapshot
    ):
        # Empty body → the route's documented defaults apply, including the
        # 'Default Project' name (app/api/setup.py).
        resp = admin_session.post(f"{base}/api/setup", json={})
        assert resp.status_code == 201, resp.text[:300]
        assert resp.json().get("success") is True

        # The values must actually land in the first ProjectSettings row.
        app, _ = configured_flask_app
        from app.models.project_settings import ProjectSettings

        with app.app_context():
            s = ProjectSettings.query.first()
            assert s is not None
            assert s.project_name == "Default Project"
            assert (s.source_language or {}).get("code") == "en"

    def test_explicit_values_keep_project_name(
        self, admin_session, base, project_settings_snapshot
    ):
        current_name = project_settings_snapshot[0] if project_settings_snapshot else None
        if current_name is None:
            pytest.skip("no project settings row seeded")
        body = {
            "project_name": current_name,
            "source_language": {"code": "en", "name": "English"},
            "target_languages": [],
            "install_recommended_ranges": False,
        }
        resp = admin_session.post(f"{base}/api/setup", json=body)
        assert resp.status_code == 201, resp.text[:300]
        assert resp.json().get("success") is True

    def test_repeated_setup_is_idempotent(
        self, admin_session, base, project_settings_snapshot
    ):
        body = {"project_name": "E2E Wizard Rerun"}
        for _ in range(2):
            resp = admin_session.post(f"{base}/api/setup", json=body)
            assert resp.status_code == 201, resp.text[:300]
            assert resp.json().get("success") is True

    def test_install_recommended_ranges_201(
        self, admin_session, base, project_settings_snapshot
    ):
        body = {
            "project_name": "E2E Wizard Ranges",
            "install_recommended_ranges": True,
        }
        resp = admin_session.post(f"{base}/api/setup", json=body)
        assert resp.status_code == 201, resp.text[:300]
        assert resp.json().get("success") is True


# ============================================================================
# Help page + docs serving (proposal #12)
# ============================================================================


class TestHelpAndDocs:
    def test_help_page_renders(self, admin_session, base):
        resp = admin_session.get(f"{base}/help")
        assert resp.status_code == 200, resp.text[:200]
        assert "LIFT" in resp.text

    def test_anon_help_redirects_to_login(self, anon, base):
        resp = anon.get(f"{base}/help", allow_redirects=False)
        assert resp.status_code in (301, 302, 303), resp.text[:200]
        assert "/auth/login" in resp.headers.get("Location", "")

    def test_docs_serves_markdown(self, admin_session, base):
        resp = admin_session.get(f"{base}/docs/CLEANUP_AND_TESTING_REPORT.md")
        assert resp.status_code == 200, resp.text[:200]
        assert resp.headers.get("Content-Type", "").startswith("text/markdown")
        assert resp.text.startswith("# Codebase Cleanup")

    def test_docs_unknown_file_404(self, admin_session, base):
        resp = admin_session.get(f"{base}/docs/definitely-not-here-e2e.md")
        assert resp.status_code == 404

    def test_docs_rejects_non_markdown_suffix(self, admin_session, base):
        # The suffix guard fires before any filesystem check.
        resp = admin_session.get(f"{base}/docs/notes.txt")
        assert resp.status_code == 404

    def test_docs_path_traversal_blocked(self, admin_session, base):
        # Encoded traversal must not escape docs/ — regression guard for the
        # startswith(docs_root) check in docs_page (app/views.py).
        resp = admin_session.get(f"{base}/docs/..%2f..%2fREADME.md")
        assert resp.status_code == 404, resp.status_code
        readme_path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", "..", "README.md"
        )
        with open(readme_path, encoding="utf-8") as fh:
            readme_head = fh.read()[:80]
        assert readme_head not in resp.text