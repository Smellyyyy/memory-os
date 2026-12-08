#!/usr/bin/env bash
# install.sh - one-time setup of kb-tools (the `kb code` tool) on a Windows box (Git Bash).
#
# Usage:  cd ~/kb-tools && bash windows/install.sh [--dry-run]
#
# Idempotent; run it as many times as you like. Every check (python, git, the venv) always
# runs; with --dry-run each state-changing command is printed prefixed `DRY:` instead of
# being run.
#
# What it does, in order: 1 python 3.11-3.14 -> 2 git -> 3 .venv + pip install ->
# 4 ~/bin/kb -> 5 the package's tests -> 6 one smoke query over this package's own python ->
# 7 done.
#
# Exit codes: 0 done; 2 a prerequisite is missing (python version, git) or "not Windows"
# without --dry-run; 3 the pip install failed; 4 the tests or the smoke query did not pass.

set -euo pipefail

DRY=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY=1 ;;
    *) printf 'install: unknown argument %s (only --dry-run)\n' "$arg" >&2; exit 2 ;;
  esac
done

# Package root: this file lives at <pkg>/windows/install.sh.
PKG="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"

# Mixed-mode Windows paths (C:/Users/...): valid for Python on Windows and for bash.
winpath() {
  if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf '%s\n' "$1"; fi
}

say() { printf 'install: %s\n' "$*" >&2; }

IS_WIN=0
case "$(uname -s)" in MINGW*|MSYS*|CYGWIN*) IS_WIN=1 ;; esac
# Never a real run on a non-Windows box (a Linux box uses the checkout directly): only --dry-run there.
if [[ $IS_WIN -eq 0 && $DRY -eq 0 ]]; then printf 'install: not Windows: only --dry-run is allowed here\n' >&2; exit 2; fi

# run "<command line>" - print it and run it through bash, or print it prefixed DRY:.
run() {
  local cmd="$1"
  if [[ $DRY -eq 1 ]]; then
    printf 'DRY: %s\n' "$cmd" >&2
    return 0
  fi
  printf 'install: run: %s\n' "$cmd" >&2
  bash -c "$cmd"
}

# write_file <path>  (content on stdin; discarded with a DRY: line in --dry-run)
write_file() {
  local path="$1"
  if [[ $DRY -eq 1 ]]; then
    cat >/dev/null
    printf 'DRY: write %s\n' "$path" >&2
    return 0
  fi
  cat > "$path"
}

# Windows reads text files as cp1252 unless told otherwise; the index dies on a smart quote.
export PYTHONUTF8=1

FAIL=0

say "package: $PKG"
[[ -f "$PKG/pyproject.toml" && -d "$PKG/kb" ]] || { say "no kb/ + pyproject.toml under $PKG - run this from ~/kb-tools"; exit 2; }
if [[ $DRY -eq 1 ]]; then say "dry run: nothing below is changed on disk"; fi

# --- 1. Python 3.11 to 3.14 ------------------------------------------------------------------------
# Every dependency ships a cp314 Windows wheel (checked on PyPI 2026-10-26), so 3.14 is in.
# PY holds a whole command string ("py -3.14" is two words), so every later call uses $PY unquoted.
PY=""
for c in "py -3.14" "py -3.13" "py -3.12" "py -3.11" python3 python; do
  if $c -c "import sys; raise SystemExit(0 if (3, 11) <= sys.version_info[:2] <= (3, 14) else 1)" >/dev/null 2>&1; then PY="$c"; break; fi
done
if [[ -z "$PY" ]]; then
  say "need Python 3.11 to 3.14. In PowerShell:  winget install --id Python.Python.3.13 -e --scope user   then open a NEW Git Bash window and run this again."
  exit 2
fi
say "1. python: $PY ($($PY -V 2>&1))"

# --- 2. git ----------------------------------------------------------------------------------------
# The index takes git's view of a repo (which files exist, what is tracked), so the CLI needs git.
if out="$(git --version 2>/dev/null | head -1)"; then
  say "2. git: ${out:-ok}"
else
  say "2. missing: 'git' did not run - install it in PowerShell:  winget install --id Git.Git -e   then run this again"
  exit 2
fi

