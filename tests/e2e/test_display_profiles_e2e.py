"""
End-to-end tests for display profile management and entry rendering
(proposal #10).

Covers, against a live test server + real BaseX gold database (3 entries:
cat / dog / run):

- ``POST /api/profiles`` — create with elements (201 + ``to_dict`` shape),
  missing name / empty body (400), duplicate name (400 "already exists").
- ``GET /api/profiles`` / ``GET /api/profiles/<id>`` — list envelope
  ``{profiles, count}``, single fetch, 404 for unknown ids.
- Default-profile flow — ``POST /api/profiles/<id>/default`` unsets the
  previous default; ``GET /api/profiles/default`` returns the new one
  (404 "No default profile configured" when none is set).
- ``DELETE /api/profiles/<id>`` — 204, then 404 on re-delete.
- Export/import round trip — ``GET /api/profiles/<id>/export`` re-imported
  under a new name yields 201 with a fresh id.
- ``POST /api/profiles/preview`` — renders the gold entry (html contains
  the headword), and rendering genuinely changes with profile config
  (custom CSS is embedded verbatim; different configs → different html).
  An unknown entry id falls back to the built-in sample entry instead of
  erroring.
- ``GET /api/display-profiles/entries/<entry_id>/preview?profile_id=`` —
  regression for bug #5: the stored-profile preview endpoint used to 404
  for EVERY API-created profile because it resolved profiles from the
  empty CSSMappingService JSON-file placeholder store instead of the
  database where profiles actually live. Now renders the entry with the
  stored profile; missing profile_id param → 400; unknown profile → 404;
  unknown entry → 404; non-integer id → graceful 404.
- ``POST /api/display-profiles`` consistency — duplicate name → 400 (was
  an uncaught 500 before the fix), ``profile_name`` fallback works, empty
  body → 400.
- UI — the /display-profiles page renders (create button, tab lists) and
  an API-created profile shows up in the user-profiles list.
- Auth gate — anonymous HTML navigation → 302 login; anonymous API calls
  → 401.

Design notes:
- The SQL side of display profiles persists across test runs (only BaseX
  is reset per test), so every profile is created with a uuid-suffixed
  unique name and removed by the ``profile_factory`` cleanup.
- Requests pattern mirrors test_analytics_spreadsheet_e2e.py: real form
  login for the admin session; ``_AnonSession`` (``cookies={}`` escape
  hatch) for anonymous calls.
"""

import uuid

import pytest
import requests

from playwright.sync_api import expect

pytestmark = pytest.mark.integration

# Mirrors tests/e2e/conftest.py E2E_USERNAME / E2E_PASSWORD.
E2E_USERNAME = "e2e_tester"
E2E_PASSWORD = "e2e-test-password"

# Minimal valid element configuration (keys accepted by ProfileElement).
ELEMENTS_LEXICAL_UNIT = [
    {
        "lift_element": "lexical-unit",
        "display_order": 0,
        "css_class": "headword",
        "visibility": "always",
    }
]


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
def profile_factory(admin_session, base):
    """Create database profiles with unique names; delete them afterwards.

    The display_profiles SQL table is NOT reset between tests/runs (only
    BaseX is), so uniqueness + cleanup keeps reruns stable.
    """
    created_ids = []

    def make(name=None, **fields):
        unique = name or f"e2e-dp-{uuid.uuid4().hex[:8]}"
        resp = admin_session.post(
            f"{base}/api/profiles", json={"name": unique, **fields}
        )
        assert resp.status_code == 201, resp.text[:300]
        data = resp.json()
        created_ids.append(data["id"])
        return unique, data

    make.created_ids = created_ids
    yield make

    for pid in created_ids:
        try:
            admin_session.delete(f"{base}/api/profiles/{pid}")
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Profile CRUD (/api/profiles — the DB-backed store the UI uses)
# ---------------------------------------------------------------------------


