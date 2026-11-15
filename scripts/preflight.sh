#!/usr/bin/env bash
# ============================================================================
# AJST preflight
#
# Purpose: before any agent (Hermes / kimi-code / OpenCode / dsh) touches AJST,
# intercept "already-hit pitfalls" and "irreversible accidents" at the door. Read-only, no side effects, no network
# (except the local service health check).
#
# Each check corresponds to a real incident or hard convention (rationale in AGENTS.md and git log):
# 1. PGOPTIONS leaving a search_path behind → commands silently write into the review copy instead of production (actually hit)
# 2. .gitignore itself is not in git → inevitably missing on a new machine/new worktree,
# after which git add -A would commit all unpublished source data, backups, and GCN archives (irreversible)
# 3. conda 26.3.2's plugin failure → always use <env>/bin/python directly, never rely on conda run
# 4. The service may only bind 127.0.0.1 (a hard convention; do not change it back to 0.0.0.0)
# 5. No scheduled backups at all → backup freshness depends on someone watching
# 6. Deployment order: restart the service to run init_db's migration first, then run etl/backfill (reversed, it reports UndefinedColumn)
#
# Usage:
# scripts/preflight.sh # run in the repository
#      scripts/preflight.sh --repo /path/to/AJST_Transient_lc_Cata
# scripts/preflight.sh --quiet # print only WARN/FAIL and the summary
#
# Exit codes: 0 = no FAIL (judge WARNs yourself); 1 = FAILs exist, do not start work yet; 2 = usage error
# ============================================================================
set -uo pipefail

REPO=""
QUIET=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo)    REPO="${2:-}"; shift 2 ;;
    --repo=*)  REPO="${1#*=}"; shift ;;
    --quiet|-q) QUIET=1; shift ;;
    --help|-h) sed -n '3,24p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown argument: $1 (see --help for usage)" >&2; exit 2 ;;
  esac
done

if [[ -z "$REPO" ]]; then
  REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
fi
REPO="$(cd "$REPO" 2>/dev/null && pwd -P)" || { echo "Repository path does not exist" >&2; exit 2; }

PORT="${PORT:-27101}"
DBNAME="${AJST_DB:-ajst_catalog}"
DATA_DIR="${AJST_DATA_DIR:-$REPO/catadata}"

# Output
if [[ -t 1 ]]; then C_R=$'\033[31m'; C_G=$'\033[32m'; C_Y=$'\033[33m'; C_B=$'\033[1m'; C_0=$'\033[0m'
else C_R=""; C_G=""; C_Y=""; C_B=""; C_0=""; fi

FAILS=0; WARNS=0; SEC=""
pfx() { [[ $QUIET -eq 1 && -n "$SEC" ]] && printf '[%s] ' "$SEC"; }
section() { SEC="${1%%.*}"; [[ $QUIET -eq 1 ]] || printf '\n%s%s%s\n' "$C_B" "$1" "$C_0"; }
pass() { [[ $QUIET -eq 1 ]] || printf '  %s✓%s %-26s %s\n' "$C_G" "$C_0" "$1" "$2"; }
info() { [[ $QUIET -eq 1 ]] || printf '    %-26s %s\n' "$1" "$2"; }
warn() { WARNS=$((WARNS+1)); printf '  %s!%s %s%-26s %s\n' "$C_Y" "$C_0" "$(pfx)" "$1" "$2"; }
fail() { FAILS=$((FAILS+1)); printf '  %s✗%s %s%-26s %s\n' "$C_R" "$C_0" "$(pfx)" "$1" "$2"; }
note()  { printf '      %s→ %s%s\n' "$C_Y" "$1" "$C_0"; }
pnote() { [[ $QUIET -eq 1 ]] || note "$1"; }

printf '%sAJST preflight%s %s\n' "$C_B" "$C_0" "$(date '+%Y-%m-%d %H:%M:%S %Z')"
printf 'Repository %s\n' "$REPO"

# ============================================================================
section "1. Environment variable pollution (the top cause of writing to the wrong database)"
# ============================================================================
if [[ -n "${PGOPTIONS:-}" ]]; then
  fail "PGOPTIONS" "non-empty: $PGOPTIONS"
  note "The only known use is the temporary test with -c search_path=review,public; leftovers make later commands"
  note "silently write into the copy instead of production (actually hit). Fix: unset PGOPTIONS"
else
  pass "PGOPTIONS" "not set"
fi

