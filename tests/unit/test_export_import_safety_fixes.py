"""
Safety-fix tests for A1 (export_lift live-DB mutation) and A5 (service-layer
safety backup for replace imports) in app/services/dictionary_service.py.

A1: export_lift previously deleted the ranges document and re-added it in
    two steps on every export — a crash in between lost the ranges, and a
    read-only export mutated the live DB. Now:
      * semantically-unchanged ranges are not re-synced at all (read-only),
      * replacement is skipped when no snapshot can be taken,
      * a failed re-add restores the snapshot before re-raising.

A5: import_lift(mode='replace') creates a safety backup at the service
    layer before dropping anything. A failed backup aborts the import;
    direct callers (CLI/background jobs) are protected, not just HTTP routes.

Usage:
    pytest tests/unit/test_export_import_safety_fixes.py -v
"""

import pytest
from unittest.mock import Mock, patch

from app.utils.exceptions import DatabaseError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_service():
    """Build a DictionaryService over a fully mocked connector."""
    from app.services.dictionary_service import DictionaryService

    connector = Mock()
    connector.database = "test_db"
    service = DictionaryService(connector)
    return service, connector


def _run_export_lift(service, connector, snapshot, new_ranges_content,
                     add_fails=False, snapshot_raises=False,
                     ranges_file_exists=True):
    """
    Drive service.export_lift() through the ranges-sync block with mocks.

    Returns dict with recorded calls: updates (execute_update), commands
    (execute_command), and the lift_xml result.
    """
    updates = []
    commands = []

    def fake_execute_query(query):
        if query == "/*":
            return "<lift><entry id='1'/></lift>"
        if "doc(" in query:
            if snapshot_raises:
                raise RuntimeError("snapshot exploded")
            return snapshot
        return None

    def fake_execute_command(command):
        commands.append(command)
        if add_fails and command.startswith("ADD TO"):
            raise RuntimeError("ADD exploded")

    def fake_execute_update(query):
        updates.append(query)

    connector.execute_query.side_effect = fake_execute_query
    connector.execute_command.side_effect = fake_execute_command
    connector.execute_update.side_effect = fake_execute_update

    ranges_service = Mock()
    export_service = Mock()

    def fake_export_ranges_file(project_id, path):
        with open(path, "w", encoding="utf-8") as f:
            f.write(new_ranges_content)

    export_service.export_ranges_file.side_effect = fake_export_ranges_file

    with patch("app.services.dictionary_service.RangesService",
               return_value=ranges_service), \
         patch("app.services.dictionary_service.LIFTExportService",
               return_value=export_service), \
         patch.object(service, "_get_ranges_source_documents",
                      return_value=["ranges.lift-ranges"]), \
         patch.object(service, "_detect_namespace_usage", return_value=False), \
         patch.object(service, "_verify_ranges_file",
                      return_value=ranges_file_exists):
        result = service.export_lift(project_id=1)

    return {
        "result": result,
        "updates": updates,
        "commands": commands,
    }


# ---------------------------------------------------------------------------
# A1: export_lift ranges sync — read-only when unchanged
# ---------------------------------------------------------------------------

