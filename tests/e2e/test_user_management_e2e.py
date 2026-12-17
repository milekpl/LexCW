"""
End-to-end tests for user management (report proposal #4).

Covers the /api/users surface against a live test server: admin-gated
listing, self/other profile visibility (private-field redaction), profile
updates, deactivation/reactivation with real login consequences, user
search and project membership queries.

Design notes:
- API-level tests via ``requests`` against ``flask_test_server`` (same
  pattern as test_merge_split_e2e.py); no browser needed.
- The admin identity is the seeded ``e2e_user`` fixture account
  (is_admin=True). Throwaway users are registered through the real
  ``POST /auth/register`` form endpoint, so every test exercises the same
  code path a browser would.
- Registration auto-logs-in, so each throwaway user owns its own session;
  the admin session logs in via ``POST /auth/login``.
- The autouse ``authenticated_requests`` injection fixture (conftest)
  attaches the ADMIN session cookie to every request that lacks an explicit
  ``cookies=`` kwarg. Any test that needs a *different* identity therefore
  wraps its session in ``_PinnedSession`` below, which always passes the
  cookie jar explicitly and so bypasses the injection. Registration must
  arrive ANONYMOUS (empty pinned jar): auth_routes.py:103 redirects
  already-logged-in visitors without creating a user, and the gate only
  un-gates /auth/register while ALLOW_REGISTRATION is on — flipped per-test
  by the ``registration_enabled`` fixture (same pattern as proposal #6).
- Deactivation is asserted through a *fresh* login attempt, because an
  already-established session keeps working (the decorators only look up
  the user by id) — only ``authenticate_user`` rejects ``is_active=False``.
"""

import uuid

import pytest
import requests

pytestmark = pytest.mark.integration

# Mirrors tests/e2e/conftest.py E2E_USERNAME / E2E_PASSWORD.
E2E_USERNAME = "e2e_tester"
E2E_PASSWORD = "e2e-test-password"
# Passes AuthenticationService.validate_password: >=8 chars, upper, lower, digit.
STRONG_PASSWORD = "Str0ngPassw0rd!"


def _base_url(flask_test_server):
    """flask_test_server returns a base URL string (some variants a tuple)."""
    if isinstance(flask_test_server, tuple):
        return flask_test_server[0]
    return flask_test_server


