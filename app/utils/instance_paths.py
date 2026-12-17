"""Resolve instance-relative paths consistently across the app.

Flask's ``instance_path`` is the single source of truth for runtime state
(backups, exports, uploads, ...). These helpers prevent CWD-relative paths
from silently writing into the wrong tree when the process is started from
a different directory, and redirect test runs to ``tests/instance`` so that
tests never pollute the production instance directory.

Redirection convention (mirrors ``app/__init__.py`` ``is_testing``):
``TESTING`` is on and ``E2E_TESTING`` is not → tests/instance/<sub>.
E2E runs keep the canonical instance directory (their databases are
isolated by name, and some flows intentionally exercise the real tree).
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional


def resolve_instance_subdir(sub: str, app=None, *, mkdir: bool = True) -> Path:
    """Resolve ``<instance_path>/<sub>``.

    Args:
        sub: Instance-relative subdirectory name (e.g. ``"backups"``).
        app: Explicit Flask app. Use this when building services inside
            ``create_app`` before an application context is active.
            When ``None``, the active ``current_app`` is used if there is
            one (e.g. during a request).
        mkdir: Create the directory (parents included) if missing.

    Returns:
        Resolved path. Without any app context the legacy CWD-relative
        ``instance/<sub>`` is returned, so scripts keep working.
    """
    if app is None:
        try:
            from flask import current_app, has_app_context

            if has_app_context():
                app = current_app._get_current_object()
        except Exception:  # pragma: no cover - flask import issues
            app = None

    if app is not None:
        base = Path(app.instance_path)
        if app.config.get("TESTING") and not app.config.get("E2E_TESTING"):
            # Repo root is the parent of the canonical instance directory;
            # tests get a self-contained instance tree under tests/.
            base = base.resolve().parent / "tests" / "instance"
        path = base / sub
    else:
        path = Path("instance") / sub

    if mkdir:
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    return path