"""
End-to-end tests for the spreadsheet workbench, change analytics, data
quality dashboard and corpus management page (proposal #9).

Covers, against a live test server + real BaseX gold database (3 entries:
cat / dog / run):

- ``GET /api/entries`` (additional_api.list_entries) — returns the gold
  fixture with the documented default contract (limit=10, offset=0),
  ``filter_text`` narrows results, ``sort_by``/``sort_order`` reorder them.
- ``POST /api/bulk/batch-update`` — a cell edit persists to BaseX (re-read
  through the API shows the new value); empty payloads 400; an unknown
  change key surfaces as a per-item error instead of a fake success (the
  B4 allowlist guard); an unknown entry id errors cleanly.
- Spreadsheet UI — the grid renders the gold entries; the grid fetch uses
  the backend's ``limit``/``offset`` parameter names (regression for bug #4:
  the JS used to send ``page``/``per_page``, which the backend ignored, so
  the grid silently showed at most 10 rows and pagination never worked);
  the debounced search box filters the grid; and the headline flow —
  double-click a cell, type, Enter, Save — survives a full page reload.
- ``GET /api/revisions/stats`` — documented envelope (timespan,
  total_revisions, by_field, timeline, top_edited_entries, top_editors...);
  the analytics page replaces its "—" placeholders once the fetch resolves.
- ``GET /data-quality`` — metrics render from the gold database (no
  "Could not load quality metrics" flash; the totals card shows 3 entries).
- ``GET /corpus-management`` — renders (Lucene is optional; the page shows
  defaults when the corpus service is absent).
- Auth gate — anonymous HTML navigations redirect to the login page;
  anonymous API calls 401.

Design notes:
- Requests pattern mirrors test_tools_pages_e2e.py: real form login for the
  admin session; ``_AnonSession`` (``cookies={}`` escape hatch) for
  anonymous calls; ``allow_redirects=False`` keeps the raw 302 for Location
  assertions.
- Each test's database is reset to the pristine gold fixture by the
  function-scoped ``test_database`` chain, so the batch-update writes here
  cannot leak into other tests.
"""

import json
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


@pytest.fixture(scope="function")
def anon():
    return _AnonSession()


# ============================================================================
# Spreadsheet entries API (GET /api/entries)
# ============================================================================


def test_list_entries_returns_gold_fixture(base, admin_session):
    resp = admin_session.get(f"{base}/api/entries")
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    for key in ("entries", "total", "total_count", "limit", "offset"):
        assert key in body, f"missing {key} in {list(body)}"
    assert body["total"] == 3
    assert len(body["entries"]) == 3
    # Backend defaults — the JS grid must send limit/offset explicitly
    # (see test_grid_fetches_with_backend_param_names).
    assert body["limit"] == 10
    assert body["offset"] == 0


def test_list_entries_honours_explicit_limit_and_offset(base, admin_session):
    resp = admin_session.get(
        f"{base}/api/entries", params={"limit": 50, "offset": 0}
    )
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body["limit"] == 50
    assert len(body["entries"]) == 3

    # offset past the end → empty page, total unchanged
    resp2 = admin_session.get(
        f"{base}/api/entries", params={"limit": 50, "offset": 10}
    )
    body2 = resp2.json()
    assert body2["entries"] == []
    assert body2["total"] == 3


def test_list_entries_filter_text(base, admin_session):
    resp = admin_session.get(f"{base}/api/entries", params={"filter_text": "cat"})
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body["total"] == 1
    assert len(body["entries"]) == 1
    assert "cat" in json.dumps(body["entries"][0]).lower()


def test_list_entries_sort_desc(base, admin_session):
    resp = admin_session.get(
        f"{base}/api/entries",
        params={"sort_by": "lexical_unit", "sort_order": "desc"},
    )
    assert resp.status_code == 200, resp.text[:300]
    entries = resp.json()["entries"]
    assert len(entries) == 3

    def index_of(word):
        # Word-boundary match: "cat" is a substring of "domesticated".
        pat = re.compile(rf"\b{word}\b", re.IGNORECASE)
        return next(
            i for i, e in enumerate(entries) if pat.search(json.dumps(e))
        )

    # desc → run, dog, cat
    assert index_of("run") < index_of("dog") < index_of("cat")


