"""
End-to-end tests for API key management and project settings (proposal #6).

Covers, against a live test server:
- ``GET /api/keys/scopes`` — the enforced-scope catalogue
- API key CRUD: create (raw key shown once), validation 400s, 404 unknown
  project, 403 for non-admin users on projects they cannot access, list
  (never leaks secrets), revoke (soft delete) + reactivate
- Bearer-key authentication against the display-profiles API:
  granted scope → 200, missing scope → 403 ``insufficient_scope``,
  invalid key → 401 ``invalid_api_key``, no credentials → 401
  ``authentication_required``, revoked key → rejected then works again
  after reactivation
- Project settings: create (201) + required-field validation (400),
  select (valid → dashboard, unknown → settings list), delete round trip
  with cleanup, delete 404, admin-only delete
- Project members: list shape, check-access requires login

Design notes:
- ``requests``-based against ``flask_test_server`` (same pattern as
  test_user_management_e2e.py); CSRF is disabled in the test config.
- The admin session logs in through the real form (``e2e_user`` fixture
  seeds the user, ``is_admin=True``).
- Project rows are created with unique names and deleted again in the
  same test, so no state leaks between tests.
"""

import uuid
from urllib.parse import urlparse

import pytest
import requests

pytestmark = pytest.mark.integration

# Mirrors tests/e2e/conftest.py E2E_USERNAME / E2E_PASSWORD.
E2E_USERNAME = "e2e_tester"
E2E_PASSWORD = "e2e-test-password"
# Passes AuthenticationService.validate_password.
STRONG_PASSWORD = "Str0ngPassw0rd!"


