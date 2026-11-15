#!/usr/bin/env bash
# ============================================================================
# The AJST acceptance test entry
#
# Usage:
# scripts/acceptance/run_all.sh # run everything (currently L1)
# scripts/acceptance/run_all.sh -k zeropoint # pass through pytest arguments
#      scripts/acceptance/run_all.sh -v
#
# Interpreter resolution: the AJST_PYTHON environment variable → the systemd user unit's drop-in (*.service.d/override.conf)
# → fall back to python3 — always use <env>/bin/python directly, never rely on conda run
# (conda 26.3.2's plugin failure silently falls back to base python, missing dependencies).
#
# Exit codes: 0 = all pass; 1 = failures exist; 2 = environment problems (interpreter/pytest not found)
# ============================================================================
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"

PY="${AJST_PYTHON:-}"
if [[ -z "$PY" ]]; then
  for f in "$HOME"/.config/systemd/user/*.service.d/override.conf; do
    [[ -f "$f" ]] || continue
    PY="$(grep -oP 'AJST_PYTHON=\K\S+' "$f" 2>/dev/null | tail -1 | tr -d '"'"'"'')"
    [[ -n "$PY" ]] && break
  done
fi
PY="${PY:-python3}"

if [[ ! -x "$PY" ]]; then
  echo "No usable interpreter found: $PY" >&2
  echo "Set AJST_PYTHON=<conda env>/bin/python and retry" >&2
  exit 2
fi
if ! "$PY" -c 'import pytest' >/dev/null 2>&1; then
  echo "pytest is not installed in interpreter $PY: $PY -m pip install pytest" >&2
  exit 2
fi

echo "AJST acceptance tests $(date '+%Y-%m-%d %H:%M:%S')"
echo "Repository $REPO"
echo "Interpreter $PY"
echo

cd "$REPO"
"$PY" -m pytest tests/acceptance -q -p no:cacheprovider "$@"
rc=$?

echo
if [[ $rc -eq 0 ]]; then
  echo "All passed."
else
  echo "There are failures (exit code $rc) — do not commit yet; read the failure reasons first, then decide whether to change code or tests."
fi
exit $rc
