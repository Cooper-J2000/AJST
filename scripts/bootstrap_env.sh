#!/usr/bin/env bash
# ============================================================================
# Rebuilding the AJST runtime environment (P2-1)
#
# Usage:
# scripts/bootstrap_env.sh --dry-run # print the plan only, touching nothing
# scripts/bootstrap_env.sh <target env path> # really build (refused if the target exists)
# scripts/bootstrap_env.sh <target env path> --force # allow writing into an existing path
# scripts/bootstrap_env.sh <target env path> --venv # use venv instead of conda
#
# Does: build the env → install the full dependency set per requirements-lock.txt → verify in place
# (importing core dependencies + running the L1 acceptance tests; L1 touches no database and starts no service — the right tool for verifying an environment)
# Does not (a hint prints at the end; manual work needed): database creation and data import, SVO/pcigale filter curves,
# the dustmaps dust data, the two local editable packages, and systemd/port/password configuration.
#
# ⚠ Pitfalls this machine hit: conda 26.3.2's run/install plugins crash and silently fall back to base python,
# so use <env>/bin/python and <env>/bin/pip throughout, never through conda run.
# For the same reason this script never modifies existing environments — it only builds into a new path.
# ============================================================================
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
LOCK="$REPO/requirements-lock.txt"
DRY=0; FORCE=0; USE_VENV=0; TARGET=""; PYBASE=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --force)   FORCE=1 ;;
    --venv)    USE_VENV=1 ;;
    --python)  PYBASE="${2:-}"; shift ;;
    -h|--help) sed -n '2,20p' "${BASH_SOURCE[0]}"; exit 0 ;;
    -*)        echo "Unknown argument: $1" >&2; exit 2 ;;
    *)         TARGET="$1" ;;
  esac
  shift
done

[[ -f "$LOCK" ]] || { echo "Missing $LOCK" >&2; exit 2; }
if [[ -z "$TARGET" ]]; then
  if [[ $DRY -eq 1 ]]; then
    TARGET="$HOME/miniconda3/envs/ajst-rebuild" # dry-run: an example path for demonstration, nothing written
  else
    echo "A target env path must be specified (this script will not overwrite an existing environment)." >&2
    echo "Example: scripts/bootstrap_env.sh \$HOME/miniconda3/envs/ajst-rebuild" >&2
    exit 2
  fi
fi
if [[ -e "$TARGET" && $FORCE -eq 0 && $DRY -eq 0 ]]; then
  echo "Target already exists: $TARGET" >&2
  echo "Refusing to write (use a new path for a rebuild drill; to really overwrite, add --force)." >&2
  exit 2
fi

step() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

step "0/4 plan"
cat <<PLAN
  Repository $REPO
  The lock file $LOCK ($(grep -cE '^[A-Za-z]' "$LOCK") packages)
  The target env $TARGET
  Method $( [[ $USE_VENV -eq 1 ]] && echo "venv" || echo "conda -p" )
  The interpreter base ${PYBASE:-（默认取 python3 / conda 自带）}
PLAN
if [[ $DRY -eq 1 ]]; then
  step "dry-run: only printing the commands that would run; nothing changed"
  echo "conda create -y -p '$TARGET' python=3.12 # or python -m venv"
  echo "  '$TARGET/bin/pip' install -U pip"
  echo "  '$TARGET/bin/pip' install -r '$LOCK'"
  echo "  '$TARGET/bin/python' -c 'import flask, sqlalchemy, numpy, astropy, pcigale, ...'"
  echo "  AJST_PYTHON='$TARGET/bin/python' '$REPO/scripts/acceptance/run_all.sh' -k l1"
  exit 0
fi

step "1/4 build the env"
if [[ $USE_VENV -eq 1 ]]; then
  "${PYBASE:-python3}" -m venv "$TARGET"
else
  command -v conda >/dev/null || { echo "No conda; use --venv instead, or --python <Python 3.12 binary>" >&2; exit 2; }
  conda create -y -p "$TARGET" python=3.12
fi
PYT="$TARGET/bin/python"
[[ -x "$PYT" ]] || { echo "Failed to create env: $PYT does not exist" >&2; exit 1; }
"$PYT" -V

step "2/4 install dependencies (about $(( $(grep -cE '^[A-Za-z]' "$LOCK") )) packages; pcigale/astropy are large)"
"$TARGET/bin/pip" install -U pip
"$TARGET/bin/pip" install -r "$LOCK"

step "3/4 import self-check"
"$PYT" - <<'PY'
import importlib, sys
mods = ['flask', 'flask_cors', 'sqlalchemy', 'psycopg2', 'numpy', 'scipy', 'astropy',
        'dustmaps', 'dust_extinction', 'extinction', 'emcee', 'configobj', 'pcigale']
bad = []
for m in mods:
    try:
        importlib.import_module(m)
    except Exception as e:
        bad.append(f'{m}: {type(e).__name__}: {e}')
print(' modules that failed to import:', bad if bad else 'none')
sys.exit(1 if bad else 0)
PY

step "4/4 verify this environment with the L1 acceptance tests (no database, no service)"
AJST_PYTHON="$PYT" "$REPO/scripts/acceptance/run_all.sh" -k l1

step "What is still missing (untouched by this script; manual work)"
cat <<'TODO'
  · 数据库：建库 + 导入 catadata/ 数据（catadata/ 不在仓库里）
  · dustmaps 尘图数据：确认是否随包安装（当前 292MB 在 site-packages 内）；需要时 python -m dustmaps.fetch
  · SVO/pcigale 滤光片曲线：库可用后跑 scripts/fetch_svo_filters.py
  · 两个本地可编辑包（ajst_phot / photometry_ajst）：源码目录已不存在，生产代码不 import，无需安装
  · 运行配置：AJST_PYTHON / DATABASE_URL / AJST_SECRET_KEY / AJST_INGEST_TOKEN / PORT
    (written into ~/.config/systemd/user/ajst-catalog.service.d/override.conf, see AGENTS.md)
  · 验收：scripts/preflight.sh 退出码 0 才算这台机器可以开工
TODO
