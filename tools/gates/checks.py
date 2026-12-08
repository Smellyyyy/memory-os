"""The five gate checks: signature, counter, scan, question, evidence.

Usage (library; not run standalone):

    from tools.gates import checks
    result = checks.evaluate(rule, evn, target, nbytes, ctx)   # {"fired": bool, ...}

SPEC §3. A check never raises and never blocks: an unusable scanner counts as zero hits
(fail open). `ctx` carries the session state, the rules-by-id map (for question fallbacks)
and the callable used to ask the lane judge.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import time
from pathlib import Path

__all__ = ["evaluate", "SCANNERS", "DEFAULT_SCANNER", "scanner_path"]

# name -> script path, the table a `scan` rule's `scanner:` picks from
SCANNERS = {"ai-tells": str(Path(__file__).resolve().parents[2] / "skills" / "ai-tell-gate" / "scripts" / "ai-tell-scan.py")}
DEFAULT_SCANNER = SCANNERS["ai-tells"]
SCANNER_TIMEOUT = 10


def scanner_path(name):
    """Path of a named scanner; $GATE_SCANNER overrides it wholesale (tests, swaps)."""
    override = os.environ.get("GATE_SCANNER", "").strip()
    if override:
        return override
    return SCANNERS.get(name, DEFAULT_SCANNER)


def _scan(rule, evn, target):
    """Number of hit lines the rule's scanner reports for this event's content."""
    script = scanner_path(rule.check.get("scanner", "ai-tells"))
    tmp = None
    path = target if (evn.get("event") == "Stop" and target) else None
    if path is None:
        try:
            with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as fh:
                fh.write(evn.get("content") or "")
                tmp = path = fh.name
        except Exception:
            return 0
    try:
        proc = subprocess.run(["python3", script, path], capture_output=True, text=True,
                              timeout=SCANNER_TIMEOUT)
    except Exception:
        return 0
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except Exception:
                pass
    if proc.returncode not in (0, 1):        # usage error / missing scanner -> no hits, fail open
        return 0
    return sum(1 for line in (proc.stdout or "").splitlines() if line.strip())


def _sidecar_missing(rule, target):
    """True when the rule's sidecar file for `target` is missing or empty."""
    path = (rule.check.get("sidecar") or "").replace("{target}", target or "")
    if not path:
        return False
    try:
        return os.path.getsize(path) == 0
    except OSError:
        return True


def _run_fallback(rule, evn, target, nbytes, ctx):
    """Run the check of the rule named in `fallback`, once (no cycles, depth-limited)."""
    fallback = rule.check.get("fallback")
    if not fallback:
        return None
    asked = ctx.setdefault("_asked", set())
    if fallback in asked:
        return None
    other = (ctx.get("rules_by_id") or {}).get(fallback)
    if other is None:
        return None
    asked.add(fallback)
    try:
        return evaluate(other, evn, target, nbytes, ctx)
    finally:
        asked.discard(fallback)


def evaluate(rule, evn, target, nbytes, ctx):
    """Run the rule's check.

    Returns {"fired", "id", "verdict", "judge", "ms", "detail"} - `id`/`verdict` name the rule
    that actually fired (a question's fallback when the judge did not answer "yes"), plus an
    optional "target" override for evidence rules on Stop.
    """
    out = {"fired": False, "id": rule.id, "verdict": rule.verdict, "judge": None,
           "ms": 0, "detail": ""}
    ctype = rule.check.get("type")

    if ctype == "signature":
        out["fired"] = True
        return out

    if ctype == "counter":
        state = ctx.get("state")
        name = rule.check.get("name") or "counter"
        key = rule.check.get("key", "session")
        distinct = bool(rule.check.get("distinct"))
        counted = target if key == "file" else None
        count = state.bump(name, counted, distinct) if state else 0
        threshold = rule.check.get("threshold", 0)
        out["detail"] = f"{name}={count} (threshold {threshold})" + (f" on {target}" if counted else "")
        out["fired"] = count > threshold
        return out

    if ctype == "scan":
        hits = _scan(rule, evn, target)
        min_hits = rule.check.get("min_hits", 1)
        out["detail"] = f"{hits} scan hit(s), min {min_hits}"
        out["fired"] = hits >= min_hits
        return out

    if ctype == "question":
        started = time.monotonic()
        asker = ctx.get("ask") or (lambda q, t: None)
        try:
            answer = asker(rule.check.get("text", ""), evn.get("content") or "")
        except Exception:
            answer = None
        out["ms"] = int((time.monotonic() - started) * 1000)
        out["judge"] = answer
        if answer == "yes":
            out["fired"] = True
            out["detail"] = "judge: yes"
            return out
        sub = _run_fallback(rule, evn, target, nbytes, ctx)
        if sub is not None and sub.get("fired"):
            out["fired"] = True
            out["id"] = sub["id"]
            out["verdict"] = sub["verdict"]
            out["detail"] = f"judge: {answer}; fallback {sub['id']}: {sub['detail']}"
            if sub.get("target"):
                out["target"] = sub["target"]
            return out
        out["detail"] = f"judge: {answer}" + (f"; fallback {sub['id']}: {sub['detail']}"
                                             if sub is not None else "; no fallback")
        return out

    if ctype == "evidence":
        state = ctx.get("state")
        if rule.check.get("targets", "matched") == "written" and evn.get("event") == "Stop":
            paths = list(state.written_paths) if state else []
            missing = [p for p in paths if _sidecar_missing(rule, p)]
            out["detail"] = f"{len(missing)} of {len(paths)} written path(s) without audit sidecar"
            out["fired"] = bool(missing)
            if missing:
                out["target"] = missing[0]
            return out
        out["fired"] = _sidecar_missing(rule, target)
        out["detail"] = "sidecar missing or empty" if out["fired"] else "sidecar present"
        return out

    return out
