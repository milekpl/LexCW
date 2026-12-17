#!/usr/bin/env bash
# Quick script to summarize integration test results

cd "$(dirname "$0")"

echo "Running integration tests (this may take a few minutes)..."
echo ""

source .venv/bin/activate 2>/dev/null || true

# NB: no `-m integration` marker filter — only ~180 of 228 integration files
# carry the marker, so filtering silently ran a subset of the suite.
python -m pytest tests/integration/ --tb=no -q 2>&1 | tail -5
