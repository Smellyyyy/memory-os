"""Per-prompt skill picking for the Claude Code UserPromptSubmit hook.

Usage from the hook (kb/recall.py), where one Embedder is already loaded for
recall and is reused here -- this module never loads a model::

    from kb import skills

    p = skills.pick(cfg, prompt, embedder, session_id=session_id)
    block = skills.block(p)          # "" when nothing fits
    if block:
        emit(block)                  # hookSpecificOutput.additionalContext

Three stages, in cost order:

1. CATALOG (CPU only). Every ``SKILL.md`` under ``skills.roots`` is read and its
   frontmatter ``description`` (+ ``when_to_use``) is embedded on the CPU with
   the shared Embedder. The result is cached in ``skills.cache`` keyed by the
   set of ``(path, mtime)`` pairs, so an untouched skills tree costs one
   directory walk and no embedding at all.
2. SHORTLIST. The prompt is embedded once and dotted against every description
   (both sides L2-normalised, so a dot product IS the cosine); the best
   ``skills.shortlist`` candidates survive.
3. JUDGE. One chat call to the lane (``skills.judge_url``) names the one skill
   that fits, or ``none``. When the lane is down or answers unparseably the
   cosine winner is used -- but only above ``skills.fallback_min_cosine``, so a
   prompt that resembles nothing emits nothing.

The hook contract is fail-open and binding (same rule as kb.recall): no public
function here ever raises, and every failure path returns the empty value
documented on that function -- ``[]``, ``""``, ``"default"`` or ``None``. A
raised exception inside UserPromptSubmit blocks the user's prompt; a skill
picker that cannot see the skills is never worth that.
"""

import glob
import json
import os
import re
import time
import urllib.request

from kb.corpus import parse_frontmatter

# Every setting lives under cfg["skills"]. Reading them through setting() with
# these defaults is what lets the module work on a bare dict -- the hook builds
# cfg through kb.config, which may not carry a [skills] section at all.
DEFAULTS = {
    # Directory globs, each expanded then globbed. The plugin paths are two deep
    # on purpose: <marketplace>/plugins/<plugin>/skills and
    # <cache>/<plugin>/<version>/skills.
    "roots": [
        "~/.claude/skills",
        "~/claude-home/skills",
        "~/claude-home/skills-library",
        "~/.claude/plugins/cache/*/*/*/skills",
        "~/.claude/plugins/marketplaces/*/plugins/*/skills",
    ],
    # A SKILL.md at most this many directory levels below a root.
    "max_depth": 4,
    "cache": "~/.cache/kb/skills-catalog.json",
    "log": "~/.cache/kb/skill-pick-log.tsv",
    "log_max_bytes": 204800,
    "log_keep_lines": 1000,
    "judge_url": "http://127.0.0.1:8000/v1/chat/completions",
    "judge_key_file": "~/.config/kb/lane-api.key",
    # "" = discover it from GET <judge_url -> /v1/models> and cache it.
    "judge_model": "",
    "judge_timeout": 3.0,
    "shortlist": 6,
    "fallback_min_cosine": 0.40,
    "prompt_max_chars": 2000,
    "description_max_chars": 400,
    "enabled": True,
}

# Keys whose value is a filesystem path and therefore takes expanduser().
PATH_SETTINGS = ("cache", "log", "judge_key_file")

PRUNE_DIRS = frozenset((".git", "node_modules", "__pycache__"))

# The model id from /v1/models changes only when the lane is restacked; an hour
# is often enough to notice and never pays a GET per prompt.
JUDGE_MODEL_TTL = 3600.0
MODELS_TIMEOUT = 2.0
MAX_RESPONSE_BYTES = 4 * 1024 * 1024

SYSTEM_PROMPT = ("You pick which skill fits the user prompt. Answer with exactly "
                 "one skill name from the list, or none.")

# What a one-word judge answer is trimmed of before it is compared to the names.
ANSWER_STRIP = "`\"'.,!?;:"

WS_RE = re.compile(r"\s+")
FIELD_WS_RE = re.compile(r"[\t\n\r]+")


