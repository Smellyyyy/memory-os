"""Gate replay: run a logged gate log through the new rule set and write a markdown report.

Usage:

    python3 -m tools.gates.replay --log logs/delegation-gate.jsonl \
        --rules references/gates [--project-rules DIR]... --out reports/gate-replay.md

SPEC §5. Every logged row (ts, sid, tool, target, bytes, action, reason, lane, ledger, head)
is rebuilt as a hook JSON and handed to `dispatch.run` with the judge disabled (GATE_JUDGE=off,
so `question` checks run their fallback and count as needs-lane) and a temp state dir keyed by
the row's sid, so counters accumulate per session in ts order.

The report gives, per rule, how often it fired; a 3x4 table of logged action (deny/nudge/pass)
against the verdict the new rule set emits; and the rows the old gate denied that the new rules
would allow. Exit is always 0 - the parity judgment is the supervisor's.

Not run standalone for logic: all matching lives in `dispatch`/`match`; this module only
rebuilds events, runs them and formats the report.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_TOOLS = _HERE.parent
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

from gates import dispatch, match, rules                              # noqa: E402

__all__ = ["load_rows", "hook_for_row", "run_replay", "build_report", "replay", "main"]

DEFAULT_LOG = "logs/delegation-gate.jsonl"
DEFAULT_RULES = "references/gates"
ACTIONS = ("deny", "nudge", "pass")
VERDICTS = ("deny", "ask", "nudge", "allow")
HEREDOC_MARK = "GATE_REPLAY_EOF"
# tool -> the tool_input key that carries the target argument
ARG_KEY = {"Write": "file_path", "Edit": "file_path", "Read": "file_path",
           "WebFetch": "url", "WebSearch": "query"}


# --- input ----------------------------------------------------------------------------------
def load_rows(path):
    """Read the gate log. Returns (rows, malformed) - a bad line is skipped, never fatal."""
    rows, malformed = [], 0
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                malformed += 1
                continue
            if not isinstance(row, dict):
                malformed += 1
                continue
            rows.append(row)
    # stable sort keeps file order inside a timestamp
    rows.sort(key=lambda r: str(r.get("ts") or ""))
    return rows, malformed


def _epoch(ts):
    """Seconds since the epoch for a log timestamp; None when unparseable."""
    try:
        return datetime.strptime(str(ts), "%Y-%m-%dT%H:%M:%S").timestamp()
    except (TypeError, ValueError):
        return None


def padded_head(row):
    """The logged head padded with spaces out to the row's logged byte count.

    The log stores only a 300-char `head`; `bytes` carries the real size of the write, so the
    rebuilt content gets that size and min_bytes rules fire in replay exactly as they did live.
    """
    head = str(row.get("head") or "")
    nbytes = row.get("bytes")
    if isinstance(nbytes, int) and not isinstance(nbytes, bool) and nbytes > len(head):
        return head.ljust(nbytes)
    return head


def hook_for_row(row):
    """Rebuild one hook JSON from a logged row (SPEC §5)."""
    tool = str(row.get("tool") or "")
    target = str(row.get("target") or "")
    head = padded_head(row)
    sid = str(row.get("sid") or "unknown")

    if tool == "Bash":
        command = (f"cat > {shq(target)} <<'{HEREDOC_MARK}'\n{head}\n{HEREDOC_MARK}\n")
        tool_input = {"command": command}
    elif tool in ("Read", "WebFetch", "WebSearch"):
        tool_input = {ARG_KEY[tool]: target}
    elif tool == "Edit":
        tool_input = {ARG_KEY[tool]: target, "new_string": head}
    else:                                            # Write and anything unknown
        tool_input = {ARG_KEY.get(tool, "file_path"): target, "content": head}

    return {"hook_event_name": "PreToolUse", "session_id": sid,
            "tool_name": tool, "tool_input": tool_input}


def shq(value):
    """Single-quote one string for the shell."""
    return "'" + str(value).replace("'", "'\\''") + "'"


# --- replay ---------------------------------------------------------------------------------
def _tail(path, start):
    """Lines of `path` from index `start` on."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    return lines[start:]


def _parse_row(line):
    try:
        return json.loads(line)
    except ValueError:
        return {}


def run_replay(rows, rule_dirs, state_dir=None, log_path=None):
    """Replay every row through dispatch.run. One result dict per row, in ts order."""
    state_dir = Path(state_dir) if state_dir else Path(tempfile.mkdtemp(prefix="gate-replay-"))
    log_path = Path(log_path) if log_path else state_dir / "fires.jsonl"
    state_dir.mkdir(parents=True, exist_ok=True)

    saved = {k: os.environ.get(k) for k in ("GATE_STATE_DIR", "GATE_LOG", "GATE_JUDGE")}
    os.environ["GATE_STATE_DIR"] = str(state_dir)
    os.environ["GATE_LOG"] = str(log_path)
    os.environ["GATE_JUDGE"] = "off"          # SPEC §5: question checks fall back, count needs-lane

    questions = {rule.id: rule for rule in rules.load(list(rule_dirs))
                 if (rule.check or {}).get("type") == "question"}

    results = []
    try:
        for row in rows:
            before = len(_tail(log_path, 0))
            note = {"row": row, "logged": str(row.get("action") or ""), "verdict": "allow",
                    "rules": [], "asks": [], "reason": "", "target": str(row.get("target") or ""),
                    "sid": str(row.get("sid") or "unknown"), "error": ""}
            try:
                hook = hook_for_row(row)
                # a question rule that matches counts as needs-lane even when its fallback passes
                evn = match.normalize_event(hook)
                note["asks"] = [rid for rid, rule in questions.items()
                                if match.rule_matches(rule, evn)[0]]
                envelope = dispatch.run(hook, list(rule_dirs), now=_epoch(row.get("ts")))
            except Exception as exc:                        # a rule that blows up is reported, not fatal
                note["error"] = f"{type(exc).__name__}: {exc}"
                results.append(note)
                continue
            fired = [_parse_row(line) for line in _tail(log_path, before)]
            if fired:
                note["verdict"] = str(fired[-1].get("verdict") or "allow")
                note["rules"] = list(fired[-1].get("rules") or [])
                note["reason"] = str(fired[-1].get("reason") or "")
            note["envelope"] = envelope
            results.append(note)
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return results


