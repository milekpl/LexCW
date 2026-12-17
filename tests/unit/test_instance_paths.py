"""Tests for instance-path resolution and backup-manager defaults.

Covers the round-6 fixes:
  * ``resolve_instance_subdir`` — app-context resolution, TESTING redirect
    to ``tests/instance``, E2E exemption, CWD fallback.
  * ``BaseXBackupManager`` default backup directory — no longer the
    CWD-relative "instance/backups" when an app (context) is available.
  * Backup filename pattern unchanged (``{db}_backup_{ts}.lift``), so
    ``get_backup_by_id`` inference and listings keep working after the
    unique ``.part`` temp-name change.
"""
import re
from pathlib import Path
from unittest.mock import Mock

import flask
import pytest

from app.utils.instance_paths import resolve_instance_subdir


def _make_app(tmp_path: Path, testing: bool, e2e_testing: bool = False) -> flask.Flask:
    app = flask.Flask("instance_paths_test")
    app.instance_path = str(tmp_path / "instance")
    app.config["TESTING"] = testing
    app.config["E2E_TESTING"] = e2e_testing
    return app


class TestResolveInstanceSubdir:
    def test_no_app_context_falls_back_to_cwd(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = resolve_instance_subdir("backups")
        # Legacy CWD-relative behavior outside an app context.
        assert result == Path("instance") / "backups"
        assert result.resolve() == tmp_path / "instance" / "backups"
        assert (tmp_path / "instance" / "backups").is_dir()

    def test_explicit_app_uses_instance_path(self, tmp_path):
        app = _make_app(tmp_path, testing=False)
        result = resolve_instance_subdir("exports", app=app)
        assert result == tmp_path / "instance" / "exports"
        assert result.is_dir()

    def test_testing_app_redirects_to_tests_instance(self, tmp_path):
        app = _make_app(tmp_path, testing=True)
        result = resolve_instance_subdir("backups", app=app)
        assert result == tmp_path / "tests" / "instance" / "backups"
        assert result.is_dir()
        # Production tree must NOT have been created by a testing run.
        assert not (tmp_path / "instance" / "backups").exists()

    def test_e2e_testing_app_keeps_canonical_instance(self, tmp_path):
        app = _make_app(tmp_path, testing=True, e2e_testing=True)
        result = resolve_instance_subdir("backups", app=app)
        assert result == tmp_path / "instance" / "backups"

    def test_app_context_current_app_used_when_no_explicit_app(self, tmp_path):
        app = _make_app(tmp_path, testing=True)
        with app.app_context():
            result = resolve_instance_subdir("backups")
        assert result == tmp_path / "tests" / "instance" / "backups"


class TestBackupManagerDefaults:
    def test_default_directory_redirects_under_testing_app(self, tmp_path):
        from app.services.basex_backup_manager import BaseXBackupManager

        app = _make_app(tmp_path, testing=True)
        with app.app_context():
            manager = BaseXBackupManager(Mock())
        assert manager.backup_directory == tmp_path / "tests" / "instance" / "backups"

    def test_default_directory_falls_back_to_cwd_without_context(self, tmp_path, monkeypatch):
        from app.services.basex_backup_manager import BaseXBackupManager

        monkeypatch.chdir(tmp_path)
        manager = BaseXBackupManager(Mock())
        assert manager.backup_directory == Path("instance/backups")
        assert manager.backup_directory.resolve() == tmp_path / "instance" / "backups"

    def test_explicit_directory_still_wins(self, tmp_path):
        from app.services.basex_backup_manager import BaseXBackupManager

        explicit = tmp_path / "custom_backups"
        manager = BaseXBackupManager(Mock(), backup_directory=str(explicit))
        assert manager.backup_directory == explicit


class TestBackupFilenamePattern:
    def test_backup_file_matches_legacy_pattern_and_is_lookupable(self, tmp_path):
        """The unique .part temp names must not change the final filename."""
        from app.services.basex_backup_manager import BaseXBackupManager

        connector = Mock()
        connector.database = "dictionary"
        connector.execute_command.return_value = True
        connector.execute_query.return_value = (
            '<lift version="0.13"><entry id="e1"/></lift>'
        )

        manager = BaseXBackupManager(connector, backup_directory=str(tmp_path))
        backup = manager.backup_database("dictionary")

        assert backup is not None
        created = [p for p in tmp_path.iterdir() if p.suffix == ".lift"]
        assert len(created) == 1
        assert re.match(r"^dictionary_backup_\d{8}_\d{6}\.lift$", created[0].name)
        # No leftover .part temp files (A6 atomic write cleaned up / renamed).
        assert not list(tmp_path.glob("*.part"))
        # The id-based lookup path still resolves the file.
        entries = manager.list_backups("dictionary")
        assert len(entries) == 1
        info = manager.get_backup_by_id(entries[0]["id"])
        assert info is not None