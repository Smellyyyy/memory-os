"""Judge wrapper for the gate dispatcher.

Usage (library; not run standalone):

    from tools.gates.judge import ask
    answer = ask("Is this customer-facing copy?", text)   # "yes" | "no" | None

`ask` puts the question to the lane over one chat request, sent in order to every URL in
$GATE_JUDGE_URLS (default: the shared lane server, Bearer key from $GATE_JUDGE_KEY_FILE), 3 s each, and
keeps the first plain "yes"/"no" answer. GATE_JUDGE=off (or any timeout/network failure) returns
None, which the question check turns into its fallback rule.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request

from .log import log_path

# tools/ on sys.path: this module is imported both as tools.gates.judge and by path.
_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

__all__ = ["ask"]

DEFAULT_URLS = "http://127.0.0.1:8000/v1/chat/completions"
KEY_FILE = os.environ.get("GATE_JUDGE_KEY_FILE", os.path.expanduser("~/.config/kb/lane-api.key"))


def _auth():
    """{"Authorization": "Bearer <key>"} from KEY_FILE, or {} when it is missing or empty."""
    try:
        with open(KEY_FILE, encoding="utf-8") as f:
            key = f.read().strip()
    except Exception:
        return {}
    return {"Authorization": f"Bearer {key}"} if key else {}
TIMEOUT = 3.0
PUNCT = ".,!?;:"
SYSTEM = "Answer with one word: yes or no."


def _word(raw):
    """First word of the reply, lowercased, stripped of punctuation; anything but yes/no -> None."""
    parts = (raw or "").strip().lower().split()
    word = parts[0].rstrip(PUNCT) if parts else ""
    if word in ("yes", "no"):
        return word
    return None


def _model(base):
    """First model id from GET <base>/v1/models; $DELEGATION_JUDGE_MODEL when unreachable."""
    try:
        req = urllib.request.Request(f"{base}/v1/models", None, _auth(), "GET")
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            data = json.loads(r.read().decode())["data"]
        return str(data[0]["id"])
    except Exception:
        return os.environ.get("DELEGATION_JUDGE_MODEL", "Qwen3.8-Flash-Next")


def _reply(url, model, question, text):
    """One chat request to one lane URL: the reply's first word ("yes"/"no") or None."""
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"{question}\n\nText:\n{text[:6000]}"},
        ],
        "max_tokens": 4,
        "temperature": 0,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    try:
        req = urllib.request.Request(url, json.dumps(payload).encode(),
                                     {"Content-Type": "application/json", **_auth()}, "POST")
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            raw = json.loads(r.read().decode())["choices"][0]["message"]["content"]
    except Exception:
        return None
    return _word(raw)


def _log(url, question, answer, ms):
    """One JSON row per judge call; best-effort, logging must never break the hook."""
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": "judge",
                                 "url": url, "question": str(question)[:120],
                                 "answer": answer, "ms": ms}) + "\n")
    except Exception:
        pass


def ask(question, text=""):
    """Ask the lane judge one yes/no question. "yes" | "no" | None (no lane / error)."""
    if os.environ.get("GATE_JUDGE", "").strip().lower() == "off":
        return None
    fake = os.environ.get("GATE_JUDGE_FAKE", "").strip().lower()
    if fake:
        return fake if fake in ("yes", "no") else None
    urls = [u.strip() for u in
            (os.environ.get("GATE_JUDGE_URLS") or DEFAULT_URLS).split(",") if u.strip()]
    started = time.monotonic()
    answer, used = None, ""
    for url in urls:
        used = url
        answer = _reply(url, _model(url.rsplit("/v1/", 1)[0]), question, text)
        if answer is not None:
            break
    _log(used, question, answer, int((time.monotonic() - started) * 1000))
    return answer
