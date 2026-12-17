#!/usr/bin/env bash
#
# clean-test-dbs.sh — Remove leftover test_* databases from a BaseX data directory.
#
# Why this exists:
#   Test runs normally clean up after themselves — the session-scoped
#   `unit_shared_basex_db` fixture and the isolated-connector fixture in
#   tests/conftest.py each DROP their database in a `finally` block. But an
#   interrupted run (Ctrl-C / kill) or a crash skips those `finally` blocks, so
#   test_* databases leak and accumulate over time (hundreds can pile up).
#   Run this script manually, after an interrupted test run, or as a CI/cron
#   step to sweep them.
#
# Safety:
#   - Only deletes entries whose name starts with "test_" (the test-DB naming
#     convention guarantees these are test databases).
#   - Never touches production databases (e.g. `dictionary`), `users.xml`,
#     `dictionary_test`, `dictionary123`, or `import_*` staging databases.
#   - Refuses to run unless the target directory looks like a BaseX data dir
#     (contains `users.xml`).
#   - Test databases from completed runs are not open by BaseX, so deleting
#     their directories is safe while the server runs; BaseX re-discovers
#     databases when it lists them. Run this when no tests are active.
#
# Usage:
#   scripts/clean-test-dbs.sh [options] [DATA_DIR]
#
# Options:
#   -n, --dry-run   List the test_* databases that would be removed; remove nothing.
#   -h, --help      Show this help.
#
# DATA_DIR:
#   BaseX data directory. Resolution order:
#     1. positional argument
#     2. $BASEX_DATA environment variable
#     3. $BASEX_HOME/data  (BASEX_HOME defaults to ~/basex, matching start-basex.sh)
#
# Examples:
#   scripts/clean-test-dbs.sh --dry-run          # preview
#   scripts/clean-test-dbs.sh                    # clean ~/basex/data
#   scripts/clean-test-dbs.sh /path/to/data      # clean a specific directory
#

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log_info()  { echo -e "${GREEN}[INFO]${NC} $1"; }
log_warn()  { echo -e "${YELLOW}[WARN]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1" >&2; }

usage() { sed -n '2,40p' "$0" | sed 's/^# \{0,1\}//'; }

DRY_RUN=0
DATA_DIR=""

for arg in "$@"; do
    case "$arg" in
        -n|--dry-run) DRY_RUN=1 ;;
        -h|--help)    usage; exit 0 ;;
        -*)           log_error "Unknown option: $arg"; usage; exit 1 ;;
        *)            DATA_DIR="$arg" ;;
    esac
done

# Resolve the data directory.
if [ -z "$DATA_DIR" ]; then
    DATA_DIR="${BASEX_DATA:-${BASEX_HOME:-"$HOME/basex"}/data}"
fi

if [ ! -d "$DATA_DIR" ]; then
    log_error "BaseX data directory not found: $DATA_DIR"
    log_error "Pass it as an argument, or set BASEX_DATA / BASEX_HOME."
    exit 1
fi

# Safety guard: confirm this looks like a BaseX data directory.
if [ ! -f "$DATA_DIR/users.xml" ]; then
    log_error "'$DATA_DIR' does not contain users.xml — this does not look like a BaseX data directory."
    log_error "Refusing to proceed. Pass the correct directory or set BASEX_DATA."
    exit 1
fi

cd "$DATA_DIR"

# Collect test_* database directories (names only, sorted, NUL-safe).
mapfile -t TEST_DBS < <(find . -maxdepth 1 -name 'test_*' -type d -printf '%f\n' 2>/dev/null | sort)
COUNT="${#TEST_DBS[@]}"

log_info "BaseX data dir: $DATA_DIR"

if [ "$COUNT" -eq 0 ]; then
    log_info "No test_* databases found — nothing to clean."
    exit 0
fi

log_info "Found $COUNT test_* database(s)."

if [ "$DRY_RUN" -eq 1 ]; then
    log_info "[dry-run] would remove:"
    printf '  %s\n' "${TEST_DBS[@]}"
    exit 0
fi

# Informational: is BaseX running? (Test DBs from finished runs are not open.)
if timeout 1 bash -c "echo >/dev/tcp/localhost/${BASEX_PORT:-1984}" 2>/dev/null; then
    log_warn "BaseX appears to be running on :${BASEX_PORT:-1984}. Test databases from"
    log_warn "completed runs are not open, so removal is safe. Run this when no tests are active."
fi

DELETED=0
FAILED=0
for db in "${TEST_DBS[@]}"; do
    # Explicit per-directory removal; never expand beyond a single test_* name.
    if rm -rf -- "./$db"; then
        DELETED=$((DELETED + 1))
    else
        FAILED=$((FAILED + 1))
        log_error "failed to remove: $db"
    fi
done

log_info "Removed $DELETED test database(s); $FAILED failed."
log_info "Remaining entries in $DATA_DIR: $(ls -1 | wc -l)"
if [ ! -d dictionary ]; then
    log_warn "note: no 'dictionary' directory here (was this the production data dir?)"
fi