# ============================================================================
# Bulk batch-update API (the spreadsheet's save path)
# ============================================================================


def test_batch_update_persists_to_basex(base, admin_session):
    resp = admin_session.post(
        f"{base}/api/bulk/batch-update",
        json={
            "updates": [
                {"id": "test_entry_1", "changes": {"lexical_unit": "kitten_probe"}}
            ]
        },
    )
    assert resp.status_code == 200, resp.text[:300]
    body = resp.json()
    assert body["summary"]["requested"] == 1
    assert body["summary"]["success"] == 1
    assert body["summary"]["failed"] == 0
    assert body["results"][0]["status"] == "success"

    # The write reached BaseX: a fresh read sees the new headword only.
    after = admin_session.get(
        f"{base}/api/entries", params={"filter_text": "kitten_probe"}
    )
    assert after.status_code == 200
    assert after.json()["total"] == 1


def test_batch_update_rejects_empty_payloads(base, admin_session):
    r1 = admin_session.post(f"{base}/api/bulk/batch-update", json={})
    assert r1.status_code == 400
    assert r1.json()["error"] == "Missing required updates payload"

    r2 = admin_session.post(f"{base}/api/bulk/batch-update", json={"updates": []})
    assert r2.status_code == 400
    assert r2.json()["error"] == "Updates list cannot be empty"


def test_batch_update_unknown_field_surfaces_error(base, admin_session):
    # B4 allowlist guard: a typo'd change key must NOT be reported as success.
    resp = admin_session.post(
        f"{base}/api/bulk/batch-update",
        json={
            "updates": [
                {"id": "test_entry_1", "changes": {"definiton": "typo-probe"}}
            ]
        },
    )
    # Partial failure → 207 Multi-Status (documented B4 contract).
    assert resp.status_code == 207, resp.text[:300]
    body = resp.json()
    assert body["summary"]["success"] == 0
    assert body["summary"]["failed"] == 1
    item = body["results"][0]
    assert item["status"] == "error"
    assert "No recognized change fields" in item["error"]

    # The entry must be untouched.
    after = admin_session.get(f"{base}/api/entries", params={"filter_text": "cat"})
    assert after.json()["total"] == 1


def test_batch_update_unknown_entry_errors(base, admin_session):
    resp = admin_session.post(
        f"{base}/api/bulk/batch-update",
        json={
            "updates": [
                {"id": "no-such-entry-id", "changes": {"lexical_unit": "x"}}
            ]
        },
    )
    # Partial failure → 207 Multi-Status (documented B4 contract).
    assert resp.status_code == 207, resp.text[:300]
    body = resp.json()
    assert body["summary"]["failed"] == 1
    item = body["results"][0]
    assert item["status"] == "error"
    assert "not found" in item["error"].lower()


# ============================================================================
# Spreadsheet UI (authenticated page fixture)
# ============================================================================


def test_grid_renders_gold_entries(base, page):
    page.goto(f"{base}/workbench/spreadsheet")
    rows = page.locator("#spreadsheet-body tr[data-entry-id]")
    expect(rows).to_have_count(3, timeout=15000)
    body_text = page.locator("#spreadsheet-body").inner_text().lower()
    for word in ("cat", "dog", "run"):
        assert word in body_text, f"grid does not show {word!r}"


def test_grid_fetches_with_backend_param_names(base, page):
    """Regression for bug #4: the grid fetch must use limit/offset.

    Before the fix the JS sent ``page=``/``per_page=`` which the backend
    ignores → every fetch silently fell back to limit=10/offset=0, so grids
    bigger than 10 rows showed only the first 10 and pagination was dead.
    """
    with page.expect_request("**/api/entries*") as req_info:
        page.goto(f"{base}/workbench/spreadsheet")
        page.wait_for_selector(
            "#spreadsheet-body tr[data-entry-id]", timeout=15000
        )
    url = req_info.value.url
    assert "limit=50" in url, url
    assert "offset=0" in url, url
    assert "per_page" not in url, url


def test_grid_search_filters(base, page):
    page.goto(f"{base}/workbench/spreadsheet")
    rows = page.locator("#spreadsheet-body tr[data-entry-id]")
    expect(rows).to_have_count(3, timeout=15000)

    page.fill("#grid-search", "dog")  # 300ms debounce → auto-wait covers it
    expect(rows).to_have_count(1, timeout=15000)
    expect(page.locator("#spreadsheet-body")).to_contain_text("dog")


