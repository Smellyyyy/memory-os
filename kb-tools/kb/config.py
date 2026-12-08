"""Config discovery, defaults, path expansion and validation.

Lookup order, first hit wins: $KB_CONFIG, ~/.config/kb/kb.toml, built-in
DEFAULTS. A file is merged over the defaults key by key at the leaf level; a
list key given in the file REPLACES the default list. Only two env overrides
exist, applied after the merge: KB_LLM_URL and KB_LLM_MODEL.

A key the file carries that DEFAULTS has no slot for is still ignored, but it
is reported: load_config returns the list of complaints as cfg["_warnings"],
and cli.main prints them on stderr for every command except hook mode.
"""

import copy
import os
import tomllib


class ConfigError(Exception):
    """A config file is unreadable or unparseable. Never silently ignored."""


DEFAULTS = {
    "stores": {
        "roots": [
            "~/.claude/projects/*/memory",
            "~/claude-home/projects/*",
        ],
        "exclude": [
            "*/.git",
            "*/node_modules",
            "*/__pycache__",
            "*/.venv",
            "*/venv",
            "*/.proposals",
            "*/projects/*-AppData-Local-Temp-*",
            "*/projects/*claude-tmp-*",
            "*/_trash-*",
        ],
        "max_file_bytes": 2097152,
        # Store LABELS (the files.store column) that hygiene reports skip. kb
        # lint runs no per-store checks for them and kb consolidate never
        # compares their files. Search and recall keep indexing them.
        "report_exclude": [],
    },
    # No head project by default: the shipped code names no machine and no
    # operator. An adopter fills these in; kb.toml.example carries a worked
    # example. While head.path is empty every head-dependent path -- the
    # registry parse, the references glob and the head tree files -- is skipped
    # by corpus.discover(), so discovery yields store files only.
    "head": {
        "name": "",
        "path": "",
        "registry": "",
        "references_glob": "",
    },
    "projects": {
        "tree_files": ["CLAUDE.md", "NEXT_SESSION.md", "rules.md"],
        "tree_globs": ["references/*.md", "docs/*.md"],
    },
    "schema": {
        "index_basenames": ["MEMORY.md", "ARCHIVE.md", "RULES.md", "ANSWERS.md"],
        "answers_basename": "ANSWERS.md",
    },
    "index": {
        "path": "~/.cache/kb/index.sqlite",
        "lock_path": "~/.cache/kb/index.lock",
        "chunk_target_words": 220,
        "chunk_max_words": 300,
        "chunk_min_words": 60,
        # fp32, 384-dim. fp32 matmul has a fast path on every x86 CPU, while
        # an int8 model (e.g. BAAI/bge-small-en-v1.5) only has one where the
        # CPU carries VNNI. Measured on a 16-core desktop CPU, no VNNI: 154 chunks/s
        # here against 3.2 for int8 bge-small-en-v1.5 and 30 for fp32
        # bge-small-en, with better hit@1 on a real KB.
        "embed_model": "sentence-transformers/all-MiniLM-L6-v2",
        "embed_dim": 384,
        "embed_cache_dir": "~/.cache/kb/models",
    },
    # kb code: per-repo code retrieval (symbol-aware chunks, FTS5 + cosine +
    # RRF). One SQLite per root under index_dir, never in the prose index.
    "code": {
        "roots": [],
        "index_dir": "~/.cache/kb/code",
        "exclude": ["*/.git", "*/node_modules", "*/.venv", "*/venv", "*/dist",
                    "*/build", "*/__pycache__", "*/vendor", "*/site-packages",
                    "*/.next", "*/coverage", "*.min.js", "*.min.css", "*.lock"],
        "include_ext": [".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cs", ".java",
                        ".go", ".rs", ".rb", ".php", ".kt", ".swift", ".c", ".h",
                        ".cpp", ".hpp", ".cc", ".sql", ".sh", ".ps1", ".vue", ".svelte"],
        "max_file_bytes": 1048576,
        "max_chunk_lines": 120,
        "window_lines": 60,
        "window_overlap": 10,
        "embed_model": "sentence-transformers/all-MiniLM-L6-v2",
        "embed_dim": 384,
        "embed_chars": 1200,
        "refresh_after_minutes": 30,
        "max_hits": 8,
        "max_bytes": 1200,
        "max_per_file": 2,
        "bm25_candidates": 30,
        "semantic_candidates": 30,
        "semantic_min_score": 0.25,
        "rrf_k": 10,
        "rrf_weight_bm25": 1.0,
        "rrf_weight_semantic": 1.5,
    },
    "recall": {
        "max_pointers": 8,
        "max_bytes": 1000,
        "snippet_chars": 110,
        "bm25_candidates": 20,
        "semantic_candidates": 12,
        # Candidate floor for the cosine list, NOT a confidence gate. Measured
        # on a live index with fp32 all-MiniLM-L6-v2: a correct hit
        # scores 0.39 to 0.68 and a contentless prompt tops out around 0.33,
        # so the old 0.55 admitted almost nothing and fusion silently ran on
        # BM25 + graph alone. See recall.followup_min_semantic.
        "semantic_min_score": 0.30,
        "graph_candidates": 12,
        "graph_seeds": 3,
        "graph_hops": 2,
        # Lowered from the textbook 60 on 2026-08-28. RRF's k damps rank
        # differences; at 60 the gap between cosine rank 1 and rank 12 is
        # 1/61 vs 1/72, so a barely-above-floor candidate scored almost as
        # high as the best hit and the fused order was decided by noise.
        # Standard RRF assumes many long lists; this has three short ones.
        # Measured over a 7-project prompt battery, k=10 put the correct file
        # at rank 1 on 6 of 7.
        "rrf_k": 10,
        # Per-list RRF weights, in list order: BM25, cosine, graph, record-id.
        # Equal weights let a generic keyword ("summary", "calls") carry a whole
        # shelf of unrelated files past the one file that is actually about
        # the prompt, and the graph list inherits that error because its seeds
        # come from the BM25 head. Cosine is the list that knows what the
        # prompt is ABOUT, so it is weighted up and the derived graph down.
        "rrf_weight_bm25": 1.0,
        "rrf_weight_semantic": 2.0,
        "rrf_weight_graph": 0.6,
        "rrf_weight_id": 3.0,      # a record whose id the prompt names outranks prose that merely mentions the words
        "id_candidates": 8,
        "answer_max_bytes": 400,
        "min_prompt_words": 4,
        "scope_match_terms": 2,
        "max_query_terms": 8,
        "session_dir": "~/.cache/kb/sessions",
        "session_marker_days": 7,
        "recall_log": "~/.cache/kb/recall-log.tsv",
        "recall_log_max_bytes": 204800,
        "recall_log_keep_lines": 1000,
        "refresh_after_hours": 24,
        "refresh_budget_seconds": 2.0,
        # "every-prompt": recall runs on every prompt of the session. The first
        # prompt emits the full block; every later prompt emits only the hits
        # whose cosine clears followup_min_semantic.
        # "first-prompt": the legacy once-per-session shot, nothing after it.
        "hook_mode": "every-prompt",
        # Emission gate for prompts after the first. Deliberately LOW: a
        # false-positive pointer costs about 200 tokens, a MISS costs a
        # redundant probe or a re-derivation, so this errs toward firing.
        # 0.30 is the same floor as semantic_min_score, i.e. "emit whenever the
        # cosine list found anything at all". Measured on the live index:
        # correct topical hits 0.39-0.68; "sounds good, go ahead and commit
        # that" 0.24, "no that is wrong, try the other approach" 0.17, "what do
        # you think about that idea" 0.20 -- all silent. Trivial prompts ("ok
        # thanks", "yes do it", "please fix that") never reach the threshold at
        # all: followup_min_prompt_words stops them first.
        "followup_min_semantic": 0.30,
        # Prompts shorter than this are skipped outright on a followup.
        "followup_min_prompt_words": 5,
        "followup_max_pointers": 5,
        "followup_max_bytes": 1500,
        # PreToolUse/Agent recall is UNCONDITIONAL -- no similarity gate. An
        # agent dispatch is expensive enough that always paying ~1.5 KB to
        # maybe skip it is the cheap side of the trade.
        "agent_max_pointers": 5,
        "agent_max_bytes": 1500,
    },
    "skills": {
        # Per-prompt skill pick (kb/skills.py): SKILL.md descriptions embedded
        # on the CPU, cosine shortlist, one chat call to the lane judge; judge
        # down -> cosine fallback above fallback_min_cosine.
        "enabled": True,
        "roots": [
            "~/.claude/skills",
            "~/claude-home/skills",
            "~/claude-home/skills-library",
            "~/.claude/plugins/cache/*/*/*/skills",
            "~/.claude/plugins/marketplaces/*/plugins/*/skills",
        ],
        "max_depth": 4,
        "cache": "~/.cache/kb/skills-catalog.json",
        "log": "~/.cache/kb/skill-pick-log.tsv",
        "log_max_bytes": 204800,
        "log_keep_lines": 1000,
        "judge_url": "http://127.0.0.1:8000/v1/chat/completions",
        "judge_key_file": "~/.config/kb/lane-api.key",
        "judge_model": "",
        "judge_timeout": 3.0,
        "shortlist": 6,
        "fallback_min_cosine": 0.40,
        "prompt_max_chars": 2000,
        "description_max_chars": 400,
    },
    "lint": {
        "bloat_line_chars": 500,
        "bloat_file_bytes": 16384,
        "decay_days": 60,
        "overlap_max_age_days": 7,
        # Vendor / API / service / box names that make a fact SHARED: more than
        # one project will want it, so a registry under head.references_glob has
        # to point at the file. UNSHARED fires on a tier 1 fact file that names
        # one and that no registry cites. Empty ships the check OFF, because the
        # list is per-machine -- seed it from the rows of that machine's
        # shared-facts registry, never from here.
        "shared_terms": [],
    },
    "consolidate": {
        "overlap_min": 0.80,
        "overlap_out": "~/.cache/kb/overlap.tsv",
        "proposals_dirname": ".proposals",
        "max_pairs": 10,
        "max_source_chars": 24000,
        "request_timeout_seconds": 120,
        "llm_url": "",
        "llm_model": "",
    },
}