class TestExportLiftRangesSyncA1:

    def test_unchanged_ranges_export_stays_read_only(self):
        """Semantically identical ranges (different attribute order /
        whitespace) must NOT trigger delete + re-add."""
        service, connector = _make_service()
        snapshot = '<lift-ranges><range id="a" label="Noun"/></lift-ranges>'
        new_content = '<lift-ranges>\n  <range label="Noun" id="a"/>\n</lift-ranges>'

        calls = _run_export_lift(service, connector, snapshot, new_content)

        delete_updates = [u for u in calls["updates"] if "delete node" in u]
        add_tos = [c for c in calls["commands"] if c.startswith("ADD TO")]
        assert delete_updates == [], "unchanged ranges must not be deleted"
        assert add_tos == [], "unchanged ranges must not be re-added"
        assert calls["result"] == "<lift><entry id='1'/></lift>"

    def test_changed_ranges_are_replaced(self):
        """Genuinely different ranges content must be replaced."""
        service, connector = _make_service()
        snapshot = '<lift-ranges><range id="a" label="Noun"/></lift-ranges>'
        new_content = '<lift-ranges><range id="a" label="Verb"/></lift-ranges>'

        calls = _run_export_lift(service, connector, snapshot, new_content)

        delete_updates = [u for u in calls["updates"] if "delete node" in u]
        add_tos = [c for c in calls["commands"] if c.startswith("ADD TO")]
        assert len(delete_updates) == 1
        assert len(add_tos) == 1
        assert "ranges.lift-ranges" in add_tos[0]

    def test_missing_snapshot_skips_replacement(self):
        """When doc() returns None (no snapshot possible), the existing
        ranges document must be left untouched — never delete what cannot
        be restored."""
        service, connector = _make_service()
        calls = _run_export_lift(
            service, connector, None,
            '<lift-ranges><range id="a" label="Verb"/></lift-ranges>',
        )

        delete_updates = [u for u in calls["updates"] if "delete node" in u]
        add_tos = [c for c in calls["commands"] if c.startswith("ADD TO")]
        assert delete_updates == []
        assert add_tos == []

    def test_snapshot_failure_skips_replacement(self):
        """An exception while snapshotting must degrade to read-only, not
        crash the export or delete the ranges."""
        service, connector = _make_service()
        calls = _run_export_lift(
            service, connector, None,
            '<lift-ranges><range id="a" label="Verb"/></lift-ranges>',
            snapshot_raises=True,
        )

        delete_updates = [u for u in calls["updates"] if "delete node" in u]
        add_tos = [c for c in calls["commands"] if c.startswith("ADD TO")]
        assert delete_updates == []
        assert add_tos == []
        # Export itself still succeeds (ranges-sync failure is non-fatal).
        assert calls["result"] is not None

    def test_failed_re_add_restores_snapshot(self):
        """If the ADD after delete fails, the snapshot must be restored
        and the failure surfaced (export_lift swallows it as non-fatal,
        but the rollback must have happened)."""
        service, connector = _make_service()
        snapshot = '<lift-ranges><range id="a" label="Noun"/></lift-ranges>'
        new_content = '<lift-ranges><range id="a" label="Verb"/></lift-ranges>'

        with patch.object(service, "_restore_ranges_snapshot",
                          return_value=True) as restore:
            calls = _run_export_lift(
                service, connector, snapshot, new_content, add_fails=True,
            )

        delete_updates = [u for u in calls["updates"] if "delete node" in u]
        assert len(delete_updates) == 1, "delete happened before the failure"
        restore.assert_called_once()
        args = restore.call_args[0]
        assert args[0] == "test_db"
        assert args[1] == "ranges.lift-ranges"
        assert args[2] == snapshot

    def test_ranges_file_absent_is_added_without_delete(self):
        """When no ranges document exists yet, plain ADD TO is used —
        no delete step at all."""
        service, connector = _make_service()
        calls = _run_export_lift(
            service, connector, None,
            '<lift-ranges><range id="a" label="Verb"/></lift-ranges>',
            ranges_file_exists=False,
        )

        delete_updates = [u for u in calls["updates"] if "delete node" in u]
        add_tos = [c for c in calls["commands"] if c.startswith("ADD TO")]
        assert delete_updates == []
        assert len(add_tos) == 1


# ---------------------------------------------------------------------------
# A1: canonicalization helper
# ---------------------------------------------------------------------------

class TestRangesCanonicalizationA1:

    def test_attribute_order_and_whitespace_insensitive(self):
        from app.services.dictionary_service import DictionaryService
        a = '<lift-ranges><range id="a" label="Noun">  text  </range></lift-ranges>'
        b = '<lift-ranges><range label="Noun" id="a">text</range></lift-ranges>'
        canon_a = DictionaryService._canonicalize_ranges_xml(a)
        canon_b = DictionaryService._canonicalize_ranges_xml(b)
        assert canon_a is not None
        assert canon_a == canon_b

    def test_different_content_not_equal(self):
        from app.services.dictionary_service import DictionaryService
        service, _ = _make_service()
        assert service._ranges_content_equal(
            '<lift-ranges><range id="a" label="Noun"/></lift-ranges>',
            '<lift-ranges><range id="a" label="Verb"/></lift-ranges>',
        ) is False

    def test_unparseable_input_is_conservative(self):
        from app.services.dictionary_service import DictionaryService
        service, _ = _make_service()
        assert DictionaryService._canonicalize_ranges_xml("<not xml") is None
        # Unparseable → treated as different (forces replacement path),
        # never as equal (which would silently skip a needed update).
        assert service._ranges_content_equal("<not xml", "<lift-ranges/>") is False
        assert service._ranges_content_equal(None, "<lift-ranges/>") is False


