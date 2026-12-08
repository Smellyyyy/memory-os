#!/usr/bin/env python3
"""precompact_guard.py - Claude Code PreCompact hook: survive the summariser.

Fires once per compaction (manual `/compact` or the automatic context-full
compaction) BEFORE the transcript is replaced by a summary. It does two
independent jobs, either of which is useful on its own:

  1. INJECT preservation instructions. Per the hook docs, PreCompact
     "supports `additionalContext` in `hookSpecificOutput`" - "Text to add to
     the context before compaction. Useful for preserving important
     information during compaction". Plain stdout would NOT work here:
     "Stdout is written to the debug log only, not shown in the transcript."
     So this hook prints one JSON object and nothing else. The block it emits
     tells the summariser to carry forward the three things that reliably die
     in compaction and cost a whole session to rebuild:
        (a) open loops / unfinished work and their exact next action,
        (b) verification evidence gathered this session (commands run, the
            output seen) - rule 1 forbids re-asserting anything whose proof
            was summarised away,
        (c) facts + decisions not yet written to a KB file, which exist
            NOWHERE else once the transcript is gone.
  2. LOG the compaction event. One TSV line per compaction into
     ~/.cache/claude-kb-recall/precompact.log recording epoch, ISO time,
     trigger, session_id and transcript_path - so a later session can find
     and re-read the PRE-compaction transcript instead of trusting the
     summary. Entries older than LOG_MAX_AGE_DAYS are pruned in place.

Design constraints (do not weaken):
  - FAIL-OPEN: any exception -> exit 0 with no output. A PreCompact hook that
    exits 2 BLOCKS compaction, which would wedge a full context window; this
    hook must never do that, and never exits non-zero.
  - Stdout carries ONLY the JSON object (docs: "Your hook's stdout must
    contain only the JSON object"), built as a single string and written in
    one call, so a late error can never emit a half object.
  - The log is written AFTER stdout and is swallowed on any error: a broken
    or unwritable log can never change the emitted context or the exit code.
  - Read-only except its own log file in ~/.cache/claude-kb-recall/.
  - additionalContext is capped by Claude Code at 10,000 characters; the
    block below is ~1.5k and must stay far under that ceiling.

Registered in ~/.claude/settings.json under hooks.PreCompact (matcher "*" so
it covers both the `manual` and `auto` triggers).
"""

import json
import os
import sys
import time

MARKER_DIR = os.path.expanduser("~/.cache/claude-kb-recall")
PRECOMPACT_LOG = os.path.join(MARKER_DIR, "precompact.log")
LOG_MAX_AGE_DAYS = 30
LOG_MAX_AGE = LOG_MAX_AGE_DAYS * 24 * 3600

PRESERVE_BLOCK = """\
COMPACTION PRESERVATION CONTRACT (PreCompact hook). The summary you are about \
to write REPLACES the transcript: anything you drop is gone for the rest of \
this session. Carry these forward verbatim-enough to act on, ahead of \
narrative recap:

1. OPEN LOOPS / UNFINISHED WORK - every task started and not finished, every \
promised "next step", every blocked item. For each: what it is, the exact \
next action, the file/path or command it acts on, and who or what it waits \
on. A loop summarised as "was working on X" is a lost loop.

2. VERIFICATION EVIDENCE - the commands actually run this session and the \
output actually seen (exit codes, counts, IDs, paths, quoted lines), plus \
what each one proved or failed to prove. Evidence-before-assertion means a \
claim whose proof was compacted away is downgraded to unverified, so keep \
the proof, not the verdict. Explicitly keep failed and skipped checks - \
those are the ones that get silently upgraded to "done" after compaction.

3. FACTS + DECISIONS NOT YET WRITTEN TO DISK - anything established this \
session that is not yet in a KB/memory/tracker/config file: decisions made \
and their rationale, numbers, IDs, paths, versions, credentials-locations, \
rejected options and WHY they were rejected, and user instructions or \
approvals given this session (approvals are per-batch; note their exact \
scope). These exist nowhere else once the transcript is gone. Flag each as \
UNWRITTEN so the next turn can persist it.

Preserve exact strings (paths, IDs, flags, numbers, error text) over \
paraphrase. When space is tight, cut narrative and tool-call chatter first; \
cut the three categories above last."""


def read_hook_input():
    try:
        return json.loads(sys.stdin.read() or "{}")
    except Exception:
        return {}


def build_output():
    """-> the single JSON object string Claude Code parses from stdout."""
    return json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreCompact",
            "additionalContext": PRESERVE_BLOCK,
        },
        "suppressOutput": True,
    })


def log_compaction(data):
    """Append one TSV line for this compaction, then prune lines older than
    LOG_MAX_AGE_DAYS. Fail-open by contract: this runs after the JSON is
    already on stdout and every error is swallowed, so a broken log can never
    change the hook's output or its exit code."""
    try:
        # Nothing identifying -> nothing worth a row. (Unparseable stdin still
        # gets the preservation block on stdout: injecting it is the whole
        # point and costs nothing, but a "- - -" row would just be noise.)
        if not (data.get("session_id") or data.get("transcript_path")):
            return
        now = int(time.time())

        def clean(value):
            # Keep the TSV one-record-per-line: no tabs, newlines or blanks.
            text = str(value if value is not None else "").strip()
            text = text.replace("\t", " ").replace("\r", " ").replace("\n", " ")
            return text or "-"

        row = "\t".join([
            str(now),
            time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)),
            clean(data.get("trigger")),
            clean(data.get("session_id")),
            clean(data.get("transcript_path")),
        ])
        os.makedirs(MARKER_DIR, exist_ok=True)
        with open(PRECOMPACT_LOG, "a", encoding="utf-8") as fh:
            fh.write(row + "\n")
        prune_log(now)
    except Exception:
        pass


def prune_log(now):
    """Drop log lines whose leading epoch is older than LOG_MAX_AGE. Lines
    with an unparseable epoch are KEPT - never lose a record to a parse bug."""
    try:
        cutoff = now - LOG_MAX_AGE
        with open(PRECOMPACT_LOG, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
        keep = []
        dropped = False
        for line in lines:
            try:
                if int(line.split("\t", 1)[0]) < cutoff:
                    dropped = True
                    continue
            except (ValueError, IndexError):
                pass
            keep.append(line)
        if dropped:
            with open(PRECOMPACT_LOG, "w", encoding="utf-8") as fh:
                fh.writelines(keep)
    except Exception:
        pass


def main():
    data = read_hook_input()
    if not isinstance(data, dict):
        data = {}
    # One write, built first: a late error can never emit a partial object.
    sys.stdout.write(build_output())
    log_compaction(data)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
