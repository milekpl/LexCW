from __future__ import annotations
import json
from pathlib import Path
from app.services.basex_backup_manager import BaseXBackupManager


class FakeConnector:
    def __init__(self):
        self.database = None
        self._lock = None  # Add missing lock attribute

    def execute_command(self, cmd: str):
        # Simulate EXPORT command creating the indicated path
        if cmd.startswith('OPEN '):
            # set database name
            self.database = cmd.split(' ', 1)[1]
            return True
        if cmd.startswith('EXPORT '):
            # Real BaseX EXPORT writes each resource as a file INSIDE the
            # (pre-existing) target directory — simulate that faithfully.
            path_part = cmd[7:].strip()  # Remove 'EXPORT ' prefix
            # Remove quotes if present
            path = path_part.strip("'\"")
            p = Path(path)
            p.mkdir(parents=True, exist_ok=True)
            (p / 'simulated_resource.xml').write_text(
                '<?xml version="1.0"?><lift version="0.13"><entry id="test_entry">'
                '<lexical-unit><form lang="en"><text>test</text></form></lexical-unit>'
                '</entry></lift>',
                encoding='utf-8',
            )
            return True
        return True


def test_backup_writes_ranges_and_display_profiles(tmp_path):
    connector = FakeConnector()
    manager = BaseXBackupManager(connector, config_manager=None, backup_directory=str(tmp_path))

    backup = manager.backup_database(db_name='testdb', backup_type='manual', description='desc', include_media=False)
    # Confirm backup file exists
    file_path = Path(backup.file_path)
    assert file_path.exists()

    # Check ranges export (legacy .ranges.xml should exist)
    ranges_legacy = Path(str(file_path) + '.ranges.xml')
    assert ranges_legacy.exists()
    contents = ranges_legacy.read_text(encoding='utf-8')
    assert '<range' in contents
    assert '<range-element' in contents

    # Check display profiles default exists
    dp = Path(str(file_path) + '.display_profiles.json')
    assert dp.exists()
    dp_json = json.loads(dp.read_text(encoding='utf-8'))
    assert 'profiles' in dp_json and len(dp_json['profiles']) >= 1
"""
Unit tests for BaseXBackupManager.
"""

import os
import tempfile
import json
from pathlib import Path
from datetime import datetime
import pytest
from unittest.mock import Mock, MagicMock, patch, mock_open
from app.services.basex_backup_manager import BaseXBackupManager
from app.utils.exceptions import DatabaseError, ValidationError