# ---------------------------------------------------------------------------
# A5: _safety_backup_for_replace
# ---------------------------------------------------------------------------

class TestSafetyBackupForReplaceA5:

    def test_no_database_configured_skips_backup(self):
        """No db configured → nothing to back up; return None, no manager."""
        from app.services.dictionary_service import DictionaryService
        connector = Mock()
        connector.database = None
        service = DictionaryService(connector)

        with patch("app.services.basex_backup_manager.BaseXBackupManager") as mgr:
            result = service._safety_backup_for_replace("test backup")

        assert result is None
        mgr.assert_not_called()

    def test_absent_database_skips_backup(self):
        """OPEN failing (database does not exist) → skip backup, return None."""
        from app.services.dictionary_service import DictionaryService
        connector = Mock()
        connector.database = "test_db"
        connector.execute_command.side_effect = RuntimeError("no such database")
        service = DictionaryService(connector)

        with patch("app.services.basex_backup_manager.BaseXBackupManager") as mgr:
            result = service._safety_backup_for_replace("test backup")

        assert result is None
        mgr.assert_not_called()

    def test_backup_failure_raises_database_error(self):
        """A failing backup must abort with DatabaseError — the caller
        cannot proceed with a destructive replace."""
        from app.services.dictionary_service import DictionaryService
        connector = Mock()
        connector.database = "test_db"
        service = DictionaryService(connector)

        mgr_instance = Mock()
        mgr_instance.backup_database.side_effect = RuntimeError("disk full")

        with patch("app.services.basex_backup_manager.BaseXBackupManager",
                   return_value=mgr_instance):
            with pytest.raises(DatabaseError, match="safety backup FAILED"):
                service._safety_backup_for_replace("test backup")

    def test_backup_success_returns_file_path(self):
        """Successful backup returns the backup file path."""
        from app.services.dictionary_service import DictionaryService
        connector = Mock()
        connector.database = "test_db"
        service = DictionaryService(connector)

        mgr_instance = Mock()
        mgr_instance.backup_database.return_value = {
            "file_path": "/backups/test_db_pre_import.lift"
        }

        with patch("app.services.basex_backup_manager.BaseXBackupManager",
                   return_value=mgr_instance):
            result = service._safety_backup_for_replace("test backup")

        assert result == "/backups/test_db_pre_import.lift"
        mgr_instance.backup_database.assert_called_once_with(
            "test_db", backup_type="manual", description="test backup"
        )


# ---------------------------------------------------------------------------
# A5: import_lift wiring — backup runs before the destructive replace
# ---------------------------------------------------------------------------

class TestImportLiftReplaceWiringA5:

    def test_replace_mode_backs_up_before_replacing(self):
        """import_lift(mode='replace') must invoke the safety backup
        BEFORE the destructive _import_lift_replace."""
        service, connector = _make_service()
        order = []

        with patch.object(service, "_safety_backup_for_replace",
                          side_effect=lambda desc: order.append("backup")
                          or "/backups/pre.lift"), \
             patch.object(service, "_import_lift_replace",
                          side_effect=lambda path, ranges_path=None:
                          order.append("replace") or 7):
            count = service.import_lift("/test/path.lift", mode="replace")

        assert count == 7
        assert order == ["backup", "replace"]

    def test_failed_backup_aborts_replace(self):
        """If the safety backup fails, the replace must NOT run and the
        DatabaseError must propagate."""
        service, connector = _make_service()

        with patch.object(service, "_safety_backup_for_replace",
                          side_effect=DatabaseError(
                              "Aborting replace import: safety backup FAILED (disk full); "
                              "database was NOT modified")), \
             patch.object(service, "_import_lift_replace") as replace_mock:
            with pytest.raises(DatabaseError, match="safety backup FAILED"):
                service.import_lift("/test/path.lift", mode="replace")

        replace_mock.assert_not_called()

    def test_merge_mode_does_not_back_up(self):
        """Merge mode is non-destructive at the DB level and must not
        trigger the replace-only safety backup."""
        service, connector = _make_service()

        with patch.object(service, "_safety_backup_for_replace") as backup_mock, \
             patch.object(service, "_import_lift_merge", return_value=3):
            count = service.import_lift("/test/path.lift", mode="merge")

        assert count == 3
        backup_mock.assert_not_called()