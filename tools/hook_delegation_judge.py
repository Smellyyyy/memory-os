#!/usr/bin/env python3
"""UserPromptSubmit hook (2026-09-24, v4): asks the lane judge (delegation_judge.judge) one word per prompt -
an executor word or `judgment`. On an executor verdict it prints ONE line of additionalContext pointing at
`delegate submit --kind <kind>`; it never denies. Fable sessions only, subagents (agent_id) exempt, per-
session .off file exempt, prompts under 20 chars and /slash prompts skipped, lane not "up" = silent. Any
error -> exit 0 silently: a judge that is down never blocks a prompt."""
import json, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from delegation_judge import judge, is_fable, lane_state, STATE_DIR


def main():
    ev = json.loads(sys.stdin.read())
    if not isinstance(ev, dict) or ev.get("agent_id"):
        return
    sid = ev.get("session_id") or "unknown"
    if (STATE_DIR / f"{sid}.off").exists():
        return
    if not is_fable(ev.get("transcript_path") or ""):
        return
    prompt = (ev.get("prompt") or "").strip()
    if len(prompt) < 20 or prompt.startswith("/"):
        return
    if lane_state() != "up":
        return
    v = judge(prompt, "prompt", sid)
    if v and v["verdict"] == "executor":
        msg = (f"delegation judge: this prompt reads as executor work ({v['word']}). Open a "
               f"`delegate submit --kind {v['kind']}` ticket before drafting anything; Fable keeps the brief, "
               f"the review and the verification.")
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": msg}}))


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException:
        pass
    sys.exit(0)