class TestProfileCrudAPI:
    def test_create_profile_with_elements_201(self, profile_factory):
        name, prof = profile_factory(elements=ELEMENTS_LEXICAL_UNIT)
        assert isinstance(prof["id"], int)
        assert prof["name"] == name
        assert prof["elements"][0]["lift_element"] == "lexical-unit"
        assert prof["is_default"] is False

    def test_create_profile_requires_name_and_body(self, admin_session, base):
        resp = admin_session.post(f"{base}/api/profiles", json={})
        assert resp.status_code == 400, resp.text[:200]
        assert "Request body is required" in resp.json()["error"]

        resp = admin_session.post(
            f"{base}/api/profiles", json={"description": "no name here"}
        )
        assert resp.status_code == 400, resp.text[:200]
        assert "Profile name is required" in resp.json()["error"]

    def test_duplicate_profile_name_400(self, admin_session, base, profile_factory):
        name, _ = profile_factory()
        resp = admin_session.post(f"{base}/api/profiles", json={"name": name})
        assert resp.status_code == 400, resp.text[:200]
        assert "already exists" in resp.json()["error"]

    def test_list_and_get_profile(self, admin_session, base, profile_factory):
        name, prof = profile_factory()
        resp = admin_session.get(f"{base}/api/profiles")
        assert resp.status_code == 200, resp.text[:200]
        body = resp.json()
        assert body["count"] == len(body["profiles"])
        assert any(p["id"] == prof["id"] for p in body["profiles"])

        resp = admin_session.get(f"{base}/api/profiles/{prof['id']}")
        assert resp.status_code == 200, resp.text[:200]
        assert resp.json()["name"] == name

        resp = admin_session.get(f"{base}/api/profiles/999999")
        assert resp.status_code == 404, resp.text[:200]

    def test_default_profile_flow(self, admin_session, base, profile_factory):
        prev = admin_session.get(f"{base}/api/profiles/default")
        prev_id = prev.json().get("id") if prev.status_code == 200 else None
        try:
            name, prof = profile_factory()
            resp = admin_session.post(f"{base}/api/profiles/{prof['id']}/default")
            assert resp.status_code == 200, resp.text[:200]
            # api_response_handler wraps bare payloads as {'success': True, 'data': ...}
            assert resp.json()["data"]["id"] == prof["id"]

            resp = admin_session.get(f"{base}/api/profiles/default")
            assert resp.status_code == 200, resp.text[:200]
            assert resp.json()["id"] == prof["id"], "default did not switch"

            # The old default (if any) must have been unset.
            resp = admin_session.get(f"{base}/api/profiles/{prev_id}")
            if prev_id is not None and resp.status_code == 200:
                assert resp.json()["is_default"] is False
        finally:
            if prev_id is not None:
                admin_session.post(f"{base}/api/profiles/{prev_id}/default")

    def test_delete_profile_204_then_404(self, admin_session, base, profile_factory):
        name, prof = profile_factory()
        resp = admin_session.delete(f"{base}/api/profiles/{prof['id']}")
        assert resp.status_code == 204, resp.text[:200]

        resp = admin_session.delete(f"{base}/api/profiles/{prof['id']}")
        assert resp.status_code == 404, resp.text[:200]
        assert "not found" in resp.json()["error"].lower()

        resp = admin_session.delete(f"{base}/api/profiles/999999")
        assert resp.status_code == 404, resp.text[:200]

    def test_export_import_roundtrip(
        self, admin_session, base, profile_factory
    ):
        name, prof = profile_factory(elements=ELEMENTS_LEXICAL_UNIT)
        resp = admin_session.get(f"{base}/api/profiles/{prof['id']}/export")
        assert resp.status_code == 200, resp.text[:200]
        exported = resp.json()
        assert exported["name"] == name

        copy_name = f"{name}-copy-{uuid.uuid4().hex[:6]}"
        resp = admin_session.post(
            f"{base}/api/profiles/import", json={**exported, "name": copy_name}
        )
        try:
            assert resp.status_code == 201, resp.text[:300]
            imported = resp.json()
            assert imported["id"] != prof["id"]
            assert imported["name"] == copy_name
        finally:
            admin_session.delete(f"{base}/api/profiles/{imported['id']}")

    def test_export_unknown_profile_404(self, admin_session, base):
        resp = admin_session.get(f"{base}/api/profiles/999999/export")
        assert resp.status_code == 404, resp.text[:200]
        assert "not found" in resp.json()["error"].lower()


