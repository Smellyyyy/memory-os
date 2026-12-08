#!/usr/bin/env python3
"""Gate dispatcher entry: one hook, all rules (SPEC: plans/gate-dispatcher-2026-10/SPEC.md).

Usage:
    python3 tools/hook_gate_dispatcher.py < hook-event.json

Registered in ~/.claude/settings.json on PreToolUse, Stop and UserPromptSubmit. Reads the
hook JSON on stdin, prints at most one JSON envelope on stdout. Fail open: any error is
logged as a gate-error row and the hook exits 0 with no output, so a broken gate can never
block work.

Environment:
    GATE_RULE_DIRS   colon-separated rule directories (replaces the defaults)
    GATE_STATE_DIR   where per-session state lives (default <system temp dir>/gate-dispatcher)
    GATE_LOG         JSONL log path (default <HEAD_PROJECT>/logs/gate-dispatcher.jsonl)
    GATE_JUDGE=off   never ask the lane judge (question checks use their fallback)
    GATE_SCANNER     path of the scanner used by `scan` checks
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gates import dispatch                                   # noqa: E402
from gates import log as log_mod                            # noqa: E402


def default_rule_dirs():
    """$GATE_RULE_DIRS (colon-separated) when set, else the global dir then the project dir."""
    env = os.environ.get("GATE_RULE_DIRS", "").strip()
    if env:
        return [p for p in env.split(":") if p]
    admin = Path(__file__).resolve().parent.parent
    project = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    return [str(admin / "references" / "gates"), str(Path(project) / ".claude" / "gates")]


def selfcheck():
    """`--selfcheck`: load every rule dir, report skipped rows, and prove one deny rule still fires.

    Exit 1 when any row was skipped, when no rules loaded, or when the synthetic
    `pkill -f x` event does not come back as a deny (kill-by-pattern is the canary).
    Runs against a throwaway state dir and the real log is NOT written (GATE_LOG
    points at a temp file), so the check never pollutes a session. Prints a summary.
    """
    import tempfile
    from gates import rules as rules_mod                          # same path style as main()'s imports
    dirs = default_rule_dirs()
    errors = []
    rule_list = rules_mod.load(dirs, errors)
    rc = 0
    print(f"selfcheck: {len(rule_list)} rule(s) loaded from {', '.join(dirs)}")
    for msg in errors:
        print(f"selfcheck: SKIPPED ROW: {msg}")
        rc = 1
    if not rule_list:
        print("selfcheck: no rules loaded")
        rc = 1
    with tempfile.TemporaryDirectory() as td:
        saved = {k: os.environ.get(k) for k in ("GATE_STATE_DIR", "GATE_LOG")}
        os.environ["GATE_STATE_DIR"] = td
        os.environ["GATE_LOG"] = os.path.join(td, "log.jsonl")
        try:
            ev = {"hook_event_name": "PreToolUse", "session_id": "selfcheck", "tool_name": "Bash",
                  "tool_input": {"command": "pkill -f selfcheck-canary"}, "cwd": os.getcwd()}
            env = dispatch.run(ev, dirs)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
    decision = ((env or {}).get("hookSpecificOutput") or {}).get("permissionDecision")
    if decision == "deny":
        print("selfcheck: canary kill-by-pattern -> deny (ok)")
    else:
        print(f"selfcheck: canary kill-by-pattern did NOT deny (got {decision!r})")
        rc = 1
    print("selfcheck: OK" if rc == 0 else "selfcheck: FAILED")
    return rc


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--selfcheck":
        return selfcheck()
    raw = sys.stdin.read()
    try:
        ev = json.loads(raw)
    except Exception as exc:
        log_mod.error("unknown", "unknown", f"invalid JSON on stdin: {exc}")
        return 0
    if not isinstance(ev, dict):
        return 0
    envelope = dispatch.run(ev, default_rule_dirs())
    if envelope is not None:
        print(json.dumps(envelope))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as exc:                              # fail open, always
        try:
            log_mod.error(os.environ.get("GATE_SID", "unknown"), "unknown", f"{type(exc).__name__}: {exc}")
        except Exception:
            pass
        sys.exit(0)
