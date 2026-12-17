"""B5 (data-loss/security review): /settings/health-check hardening.

The health-check endpoint makes server-side requests, so it must not be an
unauthenticated SSRF probe. These tests pin three guarantees:

  1. the route requires a logged-in user (was: wide open);
  2. the requested services are intersected with a fixed allowlist, so client
     input can never select anything beyond the three server-controlled branches;
  3. a configured service URL that uses a dangerous scheme (file://, gopher://,
     …) is reported as 'invalid-config' and is NEVER fetched.
"""

import pytest
from unittest.mock import MagicMock, patch


def _authed_client(db_app, is_admin=True):
    """Return a test client with a (optionally admin) logged-in user."""
    db_app.config["WTF_CSRF_ENABLED"] = False
    dummy = MagicMock()
    dummy.is_admin = is_admin
    return db_app.test_client(), dummy


def test_health_check_requires_login(db_app):
    """B5: an unauthenticated caller must not be able to trigger server-side requests."""
    db_app.config["WTF_CSRF_ENABLED"] = False
    with patch("app.utils.auth_decorators.get_current_user", return_value=None):
        client = db_app.test_client()
        resp = client.post("/settings/health-check", json={"services": ["languagetool"]})
    # JSON or browser navigation: either 401 or a redirect to login — never 200.
    assert resp.status_code in (401, 302)


def test_health_check_dangerous_scheme_not_fetched(db_app):
    """B5: a file:// URL in ProjectSettings must be refused, not fetched (SSRF)."""
    client, dummy = _authed_client(db_app)
    mock_ps = MagicMock()
    mock_ps.languagetool_url = "file:///etc/passwd"
    mock_settings_cls = MagicMock()
    mock_settings_cls.query.first.return_value = mock_ps

    with patch("app.utils.auth_decorators.get_current_user", return_value=dummy), \
         patch("app.routes.settings_routes_clean.ProjectSettings", mock_settings_cls), \
         patch("requests.get") as mock_get:
        resp = client.post("/settings/health-check", json={"services": ["languagetool"]})

    assert resp.status_code == 200
    data = resp.get_json()
    assert data["languagetool"]["status"] == "invalid-config"
    # The dangerous URL must never reach the network layer.
    mock_get.assert_not_called()


def test_health_check_valid_url_is_fetched(db_app):
    """B5: an http(s) URL still works and is fetched."""
    client, dummy = _authed_client(db_app)
    mock_ps = MagicMock()
    mock_ps.languagetool_url = "http://localhost:9999"
    mock_settings_cls = MagicMock()
    mock_settings_cls.query.first.return_value = mock_ps

    with patch("app.utils.auth_decorators.get_current_user", return_value=dummy), \
         patch("app.routes.settings_routes_clean.ProjectSettings", mock_settings_cls), \
         patch("requests.get", return_value=MagicMock(ok=True)) as mock_get:
        resp = client.post("/settings/health-check", json={"services": ["languagetool"]})

    assert resp.status_code == 200
    data = resp.get_json()
    assert data["languagetool"]["status"] == "ok"
    mock_get.assert_called_once()


def test_health_check_allowlist_drops_unknown_services(db_app):
    """B5: services outside the allowlist are ignored — no branch runs, no request."""
    client, dummy = _authed_client(db_app)
    mock_ps = MagicMock()
    mock_ps.languagetool_url = "http://localhost:9999"
    mock_settings_cls = MagicMock()
    mock_settings_cls.query.first.return_value = mock_ps

    with patch("app.utils.auth_decorators.get_current_user", return_value=dummy), \
         patch("app.routes.settings_routes_clean.ProjectSettings", mock_settings_cls), \
         patch("requests.get") as mock_get:
        # 'evil' is not in the allowlist; even paired with a valid service it is dropped.
        resp = client.post("/settings/health-check",
                           json={"services": ["evil", "languagetool"]})

    assert resp.status_code == 200
    data = resp.get_json()
    # Only the allowlisted service appears in the result.
    assert "evil" not in data
    assert "languagetool" in data
    # A request was made only for the allowlisted languagetool branch.
    assert mock_get.call_count == 1


def test_health_check_unknown_only_service_returns_empty(db_app):
    """B5: requesting only non-allowlisted services yields an empty result and no I/O."""
    client, dummy = _authed_client(db_app)
    mock_settings_cls = MagicMock()
    mock_settings_cls.query.first.return_value = MagicMock()

    with patch("app.utils.auth_decorators.get_current_user", return_value=dummy), \
         patch("app.routes.settings_routes_clean.ProjectSettings", mock_settings_cls), \
         patch("requests.get") as mock_get:
        resp = client.post("/settings/health-check", json={"services": ["evil"]})

    assert resp.status_code == 200
    assert resp.get_json() == {}
    mock_get.assert_not_called()