# ---------------------------------------------------------------------------
# Rendering changes with profile config (/api/profiles/preview)
# ---------------------------------------------------------------------------


class TestPreviewRendering:
    def test_preview_renders_gold_entry(self, admin_session, base):
        resp = admin_session.post(
            f"{base}/api/profiles/preview",
            json={"entry_id": "test_entry_1", "elements": ELEMENTS_LEXICAL_UNIT},
        )
        assert resp.status_code == 200, resp.text[:300]
        html = resp.json()["html"]
        assert "entry-render-error" not in html
        assert "cat" in html

    def test_preview_rendering_differs_by_config(self, admin_session, base):
        css_a = ".e2e-marker-a { color: rgb(1, 2, 3); }"
        css_b = ".e2e-marker-b { color: rgb(4, 5, 6); }"
        resp_a = admin_session.post(
            f"{base}/api/profiles/preview",
            json={
                "entry_id": "test_entry_1",
                "elements": ELEMENTS_LEXICAL_UNIT,
                "custom_css": css_a,
            },
        )
        resp_b = admin_session.post(
            f"{base}/api/profiles/preview",
            json={
                "entry_id": "test_entry_1",
                "elements": ELEMENTS_LEXICAL_UNIT,
                "custom_css": css_b,
            },
        )
        assert resp_a.status_code == 200, resp_a.text[:300]
        assert resp_b.status_code == 200, resp_b.text[:300]
        html_a, html_b = resp_a.json()["html"], resp_b.json()["html"]
        assert css_a in html_a and css_a not in html_b
        assert css_b in html_b and css_b not in html_a
        assert html_a != html_b

    def test_preview_unknown_entry_falls_back_to_sample(
        self, admin_session, base
    ):
        resp = admin_session.post(
            f"{base}/api/profiles/preview",
            json={
                "entry_id": f"no-such-entry-{uuid.uuid4().hex[:8]}",
                "elements": ELEMENTS_LEXICAL_UNIT,
            },
        )
        assert resp.status_code == 200, resp.text[:300]
        html = resp.json()["html"]
        assert "entry-render-error" not in html
        # The built-in fallback sample entry renders instead of failing.
        assert "example" in html

    def test_preview_empty_body_400(self, admin_session, base):
        resp = admin_session.post(f"{base}/api/profiles/preview", json={})
        assert resp.status_code == 400, resp.text[:200]
        assert "Request body is required" in resp.json()["error"]


# ---------------------------------------------------------------------------
# Stored-profile entry preview (bug #5 regression)
# ---------------------------------------------------------------------------


