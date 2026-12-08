#!/usr/bin/env python3
"""Delegation judge v4 (2026-09-24; remote lane + Bearer key since 2026-10-17): the qwen lane IS the judge (probe 20260924-155641-judge-probe: 18/18
one-word answers, median 115 ms, max 306 ms, thinking off). One question per request: an executor word from
tools/delegate/judge-labels.yaml (code, prose, research, transform, triage) or `judgment`. Executor = the
request asks for a deliverable; judgment = a call, a review, a diagnosis, a question, a plan or a small fix.
Every verdict is appended to LOG (ts, sid, source, 300-char head, verdict, word, kind, ms) - the calibration
set. No yaml module: the labels file is regex-parsed (fixed shape: executor items word/kind/label; judgment
items label). DELEGATION_JUDGE_FAKE (error | judgment | <executor word>) bypasses the network for tests and
is logged like a real verdict. Any error, timeout or unknown answer -> None (the byte rules stay the floor)."""
import json, os, re, sys, tempfile, time, urllib.request
from pathlib import Path

LABELS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "judge-labels.yaml")
URL = os.environ.get("DELEGATION_JUDGE_URL", "http://127.0.0.1:8000/v1/chat/completions")
HEALTH_URL = os.environ.get("DELEGATION_JUDGE_HEALTH_URL", "http://127.0.0.1:8000/health")
KEY_FILE = os.environ.get("DELEGATION_JUDGE_KEY_FILE", os.path.expanduser("~/.config/kb/lane-api.key"))


def auth_headers():
    """{"Authorization": "Bearer <key>"} from KEY_FILE, or {} when the file is missing or empty."""
    try:
        key = Path(KEY_FILE).read_text().strip()
    except Exception:
        return {}
    return {"Authorization": f"Bearer {key}"} if key else {}
MODEL = os.environ.get("DELEGATION_JUDGE_MODEL", "Qwen3.8-Flash-Next")
LOG = Path(os.environ.get("DELEGATION_JUDGE_LOG") or str(Path(__file__).resolve().parents[1] / "logs" / "delegation-judge.jsonl"))
TIMEOUT = 3.0
PUNCT = ".,!?;:"

# --- session scope (from tools/hook_delegation_gate.py v6, retired) ---------------------------------------
LANE_TTL = 120            # seconds the lane probe result is cached
STATE_DIR = Path(os.environ.get("DELEGATION_GATE_STATE_DIR") or os.path.join(tempfile.gettempdir(), "delegation-gate"))
# only real model ids ("claude-..."): tool inputs such as the Agent tool's "model":"opus" must not match
MODEL_RE = re.compile(r'"model"\s*:\s*"(claude-[^"]*)"')

__all__ = ["judge", "is_fable", "lane_state", "STATE_DIR"]


def is_fable(transcript_path):
    try:
        with open(transcript_path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 262144))
            tail = f.read().decode("utf-8", "replace")
        found = MODEL_RE.findall(tail)
    except Exception:
        return True
    return True if not found else "fable" in found[-1].lower()


def lane_state():
    env = os.environ.get("DELEGATION_GATE_LANE")
    if env in ("up", "idle", "busy", "down"):
        return env
    cache = STATE_DIR / "lane.json"
    try:
        c = json.loads(cache.read_text())
        if time.time() - c["ts"] < LANE_TTL and c["lane"] in ("up", "idle", "busy", "down"):
            return c["lane"]
    except Exception:
        pass
    try:
        with urllib.request.urlopen(HEALTH_URL, timeout=2) as r:
            lane = "up" if r.status == 200 else "down"
    except Exception:
        lane = "down"
    try:
        cache.write_text(json.dumps({"ts": time.time(), "lane": lane}))
    except Exception:
        pass
    return lane


def load_labels():
    """(executor: [dict(word, kind, label)], judgment: [str]) from judge-labels.yaml, regex-parsed."""
    t = open(LABELS).read()
    executor = [{"word": m.group(1), "kind": m.group(2), "label": m.group(3).strip()}
                for m in re.finditer(r"- word:\s*(\S+)\s*\n\s*kind:\s*(\S+)\s*\n\s*label:\s*([^\n]+)", t)]
    block = re.search(r"^judgment:\n((?:\s*- label:\s*[^\n]+\n)+)", t, re.M)
    judgment = [l.strip() for l in re.findall(r"- label:\s*([^\n]+)", block.group(1))] if block else []
    return executor, judgment


def system_prompt():
    executor, judgment = load_labels()
    p = "You classify requests sent to a supervising AI assistant. Reply with exactly one word.\n"
    for e in executor:
        p += f"{e['word']} = the request asks for a deliverable: {e['label']}\n"
    p += "judgment = the request asks for one of: " + "; ".join(judgment) + "\n"
    p += "Answer with one of: " + ", ".join(e["word"] for e in executor) + ", judgment."
    return p


def _log(v, text, source, sid):
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a") as f:
            f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "sid": sid, "source": source,
                                "head": text[:300], "verdict": v["verdict"], "word": v["word"],
                                "kind": v["kind"], "ms": v["ms"]}) + "\n")
    except Exception:
        pass


def judge(text, source, sid):
    """Verdict dict {"verdict": "executor"|"judgment", "word": str, "kind": str|None, "ms": int, "raw": str}
    or None on any error, timeout or unknown answer."""
    fake = os.environ.get("DELEGATION_JUDGE_FAKE")
    if fake:
        if fake == "error":
            return None
        entry = next((e for e in load_labels()[0] if e["word"] == fake), None)
        if entry is None and fake != "judgment":
            return None
        v = ({"verdict": "executor", "word": entry["word"], "kind": entry["kind"]} if entry
             else {"verdict": "judgment", "word": "judgment", "kind": None})
        v.update(ms=0, raw=fake)
        _log(v, text, source, sid)
        return v
    try:
        t0 = time.monotonic()
        payload = {"model": MODEL,
                   "messages": [{"role": "system", "content": system_prompt()},
                                {"role": "user", "content": text[:4000]}],
                   "max_tokens": 4, "temperature": 0,
                   "chat_template_kwargs": {"enable_thinking": False}}
        req = urllib.request.Request(URL, json.dumps(payload).encode(),
                                     {"Content-Type": "application/json", **auth_headers()}, "POST")
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            raw = json.loads(r.read().decode())["choices"][0]["message"]["content"]
        ms = int((time.monotonic() - t0) * 1000)
    except Exception:
        return None
    word = (raw or "").strip().lower()
    word = word.split()[0].rstrip(PUNCT) if word.split() else ""
    entry = next((e for e in load_labels()[0] if e["word"] == word), None)
    if entry is not None:
        v = {"verdict": "executor", "word": word, "kind": entry["kind"], "ms": ms, "raw": raw}
        _log(v, text, source, sid)
        return v
    if word == "judgment":
        v = {"verdict": "judgment", "word": "judgment", "kind": None, "ms": ms, "raw": raw}
        _log(v, text, source, sid)
        return v
    return None


if __name__ == "__main__":
    print(json.dumps(judge(sys.argv[1] if len(sys.argv) > 1 else "", "cli", "cli")))