def setting(cfg, key):
    """One skills setting, falling back to DEFAULTS; path values are expanded.

    `(cfg.get("skills") or {})` rather than `cfg.get("skills", {})`: a config
    file that carries an empty `[skills]` table yields None, and the hook must
    not die over it.
    """
    val = (cfg.get("skills") or {}).get(key, DEFAULTS[key])
    if key in PATH_SETTINGS and isinstance(val, str):
        return os.path.expanduser(val)
    return val


# ------------------------------------------------------------- stage 1 ----

def _as_list(value):
    """roots accepts one pattern or a list; empty -> []."""
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    return [v for v in value if v]


def _flat(value):
    """Frontmatter value with every whitespace run collapsed to one space."""
    return WS_RE.sub(" ", str(value or "")).strip()


def _roots(cfg, extra_roots=()):
    """-> existing directories behind the configured globs plus extra_roots."""
    out = []
    for pattern in _as_list(setting(cfg, "roots")):
        for match in sorted(glob.glob(os.path.expanduser(str(pattern)))):
            if os.path.isdir(match):
                out.append(match)
    for path in _as_list(extra_roots):
        expanded = os.path.expanduser(str(path))
        if os.path.isdir(expanded):
            out.append(expanded)
    return out


BLOCK_MARKERS = frozenset((">", "|", ">-", "|-", ">+", "|+"))


def _block_value(lines, key):
    """-> the text of a YAML folded/literal block `key: >` (or |, >-, |-) in the
    frontmatter: the indented lines after the key, joined by single spaces;
    "" when the key is absent or not a block."""
    try:
        end = None
        for i in range(1, min(len(lines), 200)):
            if lines[i].strip() == "---":
                end = i
                break
        if not lines or lines[0].strip() != "---" or end is None:
            return ""
        for i in range(1, end):
            raw = lines[i]
            if raw.startswith(" ") or ":" not in raw:
                continue
            k, _sep, v = raw.partition(":")
            if k.strip() != key or v.strip() not in BLOCK_MARKERS:
                continue
            out = []
            for j in range(i + 1, end):
                nxt = lines[j]
                if nxt.strip() == "":
                    continue
                if not nxt.startswith(" "):
                    break
                out.append(nxt.strip())
            return " ".join(out)
        return ""
    except Exception:
        return ""


def _read_skill(path):
    """-> {"name", "description", "path", "mtime"} for one SKILL.md, or None.

    None means "not a pickable skill": unreadable, or no description to embed.
    A skill with nothing to say about when it applies cannot be matched against
    a prompt by either the cosine or the judge, so it is dropped here rather
    than picked by accident later.
    """
    try:
        mtime = os.path.getmtime(path)
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None
    fm, _body = parse_frontmatter(text.splitlines())
    lines = text.splitlines()
    desc = _flat(fm.get("description"))
    if desc in BLOCK_MARKERS:
        desc = _block_value(lines, "description")
    when = _flat(fm.get("when_to_use"))
    if when in BLOCK_MARKERS:
        when = _block_value(lines, "when_to_use")
    if when:
        desc = (desc + " " + when).strip()
    if not desc:
        return None
    name = _flat(fm.get("name")) or os.path.basename(os.path.dirname(path))
    return {"name": name, "description": desc,
            "path": os.path.abspath(path), "mtime": mtime}


def _walk_root(root, max_depth):
    """Yield one entry per SKILL.md at most `max_depth` levels below `root`.

    followlinks=True because the skills-library on this box IS a tree of
    symlinks; `seen` is what keeps that safe, pruning any directory whose
    realpath has already been walked.
    """
    root = os.path.abspath(root)
    seen = {os.path.realpath(root)}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
        rel = os.path.relpath(dirpath, root)
        depth = 0 if rel == "." else len(rel.split(os.sep))
        keep = []
        for name in sorted(dirnames):
            if name in PRUNE_DIRS or depth >= max_depth:
                continue
            real = os.path.realpath(os.path.join(dirpath, name))
            if real in seen:
                continue
            seen.add(real)
            keep.append(name)
        dirnames[:] = keep
        if "SKILL.md" not in filenames:
            continue
        entry = _read_skill(os.path.join(dirpath, "SKILL.md"))
        if entry is not None:
            yield entry


