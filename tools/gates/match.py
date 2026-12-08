"""Matching for the gate dispatcher: event -> (tool, targets, content) and rule matching.

Usage (library; not run standalone):

    from tools.gates import match
    evn = match.normalize_event(hook_json)
    fired, target, nbytes = match.rule_matches(rule, evn)

Bash target expansion, heredoc body extraction and the code-path pattern are the v6 logic of
`tools/hook_delegation_gate.py` (SPEC §1).

Key rule of SPEC §2: `match.command` runs over the command with every heredoc body removed and
every quoted string replaced by an empty string - quoted data is never a command. That is the
2026-10-07 lesson: the staged kill hook matched its own regex inside a heredoc the supervisor was
writing and blocked a spec file.

`match.min_file_bytes` (SPEC §6 item 3, rule `big-read`) is evaluated here: it fires on the size
of the target file on disk, and only for a whole-file read - a `tool_input` carrying neither
`offset` nor `limit`. SPEC §2 lists five match keys; this is the sixth, so importing this module
registers the key with `rules.py` (which validates every match key against its module-level
MATCH_KEYS tuple). Every consumer of rule matching imports this module first, so registration
always runs ahead of any rule file being parsed.
"""
from __future__ import annotations

import os
import re

from . import rules as _rules

if "min_file_bytes" not in _rules.MATCH_KEYS:
    _rules.MATCH_KEYS = tuple(_rules.MATCH_KEYS) + ("min_file_bytes",)

# --- copied from hook_delegation_gate.py v6 ------------------------------------------------
HEREDOC_START = re.compile(r"<<-?\s*['\"]?\w+")
CODE_PATH = re.compile(
    r"\.(py|sh|bash|js|mjs|cjs|jsx|ts|tsx|svelte|vue|rs|css|scss|less|toml|php|rb|pl|ps1|go|c|cpp|h|hpp|java|kt|swift|sql|lua)$"
)
CODE_LITERAL = re.compile(
    r"""["']([^"'\n]+\.(?:py|sh|bash|js|mjs|cjs|jsx|ts|tsx|svelte|vue|rs|css|scss|less|toml|php|rb|pl|ps1|go|c|cpp|h|hpp|java|kt|swift|sql|lua))["']"""
)
WRITE_MODE = re.compile(r"""["'][wa]["']""")
ASSIGN_RE = re.compile(r"(?:^|[;&|]|\bexport\s+)\s*([A-Za-z_]\w*)=(\"[^\"]*\"|'[^']*'|[^\s;|&]*)", re.M)
VAR_RE = re.compile(r"\$\{(\w+)\}|\$(\w+)")

# a single- or double-quoted string, escapes honoured
_QUOTED = re.compile("\"(?:[^\"\\\\]|\\\\.)*\"|'(?:[^'\\\\]|\\\\.)*'")

# group 1 = heredoc delimiter, group 2 = the heredoc body
_HEREDOC_BLOCK = re.compile("<<-?\\s*['\\\"]?(\\w+)['\\\"]?[^\\n]*\\n(.*?)\\n\\1[ \\t]*$", re.S | re.M)

__all__ = ["normalize", "normalize_event", "rule_matches", "expand_target", "heredoc_body",
           "bash_targets", "heredoc_code_targets", "command_subject", "strip_heredocs",
           "strip_quoted", "file_size", "CODE_PATH", "HEREDOC_START"]


# --- text helpers --------------------------------------------------------------------------
def strip_heredocs(cmd):
    """The command with every heredoc body (and its delimiter line) removed."""
    return _HEREDOC_BLOCK.sub(" ", cmd)


def strip_quoted(text):
    """Every single- or double-quoted string replaced by an empty string."""
    return _QUOTED.sub("", text)


def command_subject(cmd):
    """The text `match.command` runs over: heredoc bodies and quoted strings stripped."""
    return strip_quoted(strip_heredocs(cmd or ""))


def heredoc_body(cmd):
    """Body of the first heredoc in the command ('' when there is none)."""
    m = _HEREDOC_BLOCK.search(cmd or "")
    return m.group(2) if m else ""


def file_size(path):
    """Size of `path` on disk, or None when it is missing/unreadable (a rule then cannot fire)."""
    try:
        return os.path.getsize(path)
    except OSError:
        return None


def expand_target(t, shell=""):
    """Resolve $VAR/${VAR}/~ in a target path using assignments found in the same command."""
    env = {"HOME": os.path.expanduser("~")}
    for k, v in ASSIGN_RE.findall(shell or ""):
        env[k] = v[1:-1] if len(v) > 1 and v[0] in "\"'" and v[-1] == v[0] else v
    for _ in range(4):
        new = VAR_RE.sub(lambda m: env.get(m.group(1) or m.group(2), m.group(0)), t)
        if new == t:
            break
        t = new
    return os.path.expanduser(t) if t.startswith("~") else t