# Scalar keys whose value is a filesystem path or a glob over paths.
PATH_KEYS = (
    ("head", "path"),
    ("head", "registry"),
    ("head", "references_glob"),
    ("index", "path"),
    ("index", "lock_path"),
    ("index", "embed_cache_dir"),
    ("recall", "session_dir"),
    ("recall", "recall_log"),
    ("skills", "cache"),
    ("skills", "log"),
    ("skills", "judge_key_file"),
    ("consolidate", "overlap_out"),
    ("code", "index_dir"),
    ("code", "roots"),
)

USER_CONFIG = "~/.config/kb/kb.toml"

# Top-level keys that are not in DEFAULTS but are still legitimate: the two
# consolidate LLM settings are also accepted at the top level. Anything else
# outside DEFAULTS is a typo until proven otherwise.
KNOWN_EXTRA_KEYS = ("llm_url", "llm_model")

UNKNOWN_KEY_WARNING = "unknown config key: %s (ignored)"


def expand_path(value, base=None):
    """Expand ~ and $VAR, then make absolute against `base` (or cwd)."""
    p = os.path.expandvars(os.path.expanduser(str(value)))
    if not os.path.isabs(p):
        p = os.path.join(base or os.getcwd(), p)
    return os.path.normpath(p)


def deep_merge(base, over):
    """Merge `over` onto `base` leaf by leaf. A list in `over` replaces."""
    out = dict(base)
    for key, val in over.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], val)
        else:
            out[key] = val
    return out


