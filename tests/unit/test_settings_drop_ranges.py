"""Settings drop-database endpoint: 'drop_ranges' must re-seed recommended ranges.

The action used to drop content and then do nothing ("Install ranges - this would
need to be implemented"); the UI (settings.html "Drop with ranges") expects the
recommended ranges back on the clean slate, so it now calls
DictionaryService.install_recommended_ranges() after drop_database_content().
"""

import pytest
from unittest.mock import MagicMock, patch


@pytest.fixture
def drop_client(db_app):
    db_app.config["REQUIRE_AUTH"] = False
    db_app.config["WTF_CSRF_ENABLED"] = False
    svc = MagicMock()
    db_app.dict_service = svc
    # /settings/drop-database is now admin-gated (session-only, fix 2):
    # mock an admin user for the request.
    dummy = MagicMock()
    dummy.is_admin = True
    # Keep the pre-drop safety backup deterministic (no real BaseX I/O).
    with patch("app.utils.auth_decorators.get_current_user", return_value=dummy), \
         patch("app.routes.settings_routes_clean._pre_destructive_backup",
               return_value={"skipped": True, "file_path": None, "error": None}):
        yield db_app.test_client(), svc


def test_drop_ranges_installs_recommended(drop_client):
    client, svc = drop_client
    resp = client.post("/settings/drop-database", json={"action": "drop_ranges"})
    assert resp.status_code == 200
    assert resp.get_json()["success"] is True
    svc.drop_database_content.assert_called_once_with()
    svc.install_recommended_ranges.assert_called_once_with()


def test_drop_ranges_install_failure_is_reported(drop_client):
    client, svc = drop_client
    svc.install_recommended_ranges.side_effect = RuntimeError("ranges exploded")
    resp = client.post("/settings/drop-database", json={"action": "drop_ranges"})
    assert resp.status_code == 500
    assert resp.get_json()["success"] is False
    assert "ranges installation failed" in resp.get_json()["error"]


def test_plain_drop_does_not_install(drop_client):
    client, svc = drop_client
    resp = client.post("/settings/drop-database", json={"action": "drop"})
    assert resp.status_code == 200
    svc.drop_database_content.assert_called_once_with()
    svc.install_recommended_ranges.assert_not_called()


def test_pre_drop_backup_failure_aborts(db_app):
    """Fix 2/3: if the pre-drop backup fails, the drop must not run."""
    db_app.config["REQUIRE_AUTH"] = False
    db_app.config["WTF_CSRF_ENABLED"] = False
    svc = MagicMock()
    db_app.dict_service = svc
    dummy = MagicMock()
    dummy.is_admin = True
    with patch("app.utils.auth_decorators.get_current_user", return_value=dummy), \
         patch("app.routes.settings_routes_clean._pre_destructive_backup",
               return_value={"skipped": False, "file_path": None,
                             "error": "BaseX not reachable"}):
        client = db_app.test_client()
        resp = client.post("/settings/drop-database", json={"action": "drop"})
    assert resp.status_code == 500
    assert resp.get_json()["success"] is False
    assert "was NOT dropped" in resp.get_json()["error"]
    svc.drop_database_content.assert_not_called()


def test_non_admin_drop_forbidden(db_app):
    """Fix 2: a normal logged-in user must not reach drop-database."""
    db_app.config["REQUIRE_AUTH"] = False
    db_app.config["WTF_CSRF_ENABLED"] = False
    svc = MagicMock()
    db_app.dict_service = svc
    dummy = MagicMock()
    dummy.is_admin = False
    with patch("app.utils.auth_decorators.get_current_user", return_value=dummy):
        client = db_app.test_client()
        resp = client.post("/settings/drop-database", json={"action": "drop"})
    assert resp.status_code == 403
    svc.drop_database_content.assert_not_called()