def _uid(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _base_url(flask_test_server):
    if isinstance(flask_test_server, tuple):
        return flask_test_server[0]
    return flask_test_server


def _app_of(configured_flask_app):
    if isinstance(configured_flask_app, tuple):
        return configured_flask_app[0]
    return configured_flask_app


def _login(base, session, username=E2E_USERNAME, password=E2E_PASSWORD):
    """Real form login; returns True when the session became authenticated.

    Bypasses the autouse cookie-injection funnel (tests/e2e/conftest.py:607):
    arriving with the admin cookie already present makes the login route
    short-circuit ("redirect if already logged in", auth_routes.py:30) without
    setting a cookie — the jar would stay empty and every later assertion
    would ride on the injected cookie instead of a real login.
    """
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
def registration_enabled(configured_flask_app, monkeypatch):
    """Turn ALLOW_REGISTRATION on for one test.

    The auth gate (app/auth_gate.py:36-58) only adds auth.register to the
    public allowlist when ALLOW_REGISTRATION is set; with it off (the shipped,
    fail-closed default) an anonymous /auth/register POST is bounced to
    /auth/login. Same pattern as test_auth_registration_reset_e2e.py:46.
    """
    app = _app_of(configured_flask_app)
    monkeypatch.setitem(app.config, "ALLOW_REGISTRATION", True)


def _register(base, password=STRONG_PASSWORD):
    """Register a fresh throwaway (non-admin) user through the real form.

    Returns a session carrying the new user's cookie. Requires the
    `registration_enabled` fixture, and the POST must arrive anonymous (the
    _raw bypass of the cookie-injection funnel): auth_routes.py:103 redirects
    already-logged-in visitors without creating a user.
    """
    username = _uid("e2e_u")
    session = requests.Session()
    resp = _raw(
        session,
        "POST",
        f"{base}/auth/register",
        data={
            "username": username,
            "email": f"{username}@example.test",
            "password": password,
            "password_confirm": password,
            "first_name": "E2E",
            "last_name": "User",
        },
    )
    assert resp.status_code in (302, 303), (
        f"registration failed ({resp.status_code}): {resp.text[:300]}"
    )
    return session


@pytest.fixture(scope="function")
def base(flask_test_server):
    return _base_url(flask_test_server)


@pytest.fixture(scope="function")
def admin_session(base, e2e_user):
    session = requests.Session()
    assert _login(base, session), "e2e admin user could not log in"
    return session


@pytest.fixture(scope="function")
def project_id(configured_flask_app):
    """id of the 'Test Project' row seeded by the autouse conftest fixture."""
    from app.models.project_settings import ProjectSettings

    app = _app_of(configured_flask_app)
    with app.app_context():
        project = (
            ProjectSettings.query.filter_by(project_name="Test Project").first()
            or ProjectSettings.query.first()
        )
        assert project is not None, "no ProjectSettings row seeded"
        return project.id


class _AnonSession:
    """HTTP session that stays anonymous.

    The autouse `authenticated_requests` fixture (tests/e2e/conftest.py:607)
    monkeypatches ``requests.Session.request`` and injects the admin login
    cookies into every call to the app that does not pass an explicit
    ``cookies=`` kwarg. Anonymous tests use the fixture's documented escape
    hatch: every request carries ``cookies={}`` explicitly.
    """

    def __init__(self):
        self._session = requests.Session()

    def get(self, url, **kwargs):
        kwargs.setdefault("cookies", {})
        return self._session.get(url, **kwargs)

    def post(self, url, **kwargs):
        kwargs.setdefault("cookies", {})
        return self._session.post(url, **kwargs)

    def delete(self, url, **kwargs):
        kwargs.setdefault("cookies", {})
        return self._session.delete(url, **kwargs)


def _raw(session, method, url, **kwargs):
    """Send a request bypassing the autouse cookie-injection funnel.

    ``authenticated_requests`` (tests/e2e/conftest.py:607) replaces the admin
    cookie on any patched call, silently turning "non-admin user" tests into
    admin tests. ``prepare_request`` + ``send`` skips the patched
    ``Session.request`` while keeping this session's own cookie jar, so the
    server sees exactly the user that logged in.
    """
    prepared = session.prepare_request(requests.Request(method, url, **kwargs))
    # allow_redirects=False: several assertions expect the raw 302/303 the
    # auth/admin checks produce; following them lands on the login page (200)
    # and masks the real outcome.
    return session.send(prepared, allow_redirects=False)


@pytest.fixture(scope="function")
def anon():
    return _AnonSession()


# ---------------------------------------------------------------------------
# Scope catalogue
# ---------------------------------------------------------------------------


class TestApiKeyScopes:
    def test_scopes_endpoint_lists_enforced_scopes(self, base, admin_session):
        resp = admin_session.get(f"{base}/api/keys/scopes")
        assert resp.status_code == 200, resp.text[:300]
        scopes = resp.json()["scopes"]
        assert isinstance(scopes, list)
        # The display-profiles API enforces exactly these two.
        assert "profiles:read" in scopes
        assert "profiles:write" in scopes

    def test_scopes_requires_login(self, base, anon):
        resp = anon.get(f"{base}/api/keys/scopes")
        # /api/ paths answer JSON 401 via auth_error; tolerate a redirect too.
        assert resp.status_code in (301, 302, 303, 401), resp.status_code


# ---------------------------------------------------------------------------
# Key CRUD
# ---------------------------------------------------------------------------


class TestApiKeyCrud:
    def test_create_key_success(self, base, admin_session, project_id):
        label = _uid("e2e-key")
        resp = admin_session.post(
            f"{base}/api/keys/",
            json={"project_id": project_id, "label": label, "scopes": ["profiles:read"]},
        )
        assert resp.status_code == 201, resp.text[:300]
        body = resp.json()
        assert body["message"] == "API key created"
        key = body["key"]
        raw_key = key["raw_key"]
        assert raw_key.startswith("sw_")
        assert key["key_prefix"] == raw_key[:11]
        assert key["label"] == label
        assert key["scopes"] == ["profiles:read"]
        assert key["is_active"] is True
        assert key["project_id"] == project_id

    def test_create_key_validation_errors(self, base, admin_session, project_id):
        # Missing project_id
        resp = admin_session.post(
            f"{base}/api/keys/", json={"label": "x", "scopes": ["profiles:read"]}
        )
        assert resp.status_code == 400
        assert resp.json()["error"] == "project_id is required"
        # Missing label
        resp = admin_session.post(
            f"{base}/api/keys/",
            json={"project_id": project_id, "scopes": ["profiles:read"]},
        )
        assert resp.status_code == 400
        assert resp.json()["error"] == "label is required"
        # scopes must be a non-empty list of strings
        for bad_scopes in ([], "profiles:read", ["", "x"], [1, 2]):
            resp = admin_session.post(
                f"{base}/api/keys/",
                json={
                    "project_id": project_id,
                    "label": _uid("e2e-key"),
                    "scopes": bad_scopes,
                },
            )
            assert resp.status_code == 400, (bad_scopes, resp.status_code)
            assert "scopes" in resp.json()["error"]
        # Unknown project
        resp = admin_session.post(
            f"{base}/api/keys/",
            json={
                "project_id": 999_999_999,
                "label": _uid("e2e-key"),
                "scopes": ["profiles:read"],
            },
        )
        assert resp.status_code == 404
        assert resp.json()["error"] == "Project not found"

    def test_create_key_non_admin_forbidden(self, base, project_id, registration_enabled):
        session = _register(base)
        resp = _raw(
            session,
            "POST",
            f"{base}/api/keys/",
            json={
                "project_id": project_id,
                "label": _uid("e2e-key"),
                "scopes": ["profiles:read"],
            },
        )
        assert resp.status_code == 403
        assert resp.json()["error"] == "Not authorized for this project"

    def test_list_keys_never_leaks_secrets(self, base, admin_session, project_id):
        label = _uid("e2e-key")
        created = admin_session.post(
            f"{base}/api/keys/",
            json={"project_id": project_id, "label": label, "scopes": ["profiles:read"]},
        ).json()["key"]
        resp = admin_session.get(f"{base}/api/keys/")
        assert resp.status_code == 200, resp.text[:300]
        keys = resp.json()["keys"]
        entry = next(k for k in keys if k["id"] == created["id"])
        assert entry["key_prefix"] == created["key_prefix"]
        assert entry["scopes"] == ["profiles:read"]
        assert entry["is_active"] is True
        assert "raw_key" not in entry
        assert "key_hash" not in entry

    def test_revoke_and_reactivate(self, base, admin_session, project_id):
        created = admin_session.post(
            f"{base}/api/keys/",
            json={"project_id": project_id, "label": _uid("e2e-key"), "scopes": ["profiles:read"]},
        ).json()["key"]
        key_id = created["id"]

        resp = admin_session.delete(f"{base}/api/keys/{key_id}")
        assert resp.status_code == 200
        assert resp.json()["message"] == "API key revoked"

        keys = admin_session.get(f"{base}/api/keys/").json()["keys"]
        entry = next(k for k in keys if k["id"] == key_id)
        assert entry["is_active"] is False

        resp = admin_session.post(f"{base}/api/keys/{key_id}/reactivate")
        assert resp.status_code == 200
        assert resp.json()["message"] == "API key reactivated"

        keys = admin_session.get(f"{base}/api/keys/").json()["keys"]
        entry = next(k for k in keys if k["id"] == key_id)
        assert entry["is_active"] is True

        # Unknown key id → 404 on both lifecycle endpoints.
        resp = admin_session.delete(f"{base}/api/keys/999999999")
        assert resp.status_code == 404
        assert resp.json()["error"] == "API key not found"
        resp = admin_session.post(f"{base}/api/keys/999999999/reactivate")
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Bearer-key authentication
# ---------------------------------------------------------------------------


def _create_read_key(admin_session, base, project_id):
    resp = admin_session.post(
        f"{base}/api/keys/",
        json={
            "project_id": project_id,
            "label": _uid("e2e-key"),
            "scopes": ["profiles:read"],
        },
    )
    assert resp.status_code == 201, resp.text[:300]
    return resp.json()["key"]["raw_key"]


class TestApiKeyBearerAuth:
    def test_bearer_key_grants_scoped_access(self, base, admin_session, project_id, anon):
        raw_key = _create_read_key(admin_session, base, project_id)
        resp = anon.get(
            f"{base}/api/profiles", headers={"Authorization": f"Bearer {raw_key}"}
        )
        assert resp.status_code == 200, resp.text[:300]
        body = resp.json()
        assert isinstance(body["profiles"], list)
        assert body["count"] == len(body["profiles"])

    def test_wrong_scope_403_insufficient_scope(self, base, admin_session, project_id, anon):
        raw_key = _create_read_key(admin_session, base, project_id)
        # POST /api/profiles requires profiles:write — the read-only key
        # must be rejected before the handler runs.
        resp = anon.post(
            f"{base}/api/profiles",
            json={"name": _uid("e2e-profile")},
            headers={"Authorization": f"Bearer {raw_key}"},
        )
        assert resp.status_code == 403, resp.text[:300]
        assert resp.json()["code"] == "insufficient_scope"

    def test_invalid_key_401(self, base, anon):
        # Well-formed prefix, unknown key.
        resp = anon.get(
            f"{base}/api/profiles",
            headers={"Authorization": "Bearer sw_" + "x" * 40},
        )
        assert resp.status_code == 401
        body = resp.json()
        assert body["error"] == "Invalid API key"
        assert body["code"] == "invalid_api_key"
        # Wrong prefix entirely.
        resp = anon.get(
            f"{base}/api/profiles",
            headers={"Authorization": "Bearer nope" + "y" * 40},
        )
        assert resp.status_code == 401
        assert resp.json()["code"] == "invalid_api_key"

    def test_no_credentials_401(self, base, anon):
        resp = anon.get(f"{base}/api/profiles")
        assert resp.status_code == 401
        assert resp.json()["code"] == "authentication_required"

    def test_revoked_key_rejected_then_reactivated_works(
        self, base, admin_session, project_id, anon
    ):
        raw_key = _create_read_key(admin_session, base, project_id)
        headers = {"Authorization": f"Bearer {raw_key}"}
        # Key works while active.
        assert anon.get(f"{base}/api/profiles", headers=headers).status_code == 200

        key_id = admin_session.get(f"{base}/api/keys/").json()["keys"]
        entry = next(k for k in key_id if k["key_prefix"] == raw_key[:11])
        resp = admin_session.delete(f"{base}/api/keys/{entry['id']}")
        assert resp.status_code == 200

        # Revoked keys are filtered out → indistinguishable from invalid.
        resp = anon.get(f"{base}/api/profiles", headers=headers)
        assert resp.status_code == 401
        assert resp.json()["code"] == "invalid_api_key"

        resp = admin_session.post(f"{base}/api/keys/{entry['id']}/reactivate")
        assert resp.status_code == 200
        assert anon.get(f"{base}/api/profiles", headers=headers).status_code == 200


# ---------------------------------------------------------------------------
# Project settings management
# ---------------------------------------------------------------------------


class TestProjectManagement:
    def test_create_project_missing_fields_400(self, base, admin_session):
        resp = admin_session.post(
            f"{base}/settings/projects/create", json={"source_language_code": "en"}
        )
        assert resp.status_code == 400
        body = resp.json()
        assert body["success"] is False
        assert body["error"] == "Missing project_name or source_language_code"

    def test_create_select_delete_roundtrip(self, base, admin_session, configured_flask_app):
        from app.models.project_settings import ProjectSettings

        name = _uid("e2e-project")
        resp = admin_session.post(
            f"{base}/settings/projects/create",
            json={
                "project_name": name,
                "source_language_code": "en",
                "source_language_name": "English",
            },
        )
        assert resp.status_code == 201, resp.text[:300]
        assert resp.json()["success"] is True

        app = _app_of(configured_flask_app)
        with app.app_context():
            project = ProjectSettings.query.filter_by(project_name=name).first()
            assert project is not None, "created project row not found"
            pid = project.id

        try:
            # select is gate-protected (not on the public allowlist), so the
            # handler's redirect behaviour is only observable with a real
            # logged-in session; anonymous visitors get the gate's login
            # redirect instead (covered by the gate tests in proposal #2).
            resp = admin_session.get(
                f"{base}/settings/projects/{pid}/select", allow_redirects=False
            )
            assert resp.status_code in (302, 303), resp.status_code
            assert urlparse(resp.headers["Location"]).path == "/"

            # Unknown project → redirect back to the projects list.
            resp = admin_session.get(
                f"{base}/settings/projects/999999999/select", allow_redirects=False
            )
            assert resp.status_code in (302, 303)
            assert "settings/projects" in resp.headers["Location"]

            # The projects list page shows the new project.
            resp = admin_session.get(f"{base}/settings/projects")
            assert resp.status_code == 200
            assert name in resp.text
        finally:
            # Cleanup: delete drops the BaseX DB (if any) and the settings row.
            resp = admin_session.post(f"{base}/settings/projects/{pid}/delete")
            assert resp.status_code == 200, resp.text[:300]
            assert resp.json()["success"] is True

        with app.app_context():
            assert ProjectSettings.query.filter_by(project_name=name).first() is None

    def test_delete_project_not_found(self, base, admin_session):
        resp = admin_session.post(f"{base}/settings/projects/999999999/delete")
        assert resp.status_code == 404
        body = resp.json()
        assert body["success"] is False
        assert body["error"] == "Project not found"

    def test_delete_project_requires_admin(self, base, project_id, registration_enabled):
        session = _register(base)
        resp = _raw(session, "POST", f"{base}/settings/projects/{project_id}/delete")
        # Non-admin: rejected (403 JSON or gate redirect), never a successful
        # delete — and the redirect must not be the "project not found" 404.
        assert resp.status_code in (302, 303, 401, 403), resp.status_code
        if resp.status_code == 403:
            assert "not found" not in resp.text.lower()


# ---------------------------------------------------------------------------
# Project members
# ---------------------------------------------------------------------------


class TestProjectMembers:
    def test_members_list_shape(self, base, admin_session, project_id):
        resp = admin_session.get(f"{base}/api/projects/{project_id}/members")
        assert resp.status_code == 200, resp.text[:300]
        body = resp.json()
        assert isinstance(body["members"], list)
        assert body["count"] == len(body["members"])

    def test_check_access_requires_login(self, base, anon, project_id):
        resp = anon.get(f"{base}/api/projects/{project_id}/check-access")
        assert resp.status_code == 401
        assert resp.json()["code"] == "authentication_required"