def unknown_keys(data, defaults=None, prefix=""):
    """-> dotted paths in `data` that DEFAULTS has no slot for, in file order.

    Walked recursively, but an unknown SECTION stops the walk and is reported
    once by its own name -- the section is the mistake, not each key under it.
    A key whose value is the wrong shape (a table where a scalar is expected)
    is not reported here: the slot exists, and shape is not this check's job.
    """
    if defaults is None:
        defaults = DEFAULTS
    found = []
    for key, val in data.items():
        if key not in defaults:
            if not prefix and key in KNOWN_EXTRA_KEYS:
                continue
            found.append(prefix + key)
            continue
        if isinstance(val, dict) and isinstance(defaults[key], dict):
            found.extend(unknown_keys(val, defaults[key], prefix + key + "."))
    return found


def _read_toml(path):
    try:
        with open(path, "rb") as fh:
            return tomllib.load(fh)
    except OSError as exc:
        raise ConfigError("kb: cannot read config %s: %s" % (path, exc))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError("kb: cannot parse config %s: %s" % (path, exc))


def load_config(env=None):
    """-> the merged config dict. Raises ConfigError on an unusable file."""
    env = os.environ if env is None else env
    base = None
    explicit = env.get("KB_CONFIG")
    if explicit:
        path = os.path.expanduser(explicit)
        data = _read_toml(path)
        base = os.path.dirname(os.path.abspath(path))
    else:
        user = os.path.expanduser(USER_CONFIG)
        if os.path.exists(user):
            data = _read_toml(user)
            base = os.path.dirname(os.path.abspath(user))
        else:
            data = {}
    # deep_merge only shallow-copies each level, so a section absent from
    # `data` would come back as the very DEFAULTS dict object -- and the path
    # expansion below would write absolute paths back into the module global.
    cfg = deep_merge(copy.deepcopy(DEFAULTS), data)
    # Unknown keys stay ignored -- a config file has to survive a version skew
    # -- but never in silence: a typo'd `[index] db =` merged cleanly once and
    # the run then indexed to the DEFAULT path, clobbering the live index.
    cfg["_warnings"] = [UNKNOWN_KEY_WARNING % k for k in unknown_keys(data)]

    for section, key in PATH_KEYS:
        val = cfg.get(section, {}).get(key)
        if isinstance(val, list):
            cfg[section][key] = [expand_path(v, base) for v in val if v]
        elif val:
            cfg[section][key] = expand_path(val, base)
    cfg["stores"]["roots"] = [expand_path(r, base) for r in cfg["stores"]["roots"]]

    url = env.get("KB_LLM_URL")
    if url:
        cfg["consolidate"]["llm_url"] = url
    model = env.get("KB_LLM_MODEL")
    if model:
        cfg["consolidate"]["llm_model"] = model
    return cfg
