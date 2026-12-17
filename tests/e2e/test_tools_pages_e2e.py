"""
End-to-end tests for the tools hub and its standalone tool pages
(proposal #8).

Covers, against a live test server:
- ``GET /tools`` — the hub page loads and links every tool (clear cache,
  bulk edit, validation, pronunciation, browser, data quality, display
  profiles, ...).
- Redirect aliases — ``/tools/bulk-edit`` and the legacy ``/tools/batch-edit``
  both 302 to ``/workbench/bulk-operations``; ``/tools/validation`` 302s to
  ``/validation``. The aliased targets render.
- ``GET /tools/clear-cache`` — core action: one-click cache clear answers
  with a flash (success or "not available", depending on cache backend) and
  bounces back to the hub.
- ``GET /tools/pronunciation`` — panel renders (tabs + compress input);
  UI test runs the Compress action end-to-end in the browser.
- Pronunciation API — ``POST /api/pronunciation/compress`` expands
  parenthesised optional sounds (pure-Python ``ipa_service``), rejects a
  body without ``entries`` (400); ``POST /api/pronunciation/deduplicate``
  flags exact duplicates for the SAME lexeme and does not flag different
  lexemes sharing an IPA.
- Bulk API gates — ``POST /api/bulk/preview`` rejects an empty JSON body
  (400) and a body without matched/provided entry ids (400). Destructive
  bulk endpoints (``/pipeline``, ``/rollback``) are intentionally NOT
  exercised here.
- Auth gate — anonymous HTML navigations redirect to the login page;
  anonymous API calls 401.

Design notes:
- Requests pattern mirrors test_word_sketch_browser_e2e.py: real form login
  for the admin session; ``_AnonSession`` (``cookies={}`` escape hatch) for
  anonymous calls. ``allow_redirects=False`` keeps the raw 302 for
  Location assertions.
- UI assertions use the authenticated ``page`` fixture.
"""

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


@pytest.fixture(scope="function")
def anon():
    return _AnonSession()


# ============================================================================
# Hub page and redirect aliases
# ============================================================================


def test_tools_hub_page_loads(base, admin_session):
    resp = admin_session.get(f"{base}/tools")
    assert resp.status_code == 200, resp.text[:300]
    body = resp.text
    # Every hub entry point must be linked (tools.html list-group items).
    for href in (
        "/tools/clear-cache",
        "/tools/batch-edit",
        "/validation",
        "/tools/pronunciation",
        "/display-profiles",
        "/data-quality",
        "/browser",
    ):
        assert href in body, f"hub page does not link to {href}"


def test_bulk_edit_aliases_redirect_to_workbench(base, admin_session):
    for alias in ("/tools/bulk-edit", "/tools/batch-edit"):
        resp = admin_session.get(f"{base}{alias}", allow_redirects=False)
        assert resp.status_code == 302, f"{alias} → {resp.status_code}"
        assert resp.headers["Location"].endswith("/workbench/bulk-operations"), (
            f"{alias} → {resp.headers['Location']}"
        )


def test_bulk_operations_page_loads(base, admin_session):
    resp = admin_session.get(f"{base}/workbench/bulk-operations")
    assert resp.status_code == 200, resp.text[:300]


def test_validation_tool_redirect_and_page(base, admin_session):
    resp = admin_session.get(f"{base}/tools/validation", allow_redirects=False)
    assert resp.status_code == 302, resp.status_code
    assert resp.headers["Location"].endswith("/validation")
    resp = admin_session.get(f"{base}/validation")
    assert resp.status_code == 200, resp.text[:300]


def test_clear_cache_shows_feedback(base, admin_session):
    resp = admin_session.get(f"{base}/tools/clear-cache", allow_redirects=False)
    assert resp.status_code == 302, resp.status_code
    assert resp.headers["Location"].endswith("/tools")
    # Follow back to the hub: exactly one of the two flash messages appears.
    hub = admin_session.get(f"{base}/tools")
    assert hub.status_code == 200
    assert (
        "Cache cleared successfully." in hub.text
        or "Cache service is not available." in hub.text
    ), "clear-cache produced neither the success nor the unavailable flash"


def test_pronunciation_page_renders(base, admin_session):
    resp = admin_session.get(f"{base}/tools/pronunciation")
    assert resp.status_code == 200, resp.text[:300]
    body = resp.text
    assert "compressInput" in body
    assert "runCompress()" in body
    assert "compress-tab" in body


# ============================================================================
# Pronunciation API (pure-Python ipa_service; no external model needed)
# ============================================================================


