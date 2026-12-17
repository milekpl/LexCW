#!/usr/bin/env python3
"""Operational retention pruning for the backup directory.

Complements ``BaseXBackupManager.cleanup_old_backups`` (per-database,
count-based, in-app) with a directory-wide, age-based sweep suitable for
cron or manual housekeeping — including the legacy piles of ``test_*``
database backups.

Policy (per database):
  * the newest ``--keep-last`` backups are ALWAYS kept;
  * everything newer than ``--older-than-days`` is ALWAYS kept;
  * the rest (older than the cutoff AND beyond the keep-last window) is
    deleted, together with its ``.meta.json`` sidecar, ``.lift.media/``
    directory and any leftover ``.part`` temp files.

Safety rails:
  * DRY-RUN by default — pass ``--apply`` to actually delete.
  * Files modified within the last ``--recent-seconds`` (default 120) are
    never touched (a backup may be in flight).
  * Unparseable filenames fall back to mtime ordering and are grouped
    individually.

Usage:
    python scripts/prune_backups.py                  # dry run on instance/backups
    python scripts/prune_backups.py --apply          # delete per policy
    python scripts/prune_backups.py --directory tests/instance/backups --keep-last 5
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import datetime
from pathlib import Path

# {db_name}_backup_{YYYYMMDD_HHMMSS}.lift — same pattern the backup manager writes.
BACKUP_RE = re.compile(r"^(?P<db>.+)_backup_(?P<ts>\d{8}_\d{6})\.lift$")
TS_FMT = "%Y%m%d_%H%M%S"


def parse_args(argv=None):
    repo_root = Path(__file__).resolve().parent.parent
    p = argparse.ArgumentParser(description="Prune old backups (dry-run by default).")
    p.add_argument(
        "--directory",
        default=str(repo_root / "instance" / "backups"),
        help="Backup directory (default: <repo>/instance/backups).",
    )
    p.add_argument(
        "--keep-last",
        type=int,
        default=20,
        help="Number of newest backups per database to always keep (default: 20).",
    )
    p.add_argument(
        "--older-than-days",
        type=float,
        default=90,
        help="Backups newer than this many days are always kept (default: 90).",
    )
    p.add_argument(
        "--recent-seconds",
        type=float,
        default=120,
        help="Never touch files modified within this many seconds (default: 120).",
    )
    p.add_argument(
        "--apply",
        action="store_true",
        help="Actually delete; without this flag the run is a dry run.",
    )
    return p.parse_args(argv)


def backup_timestamp(path: Path):
    """Return (sortable_ts, age_seconds) for a backup file."""
    m = BACKUP_RE.match(path.name)
    if m:
        try:
            ts = datetime.strptime(m.group("ts"), TS_FMT)
            return ts, (datetime.now() - ts).total_seconds()
        except ValueError:
            pass
    mtime = path.stat().st_mtime
    return datetime.fromtimestamp(mtime), time.time() - mtime


def group_key(path: Path) -> str:
    m = BACKUP_RE.match(path.name)
    return m.group("db") if m else path.stem


def sidecars(base: Path):
    """Files/dirs belonging to a deleted backup ``base`` (…_backup_….lift)."""
    yield base.with_name(base.name + ".meta.json")
    media = base.with_name(base.name + ".media")
    if media.is_dir():
        yield media
    # Unique-suffix temp files from crashed attempts: <name>.<hex>.part
    for part in base.parent.glob(base.name + ".*.part"):
        yield part


def collect_candidates(directory: Path, keep_last: int, older_than_days: float,
                       recent_seconds: float):
    """Return (to_delete, kept_count, total_count, freed_bytes_estimate)."""
    now = time.time()
    files = sorted(
        (p for p in directory.iterdir() if BACKUP_RE.match(p.name)),
        key=lambda p: p.name,
    )
    groups: dict[str, list[Path]] = {}
    for p in files:
        groups.setdefault(group_key(p), []).append(p)

    cutoff_seconds = older_than_days * 86400
    to_delete: list[Path] = []
    kept = 0
    for db, paths in sorted(groups.items()):
        # Sort newest first by parsed timestamp (fallback mtime via backup_timestamp).
        paths_sorted = sorted(paths, key=lambda p: backup_timestamp(p)[0], reverse=True)
        for idx, p in enumerate(paths_sorted):
            ts, age = backup_timestamp(p)
            try:
                mtime_age = now - p.stat().st_mtime
            except OSError:
                mtime_age = 0
            if mtime_age < recent_seconds:
                kept += 1  # possibly in flight
                continue
            if idx < keep_last:
                kept += 1  # newest window per database
                continue
            if age <= cutoff_seconds:
                kept += 1  # inside the age window
                continue
            to_delete.append(p)
    return to_delete, kept, len(files)


def main(argv=None) -> int:
    args = parse_args(argv)
    directory = Path(args.directory)
    if not directory.is_dir():
        print(f"error: backup directory not found: {directory}", file=sys.stderr)
        return 2

    to_delete, kept, total = collect_candidates(
        directory, args.keep_last, args.older_than_days, args.recent_seconds
    )

    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"Directory : {directory}")
    print(f"Policy    : keep newest {args.keep_last}/db, keep everything "
          f"< {args.older_than_days:g} days old; skip files < {args.recent_seconds:g}s old")
    print(f"Mode      : {mode}")
    print(f"Backups   : {total} total, {kept} kept, {len(to_delete)} to delete")

    freed = 0
    if not to_delete:
        print("Nothing to delete.")
        return 0

    for p in to_delete:
        related = [s for s in sidecars(p) if s.exists()]
        size = p.stat().st_size + sum(
            s.stat().st_size for s in related if s.is_file()
        ) + sum(
            sum(f.stat().st_size for f in s.rglob("*") if f.is_file())
            for s in related if s.is_dir()
        )
        freed += size
        print(f"  {'DELETE' if args.apply else 'would delete'}: {p.name} "
              f"({size / 1e6:.1f} MB, +{len(related)} sidecar(s))")

    print(f"Freed: {freed / 1e6:.1f} MB" if args.apply
          else f"Would free: {freed / 1e6:.1f} MB — rerun with --apply to delete")
    return 0


if __name__ == "__main__":
    sys.exit(main())