# --- 3. the venv + the package ---------------------------------------------------------------------
# Python on Windows wants C:/Users/... not the MSYS /c/Users/... form (pip rejects the latter), so every path handed to python below goes through winpath.
PKG_N="$(winpath "$PKG")"
VENV="$PKG_N/.venv"
if [[ $IS_WIN -eq 1 ]]; then VPY="$VENV/Scripts/python.exe"; else VPY="$VENV/bin/python"; fi
if [[ ! -f "$VPY" ]]; then
  run "$PY -m venv '$VENV'"
fi
run "'$VPY' -m pip install -q --upgrade pip"
if ! run "'$VPY' -m pip install -q -e '$PKG_N[embed,code]' pytest"; then
  say "3. pip install failed - see the lines above"
  exit 3
fi
if [[ $DRY -eq 1 ]]; then
  say "3. venv: $VENV (the venv python's -V prints in a real run)"
else
  say "3. venv: $VENV ($("$VPY" -V 2>&1))"
fi

# --- 4. CLI shim -----------------------------------------------------------------------------------
run "mkdir -p '$HOME/bin'"
sed -e "s|@@PKG@@|$PKG|g" <<'SHIM' | write_file "$HOME/bin/kb"
#!/usr/bin/env bash
exec bash "@@PKG@@/bin/kb" "$@"
SHIM
run "chmod +x '$HOME/bin/kb'"
case ":$PATH:" in
  *":$HOME/bin:"*) say "4. shim: $HOME/bin/kb (on PATH)" ;;
  *) say "4. shim: $HOME/bin/kb - $HOME/bin is NOT in PATH; add to ~/.bashrc: export PATH=\"\$HOME/bin:\$PATH\"" ;;
esac

# --- 5. the kb code tests --------------------------------------------------------------------------
if [[ $DRY -eq 1 ]]; then
  printf 'DRY: cd %s && %s -m pytest tests/test_code.py\n' "$PKG" "\"$VPY\"" >&2
  say "5. tests: run in a real run"
else
  say "5. tests (kb code only; the prose-KB tests under tests/ are Linux-only and not what this box runs):"
  # `|| true` inside the substitution: pipefail makes a FAILED test run return non-zero, and
  # pytest's summary lines must reach the terminal even then.
  # No -q here: pyproject's addopts already carries one, and -qq drops the "N passed" line.
  TESTS="$( { cd "$PKG" && "$VPY" -m pytest tests/test_code.py 2>&1 | tail -3; } || true)"
  printf '%s\n' "$TESTS" >&2
  if ! printf '%s\n' "$TESTS" | grep -q 'passed'; then
    say "5. tests did not pass - see the lines above"
    FAIL=1
  fi
fi

# --- 6. one smoke query ----------------------------------------------------------------------------
INDEX_CMD="bash '$PKG/bin/kb' code --index --full --root '$PKG'"
QUERY_CMD="bash '$PKG/bin/kb' code 'split identifiers into words' --root '$PKG'"
if [[ $DRY -eq 1 ]]; then
  printf 'DRY: %s\n' "$INDEX_CMD" >&2
  printf 'DRY: %s\n' "$QUERY_CMD" >&2
  say "6. smoke: runs in a real run"
else
  # The first index run also downloads the 90 MB MiniLM model into ~/.cache/kb/models, so it takes
  # a few minutes once and is quick after that.
  say "6. smoke: indexing this package's own python; the first run also downloads the 90 MB MiniLM model into ~/.cache/kb/models"
  run "$INDEX_CMD"
  OUT="$(bash "$PKG/bin/kb" code 'split identifiers into words' --root "$PKG" 2>&1 || true)"
  printf '%s\n' "$OUT" >&2
  if ! printf '%s\n' "$OUT" | grep -q 'split_identifiers'; then
    say "6. smoke: the query did not find split_identifiers - see the lines above"
    FAIL=1
  fi
fi

# --- 7. done ---------------------------------------------------------------------------------------
say "7. done. Your Claude reads $PKG/windows/CLAUDE-CODE-SEARCH-SECTION.md for when to call kb code."
if [[ $FAIL -eq 1 ]]; then exit 4; fi
exit 0