def _uid(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


class _PinnedSession:
    """Cookie-jar-pinned wrapper around ``requests.Session``.

    The autouse ``authenticated_requests`` injection fixture adds the admin
    session cookie to every request to the test server that does not pass an
    explicit ``cookies=`` kwarg — which would silently mask non-admin
    identities (a register-then-check sequence reads back as the admin).
    This wrapper passes ``cookies=dict(jar)`` on every call, defeating the
    injection, while response Set-Cookie headers still land in the
    underlying jar so a session that logs in mid-test keeps its identity.
    An empty jar yields ``cookies={}`` — i.e. genuinely anonymous.
    """

    def __init__(self, session=None):
        self._s = session or requests.Session()

    def _request(self, method, url, **kwargs):
        kwargs["cookies"] = dict(self._s.cookies)
        return self._s.request(method, url, **kwargs)

    def get(self, url, **kwargs):
        return self._request("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self._request("POST", url, **kwargs)

    def put(self, url, **kwargs):
        return self._request("PUT", url, **kwargs)

    def delete(self, url, **kwargs):
        return self._request("DELETE", url, **kwargs)


def _login(base, session, username=E2E_USERNAME, password=E2E_PASSWORD):
    """Real form login; returns True when the session became authenticated."""
    resp = session.post(
        f"{base}/auth/login",
        data={"username": username, "password": password},
        allow_redirects=False,
    )
    if resp.status_code not in (302, 303):
        return False
    return _is_authenticated(base, session)


def _is_authenticated(base, session):
    resp = session.get(f"{base}/api/auth/check")
    assert resp.status_code == 200, resp.text[:200]
    return bool(resp.json().get("authenticated"))


def _register(base, username=None, password=STRONG_PASSWORD):
    """Register a fresh throwaway user through the real form endpoint.

    Returns (session, user_id, username, email). Registration auto-logs-in
    and redirects; a failed registration raises with the response body.
    """
    username = username or _uid("e2e_u")
    email = f"{username}@example.test"
    # Anonymous pinned session (empty jar → cookies={} → injection skipped),
    # so the register route sees a fresh visitor and creates + auto-logs-in
    # the new user instead of redirecting an already-authenticated admin.
    session = _PinnedSession()
    resp = session.post(
        f"{base}/auth/register",
        data={
            "username": username,
            "email": email,
            "password": password,
            "password_confirm": password,
            "first_name": "E2E",
            "last_name": "User",
        },
        allow_redirects=False,
    )
    assert resp.status_code in (302, 303), (
        f"registration failed ({resp.status_code}): {resp.text[:300]}"
    )
    # The auto-login Set-Cookie landed in the jar; pinned calls keep using it
    # instead of the injected admin cookie.
    assert _is_authenticated(base, session), "registration did not auto-login"
    user = session.get(f"{base}/api/auth/check").json()["user"]
    assert user["username"] == username
    return session, user["id"], username, email


@pytest.fixture
def registration_enabled(configured_flask_app, monkeypatch):
    """Turn ALLOW_REGISTRATION on for one test (gate recomputes per request)."""
    app, _ = configured_flask_app
    monkeypatch.setitem(app.config, "ALLOW_REGISTRATION", True)


@pytest.fixture
def base(flask_test_server):
    return _base_url(flask_test_server)


@pytest.fixture
def admin_session(base, e2e_user):
    """A requests.Session logged in as the seeded admin account."""
    session = requests.Session()
    assert _login(base, session), "could not log in as e2e admin fixture user"
    return session


@pytest.fixture
def throwaway(base, registration_enabled):
    session, user_id, username, email = _register(base)
    return {
        "session": session,
        "id": user_id,
        "username": username,
        "email": email,
    }


@pytest.fixture
def throwaway_pair(base, registration_enabled):
    """Two distinct non-admin users for self-vs-other assertions."""
    a_session, a_id, a_name, a_email = _register(base)
    b_session, b_id, b_name, b_email = _register(base)
    return {
        "a": {"session": a_session, "id": a_id, "username": a_name, "email": a_email},
        "b": {"session": b_session, "id": b_id, "username": b_name, "email": b_email},
    }


class TestUserListAccess:
    def test_anon_list_rejected(self, base):
        # cookies={} defeats the admin-cookie injection → genuinely anonymous.
        resp = requests.get(f"{base}/api/users/", cookies={})
        assert resp.status_code == 401
        body = resp.json()
        assert body["code"] == "authentication_required"

    def test_non_admin_list_rejected(self, base, throwaway):
        resp = throwaway["session"].get(f"{base}/api/users/")
        assert resp.status_code == 403
        body = resp.json()
        assert body["code"] == "admin_required"

    def test_admin_list_shape(self, base, admin_session):
        resp = admin_session.get(f"{base}/api/users/")
        assert resp.status_code == 200
        body = resp.json()
        assert body["count"] == len(body["users"])
        usernames = [u["username"] for u in body["users"]]
        assert E2E_USERNAME in usernames
        # Non-private to_dict(): email/bio keys are dropped entirely.
        for user in body["users"]:
            assert "email" not in user
            assert "bio" not in user


class TestUserDetail:
    def test_get_self_includes_private_fields(self, base, throwaway):
        resp = throwaway["session"].get(f"{base}/api/users/{throwaway['id']}")
        assert resp.status_code == 200
        user = resp.json()["user"]
        assert user["id"] == throwaway["id"]
        assert user["email"] == throwaway["email"]
        assert "bio" in user  # private keys present even when None

    def test_get_other_non_admin_redacts_private(self, base, throwaway_pair):
        resp = throwaway_pair["a"]["session"].get(
            f"{base}/api/users/{throwaway_pair['b']['id']}"
        )
        assert resp.status_code == 200
        user = resp.json()["user"]
        assert user["id"] == throwaway_pair["b"]["id"]
        assert "email" not in user
        assert "bio" not in user

    def test_get_unknown_user_404(self, base, admin_session):
        resp = admin_session.get(f"{base}/api/users/999999")
        assert resp.status_code == 404
        assert resp.json() == {"error": "User not found"}


class TestUserUpdate:
    def test_update_self_persists(self, base, throwaway):
        resp = throwaway["session"].put(
            f"{base}/api/users/{throwaway['id']}",
            json={"first_name": "Renamed", "bio": "updated by e2e"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["message"] == "User updated successfully"
        assert body["user"]["first_name"] == "Renamed"

        check = throwaway["session"].get(f"{base}/api/users/{throwaway['id']}")
        user = check.json()["user"]
        assert user["first_name"] == "Renamed"
        assert user["bio"] == "updated by e2e"

    def test_update_other_forbidden(self, base, throwaway_pair):
        resp = throwaway_pair["a"]["session"].put(
            f"{base}/api/users/{throwaway_pair['b']['id']}",
            json={"first_name": "Hacked"},
        )
        assert resp.status_code == 403
        assert resp.json() == {"error": "Not authorized to update this user"}

    def test_update_unknown_404(self, base, admin_session):
        resp = admin_session.put(
            f"{base}/api/users/999999", json={"first_name": "Nobody"}
        )
        assert resp.status_code == 404
        assert resp.json() == {"error": "User not found"}


class TestDeactivation:
    def test_deactivate_blocks_login_reactivate_restores(self, base, admin_session, throwaway):
        target = throwaway["id"]

        resp = admin_session.post(f"{base}/api/users/{target}/deactivate")
        assert resp.status_code == 200
        assert resp.json() == {"message": "User deactivated successfully"}

        # A fresh login must now be rejected (authenticate_user checks is_active).
        denied = _PinnedSession()
        assert not _login(base, denied, throwaway["username"], STRONG_PASSWORD)
        assert not _is_authenticated(base, denied)

        resp = admin_session.post(f"{base}/api/users/{target}/reactivate")
        assert resp.status_code == 200
        assert resp.json() == {"message": "User reactivated successfully"}

        again = _PinnedSession()
        assert _login(base, again, throwaway["username"], STRONG_PASSWORD)

    def test_deactivate_requires_admin(self, base, throwaway_pair):
        resp = throwaway_pair["a"]["session"].post(
            f"{base}/api/users/{throwaway_pair['b']['id']}/deactivate"
        )
        assert resp.status_code == 403
        assert resp.json()["code"] == "admin_required"

    def test_reactivate_requires_admin(self, base, throwaway_pair):
        resp = throwaway_pair["a"]["session"].post(
            f"{base}/api/users/{throwaway_pair['b']['id']}/reactivate"
        )
        assert resp.status_code == 403
        assert resp.json()["code"] == "admin_required"

    def test_deactivate_unknown_404(self, base, admin_session):
        resp = admin_session.post(f"{base}/api/users/999999/deactivate")
        assert resp.status_code == 404
        assert resp.json() == {"error": "User not found"}


class TestUserSearch:
    def test_search_finds_user(self, base, admin_session, throwaway):
        resp = admin_session.get(
            f"{base}/api/users/search", params={"q": throwaway["username"]}
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["count"] >= 1
        found = [u["username"] for u in body["users"]]
        assert throwaway["username"] in found

    def test_search_short_query_400(self, base, admin_session):
        resp = admin_session.get(f"{base}/api/users/search", params={"q": "a"})
        assert resp.status_code == 400
        assert resp.json() == {"error": "Query must be at least 2 characters"}

    def test_search_missing_query_400(self, base, admin_session):
        resp = admin_session.get(f"{base}/api/users/search")
        assert resp.status_code == 400
        assert resp.json() == {"error": "Query must be at least 2 characters"}

    def test_search_excludes_deactivated(self, base, admin_session, throwaway):
        target = throwaway["id"]
        resp = admin_session.post(f"{base}/api/users/{target}/deactivate")
        assert resp.status_code == 200
        try:
            resp = admin_session.get(
                f"{base}/api/users/search", params={"q": throwaway["username"]}
            )
            assert resp.status_code == 200
            found = [u["username"] for u in resp.json()["users"]]
            assert throwaway["username"] not in found
        finally:
            admin_session.post(f"{base}/api/users/{target}/reactivate")


class TestUserProjects:
    def test_admin_can_query_projects_of_any_user(self, base, admin_session, throwaway):
        resp = admin_session.get(f"{base}/api/users/{throwaway['id']}/projects")
        assert resp.status_code == 200
        body = resp.json()
        assert isinstance(body["projects"], list)
        assert body["count"] == len(body["projects"])

    def test_projects_of_other_forbidden(self, base, throwaway_pair):
        resp = throwaway_pair["a"]["session"].get(
            f"{base}/api/users/{throwaway_pair['b']['id']}/projects"
        )
        assert resp.status_code == 403
        assert resp.json() == {"error": "Not authorized"}

    def test_projects_anon_401(self, base, throwaway):
        # cookies={} defeats the admin-cookie injection → genuinely anonymous.
        resp = requests.get(f"{base}/api/users/{throwaway['id']}/projects", cookies={})
        assert resp.status_code == 401
        assert resp.json()["code"] == "authentication_required"