class TestBaseXBackupManager:
    """Test BaseXBackupManager functionality."""
    
    def setup_method(self):
        """Set up test fixtures before each test method."""
        # Create a mock BaseX connector
        self.mock_basex_connector = Mock()
        
        # Create a temporary directory for backups
        self.temp_dir = tempfile.mkdtemp()
        
        self.backup_manager = BaseXBackupManager(
            basex_connector=self.mock_basex_connector,
            config_manager=None,
            backup_directory=self.temp_dir
        )
    
    def teardown_method(self):
        """Clean up after each test method."""
        # Clean up temporary directory
        import shutil
        shutil.rmtree(self.temp_dir, ignore_errors=True)
    
    def test_backup_database_success(self):
        """Test successful database backup."""
        # Mock the execute_command method to return success
        self.mock_basex_connector.execute_command.return_value = "Backup successful"

        db_name = 'test_db'
        backup = self.backup_manager.backup_database(db_name, 'full', 'Test backup')

        # Verify the backup was created
        assert backup.db_name == db_name
        assert backup.type == 'full'
        assert backup.description == 'Test backup'
        assert backup.status == 'completed'
        assert backup.file_path.endswith('.lift')
        assert backup.file_size > 0

        # Each backup call creates a NEW timestamped file (old files are never
        # silently reused/overwritten).
        files = [
            f for f in os.listdir(self.temp_dir)
            if f.startswith('test_db_backup_') and f.endswith('.lift')
        ]
        assert len(files) == 1, f"Expected exactly one new backup file, got {files}"

        # Verify the command was executed (may be called multiple times for ranges)
        self.mock_basex_connector.execute_command.assert_called()

        # display_name should prefer the description
        assert backup.to_dict().get('display_name') == 'Test backup'

        # Clean up the file
        for f in files:
            os.remove(os.path.join(self.temp_dir, f))
    
    def test_backup_database_failure(self):
        """Test database backup failure."""
        # Mock the execute_command method to raise an exception
        self.mock_basex_connector.execute_command.side_effect = DatabaseError("Backup failed")
        
        db_name = 'test_db'
        
        with pytest.raises(DatabaseError):
            self.backup_manager.backup_database(db_name, 'full', 'Test backup')
    
    def test_validate_backup_valid_file(self):
        """Test validating a valid backup file."""
        # Create a temporary valid backup file
        backup_file = os.path.join(self.temp_dir, 'valid_backup.lift')
        with open(backup_file, 'w', encoding='utf-8') as f:
            f.write('<lift version="0.13"><entry id="test"></entry></lift>')
        
        result = self.backup_manager.validate_backup(backup_file)
        
        assert result['is_valid_lift'] is True
        assert result['is_not_empty'] is True
        assert result['is_valid'] is True
        assert result['file_size'] > 0
    
    def test_validate_backup_invalid_file(self):
        """Test validating an invalid backup file."""
        # Create a temporary invalid backup file
        backup_file = os.path.join(self.temp_dir, 'invalid_backup.lift')
        with open(backup_file, 'w', encoding='utf-8') as f:
            f.write('invalid content')
        
        result = self.backup_manager.validate_backup(backup_file)
        
        assert result['is_valid_lift'] is False
        assert result['is_not_empty'] is True
        assert result['is_valid'] is False
    
    def test_validate_backup_nonexistent_file(self):
        """Test validating a non-existent backup file."""
        backup_file = os.path.join(self.temp_dir, 'nonexistent.lift')
        
        with pytest.raises(ValidationError):
            self.backup_manager.validate_backup(backup_file)
    
    def test_list_backups(self):
        """Test listing backups."""
        # Create some mock backup files
        backup_files = [
            'db1_backup_20250101_120000.lift',
            'db2_backup_20250101_130000.lift',
            'not_a_backup.xml',
            'another_db_backup_20250101_140000.lift'
        ]
        
        for filename in backup_files:
            file_path = os.path.join(self.temp_dir, filename)
            with open(file_path, 'w') as f:
                f.write('<lift></lift>')
        
        # List all backups
        backups = self.backup_manager.list_backups()
        assert len(backups) == 3  # Should exclude 'not_a_backup.xml'
        
        # List backups for a specific database
        db1_backups = self.backup_manager.list_backups('db1')
        assert len(db1_backups) == 1
        assert db1_backups[0]['db_name'] == 'db1'
        
        # List backups for another database
        db2_backups = self.backup_manager.list_backups('db2')
        assert len(db2_backups) == 1
        assert db2_backups[0]['db_name'] == 'db2'

    def test_list_skips_empty_files_without_meta(self):
        """Empty .lift files without metadata should be skipped."""
        # Create an empty lift file
        empty_file = os.path.join(self.temp_dir, 'skip_db_backup_20250101_000000.lift')
        open(empty_file, 'w').close()

        backups = self.backup_manager.list_backups()
        filenames = [b['filename'] for b in backups]
        assert 'skip_db_backup_20250101_000000.lift' not in filenames

    def test_delete_backup_removes_files_and_meta(self):
        """Deleting a backup should remove the file and its metadata."""
        filename = 'del_db_backup_20250101_000001.lift'
        file_path = os.path.join(self.temp_dir, filename)
        with open(file_path, 'w', encoding='utf-8') as f:
            f.write('<lift></lift>')

        meta = {
            'id': 'del_db_20250101_000001',
            'db_name': 'del_db',
            'description': 'to be deleted'
        }
        meta_path = file_path + '.meta.json'
        with open(meta_path, 'w', encoding='utf-8') as mf:
            json.dump(meta, mf)

        # Ensure it's listed
        backups = self.backup_manager.list_backups()
        assert any(b['filename'] == filename for b in backups)

        # Delete and verify
        backup_id = f"del_db_20250101_000001"
        assert self.backup_manager.delete_backup(backup_id) is True
        assert not os.path.exists(file_path)
        assert not os.path.exists(meta_path)

    def test_restore_applies_settings_and_profiles(self):
        """Restore should read settings and display profiles files and apply them."""
        self.mock_basex_connector.execute_command.return_value = "OK"

        # Create a mock backup file
        filename = 'restore_test_db_backup_20250101_121212.lift'
        file_path = os.path.join(self.temp_dir, filename)
        with open(file_path, 'w', encoding='utf-8') as f:
            f.write('<lift version="0.13"></lift>')

        # Add settings and display profiles
        settings = [{'project_name': 'Restore Project', 'source_language': {'code': 'xx', 'name': 'Xx'}}]
        with open(file_path + '.settings.json', 'w', encoding='utf-8') as sf:
            json.dump(settings, sf)

        dp = {'profiles': [{'name': 'Default'}]}
        with open(file_path + '.display_profiles.json', 'w', encoding='utf-8') as df:
            json.dump(dp, df)

        backup_id = 'restore_test_db_20250101_121212'

        # Ensure restore_database does not raise
        result = self.backup_manager.restore_database('restored_db', backup_id, file_path)
        assert result is True

    def test_restore_validation_rules_schema_enforced(self):
        """Restore should validate validation_rules.json and fail if schema invalid."""
        # create mock backup file
        filename = 'vr_db_backup_20250101_121212.lift'
        file_path = os.path.join(self.temp_dir, filename)
        with open(file_path, 'w', encoding='utf-8') as f:
            f.write('<lift version="0.13"></lift>')

        # Create an invalid validation_rules.json (invalid structure)
        with open(file_path + '.validation_rules.json', 'w', encoding='utf-8') as vf:
            vf.write('{ invalid json }')

        with pytest.raises(ValidationError):
            self.backup_manager.restore_database('restored_db', 'vr_db_20250101_121212', file_path)

    def test_backup_includes_media_when_enabled(self):
        """When include_media is True, uploads are copied into .media alongside backup."""
        self.mock_basex_connector.execute_command.return_value = "OK"

        # Create a mock uploads directory in a Flask app instance path by creating
        # a temporary directory and setting current_app.instance_path within an app context
        from flask import Flask, current_app
        instance_dir = Path(self.temp_dir) / 'instance'
        instance_dir.mkdir(parents=True, exist_ok=True)
        app = Flask(__name__, instance_path=str(instance_dir))
        with app.app_context():
            # instance_path is set on app creation
            pass

            uploads = instance_dir / 'uploads'
            uploads.mkdir(parents=True, exist_ok=True)
            # add a small media file
            media_file = uploads / 'image.jpg'
            media_file.write_text('fake image data')

            # Create a mock backup file so backup_database finds it
            backup_file = os.path.join(self.temp_dir, 'media_db_backup_20250101_120000.lift')
            with open(backup_file, 'w', encoding='utf-8') as f:
                f.write('<lift version="0.13"></lift>')

            # Call backup with include_media flag True
            backup = self.backup_manager.backup_database('media_db', 'manual', 'media test', include_media=True)

            # Check that .media directory exists next to the created backup file
            media_tgt = Path(backup.file_path + '.media')
            assert media_tgt.exists() and media_tgt.is_dir()
            assert (media_tgt / 'image.jpg').exists()


    def test_list_backups_with_metadata(self):
        """Test that metadata files are read and merged into list results."""
        # Create a mock backup file
        filename = 'meta_db_backup_20250101_150000.lift'
        file_path = os.path.join(self.temp_dir, filename)
        with open(file_path, 'w', encoding='utf-8') as f:
            f.write('<lift version="0.13"></lift>')

        # Create metadata file
        meta = {
            'id': 'meta_db_20250101_150000',
            'db_name': 'meta_db',
            'description': 'This is a description',
            'status': 'completed',
            'type': 'manual',
            'timestamp': '2025-01-01T15:00:00'
        }
        meta_path = file_path + '.meta.json'
        with open(meta_path, 'w', encoding='utf-8') as mf:
            json.dump(meta, mf)

        backups = self.backup_manager.list_backups()
        # Find our metadata backup
        found = [b for b in backups if b.get('filename') == filename]
        assert len(found) == 1
        b = found[0]
        assert b.get('description') == 'This is a description'
        assert b.get('status') == 'completed'
        assert b.get('type') == 'manual'
        # display_name should be present from metadata
        assert b.get('display_name') == 'This is a description'
    
    def test_restore_database_success(self):
        """Test successful database restore (atomic: temp DB import, probe, swap)."""
        # Create a mock backup file
        backup_file = os.path.join(self.temp_dir, 'restore_test.lift')
        with open(backup_file, 'w') as f:
            f.write('<lift version="0.13"><entry id="cat"/></lift>')
        # The restore file is resolved server-side from backup_id (fix 1):
        # provide the meta sidecar so get_backup_by_id can locate it.
        import json
        meta_path = os.path.join(self.temp_dir, 'restore_test.lift.meta.json')
        with open(meta_path, 'w') as f:
            json.dump({'id': 'backup_id123', 'db_name': 'test_db',
                       'file_path': backup_file, 'status': 'completed'}, f)

        db_name = 'test_db'
        result = self.backup_manager.restore_database(db_name, 'backup_id123', backup_file)

        assert result is True

        # The backup must be imported into a temporary database first...
        self.mock_basex_connector.create_database.assert_called()
        self.mock_basex_connector.add_resource.assert_called()
        # ...and verified queryable before the live DB is touched.
        self.mock_basex_connector.execute_query.assert_called()
        # Only then is the live DB dropped and the temp DB renamed into place.
        self.mock_basex_connector.execute_command.assert_any_call(f"DROP DB {db_name}")
        alter_calls = [
            c for c in self.mock_basex_connector.execute_command.call_args_list
            if 'ALTER DB' in str(c)
        ]
        assert alter_calls, "Expected an ALTER DB (temp -> live) call"

    def test_restore_database_failure(self):
        """Test database restore failure — a failed import must NOT drop the live DB."""
        # Make the import into the temp database fail
        self.mock_basex_connector.add_resource.side_effect = DatabaseError("Import failed")

        backup_file = os.path.join(self.temp_dir, 'restore_test.lift')
        with open(backup_file, 'w') as f:
            f.write('<lift version="0.13"><entry id="cat"/></lift>')
        import json
        meta_path = os.path.join(self.temp_dir, 'restore_test.lift.meta.json')
        with open(meta_path, 'w') as f:
            json.dump({'id': 'backup_id123', 'db_name': 'test_db',
                       'file_path': backup_file, 'status': 'completed'}, f)

        db_name = 'test_db'

        with pytest.raises(DatabaseError):
            self.backup_manager.restore_database(db_name, 'backup_id123', backup_file)

        # The live database must never have been dropped
        drop_calls = [
            c for c in self.mock_basex_connector.execute_command.call_args_list
            if f'DROP DB {db_name}' in str(c)
        ]
        assert not drop_calls, "Live DB was dropped even though the import failed"

    def test_restore_rejects_unknown_backup_id(self):
        """Fix 1: an unresolvable backup_id must be rejected before any file access."""
        from app.utils.exceptions import ValidationError
        with pytest.raises(ValidationError):
            self.backup_manager.restore_database(
                'test_db', 'does_not_exist', '/etc/passwd'
            )

    def test_restore_rejects_empty_backup_over_nonempty_live_db(self):
        """Fix 1: a backup with 0 entries must not wipe a non-empty live DB."""
        backup_file = os.path.join(self.temp_dir, 'empty_backup.lift')
        with open(backup_file, 'w') as f:
            f.write('<lift version="0.13"></lift>')
        import json
        meta_path = os.path.join(self.temp_dir, 'empty_backup.lift.meta.json')
        with open(meta_path, 'w') as f:
            json.dump({'id': 'empty123', 'db_name': 'test_db',
                       'file_path': backup_file, 'status': 'completed'}, f)

        # Probe returns 0 for the temp DB; live DB reports 5 entries.
        def query_side_effect(q, *a, **kw):
            if 'count' in q:
                return '0' if '_restore_' in q else '5'
            return 'ok'
        self.mock_basex_connector.execute_query.side_effect = query_side_effect

        with pytest.raises(DatabaseError, match='contains no'):
            self.backup_manager.restore_database('test_db', 'empty123')

        # The live DB must not have been dropped.
        drop_calls = [
            c for c in self.mock_basex_connector.execute_command.call_args_list
            if 'DROP DB test_db' in str(c)
        ]
        assert not drop_calls, "Live DB was dropped by an empty restore"

    def test_restore_allows_empty_backup_when_live_db_empty(self):
        """Fix 1: restoring a legitimately empty dictionary is still allowed."""
        backup_file = os.path.join(self.temp_dir, 'empty_backup2.lift')
        with open(backup_file, 'w') as f:
            f.write('<lift version="0.13"></lift>')
        import json
        meta_path = os.path.join(self.temp_dir, 'empty_backup2.lift.meta.json')
        with open(meta_path, 'w') as f:
            json.dump({'id': 'empty456', 'db_name': 'test_db',
                       'file_path': backup_file, 'status': 'completed'}, f)

        def query_side_effect(q, *a, **kw):
            if 'count' in q:
                return '0'
            return 'ok'
        self.mock_basex_connector.execute_query.side_effect = query_side_effect

        result = self.backup_manager.restore_database('test_db', 'empty456')
        assert result is True

    def test_restore_ignores_mismatched_client_path(self):
        """Fix 1: client-supplied path is ignored; server-resolved file wins."""
        backup_file = os.path.join(self.temp_dir, 'real_backup.lift')
        with open(backup_file, 'w') as f:
            f.write('<lift version="0.13"><entry id="cat"/></lift>')
        import json
        meta_path = os.path.join(self.temp_dir, 'real_backup.lift.meta.json')
        with open(meta_path, 'w') as f:
            json.dump({'id': 'real789', 'db_name': 'test_db',
                       'file_path': backup_file, 'status': 'completed'}, f)

        # Attacker-style path that does NOT match the resolved backup.
        evil = os.path.join(self.temp_dir, '..', 'evil.lift')
        result = self.backup_manager.restore_database(
            'test_db', 'real789', evil
        )
        assert result is True
        # The imported resource must be the real backup file, not the evil one.
        add_calls = self.mock_basex_connector.add_resource.call_args_list
        contents = [str(c) for c in add_calls]
        assert any('cat' in c for c in contents)

    def test_restore_rejects_multi_root_backup(self):
        """Old multi-root backup files must be rejected BEFORE anything is dropped."""
        # Simulate a pre-fix backup: several root elements concatenated.
        backup_file = os.path.join(self.temp_dir, 'old_backup.lift')
        with open(backup_file, 'w') as f:
            f.write('<lift version="0.13"><entry id="a"/></lift>'
                    '<lift-ranges><range id="x"/></lift-ranges>')

        with pytest.raises(ValidationError):
            self.backup_manager.restore_database('test_db', 'old_id', backup_file)

        # Nothing was created, dropped, or renamed.
        assert not self.mock_basex_connector.create_database.called
        assert not self.mock_basex_connector.execute_command.called
    
    def test_cleanup_old_backups(self):
        """Test cleaning up old backups."""
        # Create some mock backup files for a specific database
        db_name = 'test_db'
        for i in range(15):  # Create 15 backups
            timestamp = f'20250101_{100000 + i:06}'  # 10:00:00, 10:00:01, etc.
            backup_file = os.path.join(self.temp_dir, f'{db_name}_backup_{timestamp}.lift')
            with open(backup_file, 'w') as f:
                f.write('<lift></lift>')
        
        # Initially should have 15 backups
        all_backups = self.backup_manager.list_backups(db_name)
        assert len(all_backups) == 15
        
        # Keep only 5 backups
        deleted_count = self.backup_manager.cleanup_old_backups(db_name, keep_count=5)
        
        assert deleted_count == 10  # Should delete 10 old backups
        
        # Now should have only 5 backups
        remaining_backups = self.backup_manager.list_backups(db_name)
        assert len(remaining_backups) == 5

    def test_recover_orphaned_restore_databases_renames_back(self):
        """Orphaned <db>_restore_* DBs are renamed back when the live DB is absent."""
        self.mock_basex_connector.execute_query.return_value = (
            "dictionary mydb_restore_20250101_120000_abc123 notes"
        )

        recovered = self.backup_manager.recover_orphaned_restore_databases()

        assert recovered == ['mydb']
        self.mock_basex_connector.execute_command.assert_called_once_with(
            "ALTER DB mydb_restore_20250101_120000_abc123 mydb"
        )

    def test_recover_orphaned_restore_databases_keeps_when_live_exists(self):
        """When the live DB exists, the orphan is left untouched (no clobbering)."""
        self.mock_basex_connector.execute_query.return_value = (
            "mydb mydb_restore_20250101_120000_abc123"
        )

        recovered = self.backup_manager.recover_orphaned_restore_databases()

        assert recovered == []
        # Only the db:list query ran; no ALTER/DROP was issued
        for call in self.mock_basex_connector.execute_command.call_args_list:
            assert 'ALTER' not in str(call), f"Unexpected command: {call}"

    def test_recover_orphaned_restore_databases_ignores_unrelated_dbs(self):
        """Databases that are not restore temp names are never touched."""
        self.mock_basex_connector.execute_query.return_value = (
            "dictionary backup_20250101_120000 archive"
        )

        recovered = self.backup_manager.recover_orphaned_restore_databases()

        assert recovered == []
        assert not self.mock_basex_connector.execute_command.called

    # ------------------------------------------------------------------
    # Phase 1 (REMEDIATION_PLAN): A6 atomic writes, A7 failed-backup
    # records, A11 explicit parsed-timestamp ordering.
    # ------------------------------------------------------------------

    def test_backup_failure_persists_failed_record(self):
        """A7: a failed backup persists a visible 'failed' meta record."""
        self.mock_basex_connector.execute_command.side_effect = DatabaseError("Backup failed")

        with pytest.raises(DatabaseError):
            self.backup_manager.backup_database('test_db', 'full', 'Test backup')

        metas = list(Path(self.temp_dir).glob('*_fail*.lift.meta.json'))
        assert len(metas) == 1, f"Expected exactly one failed meta record, got {metas}"
        meta = json.loads(metas[0].read_text(encoding='utf-8'))
        assert meta['status'] == 'failed'
        assert meta['missing_file'] is True
        assert 'Backup failed' in meta['error']

        # A6: no partial/truncated artifact may remain on disk.
        leftovers = [p.name for p in Path(self.temp_dir).iterdir() if p.name.endswith('.part')]
        assert leftovers == []

        # The failed attempt shows up in listings (backup health visibility).
        listed = self.backup_manager.list_backups('test_db')
        failed_listed = [b for b in listed if b.get('status') == 'failed']
        assert len(failed_listed) == 1
        assert failed_listed[0].get('missing_file') is True
        assert failed_listed[0].get('is_valid') is False

    def test_restore_rejects_failed_backup_record(self):
        """A7: a status='failed' record can never be restored."""
        failed_file = os.path.join(self.temp_dir, 'some_backup.lift')
        meta_path = os.path.join(self.temp_dir, 'some_backup.lift.meta.json')
        with open(meta_path, 'w', encoding='utf-8') as f:
            json.dump({'id': 'failed_rec', 'db_name': 'test_db',
                       'file_path': failed_file, 'status': 'failed'}, f)

        with pytest.raises(ValidationError, match='FAILED'):
            self.backup_manager.restore_database('test_db', 'failed_rec', None)

    def test_backup_success_leaves_no_part_files(self):
        """A6: a successful backup leaves no temporary .part file behind."""
        self.mock_basex_connector.execute_command.return_value = "ok"
        self.backup_manager.backup_database('test_db', 'full', 'ok')
        assert not [p for p in Path(self.temp_dir).iterdir() if p.suffix == '.part']

    def test_backup_ts_key_parses_and_orders(self):
        """A11: parsed-timestamp ordering; missing/unparseable sorts oldest."""
        key = BaseXBackupManager._backup_ts_key
        assert key({'timestamp': '2025-01-10T10:00:00'}) == datetime(2025, 1, 10, 10, 0, 0)
        assert key({'timestamp': None}) == datetime.min
        assert key({}) == datetime.min
        assert key({'timestamp': 'not-a-date'}) == datetime.min
        entries = [
            {'timestamp': '2025-01-10T10:00:00'},
            {'timestamp': None},
            {'timestamp': '2024-06-01T00:00:00'},
        ]
        assert sorted(entries, key=key, reverse=True)[0]['timestamp'] == '2025-01-10T10:00:00'

    def test_cleanup_orders_by_parsed_timestamp_not_string(self):
        """A11: an entry whose timestamp is unparseable is pruned first, even
        though lexicographic string order would have kept it."""
        # Entry A: valid ISO timestamp; lexicographically SMALLER.
        a_lift = os.path.join(self.temp_dir, 'test_db_backup_20250110_100000.lift')
        with open(a_lift, 'w', encoding='utf-8') as f:
            f.write('<lift></lift>')
        with open(a_lift + '.meta.json', 'w', encoding='utf-8') as f:
            json.dump({'id': 'a', 'db_name': 'test_db', 'file_path': a_lift,
                       'status': 'completed', 'timestamp': '2025-01-10T10:00:00'}, f)

        # Entry B: INVALID (non-ISO) timestamp that is lexicographically
        # LARGER than A's ('2025/01/09...' > '2025-01-10...'). Old string
        # sort would keep B and delete A; parsed sort must do the opposite.
        b_lift = os.path.join(self.temp_dir, 'test_db_backup_20250109_100000.lift')
        with open(b_lift, 'w', encoding='utf-8') as f:
            f.write('<lift></lift>')
        with open(b_lift + '.meta.json', 'w', encoding='utf-8') as f:
            json.dump({'id': 'b', 'db_name': 'test_db', 'file_path': b_lift,
                       'status': 'completed', 'timestamp': '2025/01/09 09:00:00'}, f)

        deleted = self.backup_manager.cleanup_old_backups('test_db', keep_count=1)

        assert deleted == 1
        assert os.path.exists(a_lift)          # valid timestamp kept
        assert not os.path.exists(b_lift)      # unparseable timestamp pruned

    def test_cleanup_failed_records_do_not_count_toward_keep(self):
        """A7+A11: failed health records neither consume keep_count nor get
        pruned while recent."""
        for i in range(6):
            ts = f'2025010{i + 1}_100000'
            lift = os.path.join(self.temp_dir, f'test_db_backup_{ts}.lift')
            with open(lift, 'w', encoding='utf-8') as f:
                f.write('<lift></lift>')

        for i, (ts, day) in enumerate([('20250108_100000', 8), ('20250109_100000', 9)]):
            fail_id = f'test_db_backup_{ts}_fail{100 + i}'
            meta = {'id': fail_id, 'db_name': 'test_db',
                    'file_path': os.path.join(self.temp_dir, f'test_db_backup_{ts}.lift'),
                    'status': 'failed', 'missing_file': True,
                    'timestamp': f'2025-01-{day:02d}T10:00:00'}
            with open(os.path.join(self.temp_dir, f'{fail_id}.lift.meta.json'), 'w',
                      encoding='utf-8') as f:
                json.dump(meta, f)

        deleted = self.backup_manager.cleanup_old_backups('test_db', keep_count=5)

        assert deleted == 1  # only the oldest COMPLETED backup was deleted
        remaining = self.backup_manager.list_backups('test_db')
        assert len([b for b in remaining if b.get('status') == 'failed']) == 2
        assert len(remaining) == 7  # 5 kept completed + 2 failed records

    # ------------------------------------------------------------------
    # Phase 2 (REMEDIATION_PLAN): A14 path confinement for validate/info.
    # ------------------------------------------------------------------

    def test_validate_backup_rejects_path_outside_backup_directory(self):
        """A14: absolute and traversal paths outside the backup directory
        are rejected before any file access (no existence oracle)."""
        with pytest.raises(ValidationError, match='outside the backup directory'):
            self.backup_manager.validate_backup('/etc/passwd')

        traversal = os.path.join(self.temp_dir, '..', '..', 'etc', 'passwd')
        with pytest.raises(ValidationError, match='outside the backup directory'):
            self.backup_manager.validate_backup(traversal)

    def test_get_backup_info_rejects_path_outside_backup_directory(self):
        """A14: get_backup_info applies the same confinement."""
        with pytest.raises(ValidationError, match='outside the backup directory'):
            self.backup_manager.get_backup_info('/etc/shadow')