def test_ipa_compress_action(base, admin_session):
    payload = {"entries": [{"lexeme": "cat", "ipa": "kæt(s)"}]}
    resp = admin_session.post(f"{base}/api/pronunciation/compress", json=payload)
    assert resp.status_code == 200, resp.text[:300]
    results = resp.json()["results"]
    assert len(results) == 1
    assert results[0]["lexeme"] == "cat"
    assert results[0]["ipa_raw"] == "kæt(s)"
    # Parenthesised optional sound expands to both variants (verified
    # against app.services.ipa_service.process_and_split).
    assert results[0]["variants"] == ["kæt", "kæts"]


def test_ipa_compress_requires_entries(base, admin_session):
    resp = admin_session.post(f"{base}/api/pronunciation/compress", json={})
    assert resp.status_code == 400
    assert "entries" in resp.json().get("error", "")


def test_deduplicate_exact_group(base, admin_session):
    # Exact duplicates require the SAME lexeme and the same normalised IPA.
    payload = {
        "entries": [
            {"lexeme": "record", "ipa": "ˈrekɔːd"},
            {"lexeme": "record", "ipa": "ˈrekɔːd"},
        ]
    }
    resp = admin_session.post(f"{base}/api/pronunciation/deduplicate", json=payload)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body["stats"]["total_entries"] == 2
    assert body["stats"]["duplicate_groups"] >= 1
    assert any(d["type"] == "exact" for d in body["duplicates"])


def test_deduplicate_different_lexemes_not_flagged(base, admin_session):
    # cat/kæt and kat/kæt share the IPA but are different lexemes — not
    # exact duplicates (find_duplicates indexes per lexeme).
    payload = {
        "entries": [
            {"lexeme": "cat", "ipa": "kæt"},
            {"lexeme": "kat", "ipa": "kæt"},
        ]
    }
    resp = admin_session.post(f"{base}/api/pronunciation/deduplicate", json=payload)
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body["stats"]["total_entries"] == 2
    assert body["stats"]["duplicate_groups"] == 0


# ============================================================================
# Bulk API gates (preview only — pipeline/rollback are destructive)
# ============================================================================


def test_bulk_preview_requires_json(base, admin_session):
    resp = admin_session.post(f"{base}/api/bulk/preview", json={})
    assert resp.status_code == 400
    assert resp.json().get("error") == "No JSON data provided"


def test_bulk_preview_requires_entries(base, admin_session):
    resp = admin_session.post(
        f"{base}/api/bulk/preview",
        json={"condition": {}, "entry_ids": []},
    )
    assert resp.status_code == 400
    assert resp.json().get("error") == "No entries matched or provided"


# ============================================================================
# Auth gate
# ============================================================================


def test_gate_anonymous_pages_redirect(base, anon):
    for path in ("/tools", "/workbench/bulk-operations", "/tools/pronunciation"):
        resp = anon.get(f"{base}{path}", allow_redirects=False)
        assert resp.status_code in (301, 302, 303), f"{path} → {resp.status_code}"
        assert "/auth/login" in resp.headers["Location"], (
            f"{path} → {resp.headers['Location']}"
        )


def test_gate_anonymous_api_401(base, anon):
    resp = anon.post(
        f"{base}/api/pronunciation/compress",
        json={"entries": [{"lexeme": "cat", "ipa": "kæt(s)"}]},
    )
    assert resp.status_code == 401, resp.text[:200]
    resp = anon.post(f"{base}/api/bulk/preview", json={"entry_ids": []})
    assert resp.status_code == 401, resp.text[:200]


# ============================================================================
# UI (authenticated page fixture)
# ============================================================================


def test_tools_hub_ui_renders(base, page):
    page.goto(f"{base}/tools")
    expect(page.locator("h1")).to_contain_text("Tools")
    # Scope to the hub list: the nav dropdown links to the same tools.
    expect(page.locator('.list-group a[href$="/tools/clear-cache"]')).to_be_visible()
    expect(page.locator('.list-group a[href$="/tools/pronunciation"]')).to_be_visible()


def test_pronunciation_compress_ui(base, page):
    page.goto(f"{base}/tools/pronunciation")
    page.click("#compress-tab")
    page.fill("#compressInput", '[{"lexeme": "cat", "ipa": "kæt(s)"}]')
    page.click('button[onclick="runCompress()"]')
    results = page.locator("#compressResults")
    expect(results).to_contain_text("cat")
    expect(results).to_contain_text("kæt")
    expect(results).to_contain_text("kæts")