if [[ -n "${DATABASE_URL:-}" ]] && [[ "$DATABASE_URL" != *"$DBNAME"* ]]; then
  fail "DATABASE_URL" "points to a non-$DBNAME database: ${DATABASE_URL%%\?*}"
  note "etl.py / the service would connect to another database. After confirming, unset DATABASE_URL (or use the .env value)"
else
  pass "DATABASE_URL" "${DATABASE_URL:+指向 $DBNAME}${DATABASE_URL:-未设置（走默认）}"
fi

if [[ -n "${AJST_DATA_DIR:-}" ]] && [[ "$(cd "$AJST_DATA_DIR" 2>/dev/null && pwd -P)" != "$(cd "$DATA_DIR" 2>/dev/null && pwd -P)" ]]; then
  warn "AJST_DATA_DIR" "=$AJST_DATA_DIR (inconsistent with the in-repository catadata)"
  note "Confirm this is the data directory you want, otherwise etl.py --dump would write elsewhere"
else
  pass "AJST_DATA_DIR" "not overridden (using the in-repository catadata/)"
fi

# ============================================================================
section "2. .gitignore guardrails (irreversible accidents)"
# ============================================================================
ROOT_GI="$REPO/.gitignore"
DATA_GI="$DATA_DIR/.gitignore"
if [[ ! -f "$ROOT_GI" ]]; then
  fail "Repository .gitignore" "does not exist!"
  note "It is itself not in git, so clones / new worktrees inevitably lack it."
  note "Consequence: git add -A would commit all unpublished source data, backups, and GCN archives to the public repository."
  note "Fix: rebuild per AGENTS.md §6 (the content can be copied from that section)"
