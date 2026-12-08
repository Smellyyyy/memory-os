"""Gate rules: load and validate the YAML rule files consumed by the gate dispatcher.

Usage (library; not run standalone):

    from tools.gates import rules
    rs = rules.load(["<HEAD_PROJECT>/references/gates"])   # list[Rule], name order

A rule file is a YAML list of rule records (see plans/gate-dispatcher-2026-10/SPEC.md §2).
Files are read in name order, `*.yaml` and `*.yml`; a later record with the same `id`
replaces an earlier one. Any structural problem raises RuleError - the dispatcher turns
that into a gate-error row and fails open.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

TOP_KEYS = ("id", "event", "tool", "match", "check", "verdict", "shadow", "record", "message", "strikes",
            "scope")
EVENTS = ("PreToolUse", "Stop", "UserPromptSubmit")
VERDICTS = ("deny", "ask", "nudge", "allow")
SCOPES = ("all", "fable-session")
MATCH_KEYS = ("command", "path", "not_path", "min_bytes", "prompt", "content")
CHECK_TYPES = ("signature", "counter", "scan", "question", "evidence")
CHECK_KEYS = {
    "signature": frozenset(),
    "counter": frozenset({"name", "threshold", "key", "distinct"}),
    "scan": frozenset({"scanner", "min_hits"}),
    "question": frozenset({"text", "fallback"}),
    "evidence": frozenset({"sidecar", "targets"}),
}
COUNTER_KEYS = ("session", "file")
EVIDENCE_TARGETS = ("written",)
EVENTS_WITHOUT_TOOL = ("Stop", "UserPromptSubmit")

__all__ = ["RuleError", "Rule", "load", "load_dir", "TOP_KEYS", "EVENTS", "VERDICTS"]


class RuleError(ValueError):
    """A rule file is malformed: unknown key, bad regex, bad type."""


def _need_id(data, source, index):
    where = f"{source}#{index}"
    rid = data.get("id")
    if not isinstance(rid, str) or not rid.strip():
        raise RuleError(f"{where}: 'id' must be a non-empty string")
    return rid


def _compile(pattern, source, where, key):
    if not isinstance(pattern, str):
        raise RuleError(f"{where}: '{key}' must be a string regex, got {type(pattern).__name__}")
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise RuleError(f"{where}: '{key}' is not a valid regex ({exc})") from None


class Rule:
    """One validated rule record with its regexes pre-compiled."""

    __slots__ = ("id", "event", "tool", "match", "check", "verdict", "shadow", "record",
                  "message", "strikes", "scope", "source", "tool_re", "command_re", "path_re",
                  "not_path_re", "prompt_re", "content_re")

    def __init__(self, data, source):
        if not isinstance(data, dict):
            raise RuleError(f"{source}: rule #{data!r} is not a mapping")
        unknown = sorted(set(data) - set(TOP_KEYS))
        if unknown:
            raise RuleError(f"{source}: rule {data.get('id')!r} has unknown key(s): {', '.join(unknown)}")

        self.source = str(source)
        where = f"{self.source} [{data.get('id') if isinstance(data.get('id'), str) else '?'}]"
        self.id = _need_id(data, source, 0)
        if not isinstance(self.id, str) or not re.fullmatch(r"[A-Za-z0-9._:@+-]+", self.id):
            raise RuleError(f"{where}: 'id' must be kebab-case (got {self.id!r})")

        event = data.get("event", "PreToolUse")
        if event not in EVENTS:
            raise RuleError(f"{where}: event must be one of {', '.join(EVENTS)} (got {event!r})")
        self.event = event

        tool = data.get("tool")
        if tool is not None and self.event in EVENTS_WITHOUT_TOOL:
            raise RuleError(f"{where}: event {self.event} takes no 'tool'")
        self.tool = tool
        self.tool_re = _compile(tool, source, where, "tool") if tool else None

        match = data.get("match") or {}
        if not isinstance(match, dict):
            raise RuleError(f"{where}: 'match' must be a mapping")
        bad = sorted(set(match) - set(MATCH_KEYS))
        if bad:
            raise RuleError(f"{where}: 'match' has unknown key(s): {', '.join(bad)}")
        self.match = dict(match)
        self.command_re = _compile(match["command"], source, where, "match.command") \
            if "command" in match else None
        self.content_re = _compile(match["content"], source, where, "match.content") \
            if "content" in match else None
        self.path_re = _compile(match["path"], source, where, "match.path") if "path" in match else None
        self.not_path_re = _compile(match["not_path"], source, where, "match.not_path") \
            if "not_path" in match else None
        self.prompt_re = _compile(match["prompt"], source, where, "match.prompt") if "prompt" in match else None
        if "min_bytes" in match:
            mb = match["min_bytes"]
            if isinstance(mb, bool) or not isinstance(mb, int) or mb < 0:
                raise RuleError(f"{where}: 'match.min_bytes' must be a non-negative int")

        self.check = self._validate_check(data.get("check"), where)

        verdict = data.get("verdict", "deny")
        if verdict not in VERDICTS:
            raise RuleError(f"{where}: verdict must be one of {', '.join(VERDICTS)} (got {verdict!r})")
        self.verdict = verdict

        scope = data.get("scope", "all")
        if scope not in SCOPES:
            raise RuleError(f"{where}: scope must be one of {', '.join(SCOPES)} (got {scope!r})")
        self.scope = scope

        for flag in ("shadow", "record"):
            if flag in data and not isinstance(data[flag], bool):
                raise RuleError(f"{where}: '{flag}' must be true/false")
        self.shadow = bool(data.get("shadow", False))
        self.record = bool(data.get("record", False))

        message = data.get("message", "")
        if not isinstance(message, str):
            raise RuleError(f"{where}: 'message' must be a string")
        self.message = message

        strikes = data.get("strikes", [])
        if not isinstance(strikes, list) or any(not isinstance(s, str) for s in strikes):
            raise RuleError(f"{where}: 'strikes' must be a list of strings")
        self.strikes = list(strikes)

    def _validate_check(self, check, where):
        if not isinstance(check, dict):
            raise RuleError(f"{where}: 'check' must be a mapping like {{type: signature}}")
        ctype = check.get("type")
        if ctype not in CHECK_TYPES:
            raise RuleError(f"{where}: check type must be one of {', '.join(CHECK_TYPES)} (got {ctype!r})")
        allowed = set(CHECK_KEYS[ctype]) | {"type"}
        bad = sorted(set(check) - allowed)
        if bad:
            raise RuleError(f"{where}: check '{ctype}' has unknown key(s): {', '.join(bad)}")
        if ctype == "counter":
            name = check.get("name")
            if not isinstance(name, str) or not name.strip():
                raise RuleError(f"{where}: counter needs a 'name'")
            threshold = check.get("threshold")
            if isinstance(threshold, bool) or not isinstance(threshold, int) or threshold < 0:
                raise RuleError(f"{where}: counter 'threshold' must be a non-negative int")
            key = check.get("key", "session")
            if key not in COUNTER_KEYS:
                raise RuleError(f"{where}: counter 'key' must be one of {', '.join(COUNTER_KEYS)}")
            if "distinct" in check and not isinstance(check["distinct"], bool):
                raise RuleError(f"{where}: counter 'distinct' must be true/false")
        elif ctype == "scan":
            scanner = check.get("scanner")
            if not isinstance(scanner, str) or not scanner.strip():
                raise RuleError(f"{where}: scan needs a 'scanner' name")
            hits = check.get("min_hits", 1)
            if isinstance(hits, bool) or not isinstance(hits, int) or hits < 1:
                raise RuleError(f"{where}: scan 'min_hits' must be an int >= 1")
        elif ctype == "question":
            text = check.get("text")
            if not isinstance(text, str) or not text.strip():
                raise RuleError(f"{where}: question needs the 'text' to ask")
            fallback = check.get("fallback")
            if fallback is not None and not isinstance(fallback, str):
                raise RuleError(f"{where}: question 'fallback' must be a rule id or null")
        elif ctype == "evidence":
            sidecar = check.get("sidecar")
            if not isinstance(sidecar, str) or not sidecar.strip():
                raise RuleError(f"{where}: evidence needs a 'sidecar' template")
            targets = check.get("targets", "matched")
            if targets not in EVIDENCE_TARGETS + ("matched",):
                raise RuleError(f"{where}: evidence 'targets' must be one of "
                                f"{'/'.join(EVIDENCE_TARGETS + ('matched',))}")
        return dict(check)

    def __repr__(self):
        return f"<Rule {self.id} {self.event} {self.verdict}>"


def parse(text, source, errors=None):
    """Parse one YAML document into a list of Rule.

    `errors`: a list that collects the message of every malformed rule row (the row is
    skipped); without it a malformed row raises RuleError as before. Invalid YAML still
    raises: there are no rows to isolate.
    """
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise RuleError(f"{source}: invalid YAML ({exc})") from None
    if doc is None:
        return []
    items = doc.get("rules") if isinstance(doc, dict) else doc
    if not isinstance(items, list):
        raise RuleError(f"{source}: expected a YAML list of rules")
    out = []
    for index, item in enumerate(items):
        where = f"{source}#{index}"
        try:
            rule = Rule(item, where)
        except RuleError as exc:
            if errors is None:
                raise
            # Row isolation (2026-10-22): one malformed row used to reject the whole file, and the
            # dispatcher then fails open with EVERY rule silently off (16 h on 2026-10-21/22). With an
            # `errors` list the bad row is skipped and reported; the good rows keep working.
            errors.append(str(exc))
            continue
        out.append(rule)
    return out


def load_dir(directory, errors=None):
    """All rules found in one directory, in file-name order (missing dir = no rules)."""
    path = Path(directory)
    if not path.is_dir():
        return []
    files = sorted(p for p in path.iterdir() if p.suffix in (".yaml", ".yml") and p.is_file())
    out = []
    for f in files:
        out.extend(parse(f.read_text(encoding="utf-8"), f, errors))
    return out


def load(rule_dirs, errors=None):
    """Rules from every directory in order (global first, project last wins on same id)."""
    by_id = {}
    for directory in rule_dirs or []:
        for rule in load_dir(directory, errors):
            by_id[rule.id] = rule
    return list(by_id.values())