class TestStoredProfilePreview:
    def test_stored_profile_preview_renders_entry(
        self, admin_session, base, profile_factory
    ):
        css = ".stored-e2e { color: rgb(7, 8, 9); }"
        name, prof = profile_factory(
            elements=ELEMENTS_LEXICAL_UNIT, custom_css=css
        )
        resp = admin_session.get(
            f"{base}/api/display-profiles/entries/test_entry_1/preview",
            params={"profile_id": prof["id"]},
        )
        assert resp.status_code == 200, resp.text[:400]
        body = resp.json()
        assert body["success"] is True
        assert body["entry_id"] == "test_entry_1"
        assert body["profile_id"] == str(prof["id"])
        html = body["html"]
        assert "entry-render-error" not in html
        assert "cat" in html
        assert css in html, "stored profile's custom CSS was not applied"

    def test_stored_profile_preview_requires_profile_id(
        self, admin_session, base
    ):
        resp = admin_session.get(
            f"{base}/api/display-profiles/entries/test_entry_1/preview"
        )
        assert resp.status_code == 400, resp.text[:200]
        assert "profile_id" in resp.json()["error"]

    def test_stored_profile_preview_unknown_profile(
        self, admin_session, base
    ):
        resp = admin_session.get(
            f"{base}/api/display-profiles/entries/test_entry_1/preview",
            params={"profile_id": 999999},
        )
        assert resp.status_code == 404, resp.text[:200]
        assert resp.json()["error"] == "Profile not found"

    def test_stored_profile_preview_non_integer_id(
        self, admin_session, base
    ):
        resp = admin_session.get(
            f"{base}/api/display-profiles/entries/test_entry_1/preview",
            params={"profile_id": "not-an-int"},
        )
        assert resp.status_code == 404, resp.text[:200]
        assert resp.json()["error"] == "Profile not found"

    def test_stored_profile_preview_unknown_entry(
        self, admin_session, base, profile_factory
    ):
        name, prof = profile_factory(elements=ELEMENTS_LEXICAL_UNIT)
        resp = admin_session.get(
            f"{base}/api/display-profiles/entries/no-such-entry-{uuid.uuid4().hex[:8]}/preview",
            params={"profile_id": prof["id"]},
        )
        assert resp.status_code == 404, resp.text[:200]
        assert resp.json()["error"] == "Entry not found"


# ---------------------------------------------------------------------------
# /api/display-profiles create consistency (bug #5b)
# ---------------------------------------------------------------------------


class TestDisplayBpCreateConsistency:
    def test_duplicate_name_400_not_500(
        self, admin_session, base, profile_factory
    ):
        name, _ = profile_factory()
        resp = admin_session.post(
            f"{base}/api/display-profiles", json={"name": name}
        )
        assert resp.status_code == 400, resp.text[:300]
        assert "already exists" in resp.json()["error"]

    def test_profile_name_fallback_and_cleanup(self, admin_session, base):
        unique = f"e2e-fb-{uuid.uuid4().hex[:8]}"
        resp = admin_session.post(
            f"{base}/api/display-profiles", json={"profile_name": unique}
        )
        try:
            assert resp.status_code == 201, resp.text[:300]
            assert resp.json()["name"] == unique
        finally:
            admin_session.delete(f"{base}/api/profiles/{resp.json()['id']}")

    def test_empty_body_400(self, admin_session, base):
        resp = admin_session.post(f"{base}/api/display-profiles", json={})
        assert resp.status_code == 400, resp.text[:200]
        assert "Request body is required" in resp.json()["error"]


# ---------------------------------------------------------------------------
# UI + auth gate
# ---------------------------------------------------------------------------


class TestDisplayProfilesUI:
    def test_page_renders(self, base, page):
        page.goto(f"{base}/display-profiles")
        expect(page.locator("#btnCreateProfile")).to_be_visible()
        expect(page.locator("#userProfilesList")).to_be_attached()
        expect(page.locator("#systemProfilesList")).to_be_attached()

    def test_api_profile_appears_in_user_list(
        self, base, page, profile_factory
    ):
        name, _ = profile_factory()
        page.goto(f"{base}/display-profiles")
        expect(page.locator("#userProfilesList")).to_contain_text(
            name, timeout=15000
        )

    def test_anon_html_redirects_to_login(self, anon, base):
        resp = anon.get(f"{base}/display-profiles", allow_redirects=False)
        assert resp.status_code in (301, 302, 303), resp.status_code
        assert "/auth/login" in resp.headers.get("Location", "")

    def test_anon_api_401(self, anon, base):
        resp = anon.get(f"{base}/api/profiles")
        assert resp.status_code == 401, resp.text[:200]

        resp = anon.get(
            f"{base}/api/display-profiles/entries/test_entry_1/preview",
            params={"profile_id": 1},
        )
        assert resp.status_code == 401, resp.text[:200]