# --- report ---------------------------------------------------------------------------------
def build_report(results, rules_loaded=(), log_path="", rule_dirs=(), malformed=0):
    """Markdown for one replay: per-rule fires, the 3x4 action/verdict table, deny->allow rows."""
    cells = {action: {verdict: 0 for verdict in VERDICTS} for action in ACTIONS}
    rule_fires = {rule.id: {"fires": 0, "lane": 0} for rule in rules_loaded}
    dropped = []

    for note in results:
        verdict = note["verdict"] if note["verdict"] in VERDICTS else "allow"
        logged = note["logged"] if note["logged"] in ACTIONS else "pass"
        cells[logged][verdict] += 1
        for rid in note["rules"]:
            rule_fires.setdefault(rid, {"fires": 0, "lane": 0})["fires"] += 1
        for rid in note.get("asks") or []:
            rule_fires.setdefault(rid, {"fires": 0, "lane": 0})["lane"] += 1
        if logged == "deny" and verdict == "allow":
            dropped.append(note)

    lines = ["# Gate replay report", ""]
    lines.append(f"- log: `{log_path}` ({len(results)} rows, {malformed} skipped)")
    lines.append("- rules: " + (", ".join(f"`{d}`" for d in rule_dirs) if rule_dirs else "(none)"))
    lines.append(f"- sessions: {len({note['sid'] for note in results})}")
    lines.append("- judge: off (question checks ran their fallback; counted as needs-lane)")
    lines.append("")

    lines += ["## Fires per rule", "", "| rule | fires | needs-lane |", "|---|---|---|"]
    for rid, counts in rule_fires.items():
        lines.append(f"| {rid} | {counts['fires']} | {counts['lane']} |")
    lines.append("")

    lines += ["## Logged action vs new verdict", ""]
    lines.append("| logged \\ new | " + " | ".join(VERDICTS) + " | total |")
    lines.append("|---|" + "---|" * (len(VERDICTS) + 1))
    for action in ACTIONS:
        row = cells[action]
        lines.append(f"| {action} | " + " | ".join(str(row[v]) for v in VERDICTS)
                     + f" | {sum(row.values())} |")
    totals = {v: sum(cells[a][v] for a in ACTIONS) for v in VERDICTS}
    lines.append("| **total** | " + " | ".join(str(totals[v]) for v in VERDICTS)
                 + f" | {sum(totals.values())} |")
    lines.append("")

    lines += [f"## Logged deny, new verdict allow ({len(dropped)} rows)", ""]
    if not dropped:
        lines.append("None.")
    for index, note in enumerate(dropped, 1):
        reason = str(note["row"].get("reason") or "").strip()
        lines.append(f"{index}. `{note['target']}` ({note['sid']}, {note['row'].get('ts')}): {reason}")
    lines.append("")

    if any(note["error"] for note in results):
        lines += ["## Replay errors", ""]
        for note in results:
            if note["error"]:
                lines.append(f"- `{note['target']}` ({note['sid']}): {note['error']}")
        lines.append("")

    return "\n".join(lines)


# --- entry point ----------------------------------------------------------------------------
def replay(log_path, rule_dirs, out_path=None):
    """Replay `log_path` against `rule_dirs`, write the report to `out_path`, return a summary."""
    rows, malformed = load_rows(log_path)
    loaded = rules.load(list(rule_dirs))
    results = run_replay(rows, rule_dirs)
    report = build_report(results, loaded, log_path=str(log_path),
                          rule_dirs=list(rule_dirs), malformed=malformed)
    if out_path:
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(report, encoding="utf-8")

    cells = {action: {v: 0 for v in VERDICTS} for action in ACTIONS}
    rule_fires = {rule.id: 0 for rule in loaded}
    for note in results:
        verdict = note["verdict"] if note["verdict"] in VERDICTS else "allow"
        logged = note["logged"] if note["logged"] in ACTIONS else "pass"
        cells[logged][verdict] += 1
        for rid in note["rules"]:
            rule_fires[rid] = rule_fires.get(rid, 0) + 1

    return {
        "rows": len(rows),
        "malformed": malformed,
        "rules": [rule.id for rule in loaded],
        "rule_fires": rule_fires,
        "cells": cells,
        "denied_then_allowed": sum(1 for note in results
                                   if note["logged"] == "deny" and note["verdict"] == "allow"),
        "report": report,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Replay a gate log through the new rule set.")
    parser.add_argument("--log", default=DEFAULT_LOG, help=f"gate log (default {DEFAULT_LOG})")
    parser.add_argument("--rules", nargs="*", default=[DEFAULT_RULES],
                        help=f"rule directories, global first (default {DEFAULT_RULES})")
    parser.add_argument("--project-rules", action="append", default=[],
                        help="extra rule directory, appended after --rules")
    parser.add_argument("--out", required=True, help="markdown report to write")
    args = parser.parse_args(argv)

    rule_dirs = list(args.rules) + list(args.project_rules)
    try:
        replay(args.log, rule_dirs, args.out)
    except Exception as exc:                                # a broken log never fails the run
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(f"# Gate replay report\n\nreplay failed: {exc}\n",
                                  encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
