#!/usr/bin/env python3
"""One-off purge of leaked test databases from a running BaseX server.

The session-startup sweeper (``tests/basex_test_utils.cleanup_stale_test_dbs``)
is deliberately budgeted (``TEST_DB_SWEEP_MAX_DROPS``, default 500/session) so
a large backlog can never block pytest startup. This script clears such a
backlog in one go: it drops every ``test_*`` database older than the age
threshold, INCLUDING the legacy/unparseable names (epoch-style
``test_<epoch>_<type>_<hex>``) the sweeper refuses to touch.

Guards (mirroring the sweeper, deliberately conservative):
  * only names starting with ``test_`` are eligible;
  * names containing a ``PROTECTED_DATABASES`` substring are never touched;
  * non-test databases (dictionary, lexicon, import_*, ...) are never touched;
  * databases NEWER than the age threshold survive (possibly a live session).

Usage:
    .venv/bin/python scripts/purge_leaked_test_dbs.py [--dry-run]
                                                      [--max-age-hours 12]
                                                      [--host localhost] [--port 1984]
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tests.test_db_safety_utils import PROTECTED_DATABASES  # noqa: E402

_EPOCH_RE = re.compile(r'^test_(\d{9,10})_')
_STAMP_RE = re.compile(r'^test_(\d{8})_(\d{4,6})_')


def parse_age_hours(name: str, now: datetime) -> float | None:
    """Age of a test DB in hours, or None if the name carries no usable date.

    Understands both generated formats:
      * ``test_YYYYMMDD_HHMM[_SS]_...``  (minute/second precision)
      * ``test_<unix-epoch>_...``        (legacy, second precision)
    """
    m = _STAMP_RE.match(name)
    if m:
        try:
            date_part, time_part = m.group(1), m.group(2)
            ts = datetime.strptime(
                f'{date_part[:4]}-{date_part[4:6]}-{date_part[6:8]} '
                f'{time_part[:2]}:{time_part[2:4]}:{(time_part + "00")[4:6]}',
                '%Y-%m-%d %H:%M:%S',
            )
            return (now - ts).total_seconds() / 3600.0
        except ValueError:
            return None
    m = _EPOCH_RE.match(name)
    if m:
        try:
            return (now - datetime.fromtimestamp(int(m.group(1)))).total_seconds() / 3600.0
        except (ValueError, OSError, OverflowError):
            return None
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--dry-run', action='store_true', help='report only; drop nothing')
    ap.add_argument('--max-age-hours', type=float, default=12.0,
                    help='only drop DBs older than this (default 12)')
    ap.add_argument('--host', default='localhost')
    ap.add_argument('--port', type=int, default=1984)
    ap.add_argument('--user', default='admin')
    ap.add_argument('--password', default='admin')
    ap.add_argument('--shards', type=int, default=1,
                    help='split eligible DBs across N processes (run in parallel)')
    ap.add_argument('--shard', type=int, default=0,
                    help='which shard index to process (with --shards)')
    args = ap.parse_args()

    from BaseXClient.BaseXClient import Session

    now = datetime.now()
    session = Session(args.host, args.port, args.user, args.password)
    try:
        names = session.execute('xquery db:list()').split()
        eligible, skipped_fresh, skipped_unparseable, skipped_protected = [], 0, 0, 0
        for name in names:
            if not name.startswith('test_'):
                continue
            if any(p in name.lower() for p in PROTECTED_DATABASES):
                skipped_protected += 1
                continue
            age = parse_age_hours(name, now)
            if age is None:
                skipped_unparseable += 1
                continue
            if age < args.max_age_hours:
                skipped_fresh += 1
                continue
            eligible.append(name)

        print(f'server dbs total      : {len(names)}')
        print(f'eligible for purge    : {len(eligible)}')
        print(f'skipped (fresh <{args.max_age_hours:g}h) : {skipped_fresh}')
        print(f'skipped (unparseable) : {skipped_unparseable}')
        print(f'skipped (protected)   : {skipped_protected}')
        if args.shards > 1:
            eligible = eligible[args.shard::args.shards]
            print(f'shard {args.shard}/{args.shards}: {len(eligible)} DBs')
        if args.dry_run:
            print('DRY RUN — nothing dropped.')
            return 0

        dropped = failed = 0
        t0 = time.time()
        for i, name in enumerate(eligible, 1):
            try:
                session.execute(f'DROP DB {name}')
                dropped += 1
            except Exception as exc:  # noqa: BLE001 — keep purging past failures
                failed += 1
                print(f'  drop failed: {name}: {exc}', flush=True)
            if i % 500 == 0:
                rate = i / max(time.time() - t0, 1e-9)
                print(f'  progress: {i}/{len(eligible)} ({rate:.0f}/s)', flush=True)
        print(f'purged {dropped} database(s), {failed} failure(s) '
              f'in {time.time() - t0:.1f}s')
        return 1 if failed and not dropped else 0
    finally:
        try:
            session.close()
        except Exception:  # noqa: BLE001
            pass


if __name__ == '__main__':
    raise SystemExit(main())