def bash_targets(cmd):
    """Redirect/tee targets of a Bash command (v6 logic, without the exemption filter)."""
    shell = strip_heredocs(cmd)
    found = re.findall(r"(?<![<>A-Za-z_-])>>?\s*(\"[^\"]*\"|'[^']*'|[^\s;|&]+)", shell)
    found += re.findall(r"\btee\s+(?:-a\s+)?(\"[^\"]*\"|'[^']*'|[^\s;|&]+)", shell)
    out = []
    for t in found:
        t = t[1:-1] if len(t) > 1 and t[0] in "\"'" and t[-1] == t[0] else t
        t = expand_target(t, cmd)
        if t in ("/dev/null", "&1", "&2") or t.startswith("/dev/"):
            continue
        if t and t not in out:
            out.append(t)
    return out


def heredoc_code_targets(cmd):
    """Code paths a heredoc'd snippet opens for writing (v6 logic)."""
    if not HEREDOC_START.search(cmd or ""):
        return []
    m = _HEREDOC_BLOCK.search(cmd)
    body = m.group(2) if m else ""
    if "open(" not in body and "write_text(" not in body:
        return []
    if not (WRITE_MODE.search(body) or ".write_text(" in body or ".write(" in body):
        return []
    return CODE_LITERAL.findall(body)


# --- event normalisation --------------------------------------------------------------------
def normalize_event(ev):
    """Flatten a hook JSON into the fields rules match on.

    Returns {"event", "sid", "tool", "cwd", "command", "prompt", "targets", "content",
    "nbytes", "head", "offset", "limit"}. `targets` are normalized (expanded, cwd-relative)
    paths; `offset`/`limit` carry a Read's paging arguments so a rule can tell a whole-file
    read from a slice.
    """
    tool = ev.get("tool_name") or ""
    inp = ev.get("tool_input") or {}
    if not isinstance(inp, dict):
        inp = {}
    cwd = ev.get("cwd") or ""

    command = inp.get("command") if isinstance(inp.get("command"), str) else (ev.get("command") or "")
    if not isinstance(command, str):
        command = ""

    targets = []
    content = ""
    if tool in ("Write", "Edit"):
        raw = inp.get("file_path") or ""
        content = (inp.get("content") if tool == "Write" else inp.get("new_string")) or ""
        if raw:
            targets = [expand_target(str(raw), command)]
    elif tool == "Bash":
        targets = bash_targets(command) + [expand_target(p, command) for p in heredoc_code_targets(command)]
        content = heredoc_body(command)
    elif inp.get("file_path"):
        # any other tool carrying a file argument targets the file it names
        targets = [expand_target(str(inp["file_path"]), command)]

    if tool == "Read" and inp.get("file_path"):
        targets = [expand_target(str(inp["file_path"]), command)]

    resolved = []
    for t in targets:
        if not t:
            continue
        if not os.path.isabs(t) and cwd:
            t = os.path.join(cwd, t)
        if t not in resolved:
            resolved.append(t)

    return {
        "event": ev.get("hook_event_name") or "PreToolUse",
        "sid": ev.get("session_id") or "unknown",
        "tool": tool,
        "cwd": cwd,
        "command": command,
        "prompt": ev.get("prompt") or "",
        "targets": resolved,
        "content": content,
        "nbytes": len(content.encode()),
        "head": content[:300],
        "offset": inp.get("offset"),
        "limit": inp.get("limit"),
    }


def normalize(ev):
    """Alias kept for readability at the call site."""
    return normalize_event(ev)


# --- rule matching --------------------------------------------------------------------------
def rule_matches(rule, evn):
    """(matched, target, nbytes): does `rule` fire on the normalized event `evn`?"""
    if rule.event != evn.get("event", "PreToolUse"):
        return False, "", 0
    if rule.tool_re is not None and not rule.tool_re.search(evn["tool"] or ""):
        return False, "", 0
    if rule.command_re is not None and not rule.command_re.search(command_subject(evn["command"])):
        return False, "", 0
    if rule.prompt_re is not None and not rule.prompt_re.search(evn["prompt"]):
        return False, "", 0
    if rule.content_re is not None and not rule.content_re.search(evn.get("content") or ""):
        return False, "", 0

    targets = evn["targets"]
    nbytes = evn["nbytes"]

    if rule.path_re is not None:
        target = ""
        for t in targets:
            if not rule.path_re.search(t):
                continue
            if rule.not_path_re is not None and rule.not_path_re.search(t):
                continue
            target = t
            break
        if not target:
            return False, "", 0
    else:
        if rule.not_path_re is not None and any(rule.not_path_re.search(t) for t in targets):
            return False, "", 0
        target = targets[0] if targets else ""

    # min_bytes: the size of the new material this call writes
    if "min_bytes" in rule.match and nbytes < rule.match["min_bytes"]:
        return False, "", 0

    # min_file_bytes: the target file on disk is over this size (big-read). A paged read -
    # `offset` or `limit` present - is already the slice the rule asks for, so it stays quiet.
    if "min_file_bytes" in rule.match:
        cap = rule.match["min_file_bytes"]
        if isinstance(cap, bool) or not isinstance(cap, (int, float)):
            return False, "", 0
        if evn.get("offset") is not None or evn.get("limit") is not None:
            return False, "", 0
        size = file_size(target) if target else None
        if size is None or size <= cap:
            return False, "", 0

    return True, target, nbytes
