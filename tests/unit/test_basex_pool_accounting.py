"""Regression tests for BaseX connection-pool semaphore accounting.

Root cause of the sporadic e2e failures ("Semaphore released too many
times" → DatabaseError → ERR_ABORTED / failed XHR assertions):

* ``disconnect()`` used to close *n* idle pooled connections and then
  release *n* semaphore slots a second time.  Idle connections already
  returned their slot in ``_release()``, so the extra releases either raised
  ``RuntimeError`` (BoundedSemaphore, when no slot was held) or — worse —
  silently over-released when another thread held a slot, and the innocent
  in-flight request's ``_release()`` then raised.  ``disconnect()`` is
  reachable from ``__del__``, i.e. at arbitrary GC time, which made the
  failures non-deterministic across unrelated requests.
* ``execute_query()``'s connection-loss branch discarded the dead
  connection and then re-acquired; if the re-acquire raised, the outer
  ``finally`` released the ALREADY-DISCARDED connection (double release).
* ``_discard()`` let ``conn.close()`` exceptions escape before returning the
  pool slot (permit leak → eventual "pool exhausted").

The tests use a REAL BoundedSemaphore (only ``_make_connection`` is mocked)
so the accounting itself is exercised.
"""

import queue
from unittest.mock import MagicMock, patch

import pytest

from app.database.basex_connector import BaseXConnector
from app.utils.exceptions import DatabaseError


def _connector(pool_size: int = 4) -> BaseXConnector:
    return BaseXConnector(
        'localhost', 1984, 'admin', 'admin', 'testdb', pool_size=pool_size
    )


def _mock_conn() -> MagicMock:
    conn = MagicMock(name='basex_conn')
    conn.current_db = 'testdb'
    return conn


class TestDisconnectAccounting:
    def test_disconnect_with_idle_pool_does_not_over_release(self):
        """Idle conns already returned their slot; disconnect must not
        release again (old code over-released → RuntimeError or silent
        corruption of the semaphore value)."""
        c = _connector(pool_size=4)
        conn = _mock_conn()
        with patch.object(c, '_make_connection', return_value=conn):
            got = c._acquire()
            assert got is conn
            c._release(conn)
            assert c._semaphore._value == 4

            # Old implementation raised RuntimeError here (value == initial
            # when the first release is attempted) or corrupted accounting.
            c.disconnect()

        assert c._semaphore._value == 4
        assert conn.close.call_count == 1
        assert c._pool.empty()

        # Connector remains fully usable afterwards.
        fresh = _mock_conn()
        with patch.object(c, '_make_connection', return_value=fresh):
            got = c._acquire()
            assert got is fresh
            c._release(fresh)
        assert c._semaphore._value == 4

    def test_disconnect_with_checked_out_conn_is_safe(self):
        """A conn held by another thread keeps its slot; disconnect must not
        touch it and must not raise (the old over-release landed on the
        holder's eventual _release() as RuntimeError)."""
        c = _connector(pool_size=4)
        held = _mock_conn()
        with patch.object(c, '_make_connection', return_value=held):
            c._acquire()  # slot held, pool empty
            c.disconnect()  # nothing idle to close, no releases
            assert c._semaphore._value == 3
            c._release(held)  # the innocent holder must not see an error
        assert c._semaphore._value == 4

    def test_disconnect_survives_close_error(self):
        c = _connector(pool_size=2)
        bad = _mock_conn()
        bad.close.side_effect = OSError('dead socket')
        # Idle pooled connections hold no semaphore slot (_release returns
        # both), so the pool state is: one conn, full semaphore.
        c._pool.put(bad)
        c.disconnect()  # must not raise
        assert c._semaphore._value == 2


class TestDiscardAccounting:
    def test_discard_returns_slot_even_if_close_raises(self):
        c = _connector(pool_size=2)
        conn = _mock_conn()
        conn.close.side_effect = OSError('dead socket')
        c._semaphore.acquire()  # simulate the checked-out state _discard expects
        c._discard(conn)  # old code let the OSError escape, leaking the slot
        assert c._semaphore._value == 2


class TestExecuteQueryConnectionLoss:
    def test_conn_loss_reacquire_failure_does_not_double_release(self):
        """If the dead connection is discarded and the re-acquire fails, the
        outer finally must NOT release the discarded connection again
        (old code: double release → RuntimeError masking the real error)."""
        c = _connector(pool_size=4)
        dead = _mock_conn()
        dead.session.query.return_value.execute.side_effect = IOError('Broken pipe')
        # Idle connection: in the pool, holding no permit (semaphore full).
        c._pool.put(dead)

        with patch.object(c, '_make_connection', side_effect=DatabaseError('server gone')):
            with pytest.raises(DatabaseError) as exc_info:
                c.execute_query('db:resources()')

        assert 'server gone' in str(exc_info.value)
        # Exactly one permit accounting error-free: pool empty, value full.
        assert c._semaphore._value == 4
        assert c._pool.empty()
        dead.close.assert_called_once()

    def test_conn_loss_reacquire_success_releases_new_conn_once(self):
        c = _connector(pool_size=4)
        dead = _mock_conn()
        dead.session.query.return_value.execute.side_effect = IOError('Broken pipe')
        c._pool.put(dead)

        fresh = _mock_conn()
        with patch.object(c, '_make_connection', return_value=fresh):
            result = c.execute_query('db:resources()')

        assert result is not None
        dead.close.assert_called_once()
        # New conn was released exactly once: pool holds it, value full.
        assert c._semaphore._value == 4
        assert c._pool.qsize() == 1