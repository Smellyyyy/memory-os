"""Gate dispatcher core: one pass of rules over one hook event.

Usage (library; not run standalone):

    from tools.gates import dispatch
    envelope = dispatch.run(hook_json, ["<HEAD_PROJECT>/references/gates"])

Returns the JSON envelope to print on stdout (SPEC §4), or None when nothing fires.
Rule loading failures raise - the entry point turns any exception into a gate-error row and
exits 0 (fail open).
"""
from __future__ import annotations

import time

from . import checks
from . import match as match_mod
from . import log as log_mod
from . import rules as rules_mod
from .judge import ask
from .state import State

__all__ = ["run", "RANK"]

RANK = {"allow": 0, "nudge": 1, "ask": 2, "deny": 3}


def _envelope(event, verdict, message):
    if verdict in ("deny", "ask"):
        return {"hookSpecificOutput": {"hookEventName": event,
                                       "permissionDecision": verdict,
                                       "permissionDecisionReason": message}}
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": message}}


def _emit(event, verdict, message):
    """Build the stdout envelope for one event/verdict pair. None = print nothing."""
    if verdict == "allow":
        return None                       # SPEC §4: allow is log-only
    if event == "Stop":
        # SPEC §4: a nudge on Stop is log-only; only deny prints.
        return {"decision": "block", "reason": message} if verdict == "deny" else None
    if event == "UserPromptSubmit":
        # SPEC §4: nudge/allow only - a deny/ask from a rule is capped to a nudge here.
        verdict = "nudge"
    return _envelope(event, verdict, message)


def _first_judge(fired):
    for _rule, result, _t, _n in fired:
        if result.get("judge") is not None:
            return result["judge"]
    return None


def _max_ms(fired):
    return max([int(r.get("ms") or 0) for _r, r, _t, _n in fired] + [0])


def _is_fable_session(hook_json):
    """True when this hook event comes from a Fable session (tools/delegation_judge.is_fable).
    An import error counts as "not Fable": a scope fable-session rule is then skipped."""
    try:
        from delegation_judge import is_fable
    except Exception:
        return False
    try:
        return bool(is_fable(hook_json.get("transcript_path") or ""))
    except Exception:
        return False


def run(hook_json, rule_dirs, now=None):
    """Evaluate every rule against one hook event. Returns the envelope dict, or None."""
    now = time.time() if now is None else now
    evn = match_mod.normalize_event(hook_json)
    sid = evn["sid"]
    event = evn["event"]
    state = State(sid)
    if state.off():
        return None

    load_errors = []
    rule_list = rules_mod.load(rule_dirs, load_errors)
    if load_errors and state.bump("rule-load-errors") == 1:
        # Once per session, not once per tool call: the 2026-10-21 outage wrote 772 identical rows.
        for msg in load_errors:
            log_mod.error(sid, event, f"rule skipped: {msg}")
    ctx = {"state": state, "rules_by_id": {r.id: r for r in rule_list}, "ask": ask}

    fired = []
    fable_session = None
    for rule in rule_list:
        ok, target, nbytes = match_mod.rule_matches(rule, evn)
        if not ok:
            continue
        # scope: a fable-session rule never fires for a subagent (they ARE the executors),
        # and never in a non-Fable session. Skips are silent - no log row.
        if getattr(rule, "scope", "all") == "fable-session":
            if hook_json.get("agent_id"):
                continue
            if fable_session is None:
                fable_session = _is_fable_session(hook_json)
            if not fable_session:
                continue
        if rule.record and target:
            state.record(target)
        result = checks.evaluate(rule, evn, target, nbytes, ctx)
        if result["fired"]:
            fired.append((rule, result, target, nbytes))

    if not fired:
        state.save()
        return None

    ids = []
    messages = []
    for rule, _result, _t, _n in fired:
        if rule.id not in ids:
            ids.append(rule.id)
        text = rule.message or rule.id
        if text not in messages:
            messages.append(text)
    message = f"{', '.join(ids)}: {' '.join(messages)}"

    # shadow rules never raise above a nudge; a check may name the path it fired on
    effective = []
    for rule, result, target, nbytes in fired:
        verdict = result.get("verdict", rule.verdict)
        if rule.shadow and RANK.get(verdict, 0) > RANK["nudge"]:
            verdict = "nudge"
        effective.append((rule, result, result.get("target") or target, nbytes, verdict))

    intended = max((r.verdict for r, _res, _t, _n in fired), key=lambda v: RANK[v])
    verdict = max((v for _r, _res, _t, _n, v in effective), key=lambda v: RANK[v])
    nbytes = max([n for _r, _res, _t, n, _v in effective] + [0])
    target = next((t for _r, _res, t, _n, v in effective if t and RANK[v] == RANK[verdict]),
                  next((t for _r, _res, t, _n, _v in effective if t), ""))

    if event == "Stop" and state.stop_blocked:
        # loop guard: one block per session; every later Stop passes (still logged)
        state.save()
        log_mod.fire(now, sid, event, evn["tool"], target, nbytes, ids, intended, "nudge",
                     "loop guard: the gate already blocked once this session",
                     head=evn["head"], judge_answer=_first_judge(fired), ms=_max_ms(fired))
        return None

    envelope = _emit(event, verdict, message)
    if event == "Stop" and verdict == "deny":
        state.stop_blocked = True

    state.save()
    log_mod.fire(now, sid, event, evn["tool"], target, nbytes, ids, intended, verdict, message,
                 head=evn["head"], judge_answer=_first_judge(fired), ms=_max_ms(fired))
    return envelope
