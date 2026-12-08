"""Session state for the gate dispatcher: counters, per-file counts, written paths.

Usage (library; not run standalone). State is one JSON file per session at
`$GATE_STATE_DIR/<session_id>.json` (default <system temp dir>/gate-dispatcher), written
atomically. Counters drive the `counter` check; `written_paths` feeds the `evidence` check
on Stop (`targets: written`).
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

DEFAULT_STATE_DIR = os.path.join(tempfile.gettempdir(), "gate-dispatcher")

__all__ = ["State", "state_dir", "DEFAULT_STATE_DIR"]


def state_dir():
    return Path(os.environ.get("GATE_STATE_DIR") or DEFAULT_STATE_DIR)


class State:
    """Per-session counters and the list of paths written this session."""

    def __init__(self, sid, directory=None):
        self.sid = sid or "unknown"
        self.dir = Path(directory) if directory else state_dir()
        self.path = self.dir / f"{self.sid}.json"
        self.counters = {}
        self.files = {}
        self.written_paths = []
        self.stop_blocked = False
        self._load()

    # --- persistence ------------------------------------------------------------------------
    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return
        if not isinstance(data, dict):
            return
        counters = data.get("counters")
        self.counters = {str(k): int(v) for k, v in counters.items()} if isinstance(counters, dict) else {}
        files = data.get("files")
        self.files = {str(k): dict(v) for k, v in files.items() if isinstance(v, dict)} \
            if isinstance(files, dict) else {}
        paths = data.get("written_paths")
        self.written_paths = [str(p) for p in paths] if isinstance(paths, list) else []
        self.stop_blocked = bool(data.get("stop_blocked"))

    def save(self):
        """Atomic write; a failure here must never break the hook."""
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps({"counters": self.counters, "files": self.files,
                                       "written_paths": self.written_paths,
                                       "stop_blocked": self.stop_blocked}), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass

    # --- switches ---------------------------------------------------------------------------
    def off(self):
        return (self.dir / f"{self.sid}.off").exists()

    # --- counters ---------------------------------------------------------------------------
    def bump(self, name, target=None, distinct=False):
        """Count one occurrence; returns the number the rule compares against the threshold.

        key=session -> the session-wide count of `name`
        key=file    -> how often this exact target has been seen
        distinct    -> how many distinct targets have been seen
        """
        if distinct:
            seen = self.files.setdefault(name, {})
            if target not in seen:
                seen[target] = 0
                self.counters[name] = len(seen)
            else:
                self.counters[name] = len(seen)
            return self.counters[name]
        if target is None:
            self.counters[name] = self.counters.get(name, 0) + 1
            return self.counters[name]
        per_file = self.files.setdefault(name, {})
        per_file[target] = per_file.get(target, 0) + 1
        self.counters[name] = self.counters.get(name, 0) + 1
        return per_file[target]

    def record(self, target):
        if target and target not in self.written_paths:
            self.written_paths.append(target)
