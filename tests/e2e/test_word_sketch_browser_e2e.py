"""
End-to-end tests for the word-sketch browser (proposal #7).

Covers, against a live test server:
- ``GET /browser`` — page loads, service-status badge reflects the backend,
  lemma search renders the collocation grid (relation tabs + items), the POS
  filter narrows results, the unavailable state appears when the backing
  service is down, and the custom-query panel renders (regression: the JS
  used to POST to ``/api/word-sketch/query`` while the route is
  ``/sketch/query`` → 404, and read ``data.count`` while the handler
  returns ``total``).
- ``/api/word-sketch`` — ``/status``, ``/relations``, ``/sketch/<lemma>``
  (grouping, POS filter, limit clamping, garbage numeric params → 400,
  blank lemma → 400, unavailable → 503), ``POST /sketch/query``
  (validation, 503), ``/enrich/<lemma>/examples`` (shape + limit 400),
  and the auth gate (anonymous → 401 / redirect).

Design notes:
- The real backing service is an external Lucene app
  (``LUCENE_WORD_SKETCH_URL``, default http://localhost:8080); the shipped
  integration tests skip when it is down. ``get_ws_client()``
  (app/api/word_sketch_api.py:53) prefers ``current_app.word_sketch_client``
  when set, so the ``fake_ws`` fixture injects a duck-typed client on the
  live e2e app object (the server runs in-process, same app instance).
  ``get_enrichment_service()`` (:63) has the same injection point via
  ``app.enrichment_service`` (truthiness-checked) → ``fake_enrichment``.
- Requests pattern mirrors test_api_keys_projects_e2e.py: real form login
  for the admin session, ``_AnonSession`` (cookies={}) for anonymous calls,
  ``_raw`` (prepare_request+send, allow_redirects=False) where the funnel
  (tests/e2e/conftest.py:607) would mask outcomes.
- UI assertions use the authenticated ``page`` fixture; the gate redirect is
  asserted with ``anonymous_page``.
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


def _app_of(configured_flask_app):
    if isinstance(configured_flask_app, tuple):
        return configured_flask_app[0]
    return configured_flask_app


def _raw(session, method, url, **kwargs):
    """Send a request bypassing the autouse cookie-injection funnel.

    ``authenticated_requests`` (tests/e2e/conftest.py:607) replaces the admin
    cookie on any patched call. ``prepare_request`` + ``send`` skips the
    patched ``Session.request`` while keeping this session's own cookie jar.
    ``allow_redirects=False`` keeps the raw 302/303 the gate produces.
    """
    prepared = session.prepare_request(requests.Request(method, url, **kwargs))
    return session.send(prepared, allow_redirects=False)


def _login(base, session, username=E2E_USERNAME, password=E2E_PASSWORD):
    """Real form login; returns True when the session became authenticated."""
    resp = _raw(
        session,
        "POST",
        f"{base}/auth/login",
        data={"username": username, "password": password},
    )
    if resp.status_code not in (302, 303):
        return False
    resp = _raw(session, "GET", f"{base}/api/auth/check")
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


@pytest.fixture(scope="function")
def anon():
    return _AnonSession()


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


# ============================================================================
# Fake backing services (the real ones need an external Lucene app)
# ============================================================================

# Four collocations for "house" across two POS groups and two relations.
# "big" carries 3 examples so the handler's ``examples[:2]`` truncation is
# observable while ``total_examples`` still counts all of them.
_FAKE_COLLS = [
    dict(collocate="big", lemma="big", relation="subject",
         relation_name="Subject", pos="adj", logdice=7.234, frequency=120,
         examples=["A big house.", "Big trouble.", "A very big one."]),
    dict(collocate="stand", lemma="stand", relation="subject",
         relation_name="Subject", pos="verb", logdice=6.5, frequency=80,
         examples=["The house stands."]),
    dict(collocate="roof", lemma="roof", relation="object",
         relation_name="Object of", pos="noun", logdice=5.1, frequency=40,
         examples=["Roof of the house.", "The roof leaked."]),
    dict(collocate="cardboard", lemma="cardboard", relation="object",
         relation_name="Object of", pos="noun", logdice=4.4, frequency=10,
         examples=["Cardboard house."]),
]
_FAKE_TOTAL_EXAMPLES = sum(len(c["examples"]) for c in _FAKE_COLLS)  # 7


def _coll(c):
    """Build a CollocationResult, stripping the fake-only 'pos' key.

    The real dataclass (app/services/word_sketch/__init__.py:19) has no pos
    field — POS filtering happens client-side in the fake.
    """
    from app.services.word_sketch import CollocationResult

    return CollocationResult(**{k: v for k, v in c.items() if k != "pos"})


class _FakeWordSketchClient:
    """Duck-typed stand-in for WordSketchClient (app/services/word_sketch)."""

    def __init__(self):
        self.available = True
        self.calls = []

    def is_available(self):
        return self.available

    def health(self):
        return {"status": "ok" if self.available else "down",
                "service": "fake-lucene"}

    def relations(self):
        return {
            "noun": [{"id": "subject", "name": "Subject"},
                     {"id": "object", "name": "Object of"}],
            "verb": [{"id": "agent", "name": "Agent"}],
        }

    def word_sketch(self, lemma, pos=None, min_logdice=0.0, limit=10):
        self.calls.append(("sketch", lemma, pos, min_logdice, limit))
        if not self.available:
            return None
        colls = [c for c in _FAKE_COLLS if pos is None or c["pos"] == pos]
        colls = colls[:limit]
        from app.services.word_sketch import WordSketchResult

        return WordSketchResult(
            lemma=lemma,
            pos=pos or "",
            collocations=[_coll(c) for c in colls],
            total_examples=_FAKE_TOTAL_EXAMPLES,
        )

    def custom_query(self, lemma, pattern, min_logdice=0.0, limit=50):
        self.calls.append(("custom", lemma, pattern, min_logdice, limit))
        if not self.available:
            return None
        from app.services.word_sketch import WordSketchResult

        colls = _FAKE_COLLS[:2]
        return WordSketchResult(
            lemma=lemma,
            collocations=[_coll(c) for c in colls],
            total_examples=sum(len(c["examples"]) for c in colls),
        )


class _FakeEnrichmentService:
    """Injection point for ``get_enrichment_service()`` (examples modal)."""

    EXAMPLES = ["A big house.", "The house stood tall."]

    def get_examples_with_translations(self, lemma, collocate=None, limit=10):
        return list(self.EXAMPLES[:limit])


@pytest.fixture(scope="function")
def fake_ws(configured_flask_app):
    """Inject the fake word-sketch client into the live e2e app."""
    app = _app_of(configured_flask_app)
    fake = _FakeWordSketchClient()
    app.word_sketch_client = fake
    yield fake
    # get_ws_client() has no truthiness guard — remove the attribute entirely.
    app.__dict__.pop("word_sketch_client", None)


@pytest.fixture(scope="function")
def fake_enrichment(configured_flask_app):
    app = _app_of(configured_flask_app)
    fake = _FakeEnrichmentService()
    app.enrichment_service = fake
    yield fake
    app.enrichment_service = None


# ============================================================================
# API: /status and /relations
# ============================================================================

def test_status_reports_availability(admin_session, base, fake_ws):
    resp = admin_session.get(f"{base}/api/word-sketch/status")
    assert resp.status_code == 200
    body = resp.json()
    assert body["available"] is True
    assert body["health"]["status"] == "ok"

    fake_ws.available = False
    resp = admin_session.get(f"{base}/api/word-sketch/status")
    assert resp.status_code == 200
    assert resp.json()["available"] is False
    assert resp.json()["health"]["status"] == "down"


def test_relations_available(admin_session, base, fake_ws):
    resp = admin_session.get(f"{base}/api/word-sketch/relations")
    assert resp.status_code == 200
    body = resp.json()
    assert body["available"] is True
    assert body["relations"]["noun"][0]["id"] == "subject"


def test_relations_unavailable_503(admin_session, base, fake_ws):
    fake_ws.available = False
    resp = admin_session.get(f"{base}/api/word-sketch/relations")
    assert resp.status_code == 503
    body = resp.json()
    assert body["available"] is False
    assert body["relations"] == {}


# ============================================================================
# API: /sketch/<lemma>
# ============================================================================

def test_sketch_groups_collocations_by_relation(admin_session, base, fake_ws):
    resp = admin_session.get(f"{base}/api/word-sketch/sketch/house")
    assert resp.status_code == 200
    body = resp.json()
    assert body["available"] is True
    assert body["lemma"] == "house"
    assert body["total_collocations"] == len(_FAKE_COLLS)
    assert body["total_examples"] == _FAKE_TOTAL_EXAMPLES

    by_id = {rel["id"]: rel for rel in body["relations"]}
    assert set(by_id) == {"subject", "object"}
    assert by_id["subject"]["name"] == "Subject"

    big = next(c for c in by_id["subject"]["collocations"] if c["lemma"] == "big")
    assert big["logdice"] == 7.23  # rounded to 2 dp by the handler
    assert big["frequency"] == 120
    assert big["examples"] == ["A big house.", "Big trouble."]  # [:2] truncation


def test_sketch_pos_filter_narrows(admin_session, base, fake_ws):
    resp = admin_session.get(f"{base}/api/word-sketch/sketch/house?pos=noun")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total_collocations"] == 2  # roof + cardboard are nouns
    assert fake_ws.calls[-1] == ("sketch", "house", "noun", 0.0, 10)


def test_sketch_limit_clamped_to_100(admin_session, base, fake_ws):
    resp = admin_session.get(f"{base}/api/word-sketch/sketch/house?limit=500")
    assert resp.status_code == 200
    assert fake_ws.calls[-1][4] == 100  # handler clamps raw_limit into [1, 100]


def test_sketch_garbage_numeric_params_400(admin_session, base, fake_ws):
    resp = admin_session.get(f"{base}/api/word-sketch/sketch/house?min_logdice=abc")
    assert resp.status_code == 400
    assert resp.json()["message"] == "min_logdice and limit must be numbers"

    resp = admin_session.get(f"{base}/api/word-sketch/sketch/house?limit=xyz")
    assert resp.status_code == 400


def test_sketch_blank_lemma_400(admin_session, base, fake_ws):
    resp = admin_session.get(f"{base}/api/word-sketch/sketch/%20")
    assert resp.status_code == 400
    assert resp.json()["message"] == "Lemma is required"


def test_sketch_unavailable_503(admin_session, base, fake_ws):
    fake_ws.available = False
    resp = admin_session.get(f"{base}/api/word-sketch/sketch/house")
    assert resp.status_code == 503
    body = resp.json()
    assert body["available"] is False
    assert "unavailable" in body["message"].lower()


def test_sketch_gate_anonymous(anon, base, fake_ws):
    resp = anon.get(f"{base}/api/word-sketch/sketch/house")
    assert resp.status_code == 401


# ============================================================================
# API: POST /sketch/query and /enrich/<lemma>/examples
# ============================================================================

def test_custom_query_endpoint(admin_session, base, fake_ws):
    resp = admin_session.post(
        f"{base}/api/word-sketch/sketch/query",
        json={"lemma": "house", "pattern": '[lemma="house"]'},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["available"] is True
    assert body["lemma"] == "house"
    assert body["pattern"] == '[lemma="house"]'
    assert body["total"] == 2
    assert [c["lemma"] for c in body["collocations"]] == ["big", "stand"]
    assert fake_ws.calls[-1][0] == "custom"

    # validation
    resp = admin_session.post(
        f"{base}/api/word-sketch/sketch/query", json={"lemma": "house"})
    assert resp.status_code == 400
    assert resp.json()["message"] == "lemma and pattern are required"

    resp = admin_session.post(f"{base}/api/word-sketch/sketch/query", json={})
    assert resp.status_code == 400
    assert resp.json()["message"] == "Request body required"

    # garbage numerics → 400, not 500
    resp = admin_session.post(
        f"{base}/api/word-sketch/sketch/query",
        json={"lemma": "house", "pattern": "x", "limit": "abc"})
    assert resp.status_code == 400

    fake_ws.available = False
    resp = admin_session.post(
        f"{base}/api/word-sketch/sketch/query",
        json={"lemma": "house", "pattern": '[lemma="house"]'})
    assert resp.status_code == 503
    assert resp.json()["available"] is False


def test_examples_endpoint(admin_session, base, fake_ws, fake_enrichment):
    resp = admin_session.get(
        f"{base}/api/word-sketch/enrich/house/examples?collocate=big")
    assert resp.status_code == 200
    body = resp.json()
    assert body["lemma"] == "house"
    assert body["collocate"] == "big"
    assert body["examples"] == _FakeEnrichmentService.EXAMPLES
    assert body["total"] == 2

    resp = admin_session.get(
        f"{base}/api/word-sketch/enrich/house/examples?limit=abc")
    assert resp.status_code == 400
    assert resp.json()["message"] == "limit must be a number"


# ============================================================================
# UI: /browser (authenticated page fixture)
# ============================================================================

def test_browser_page_loads_with_service_badge(page, app_url, fake_ws):
    page.goto(f"{app_url}/browser")
    expect(page.locator("#service-status")).to_contain_text("Service Available")
    expect(page.locator("#lemma-input")).to_be_visible()


def test_search_renders_collocation_grid(page, app_url, fake_ws):
    page.goto(f"{app_url}/browser")
    page.fill("#lemma-input", "house")
    page.click("#btn-search")

    expect(page.locator("#results-container")).to_be_visible()
    expect(page.locator("#result-lemma")).to_contain_text("house")
    expect(page.locator("#result-stats")).to_contain_text(
        "2 relations, 4 collocations found")
    expect(page.locator("#relations-tabs .nav-link")).to_have_count(2)
    expect(page.locator(".collocation-item")).to_have_count(4)
    expect(page.locator(".collocation-word").first).to_have_text("big")


def test_pos_filter_narrows_results(page, app_url, fake_ws):
    page.goto(f"{app_url}/browser")
    page.select_option("#pos-select", "noun")
    page.fill("#lemma-input", "house")
    page.click("#btn-search")

    expect(page.locator("#results-container")).to_be_visible()
    expect(page.locator(".collocation-item")).to_have_count(2)  # roof + cardboard


def test_unavailable_state_shown(page, app_url, fake_ws):
    fake_ws.available = False
    page.goto(f"{app_url}/browser")
    page.fill("#lemma-input", "house")
    page.click("#btn-search")

    expect(page.locator("#unavailable-state")).to_be_visible()


def test_custom_query_ui_renders(page, app_url, fake_ws):
    """Regression: JS posted to /query (404) and read data.count (undefined)."""
    page.goto(f"{app_url}/browser")
    page.fill("#custom-lemma", "house")
    page.fill("#custom-pattern", '[lemma="house"]')
    page.click("#btn-custom-query")

    expect(page.locator("#result-lemma")).to_contain_text("Custom Query")
    expect(page.locator("#result-stats")).to_contain_text("2 matches found")
    expect(page.locator(".collocation-item")).to_have_count(2)


def test_anonymous_browser_redirects_to_login(anonymous_page, app_url):
    anonymous_page.goto(f"{app_url}/browser")
    assert "/auth/login" in anonymous_page.url
