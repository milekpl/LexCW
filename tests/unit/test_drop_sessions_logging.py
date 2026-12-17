import os
import tempfile
import logging
import time

import pytest

import app.services.dictionary_service as dictionary_service
from app.services.dictionary_service import DictionaryService


@pytest.fixture(autouse=True)
def _no_real_safety_backup(monkeypatch):
    """Unit tests must never touch the real BaseX backup path.

    import_lift(mode='replace') runs the A5 service-layer safety backup,
    which would otherwise construct a real BaseXBackupManager and try to
    export the production 'dictionary' database — racing under
    pytest-xdist (same-second .part filenames collide) and polluting
    instance/backups with fail sidecars.
    """
    monkeypatch.setattr(DictionaryService, "_safety_backup_for_replace",
                        lambda self, description: None)


class _RecordingNoSleepTime:
    """Stand-in for the stdlib ``time`` module inside ``dictionary_service``.

    ``_drop_db_with_retry`` sleeps for the backoff duration (1s, 2s, 4s,
    8s, …) after every locked-database failure; a DROP that always fails
    burns the full retry budget (~40s wall clock) per test.  Sleeping
    here is a no-op that records the call; the retry logic itself is
    unchanged.  Any other attribute (``time.time`` etc.) delegates to
    the real module.
    """

    def __init__(self):
        self.sleeps = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)

    def __getattr__(self, name):
        return getattr(time, name)


@pytest.fixture(autouse=True)
def fast_retry_backoff(monkeypatch):
    """Zero out retry backoff sleeps for every test in this module."""
    fake_time = _RecordingNoSleepTime()
    monkeypatch.setattr(dictionary_service, 'time', fake_time)
    return fake_time


class FakeAdminWithSessions:
    def __init__(self, host, port, username, password, database=None):
        self.calls = []
        self.drop_calls = 0

    def connect(self):
        return True

    def disconnect(self):
        return True

    def execute_command(self, command: str) -> str:
        self.calls.append(command)
        if command.startswith('LIST'):
            return 'dictionary\n'
        if command.startswith('DROP DB '):
            self.drop_calls += 1
            raise Exception("Command execution failed: Database 'dictionary' is opened by another process.")
        if command == 'SHOW SESSIONS':
            # Return a fake session listing
            return '  id: 1234 user: admin host: 127.0.0.1 db: dictionary\n'
        return ''


class DummyMainConnector:
    def __init__(self):
        self.database = 'dictionary'
        self.host = 'localhost'
        self.port = 1984
        self.username = 'admin'
        self.password = 'admin'

    def connect(self):
        pass

    def disconnect(self):
        pass

    def is_connected(self):
        return True

    def execute_query(self, query: str) -> str:
        return '1'

    def execute_command(self, command: str) -> str:
        return ''


def test_drop_logs_sessions(monkeypatch, caplog, tmp_path):
    import pytest
    os.environ['TESTING'] = 'true'
    caplog.set_level(logging.WARNING)

    # Prepare a minimal lift file
    lift_file = tmp_path / 'data.lift'
    lift_file.write_text('<lift><entry id="e1"/></lift>')

    # The constructor signature of BaseXConnector expects host, port, username, password
    fake_admin = FakeAdminWithSessions('localhost', 1984, 'admin', 'admin')
    dummy_main = DummyMainConnector()
    svc = DictionaryService(dummy_main)

    # Patch BaseXConnector to our fake admin factory
    monkeypatch.setattr('app.services.dictionary_service.BaseXConnector', lambda **kwargs: fake_admin)

    with pytest.raises(Exception):
        svc.import_lift(str(lift_file), mode='replace')

    # Verify that SHOW SESSIONS was attempted and logged
    assert any('SHOW SESSIONS' in c for c in fake_admin.calls)
    assert any('Found sessions' in rec.message for rec in caplog.records)