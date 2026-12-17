"""
BaseX database connector with connection pooling.
Enables concurrent queries while serializing operations per-session.
"""

import logging
import threading
import os
import queue
from typing import Any, Optional, Dict, List
from contextlib import contextmanager
from tenacity import retry, stop_after_attempt, retry_if_exception_type, RetryError

try:
    from BaseXClient.BaseXClient import Session as BaseXSession
except ImportError:
    logging.warning("BaseXClient not found. BaseX connector will not work.")
    BaseXSession = None

from app.utils.exceptions import DatabaseError


class _BaseXConnection:
    """Wraps a raw BaseX session with per-connection state."""

    __slots__ = ('session', 'current_db', 'logger')

    def __init__(self, host: str, port: int, username: str, password: str):
        self.session = BaseXSession(host, port, username, password) if BaseXSession else None
        self.current_db: Optional[str] = None
        self.logger = logging.getLogger(__name__)

    def ensure_db(self, db_name: Optional[str]) -> None:
        if db_name and db_name != self.current_db:
            self.session.execute(f"OPEN {db_name}")
            self.current_db = db_name

    def close(self) -> None:
        if self.session:
            try:
                self.session.close()
            except Exception:
                pass
            self.session = None
            self.current_db = None


class BaseXConnector:
    """
    Thread-safe BaseX connector with connection pooling.

    Maintains a pool of TCP connections to BaseX, allowing concurrent
    read operations. Each connection is used by at most one thread at a time.

    Attributes:
        host: Hostname of the BaseX server.
        port: Port number of the BaseX server.
        username: Username for authentication.
        password: Password for authentication.
        database: Name of the database to use.
    """

    def __init__(self, host: str, port: int, username: str, password: str,
                 database: Optional[str] = None, pool_size: int = 4):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self._base_database = database
        self.logger = logging.getLogger(__name__)

        self._pool: queue.Queue = queue.Queue()
        self._max_pool = pool_size
        self._semaphore = threading.BoundedSemaphore(pool_size)
        self._created = 0

    # ---- Database name resolution ----

    @property
    def database(self) -> Optional[str]:
        test_db = os.environ.get('TEST_DB_NAME')
        if test_db:
            return test_db
        return self._base_database

    @database.setter
    def database(self, value: Optional[str]):
        self._base_database = value

    # ---- Connection lifecycle ----

    def _make_connection(self) -> _BaseXConnection:
        if BaseXSession is None:
            raise DatabaseError("BaseXClient module not found")
        conn = _BaseXConnection(self.host, self.port, self.username, self.password)
        if self.database:
            if self._is_test_mode() and not self._is_safe_database_name(self.database):
                raise DatabaseError(
                    f"Refusing to connect to potentially unsafe database in test mode: {self.database}"
                )
            try:
                conn.session.execute(f"OPEN {self.database}")
                conn.current_db = self.database
                self.logger.info(f"Opened BaseX database: {self.database}")
            except Exception as open_error:
                if "not found" in str(open_error).lower() or "unknown database" in str(open_error).lower():
                    self.logger.info(f"Database '{self.database}' not found, creating empty database")
                    conn.session.execute(f"CREATE DB {self.database}")
                    conn.current_db = self.database
                else:
                    conn.close()
                    raise
        else:
            self.logger.info("No BaseX database configured for this connector")
        self.logger.debug(
            f"Connected to BaseX server at {self.host}:{self.port} (database: {self.database})"
        )
        return conn

    def _acquire(self, timeout: float = 30) -> _BaseXConnection:
        """Get a connection from the pool. Creates a new one if under max."""
        # Use the timeout: a drained pool must raise, not block forever (a
        # leaked slot from a failed _make_connection below used to hang every
        # subsequent caller — the integration-suite freeze).
        if not self._semaphore.acquire(timeout=timeout):
            raise DatabaseError(
                f"Connection pool exhausted after {timeout}s "
                f"(max_pool={self._max_pool}, created={self._created})"
            )

        try:
            try:
                conn = self._pool.get_nowait()
                return conn
            except queue.Empty:
                pass

            conn = self._make_connection()
            self._created += 1
            return conn
        except Exception:
            # Never leak the semaphore slot: if connection creation fails
            # (e.g. transient BaseX errors), return the slot so the pool can
            # recover instead of draining one slot per failure forever.
            self._semaphore.release()
            raise

    def _release(self, conn: _BaseXConnection) -> None:
        self._pool.put(conn)
        self._semaphore.release()

    def _discard(self, conn: _BaseXConnection) -> None:
        # close() on a dead socket can itself raise; the pool slot must be
        # returned either way, otherwise repeated failures permanently leak
        # permits until the pool "exhausts".
        try:
            conn.close()
        except Exception:
            self.logger.debug("Error closing discarded connection", exc_info=True)
        finally:
            self._semaphore.release()

    def _run_with_retry(self, operation, error_context: str, max_attempts: int = 3):
        """Run *operation(conn)* with automatic retry on IOError/OSError.

        Uses tenacity decorator to handle retries on transient socket drops.
        On failure, the broken connection is discarded and a fresh one is
        acquired for the next attempt. Non-retryable exceptions fail immediately.

        Args:
            operation: Callable that takes a connection and performs an operation
            error_context: Description of the operation for logging
            max_attempts: Maximum number of attempts (used for logging, actual retry
                         controlled by decorator)

        Raises:
            DatabaseError: If all retry attempts fail
        """
        @retry(
            stop=stop_after_attempt(max_attempts),
            retry=retry_if_exception_type((IOError, OSError)),
        )
        def _op_with_retry():
            conn = None
            try:
                conn = self._acquire()
                result = operation(conn)
                self._release(conn)
                return result
            except (IOError, OSError) as e:
                # Log the transient error and discard the broken connection
                self.logger.warning(
                    "Session lost during %s: %s; discarding and retrying...",
                    error_context, e,
                )
                if conn is not None:
                    self._discard(conn)
                # Re-raise to trigger tenacity retry
                raise
            except Exception:
                # Non-retryable failure — release the connection
                if conn is not None:
                    self._release(conn)
                raise

        try:
            return _op_with_retry()
        except RetryError as e:
            # Wrap tenacity RetryError in DatabaseError for backwards compatibility
            last_exc = e.last_attempt.exception()
            raise DatabaseError(
                f"{error_context} failed after {max_attempts} attempts: {last_exc}"
            ) from e

    # ---- Compat shim: connect/disconnect for legacy callers ----

    def connect(self) -> bool:
        """Pre-warm the pool by creating one connection."""
        try:
            conn = self._acquire()
            self._release(conn)
            return True
        except Exception as e:
            self.logger.error(f"Failed to connect to BaseX: {e}")
            raise DatabaseError(f"Connection failed: {e}")

    def disconnect(self) -> None:
        """Close all pooled (idle) connections.

        Permit accounting: idle connections already returned their semaphore
        slot in _release(), so NOTHING is released here. Releasing again would
        over-release the BoundedSemaphore; worse, when another thread holds a
        slot the extra release silently succeeds (value returns to full) and
        the unrelated in-flight request's _release() then raises
        RuntimeError('Semaphore released too many times') — the sporadic
        'Failed to retrieve entry' / ERR_ABORTED e2e failures. disconnect() is
        also reachable from __del__, i.e. at arbitrary GC time.
        """
        n = 0
        while True:
            try:
                conn = self._pool.get_nowait()
                n += 1
                try:
                    conn.close()
                except Exception:
                    self.logger.debug(
                        "Error closing pooled connection during disconnect",
                        exc_info=True,
                    )
            except queue.Empty:
                break
        self._created = 0
        self.logger.debug(f"disconnect: closed {n} pooled connection(s)")

    def is_connected(self) -> bool:
        """Check if we have a live connection WITHOUT creating a new one."""
        try:
            conn = self._pool.get_nowait()
            alive = conn.session is not None
            self._pool.put(conn)
            return alive
        except queue.Empty:
            return False
        except Exception:
            return False

    # ---- XQuery execution (read) ----

    _RE_COLLECTION = None  # lazy import

    @staticmethod
    def _extract_collection_db(query: str) -> Optional[str]:
        import re
        m = re.search(r"collection\(\s*'([^']+)'\s*\)", query)
        if m:
            return m.group(1)
        return None

    def execute_query(self, query: str, db_name: str = None) -> str:
        """
        Execute an XQuery and return the result.

        Args:
            query: XQuery string to execute.
            db_name: Optional database name to execute query against.

        Returns:
            Query result as string.
        """
        conn = self._acquire()
        try:
            # Determine target database
            target_db = db_name
            if not target_db:
                try:
                    from flask import has_request_context, g
                    if has_request_context() and hasattr(g, 'project_db_name'):
                        target_db = g.project_db_name
                except ImportError:
                    pass
            if not target_db:
                target_db = self._extract_collection_db(query)
            if not target_db:
                target_db = self.database

            if target_db:
                conn.ensure_db(target_db)

            request_info = ''
            try:
                from flask import has_request_context, g, request
                if has_request_context():
                    request_info = f" [request_id={getattr(g, 'request_id', None)} path={request.path}]"
            except Exception:
                pass

            query_preview = query[:200] + '...' if len(query) > 200 else query
            self.logger.debug("BaseX query on DB '%s'%s: %s", conn.current_db, request_info, query_preview)

            clean_query = query
            if query.strip().lower().startswith('xquery '):
                clean_query = query.strip()[7:].strip()

            q = None
            try:
                q = conn.session.query(clean_query)
                result = q.execute()
                self.logger.debug(f"Query executed successfully: {query[:100]}...")
                return result
            except Exception as e:
                # Attempt DB substitution for test mode
                try:
                    ref_db = self._extract_collection_db(clean_query)
                    if ref_db:
                        env_db = os.environ.get('TEST_DB_NAME') or os.environ.get('BASEX_DATABASE')
                        if env_db and env_db != ref_db:
                            alt_query = clean_query.replace(
                                f"collection('{ref_db}')", f"collection('{env_db}')"
                            )
                            self.logger.warning(
                                f"Substituting collection('{ref_db}') -> collection('{env_db}')"
                            )
                            conn.ensure_db(env_db)
                            q = conn.session.query(alt_query)
                            result = q.execute()
                            self.logger.info("Query succeeded after DB substitution")
                            return result
                except Exception:
                    pass

                # The vendored BaseXClient raises plain IOError (== OSError in
                # py3) for BOTH socket-level failures AND server-reported query
                # errors (XQuery errors such as FODC0002 for a missing resource,
                # 'Access Denied.', failed commands). Classifying every IOError
                # as connection loss discarded a healthy connection — and paid a
                # reconnect + query retry — for each benign error. Use the
                # client's stable socket-failure markers instead (case-
                # insensitive; raw sendall errors surface as "[Errno 32] Broken
                # pipe" / "[Errno 104] Connection reset by peer" text).
                err_str = str(e).lower()
                _CONNECTION_LOST_MARKERS = (
                    "connection closed by server",
                    "socket error",
                    "broken pipe",
                    "connection reset",
                    "timed out",
                    "errno",
                )
                if any(marker in err_str for marker in _CONNECTION_LOST_MARKERS):
                    self.logger.warning("Connection lost, discarding...")
                    self._discard(conn)
                    # Detach the discarded connection: if the re-acquire below
                    # fails, the outer finally must NOT release it again
                    # (double release → BoundedSemaphore RuntimeError that can
                    # land on an unrelated in-flight request).
                    conn = None
                    conn = self._acquire()
                    if target_db:
                        conn.ensure_db(target_db)
                    q = conn.session.query(clean_query)
                    result = q.execute()
                    return result

                raise DatabaseError(f"Query execution failed: {e}\nQuery:\n{query}")
            finally:
                if q:
                    try:
                        q.close()
                    except Exception:
                        pass
        finally:
            if conn is not None:
                self._release(conn)

    def execute_lift_query(self, query: str, has_namespace: bool = False, db_name: str = None) -> str:
        if not query.strip().startswith('xquery'):
            query = f"xquery {query}"
        return self.execute_query(query, db_name=db_name)

    # ---- BaseX command execution ----

    def execute_command(self, command: str) -> str:
        # e2e tests can experience transient socket drops.
        # Retry with a fresh connection a few times before failing.
        def _op(conn):
            if conn.current_db is None and self.database:
                conn.ensure_db(self.database)
            try:
                result = conn.session.execute(command)
                self.logger.debug(f"Command executed successfully: {command}")
                return result
            except (IOError, OSError):
                raise  # let _run_with_retry handle retry
            except Exception as e:
                raise DatabaseError(f"Command execution failed: {e}")

        return self._run_with_retry(_op, "command")

    # ---- XQuery update execution ----

    def execute_update(self, query: str, db_name: str = None) -> None:
        # Retry transient socket drops during update execution.
        def _op(conn):
            q_text = query  # local copy — avoids closure rebinding issues
            target_db = db_name
            if not target_db:
                try:
                    from flask import has_request_context, g
                    if has_request_context() and hasattr(g, 'project_db_name'):
                        target_db = g.project_db_name
                except ImportError:
                    pass
            if not target_db:
                target_db = self._extract_collection_db(q_text)
            if not target_db:
                target_db = self.database

            if target_db:
                conn.ensure_db(target_db)

            # Substitute collection DB in test mode
            try:
                ref_db = self._extract_collection_db(q_text)
                if ref_db:
                    runtime_db = (
                        os.environ.get('TEST_DB_NAME')
                        or os.environ.get('BASEX_DATABASE')
                        or self.database
                    )
                    if runtime_db and ref_db != runtime_db:
                        q_text = q_text.replace(
                            f"collection('{ref_db}')",
                            f"collection('{runtime_db}')",
                        )
                        if conn.current_db != runtime_db:
                            conn.ensure_db(runtime_db)
            except Exception:
                pass

            clean_query = q_text
            if q_text.strip().lower().startswith('xquery '):
                clean_query = q_text.strip()[7:].strip()

            q = None
            try:
                q = conn.session.query(clean_query)
                q.execute()
                self.logger.debug(f"Update executed successfully: {q_text[:100]}...")
            except (IOError, OSError):
                raise  # let _run_with_retry handle retry
            except Exception as e:
                raise DatabaseError(f"Update execution failed: {e}\nQuery:\n{q_text}")
            finally:
                if q:
                    try:
                        q.close()
                    except Exception:
                        pass

        self._run_with_retry(_op, "update")

    # ---- Database management ----

    def add_resource(self, path: str, content: str, db_name: str = None) -> None:
        """Add a resource to the currently open database.

        Unlike ``execute_command('ADD ...')`` which instructs BaseX to read a
        file from its own filesystem, this method sends the content over the
        socket so it works regardless of whether BaseX shares a filesystem with
        the caller (e.g. when BaseX runs in a Docker container).

        Args:
            path:      Resource path / filename within the database.
            content:   Raw XML or text content to store.
            db_name:   If provided, ensure this database is open first.
        """
        def _op(conn):
            if db_name and conn.current_db != db_name:
                conn.ensure_db(db_name)
            conn.session.add(path, content)

        self._run_with_retry(_op, "add_resource")

    def create_database(self, db_name: str, content: str = "") -> None:
        try:
            command = f"CREATE DB {db_name}"
            if content:
                command += f" {content}"
            self.execute_command(command)
            self.logger.info(f"Database '{db_name}' created successfully")
        except Exception as e:
            raise DatabaseError(f"Failed to create database '{db_name}': {e}")

    def drop_database(self, db_name: str) -> None:
        try:
            self.execute_command(f"DROP DB {db_name}")
            self.logger.info(f"Database '{db_name}' dropped successfully")
        except Exception as e:
            raise DatabaseError(f"Failed to drop database '{db_name}': {e}")

    def close_database(self) -> None:
        conn = self._acquire()
        try:
            if conn.session:
                try:
                    conn.session.execute("CLOSE")
                    self.logger.debug(f"Closed database (previous: {conn.current_db})")
                except Exception as e:
                    self.logger.debug(f"Error while closing database: {e}")
                finally:
                    conn.current_db = None
        finally:
            self._release(conn)

    # ---- Context manager ----

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.disconnect()

    def __del__(self):
        if hasattr(self, '_pool'):
            self.disconnect()

    # ---- Diagnostics ----

    def get_status(self) -> Dict[str, Any]:
        return {
            'connected': self._created > 0,
            'pool_size': self._created,
            'max_pool': self._max_pool,
            'configured_database': self.database,
        }

    # ---- Safety checks (test mode) ----

    def _is_test_mode(self) -> bool:
        return os.environ.get('FLASK_CONFIG') == 'testing' or os.environ.get('TESTING') == 'true'

    def _is_safe_database_name(self, db_name: str) -> bool:
        if not db_name:
            return False
        if not db_name.startswith('test_'):
            return False
        protected_patterns = {'dictionary', 'production', 'backup', 'main', 'dev', 'staging'}
        db_name_lower = db_name.lower()
        for protected in protected_patterns:
            if protected in db_name_lower:
                return False
        return True