def scan(cfg, extra_roots=()):
    """-> [{"name", "description", "path", "mtime"}] sorted by name.

    Deduplicated on the exact `name`, newest mtime wins: two checkouts of the
    same plugin both advertise it, and the one the operator touched last is the
    one whose description describes the skill they are using. An unreadable file
    is skipped; nothing here raises.
    """
    try:
        max_depth = int(setting(cfg, "max_depth"))
        best = {}
        for root in _roots(cfg, extra_roots):
            for entry in _walk_root(root, max_depth):
                prev = best.get(entry["name"])
                if prev is None or entry["mtime"] > prev["mtime"]:
                    best[entry["name"]] = entry
        return [best[name] for name in sorted(best)]
    except Exception:
        return []


# -------------------------------------------------------- cache + stage 2 ----

def _load_cache(path):
    """The catalog cache as a dict; {} when it is missing or not readable JSON."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_cache(path, data):
    """Write the cache atomically. A failed write costs a rebuild, not a prompt."""
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, path)
    except Exception:
        pass


def _cache_matches(entries, cached_entries):
    """True when the cache describes exactly this scan (same paths + mtimes)."""
    if not entries:
        return False
    fresh = {(e["path"], e["mtime"]) for e in entries}
    old = set()
    for row in cached_entries or ():
        if not isinstance(row, dict):
            return False
        try:
            old.add((row["path"], row["mtime"]))
        except (KeyError, TypeError):
            return False
    return fresh == old


def _cached_vectors(entries, cached_entries):
    """Attach the cached vec to each fresh entry. -> list, or None to rebuild."""
    by_key = {}
    for row in cached_entries:
        try:
            by_key[(row["path"], row["mtime"])] = list(row["vec"])
        except (KeyError, TypeError, ValueError):
            return None
    out = []
    for entry in entries:
        vec = by_key.get((entry["path"], entry["mtime"]))
        if not vec:
            return None
        out.append(dict(entry, vec=vec))
    return out


def _embed_entries(cfg, embedder, entries):
    """Embed `name: description` for every entry. -> [{...entry, vec: [float]}]."""
    cap = int(setting(cfg, "description_max_chars"))
    texts = ["%s: %s" % (e["name"], e["description"][:cap]) for e in entries]
    out = []
    for entry, vec in zip(entries, embedder.embed_documents(texts)):
        out.append(dict(entry, vec=[float(x) for x in vec]))
    if len(out) != len(entries):
        return None
    return out


def catalog(cfg, embedder, extra_roots=()):
    """scan() + a "vec" key (list of floats) per entry. -> [] when it cannot be
    built (no entries, no embedder and no usable cache). Never raises.

    The cache is keyed on the set of (path, mtime) pairs only -- not on the
    description text. A skill that edits its own SKILL.md updates its mtime, so
    the pair set is a complete change detector for this scan; descriptions are
    read from the fresh scan on every call, so a rebuilt cache never carries
    stale prose next to a fresh vector.
    """
    try:
        entries = scan(cfg, extra_roots)
        if not entries:
            return []
        cache_path = setting(cfg, "cache")
        cached = _load_cache(cache_path)
        old_entries = cached.get("entries")
        old_entries = old_entries if isinstance(old_entries, list) else []
        if _cache_matches(entries, old_entries):
            reuse = _cached_vectors(entries, old_entries)
            if reuse is not None:
                return reuse
        if embedder is None:
            return []
        built = _embed_entries(cfg, embedder, entries)
        if built is None:
            return []
        # judge_model / judge_model_ts ride along: the model id cache lives in
        # this same file and a skills-tree rebuild must not cost a models GET.
        _write_cache(cache_path, {
            "entries": built,
            "judge_model": cached.get("judge_model", ""),
            "judge_model_ts": cached.get("judge_model_ts", 0),
        })
        return built
    except Exception:
        return []


def shortlist(qvec, entries, k):
    """-> [(cosine, entry)] for the best `k` by dot product, highest first.

    Both sides are L2-normalised (kb.index.Embedder normalises at both ends), so
    the dot product is the cosine and needs no denominator. Pure: an empty list,
    a non-positive k or a dimension mismatch gives [].
    """
    try:
        import numpy as np
        if not entries or k <= 0:
            return []
        mat = np.asarray([e["vec"] for e in entries], dtype="float32")
        q = np.asarray(qvec, dtype="float32").reshape(-1)
        sims = mat @ q
        order = np.argsort(-sims, kind="stable")
        return [(float(sims[int(i)]), entries[int(i)]) for i in order[:int(k)]]
    except Exception:
        return []


# ------------------------------------------------------------- stage 3 ----

def _api_key(cfg):
    """The first non-empty line of the key file, or "" (no Authorization header)."""
    try:
        with open(setting(cfg, "judge_key_file"), "r", encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    return line.strip()
    except OSError:
        pass
    return ""


def _auth_header(cfg):
    key = _api_key(cfg)
    return {"Authorization": "Bearer %s" % key} if key else {}


def _models_url(judge_url):
    return str(judge_url).replace("/v1/chat/completions", "/v1/models")


def _fetch_judge_model(cfg):
    """GET the models URL -> the first `id` under `data`, or "" on any failure."""
    try:
        req = urllib.request.Request(_models_url(setting(cfg, "judge_url")),
                                     headers=_auth_header(cfg))
        with urllib.request.urlopen(req, timeout=MODELS_TIMEOUT) as resp:
            data = json.loads(resp.read(MAX_RESPONSE_BYTES).decode("utf-8", "replace"))
        rows = data.get("data") if isinstance(data, dict) else None
        for row in rows or ():
            if isinstance(row, dict) and row.get("id"):
                return str(row["id"])
    except Exception:
        pass
    return ""


def judge_model(cfg):
    """The lane model id: the setting, else a cache entry under an hour old, else
    a GET. "default" when all three fail -- the lane's own server-side default,
    which is the right answer for a caller that never configured one.

    A discovery GET costs a second in the prompt path, so the id is cached in the
    catalog cache file (the same file, keyed judge_model / judge_model_ts) and
    reused for JUDGE_MODEL_TTL seconds.
    """
    try:
        configured = str(setting(cfg, "judge_model") or "")
        if configured:
            return configured
        cache_path = setting(cfg, "cache")
        cached = _load_cache(cache_path)
        model = str(cached.get("judge_model") or "")
        ts = cached.get("judge_model_ts")
        if model and isinstance(ts, (int, float)) and not isinstance(ts, bool):
            if (time.time() - float(ts)) < JUDGE_MODEL_TTL:
                return model
        model = _fetch_judge_model(cfg)
        if model:
            cached = dict(cached)
            cached["judge_model"] = model
            cached["judge_model_ts"] = time.time()
            _write_cache(cache_path, cached)
            return model
    except Exception:
        pass
    return "default"


def _judge_body(cfg, prompt, entries):
    """The chat request body. Built separately so the exact prompt the lane sees
    is readable (and assertable) without a network."""
    cap = int(setting(cfg, "description_max_chars"))
    lines = "\n".join("- %s: %s" % (e["name"], e["description"][:cap])
                      for e in entries)
    return {
        "model": judge_model(cfg),
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": "Skills:\n%s\n\nUser prompt:\n%s\n\n"
                                        "Answer (one name or none):"
             % (lines, (prompt or "")[:int(setting(cfg, "prompt_max_chars"))])},
        ],
        "max_tokens": 12,
        "temperature": 0,
        "chat_template_kwargs": {"enable_thinking": False},
    }


def _match_answer(content, entries):
    """One-word answer -> a name from `entries`, "none", or None.

    Compared case-insensitively, answered with the entry's EXACT name: the names
    are what the Skill tool menu carries, and a lowercased reply must not leak
    downstream as a skill that does not exist.
    """
    words = content.split()
    if not words:
        return None
    word = words[0].strip(ANSWER_STRIP).lower()
    if not word:
        return None
    if word == "none":
        return "none"
    for entry in entries:
        if str(entry.get("name", "")).lower() == word:
            return entry["name"]
    return None


def ask_judge(cfg, prompt, entries):
    """One chat call. -> a name from `entries`, the string "none", or None when
    the lane is unreachable or answered something unparseable.

    None means "no opinion", which is what makes the cosine fallback in pick()
    the right response: a dead lane must not silence the prompt, and a lane that
    invents a skill name must not emit it.
    """
    try:
        if not entries:
            return None
        headers = dict({"Content-Type": "application/json"}, **_auth_header(cfg))
        req = urllib.request.Request(
            setting(cfg, "judge_url"),
            data=json.dumps(_judge_body(cfg, prompt, entries)).encode("utf-8"),
            headers=headers)
        with urllib.request.urlopen(
                req, timeout=float(setting(cfg, "judge_timeout"))) as resp:
            data = json.loads(resp.read(MAX_RESPONSE_BYTES)
                              .decode("utf-8", "replace"))
        content = data["choices"][0]["message"]["content"]
    except Exception:
        return None
    if not isinstance(content, str):
        return None
    return _match_answer(content, entries)


# ------------------------------------------------------------ emission ----

def _choose(top, answer, floor):
    """-> the result dict for a judge answer, or None.

    A name the judge invented (not in `top`) is treated exactly like no answer:
    it cannot be emitted, because nothing scored it against the prompt.
    """
    if answer == "none":
        return None
    if answer:
        for score, entry in top:
            if entry["name"] == answer:
                return {"name": entry["name"], "path": entry["path"],
                        "source": "judge", "cosine": score}
    score, entry = top[0]
    if score >= floor:
        return {"name": entry["name"], "path": entry["path"],
                "source": "cosine", "cosine": score}
    return None


def pick(cfg, prompt, embedder, judge=None, extra_roots=(), session_id=""):
    """-> {"name", "path", "source", "cosine"} for the skill that fits, or None.

    `embedder` is the caller's already-loaded kb.index.Embedder (or None, which
    means no pick: nothing can be compared); it is never loaded here.
    `judge` defaults to ask_judge and is injectable so a test -- and any future
    second opinion -- can replace the lane without touching this flow.

    Every pick is logged, including the silent ones: the log is how the floor,
    the shortlist size and the judge prompt get tuned against real prompts.
    """
    try:
        if not setting(cfg, "enabled") or embedder is None:
            return None
        entries = catalog(cfg, embedder, extra_roots)
        if not entries:
            return None
        qvec = embedder.embed_query(prompt)
        ranked = shortlist(qvec, entries, len(entries))
        top = ranked[:int(setting(cfg, "shortlist"))]
        if not top:
            return None
        # The judge sees EVERY entry, in name order: a stable prompt head the
        # lane prefix-caches, and no skill can be lost to the cosine cut.
        pool = sorted(entries, key=lambda e: e["name"])
        answer = (judge or ask_judge)(cfg, prompt, pool)
        result = _choose(ranked, answer, float(setting(cfg, "fallback_min_cosine")))
        log_pick(cfg, session_id, prompt, top, answer, result)
        return result
    except Exception:
        return None


def block(p):
    """The additionalContext line for a pick; "" for None (emit nothing)."""
    if not p:
        return ""
    return ("Skill pick: `%s` fits this prompt (%s). Invoke it with the Skill "
            "tool now if it is in the menu; otherwise read %s before answering."
            % (p.get("name"), p.get("source"), p.get("path")))


def _field(value):
    """One TSV field: whitespace runs folded to spaces so a prompt can never
    forge extra columns."""
    return FIELD_WS_RE.sub(" ", str(value if value is not None else "-")).strip()


def log_pick(cfg, session_id, prompt, top, answer, result):
    """Append one TSV line: epoch, session, prompt, shortlist, answer, name,
    source. Fail-open -- it runs after the block is decided, so a broken log can
    never change what was emitted.

    The shortlist column is what makes the file auditable: `answer` against
    `name:score` shows how often the judge overrode a strong cosine, which is
    the one number that decides whether stage 3 earns its latency.
    """
    try:
        path = setting(cfg, "log")
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        ranked = ",".join("%s:%.2f" % (e["name"], score) for score, e in top)
        line = "\t".join([
            str(int(time.time())),
            _field(session_id),
            _field((prompt or "")[:120]),
            _field(ranked),
            _field(answer),
            _field(result["name"] if result else None),
            _field(result["source"] if result else None),
        ]) + "\n"
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line)
        if os.path.getsize(path) <= int(setting(cfg, "log_max_bytes")):
            return
        keep = int(setting(cfg, "log_keep_lines"))
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
        with open(path, "w", encoding="utf-8") as fh:
            fh.writelines(lines[-keep:])
    except Exception:
        pass