else
  miss=()
  for p in 'catadata/' 'backend/fitting_store/' '*.log' 'AGENTS.local.md' '技术文档.md' 'docs/ops-history/' '.gitignore'; do
    grep -qxF -- "$p" "$ROOT_GI" || miss+=("$p")
  done
  if [[ ${#miss[@]} -gt 0 ]]; then
    fail "Repository .gitignore missing entries" "${miss[*]}"
  else
    pass "Repository .gitignore" "$(wc -l < "$ROOT_GI") lines, required entries complete"
  fi
fi

# Specific source names are never written in the script (no source information appears in a public repository): always read from the local list file.
# The list format = the verbatim patterns in catadata/.gitignore, one per line.
SENS_LIST="$DATA_DIR/.sensitive_sources"
if [[ ! -f "$DATA_GI" ]]; then
  fail "catadata/.gitignore" "does not exist!"
  note "Consequence: unpublished source data, backups, and gcn/archive would be committed (the unpublished sources are unreproducible)"
elif [[ ! -f "$SENS_LIST" ]]; then
  warn "The unpublished-source list" "missing: $SENS_LIST"
  note "That list is a local file listing line by line the exclusion patterns that must never enter the public repository (see AGENTS.local.md)"
else
  miss=()
  for p in 'gcn/archive/' 'backups/' '.gitignore'; do
    grep -qxF -- "$p" "$DATA_GI" || miss+=("$p")
  done
  while IFS= read -r pat; do
    [[ -z "$pat" || "$pat" == \#* ]] && continue
    grep -qxF -- "$pat" "$DATA_GI" || miss+=("$pat")
  done < "$SENS_LIST"
  NPAT="$(grep -cvE '^$|^#' "$SENS_LIST" || true)"
  if [[ ${#miss[@]} -gt 0 ]]; then
    fail "catadata/.gitignore missing entries" "${miss[*]}"
  else
    pass "catadata/.gitignore" "required entries + the local list's $NPAT patterns complete"
  fi
fi

# List-derived globs (taking only basenames as globs, for group 4's comparison of staged basenames; no source names in the script)
SENS_GLOBS=()
if [[ -f "$SENS_LIST" ]]; then
  while IFS= read -r pat; do
    [[ -z "$pat" || "$pat" == \#* ]] && continue
    pat="${pat%/}"; SENS_GLOBS+=("${pat##*/}")
  done < "$SENS_LIST"
fi

# Behavioral verification: having the files is not enough; check that git actually ignores them (-q silent, non-0 = not ignored)
if [[ -d "$REPO/.git" ]]; then
  notignored=()
  for p in 'AGENTS.local.md' '技术文档.md' 'docs/ops-history/x' 'catadata/x' 'backend/fitting_store/x' '.gitignore'; do
    git -C "$REPO" check-ignore -q -- "$p" 2>/dev/null || notignored+=("$p")
  done
  if [[ ${#notignored[@]} -gt 0 ]]; then
    fail "Ignore rules not in effect" "${notignored[*]}"
    note "The file has the corresponding line but git does not honor it (possibly added with -f or a negating rule exists)."
    note "Check: git -C \"$REPO\" check-ignore -v -- <path>"
  else
    pass "Ignore rules in effect" "5 key paths verified via git check-ignore"
  fi
fi

# ============================================================================
section "3. git status"
# ============================================================================
if ! git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1; then
  fail "git repository" "$REPO is not a git repository"
else
  BRANCH="$(git -C "$REPO" rev-parse --abbrev-ref HEAD 2>/dev/null)"
  if [[ "$BRANCH" == "HEAD" ]]; then
    warn "Branch" "detached HEAD (changes are easily lost)"
  else
    pass "Branch" "$BRANCH"
  fi
  info "HEAD" "$(git -C "$REPO" log -1 --format='%h %ad %s' --date=short)"

  if git -C "$REPO" rev-parse --verify -q origin/main >/dev/null; then
    read -r ah bh < <(git -C "$REPO" rev-list --left-right --count HEAD...origin/main 2>/dev/null || echo "? ?")
    if [[ "$ah" == "?" ]]; then
      info "vs origin/main" "cannot compare"
    elif [[ "$ah" == "0" && "$bh" == "0" ]]; then
      pass "vs origin/main" "in sync (0 ahead / 0 behind, based on the last fetch)"
    elif [[ "$bh" != "0" ]]; then
      warn "vs origin/main" "behind by $bh commits (run git pull --ff-only first)"
    else
      info "vs origin/main" "ahead by $ah commits (unpushed)"
    fi
  fi

  UNTRACKED="$(git -C "$REPO" status --porcelain --untracked-files=all | wc -l)"
  STAGED="$(git -C "$REPO" diff --cached --name-only | wc -l)"
  if [[ "$UNTRACKED" -gt 0 ]]; then
    warn "Uncommitted/untracked" "$UNTRACKED files"
    git -C "$REPO" status --porcelain --untracked-files=all | head -5 | sed 's/^/        /'
    [[ "$UNTRACKED" -gt 5 ]] && echo "…and $((UNTRACKED-5)) more"
  else
    pass "Uncommitted/untracked" "the working tree is clean"
  fi
  [[ "$STAGED" -gt 0 ]] && info "Staged" "$STAGED files"
fi

# ============================================================================
section "4. Dangerous staged content"
# ============================================================================
if git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1; then
  # Unpublished sources: compare staged files' basenames against globs derived from the local list (no source names in the script)
  if [[ ${#SENS_GLOBS[@]} -eq 0 ]]; then
    warn "Unpublished-source check" "the local list is missing or empty; skipping source-name-level checks"
  else
    SENSITIVE=""
    while IFS= read -r f; do
      [[ -z "$f" ]] && continue
      base="${f##*/}"
      for g in "${SENS_GLOBS[@]}"; do
        # shellcheck disable=SC2053
        if [[ "$base" == $g ]]; then SENSITIVE+="$f"$'\n'; break; fi
      done
    done < <(git -C "$REPO" diff --cached --name-only 2>/dev/null || true)
    if [[ -n "$SENSITIVE" ]]; then
      fail "Unpublished source data staged" "hits the local list ($SENS_LIST)"
      printf '%s' "$SENSITIVE" | sed 's/^/        /'
      note "Fix: git restore --staged <files> (these never enter the public repository)"
    else
      pass "Unpublished sources (per the local list)" "absent from the code repository's staging area"
    fi
  fi

  # The data repository: nothing excluded by catadata/.gitignore should appear in its staging area
  if [[ -d "$DATA_DIR/.git" ]]; then
    BAD=""
    while IFS= read -r f; do
      [[ -z "$f" ]] && continue
      git -C "$DATA_DIR" check-ignore -q --no-index -- "$f" 2>/dev/null && BAD+="$f"$'\n'
    done < <(git -C "$DATA_DIR" diff --cached --name-only 2>/dev/null || true)
    if [[ -n "$BAD" ]]; then
      fail "The data repository staged ignored files" ""
      printf '%s' "$BAD" | sed 's/^/        /'
      note "Fix: git -C catadata restore --staged <files>"
    else
      pass "The data repository's staging area" "no ignored files"
    fi
  fi

  CATA="$(git -C "$REPO" diff --cached --name-only | grep -E '^catadata/' || true)"
  if [[ -n "$CATA" ]]; then
    fail "catadata/ staged" ""
    echo "$CATA" | head -5 | sed 's/^/        /'
    note "catadata is a separate second repository and must not appear in the code repository's staging area"
  else
    pass "catadata/" "absent from the staging area"
  fi

  BIG="$(git -C "$REPO" diff --cached --numstat 2>/dev/null | awk '$1=="-" {print $3}' || true)"
  if [[ -n "$BIG" ]]; then
    warn "Staging area contains binary files" "$(echo "$BIG" | tr '\n' ' ')"
    note "Confirm these are not fitting_store / backups / images that strayed in"
  else
    pass "Staged file types" "no large binary files"
  fi
fi

# ============================================================================
section "5. The Python environment (bypassing the conda plugin failure)"
# ============================================================================
PY="${AJST_PYTHON:-}"
PY_SRC="the AJST_PYTHON environment variable"
if [[ -z "$PY" ]]; then
  DROPIN="$HOME/.config/systemd/user/ajst-catalog.service.d/override.conf"
  if [[ -f "$DROPIN" ]]; then
    PY="$(grep -oP 'AJST_PYTHON=\K\S+' "$DROPIN" 2>/dev/null | tail -1)"
    [[ -n "$PY" ]] && PY_SRC="the systemd drop-in's AJST_PYTHON"
  fi
fi
if [[ -z "$PY" ]] && [[ -f "$HOME/.config/ajst.env" ]]; then
  PY="$(grep -oP '^[[:space:]]*(export[[:space:]]+)?AJST_PYTHON=\K\S+' "$HOME/.config/ajst.env" 2>/dev/null | tail -1 | tr -d '"'"'"'')"
  [[ -n "$PY" ]] && PY_SRC="~/.config/ajst.env's AJST_PYTHON"
fi

if [[ -n "$PY" ]]; then
  if [[ -x "$PY" ]]; then
    pass "Interpreter" "$PY"
    info "Source" "$PY_SRC"
    if DEPS="$("$PY" -c 'import flask, sqlalchemy, psycopg2, astropy, numpy; print("ok")' 2>&1)"; then
      pass "Core dependencies" "flask / sqlalchemy / psycopg2 / astropy / numpy all import"
    else
      fail "Core dependencies" "imports failed"
      echo "$DEPS" | tail -3 | sed 's/^/        /'
      note "Note: conda run crashes and silently falls back to base python on this environment — always use it directly"
    fi
  else
    fail "Interpreter" "$PY does not exist or is not executable (source: $PY_SRC)"
    note "The environment and interpreter conventions are in AGENTS.md §7; this machine's concrete values (conda env, AJST_PYTHON) are in AGENTS.local.md"
  fi
else
  warn "Interpreter" "no AJST_PYTHON found (the environment variable unset, no systemd drop-in, no ajst.env)"
  note "For manual CLI runs specify explicitly: <conda env>/bin/python … (never rely on conda run)"
fi

# ============================================================================
section "6. Service and database"
# ============================================================================
ACTIVE="$(systemctl --user is-active ajst-catalog 2>/dev/null || true)"
if [[ "$ACTIVE" == "active" ]]; then
  pass "systemd service" "ajst-catalog active"
else
  warn "systemd service" "ajst-catalog ${ACTIVE:-unknown}"
  note "If this is intentional, ignore; otherwise systemctl --user restart ajst-catalog"
fi

BINDS="$(ss -ltn 2>/dev/null | awk -v p=":$PORT" '$4 ~ p {print $4}' | sort -u)"
if [[ -z "$BINDS" ]]; then
  info "Port $PORT" "not listening"
elif echo "$BINDS" | grep -qE '^(0\.0\.0\.0|\*|\[::\])'; then
  fail "Port $PORT binding" "$(echo "$BINDS" | tr '\n' ' ')"
  note "Hard convention: 127.0.0.1 only (AGENTS.md §7; do not remove this guardrail, do not change it back to 0.0.0.0)"
  note "For external reachability use ssh -L $PORT:127.0.0.1:$PORT"
else
  pass "Port $PORT binding" "$(echo "$BINDS" | tr '\n' ' ')（仅 loopback）"
fi

if [[ "$ACTIVE" == "active" ]]; then
  CODE="$(curl -s -o /dev/null -m 8 -w '%{http_code}' "http://127.0.0.1:$PORT/api/transients?limit=1" 2>/dev/null)"
  if [[ "$CODE" == "200" ]]; then
    pass "HTTP health" "GET /api/transients?limit=1 → 200"
  else
    fail "HTTP health" "returned $CODE (expected 200)"
    note "Check the logs: journalctl --user -u ajst-catalog -n 50 --no-pager"
  fi
fi

if ! command -v psql >/dev/null 2>&1; then
  info "psql" "not installed; skipping the direct database check"
else
  ROWSTATS="$(psql -d "$DBNAME" -tAc \
    "SELECT (SELECT count(*) FROM transients)||' / '||(SELECT count(*) FROM lightcurves)" 2>&1)"
  if [[ "$ROWSTATS" =~ ^[0-9]+\ /\ [0-9]+$ ]]; then
    T="${ROWSTATS%% *}"; L="${ROWSTATS##* }"
    if [[ "$T" -gt 0 && "$L" -gt 0 ]]; then
      pass "Database $DBNAME" "transients=$T lightcurves=$L"
      pnote "⚠ before anything touching etl / backfill / migration, pg_dump first to catadata/backups/"
    else
      fail "Database $DBNAME" "row counts are empty! transients=$T lightcurves=$L"
      note "Suspected wipe. Stop first and check the latest backup: ls -lt $DATA_DIR/backups/*.sql | head"
    fi
  else
    fail "Database $DBNAME" "connection/query failed"
    echo "$ROWSTATS" | tail -2 | sed 's/^/        /'
  fi
fi

# ============================================================================
section "7. Backups and disk"
# ============================================================================
NEWEST="$(find "$DATA_DIR/backups" -maxdepth 1 -name '*.sql*' -printf '%T@ %p\n' 2>/dev/null | sort -rn | head -1)"
NEWEST_TS="${NEWEST%% *}"
if [[ -z "$NEWEST" ]]; then
  warn "Database backups" "no .sql files at all in catadata/backups"
  note "No scheduled backups (empty crontab, no systemd timer). pg_dump manually before etl/migrations"
else
  AGE_D=$(( ( $(date +%s) - ${NEWEST_TS%%.*} ) / 86400 ))
  BNAME="$(basename "${NEWEST#* }")"
  if [[ "$AGE_D" -gt 14 ]]; then
    warn "Latest backup" "$BNAME (${AGE_D} days ago)"
    note "All backups on the same disk, no offsite copy; the unreproducible unpublished source data is in there too"
  else
    pass "Latest backup" "$BNAME (${AGE_D} days ago)"
  fi
  info "Backup directory" "$(du -sh "$DATA_DIR/backups" 2>/dev/null | cut -f1) / $(ls -1 "$DATA_DIR/backups"/*.sql 2>/dev/null | wc -l) files"
fi

USE_PCT="$(df -P / | awk 'NR==2{gsub("%","",$5); print $5}')"
if [[ -n "$USE_PCT" && "$USE_PCT" -gt 85 ]]; then
  warn "Root partition usage" "${USE_PCT}%"
else
  pass "Root partition usage" "${USE_PCT}%"
fi

# ============================================================================
section "8. Commit-message scope distribution (informational; grounds for the unified commit convention)"
# ============================================================================
if [[ $QUIET -eq 0 ]] && git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1; then
  git -C "$REPO" log -50 --format='%s' \
    | sed -E 's/^([a-z0-9+_-]+):.*/\1/' \
    | grep -E '^[a-z0-9+_-]+$' | sort | uniq -c | sort -rn | head -10 \
    | awk '{printf "        %-14s %s\n", $2, $1}'
fi

# ============================================================================
section "9. The commit convention (informational; the spec is docs/COMMIT-CONVENTION.md)"
# ============================================================================
if [[ $QUIET -eq 0 ]] && git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1; then
  if git -C "$REPO" rev-parse --verify -q origin/main >/dev/null 2>&1; then
    RANGE='origin/main..HEAD'
  else
    RANGE='-10'
  fi
  UNPUSHED="$(git -C "$REPO" log $RANGE --format='%s' 2>/dev/null || true)"
  NUNP="$(printf '%s\n' "$UNPUSHED" | grep -c . || true)"
  if [[ "$NUNP" -eq 0 ]]; then
    info "Unpushed commits" "0 — no commit convention to check"
  else
    SCOPES='core|api|ui|data|etl|sedfit|hostfit|fitting|spectra|filters|extinction|scripts|tests|docs'
    VNEED="$(printf '%s\n' "$UNPUSHED" | grep -vE '^(docs|scripts):' || true)"
    NVNEED="$(printf '%s\n' "$VNEED" | grep -c . || true)"
    NOVER="$(printf '%s\n' "$VNEED" | grep -vcE '[（(]v[0-9]+\.[0-9]+[）)]' || true)"
    BADSC="$(printf '%s\n' "$UNPUSHED" | grep -vEc "^($SCOPES):" || true)"
    NOAGT="$(git -C "$REPO" log $RANGE --format='%(trailers:key=Agent,valueonly)' 2>/dev/null | grep -c . || true)"
    info "Unpushed commits" "$NUNP commits"
    if [[ "$NVNEED" -eq 0 ]]; then
      info "Version tags (vX.YZ)" "no feature commits in this batch (docs/scripts are exempt from version tags)"
    elif [[ "$NOVER" -eq 0 ]]; then
      pass "Version tags (vX.YZ)" "all $NVNEED code-domain commits carry one"
    else
      # The version number is a "release batch" concept; a machine cannot judge whether a commit belongs to a batch → recorded only, no warning
      info "Version tags (vX.YZ)" "$NOVER/$NVNEED code-domain commits lack one (only release batches need them)"
    fi
    if [[ "$BADSC" -eq 0 ]]; then
      pass "Scope prefixes" "all within the spec's set"
    else
      warn "Scope prefixes" "$BADSC/$NUNP outside the spec's set"
      note "The spec's set: $SCOPES (see docs/COMMIT-CONVENTION.md)"
    fi
    if [[ "$NOAGT" -gt 0 ]]; then
      info "Agent trailer" "$NOAGT/$NUNP carry one (optional)"
    fi
  fi
fi

# ============================================================================
# ============================================================================
section "10. Database↔file consistency (read-only)"
# ============================================================================
CHK="$REPO/scripts/check_db_file_sync.py"
if [[ ! -f "$CHK" ]]; then
  info "Consistency check" "scripts/check_db_file_sync.py missing"
elif [[ -z "$PY" || ! -x "$PY" ]]; then
  info "Consistency check" "no interpreter resolved; skipped (see group 5)"
else
  RC=0
  OUT="$("$PY" "$CHK" --quiet 2>&1)" || RC=$?
  case "$RC" in
    0) pass "Database ↔ files" "$(printf '%s' "$OUT" | head -1 | sed 's/^\[OK\] //')" ;;
    1) warn "Database ↔ files differ" "$(printf '%s' "$OUT" | sed -n '2p' | sed 's/^ *//')"
       note "A rebuild/--sync would pour them back into the database; cleanup: python3 backend/etl.py --dump --prune (moved to backups/, reversible)" ;;
    *) info "Consistency check" "Skipped (exit code $RC): $(printf '%s'"$OUT" | head -1)" ;;
  esac
fi

# The entry files must be thin pointers: content is maintained only in AGENTS.md; never stuff body text into an entry file
if [[ $QUIET -eq 0 ]]; then
  for f in CLAUDE.md; do
    if [[ -f "$REPO/$f" ]]; then
      n="$(wc -l < "$REPO/$f")"
      if [[ "$n" -gt 15 ]] || grep -qE '^## ' "$REPO/$f"; then
        warn "Entry file $f" "suspected body text stuffed in ($n lines); only a thin pointer to AGENTS.md is allowed"
      else
        pass "Entry file $f" "a thin pointer ($n lines)"
      fi
    fi
  done
fi

# ============================================================================
printf '\n%s──── Summary ────%s\n' "$C_B" "$C_0"
if [[ "$FAILS" -eq 0 && "$WARNS" -eq 0 ]]; then
  printf '%sAll checks passed%s\n\n' "$C_G" "$C_0"
elif [[ "$FAILS" -eq 0 ]]; then
  printf '%s%d warnings%s, no blockers — you can start work, but first review the lines flagged with !\n\n' "$C_Y" "$WARNS" "$C_0"
else
  printf '%s%d failures%s / %d warnings — %sdo not start work yet%s; fix them and run again\n\n' \
    "$C_R" "$FAILS" "$C_0" "$WARNS" "$C_R" "$C_0"
fi
exit $(( FAILS > 0 ? 1 : 0 ))
