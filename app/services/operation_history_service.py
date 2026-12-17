"""
Service for persisting and retrieving comprehensive operation history for undo/redo functionality.
"""

import json
import logging
import os
import threading
import tempfile
from typing import List, Optional, Dict, Any, TYPE_CHECKING
from datetime import datetime
from app.models.merge_split_operations import MergeSplitOperation, SenseTransfer
from app.models.backup_models import OperationHistory as OperationHistoryModel

if TYPE_CHECKING:
    from app.services.event_bus import EventBus

logger = logging.getLogger(__name__)


class OperationHistoryService:
    """
    Enhanced service for persisting and retrieving comprehensive operation history
    supporting undo/redo functionality for all editor operations including create,
    update, delete, merge, and split operations on dictionary entries.
    """

    def __init__(self, history_file_path: str = 'instance/operation_history.json', max_history: int = 100, event_bus: Optional['EventBus'] = None):
        self.history_file_path = history_file_path
        self.max_history = max_history
        self.event_bus = event_bus
        self._history_cache = None
        self._file_lock = threading.RLock()
        self._ensure_history_file_exists()

        if event_bus:
            event_bus.on('entry_updated', self._on_entry_updated)

    def _ensure_history_file_exists(self):
        dir_path = os.path.dirname(self.history_file_path)
        if dir_path and not os.path.isdir(dir_path):
            os.makedirs(dir_path, exist_ok=True)
        if not os.path.exists(self.history_file_path):
            self._atomic_write({
                'operations': [],
                'transfers': [],
                'undo_stack': [],
                'redo_stack': []
            })

    def _atomic_write(self, data: dict) -> None:
        """Write JSON data atomically via temp file + rename."""
        dir_path = os.path.dirname(self.history_file_path) or '.'
        fd, tmp_path = tempfile.mkstemp(dir=dir_path, suffix='.tmp')
        try:
            with os.fdopen(fd, 'w') as tmp:
                json.dump(data, tmp, indent=4)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_path, self.history_file_path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def _on_entry_updated(self, data: Dict[str, Any]) -> None:
        """Handle entry_updated events from EventBus."""
        self.record_operation(
            operation_type='autosave',
            data=data,
            entry_id=data.get('entry_id'),
            user_id='autosave',  # System user for autosaves
            db_name=None,
            to_undo_stack=False,  # autosaves must not pollute the undo/redo stacks
        )

    def _load_from_disk(self):
        """Read history from disk once and populate the in-memory cache."""
        try:
            with open(self.history_file_path, 'r') as f:
                content = f.read().strip()
                if not content:
                    data = {}
                else:
                    data = json.loads(content)
        except (FileNotFoundError, json.JSONDecodeError):
            data = {}

        if isinstance(data, list):
            data = {'operations': data, 'transfers': [], 'undo_stack': [], 'redo_stack': []}

        for key in ['operations', 'transfers', 'undo_stack', 'redo_stack']:
            if key not in data:
                data[key] = []

        self._history_cache = data

    def _read_history(self):
        if self._history_cache is None:
            with self._file_lock:
                if self._history_cache is None:
                    self._load_from_disk()
        return self._history_cache

    def _write_history(self, data):
        self._history_cache = data
        self._atomic_write(data)

    def record_operation(self, operation_type: str, data: Dict[str, Any], entry_id: Optional[str] = None, user_id: Optional[str] = None, db_name: Optional[str] = None, to_undo_stack: bool = True):
        """
        Record an operation in the history for potential undo/redo.

        Args:
            operation_type: Type of operation ('create', 'update', 'delete', 'merge', 'split')
            data: Dictionary containing operation details needed for undo/redo.
                  For reversible operations this should contain full entry
                  snapshots — ``{'before': {...}, 'after': {...}}`` for updates,
                  ``{'after': {...}}`` for creates and ``{'before': {...}}`` for
                  deletes — so undo/redo can restore actual data.
            entry_id: ID of the affected entry (if applicable)
            user_id: ID of the user who performed the operation
            db_name: Name of the database where operation was performed
            to_undo_stack: If False, the operation is recorded in the history log
                  only and is NOT pushed onto the undo stack (used for autosaves
                  and other background events that must not be user-undoable).
        """
        with self._file_lock:
            history = self._read_history()

            # Create an OperationHistory model instance
            operation = OperationHistoryModel(
                type_=operation_type,
                data=json.dumps(data),
                entry_id=entry_id,
                user_id=user_id,
                db_name=db_name
            )

            # Add to operations list
            history['operations'].append(operation.to_dict())

            # Maintain history size limit
            if len(history['operations']) > self.max_history:
                history['operations'] = history['operations'][-self.max_history:]

            if to_undo_stack:
                # Add to undo stack
                history['undo_stack'].append(operation.to_dict())

                # Clear redo stack since we're adding a new operation
                history['redo_stack'] = []

            self._write_history(history)

        # Return the recorded operation
        return operation

    def record_merge_split_operation(self, operation: MergeSplitOperation):
        """
        Record a merge/split operation in the history (maintaining backward compatibility).
        """
        with self._file_lock:
            history = self._read_history()
            history['operations'].append({
                **operation.to_dict(),
                'type': f'merge_split_{operation.operation_type}'  # Add type for classification
            })
            self._write_history(history)

    # Backwards-compatible aliases for older callers/tests
    def save_operation(self, operation: MergeSplitOperation):
        """Alias for recording a merge/split operation (backwards compatibility)."""
        return self.record_merge_split_operation(operation)

    def record_transfer(self, transfer: SenseTransfer):
        """
        Record a sense transfer in the history (maintaining backward compatibility).
        """
        with self._file_lock:
            history = self._read_history()
            history['transfers'].append(transfer.to_dict())
            self._write_history(history)

    def save_transfer(self, transfer: SenseTransfer):
        """Alias for recording a sense transfer (backwards compatibility)."""
        return self.record_transfer(transfer)

    def undo_last_operation(self) -> Optional[Dict[str, Any]]:
        """
        Undo the last operation in the history.

        Returns:
            Dictionary containing undo information or None if no operations to undo
        """
        with self._file_lock:
            history = self._read_history()

            if not history['undo_stack']:
                return None

            # Move last operation from undo to redo stack
            last_operation = history['undo_stack'].pop()

            # Mark the operation as undone in the main operations list
            for op in history['operations']:
                if op['id'] == last_operation['id']:
                    op['status'] = 'undone'
                    op['timestamp_undone'] = datetime.utcnow().isoformat()

            history['redo_stack'].append(last_operation)

            # Update the status of the operation to indicate it was undone
            last_operation['status'] = 'undone'
            last_operation['timestamp_undone'] = datetime.utcnow().isoformat()

            self._write_history(history)

        return last_operation

    def redo_last_operation(self) -> Optional[Dict[str, Any]]:
        """
        Redo the last undone operation.

        Returns:
            Dictionary containing redo information or None if no operations to redo
        """
        with self._file_lock:
            history = self._read_history()

            if not history['redo_stack']:
                return None

            # Move last operation from redo to undo stack
            last_operation = history['redo_stack'].pop()

            # Mark the operation as redone in the main operations list
            for op in history['operations']:
                if op['id'] == last_operation['id']:
                    op['status'] = 'completed'  # Back to completed
                    if 'timestamp_undone' in op:
                        del op['timestamp_undone']

            history['undo_stack'].append(last_operation)

            # Update the status of the operation to indicate it was redone
            last_operation['status'] = 'completed'
            last_operation['timestamp_redone'] = datetime.utcnow().isoformat()

            self._write_history(history)

        return last_operation

    def get_operation_history(self, entry_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Get operation history, optionally filtered by entry ID.

        Args:
            entry_id: Optional entry ID to filter operations

        Returns:
            List of operation history entries
        """
        with self._file_lock:
            history = self._read_history()

        operations = history['operations']

        if entry_id:
            operations = [op for op in operations if op.get('entry_id') == entry_id]

        # Sort by timestamp, newest first
        operations.sort(key=lambda x: x.get('timestamp', ''), reverse=True)

        return operations

    def get_undo_stack(self) -> List[Dict[str, Any]]:
        """
        Get the undo stack (operations that can be undone).

        Returns:
            List of operations in the undo stack
        """
        with self._file_lock:
            history = self._read_history()
        return history['undo_stack']

    def get_redo_stack(self) -> List[Dict[str, Any]]:
        """
        Get the redo stack (operations that can be redone).

        Returns:
            List of operations in the redo stack
        """
        with self._file_lock:
            history = self._read_history()
        return history['redo_stack']

    def clear_history(self):
        """
        Clear all operation history and reset stacks.
        """
        with self._file_lock:
            self._history_cache = {
                'operations': [],
                'transfers': [],
                'undo_stack': [],
                'redo_stack': []
            }
            self._atomic_write(self._history_cache)

    def get_all_merge_split_operations(self) -> List[MergeSplitOperation]:
        """
        Get all merge/split operations (maintaining backward compatibility).
        """
        with self._file_lock:
            history = self._read_history()
        merge_split_ops = []
        for op in history['operations']:
            if op.get('type', '').startswith('merge_split_'):
                # Create a basic MergeSplitOperation from the stored data
                # Note: This is a best-effort approach since the original format may differ
                try:
                    # Extract the ID and pass it as id_ parameter
                    op_id = op.get('id')
                    merge_split_ops.append(MergeSplitOperation(
                        operation_type=op.get('operation_type', 'merge_split'),
                        source_id=op.get('source_id', ''),
                        target_id=op.get('target_id'),
                        id_=op_id,  # Pass ID with underscore as expected by BaseModel
                        **{k: v for k, v in op.items() if k not in ['operation_type', 'source_id', 'target_id', 'id', 'type']}
                    ))
                except (ValueError, TypeError, KeyError) as e:
                    # If there's a problem reconstructing the object, skip it
                    logger.debug(f"Skipping malformed merge/split operation: {e}")
                    continue
        return merge_split_ops

    # Backwards-compatible alias
    def get_all_operations(self) -> List[MergeSplitOperation]:
        """Alias for getting all merge/split operations (backwards compatibility)."""
        return self.get_all_merge_split_operations()

    def get_all_transfers(self) -> List[SenseTransfer]:
        """
        Get all sense transfers (maintaining backward compatibility).
        """
        with self._file_lock:
            history = self._read_history()
        # dict(t): keep the live history cache unmutated (from_dict is
        # non-mutating since the cache-poisoning fix; copy is belt-and-braces).
        return [SenseTransfer.from_dict(dict(t)) for t in history['transfers']]