def test_inline_edit_persists_after_reload(base, page):
    """Headline flow: dblclick → type → Enter → Save → reload → value stays."""
    page.goto(f"{base}/workbench/spreadsheet")
    row = page.locator("#spreadsheet-body tr[data-entry-id='test_entry_1']")
    expect(row).to_be_visible(timeout=15000)

    cell = row.locator("td[data-field='lexical_unit']")
    cell.dblclick()
    editor = cell.locator("input.cell-editor-input")
    expect(editor).to_be_visible(timeout=5000)
    editor.fill("kitten_probe")
    editor.press("Enter")

    save_btn = page.locator("#btn-save-batch")
    expect(save_btn).to_be_enabled(timeout=5000)
    with page.expect_response("**/api/bulk/batch-update*", timeout=15000) as resp_info:
        save_btn.click()
    assert resp_info.value.ok, f"batch-update → {resp_info.value.status}"

    # Full reload: the edit must survive (proves the write reached BaseX).
    page.goto(f"{base}/workbench/spreadsheet")
    row2 = page.locator("#spreadsheet-body tr[data-entry-id='test_entry_1']")
    expect(row2).to_be_visible(timeout=15000)
    expect(row2.locator("td[data-field='lexical_unit']")).to_contain_text(
        "kitten_probe", timeout=10000
    )


# ============================================================================
# Change analytics API + page
# ============================================================================


def test_revisions_stats_envelope(base, admin_session):
    resp = admin_session.get(
        f"{base}/api/revisions/stats",
        params={"from": "2020-01-01", "to": "2030-01-01", "granularity": "day"},
    )
    assert resp.status_code == 200, resp.text[:300]
    stats = resp.json()
    for key in (
        "timespan",
        "total_revisions",
        "unique_entries_touched",
        "unique_users",
        "by_field",
        "timeline",
        "top_edited_entries",
        "top_editors",
    ):
        assert key in stats, f"missing {key} in {list(stats)}"
    assert isinstance(stats["total_revisions"], int)
    assert stats["timespan"] == {"from": "2020-01-01", "to": "2030-01-01"}


def test_analytics_page_loads_stats(base, page):
    page.goto(f"{base}/workbench/analytics")
    expect(page.locator("#analytics-root")).to_be_visible(timeout=15000)
    total = page.locator("#stat-total")
    expect(total).to_be_visible()
    # The JS replaces the "—" placeholder once /api/revisions/stats resolves.
    expect(total).not_to_have_text("—", timeout=15000)


# ============================================================================
# Data quality dashboard + corpus management
# ============================================================================


def test_data_quality_page_renders_metrics(base, page):
    page.goto(f"{base}/data-quality")
    stats = page.locator(".stat-value")
    expect(stats.first).to_be_visible(timeout=15000)
    body = page.content()
    assert "Could not load quality metrics" not in body
    values = [v.strip() for v in stats.all_text_contents()]
    # Gold fixture = 3 entries → the totals card must show 3.
    assert any(v == "3" for v in values), f"expected a totals card of 3, got {values}"


def test_corpus_management_page_renders(base, page):
    page.goto(f"{base}/corpus-management")
    expect(
        page.locator("h1").filter(has_text="Corpus Management").first
    ).to_be_visible(timeout=15000)


# ============================================================================
# Auth gate
# ============================================================================


def test_gate_anonymous_pages_redirect(base, anon):
    for path in (
        "/workbench/spreadsheet",
        "/workbench/analytics",
        "/data-quality",
        "/corpus-management",
    ):
        resp = anon.get(f"{base}{path}", allow_redirects=False)
        assert resp.status_code in (301, 302, 303), f"{path} → {resp.status_code}"
        assert "/auth/login" in resp.headers["Location"], (
            f"{path} → {resp.headers['Location']}"
        )


def test_gate_anonymous_api_401(base, anon):
    resp = anon.get(f"{base}/api/entries")
    assert resp.status_code == 401, resp.text[:200]
    resp = anon.post(f"{base}/api/bulk/batch-update", json={"updates": []})
    assert resp.status_code == 401, resp.text[:200]