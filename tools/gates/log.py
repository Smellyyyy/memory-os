"""Logging for the gate dispatcher: one JSON row per fire and per error.

Usage (library; not run standalone). Rows go to `$GATE_LOG` (default
<HEAD_PROJECT>/logs/gate-dispatcher.jsonl, derived from this file's location), one JSON object per line. Every write is
best-effort: logging must never break the hook.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

DEFAULT_LOG = str(Path(__file__).resolve().parents[2] / "logs" / "gate-dispatcher.jsonl")
HEAD_CHARS = 300

__all__ = ["log_path", "fire", "error", "HEAD_CHARS"]


def log_path():
    return Path(os.environ.get("GATE_LOG") or DEFAULT_LOG)


def _append(row):
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except Exception:
        pass


def fire(ts, sid, event, tool, target, nbytes, rule_ids, intended, verdict, reason,
         head="", judge_answer=None, ms=0):
    """One row for a rule (or set of rules) that fired."""
    row = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts)),
        "sid": sid,
        "event": event,
        "tool": tool,
        "target": target,
        "bytes": nbytes,
        "action": "fire",
        "rules": list(rule_ids),
        "intended": intended,
        "verdict": verdict,
        "reason": reason,
        "head": (head or "")[:HEAD_CHARS],
    }
    if judge_answer is not None:
        row["judge"] = judge_answer
        row["ms"] = ms
    _append(row)


def error(sid, event, detail):
    """One row for a dispatcher failure (fail-open: the hook still exits 0)."""
    _append({
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
        "sid": sid,
        "event": event,
        "action": "gate-error",
        "reason": str(detail),
    })
