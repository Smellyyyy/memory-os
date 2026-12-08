"""Recall: three ranked lists, RRF fusion, the layer stop, byte-capped emission,
and the UserPromptSubmit hook.

The three lists are BM25 over the FTS index, cosine over the stored vectors, and
an undirected walk over `links`. They are fused by reciprocal rank (spec 3.5),
run past the answers layer stop (3.6), and packed into a byte-capped block (3.7).

The hook contract is fail-open and binding (spec 3.2): any error yields exit 0
with no output. Exit code 2 would block the user's prompt and is never produced.
Every function here therefore swallows its own errors and returns an empty list
rather than raising into the caller.
"""

import json
import os
import re
import sqlite3
import sys
import time

from kb import index as kbindex

# Lifted verbatim from kb_recall_hook.py lines 66 to 74.
STOPWORDS = frozenset("""
    that this with from have what when where which will would could should
    about there their they them then than also just like need want make made
    some more only into over after before being been does doing dont cant
    your youre lets please thing things something anything everything really
    very much many still going gonna know think look trying tried talk tell
    give take come came back down here each other another same both because
    while every again once done cannot able want wants
""".split())

TERM_RE = re.compile(r"[a-z0-9][a-z0-9_.-]{3,}")
QUERY_CHARS = 300

# Everything outside this set is stripped before a term reaches FTS5, so no
# operator character (* " ( ) : ^ - + NEAR) can survive into the MATCH string.
FTS_SAFE_RE = re.compile(r"[^0-9A-Za-z_.\- ]+")
# The shortest sanitized term still worth matching on.
FTS_MIN_TERM = 2

# files.type values the indexer assigns to schema.index_basenames (MEMORY.md,
# ARCHIVE.md, RULES.md -> "index"; ANSWERS.md -> "answers"). They are link hubs
# and are cut out of the recall graph entirely -- see graph_list.
HUB_TYPES = ("index", "answers")


def extract_terms(prompt, max_terms=8):
    """Lifted from kb_recall_hook.py lines 120 to 130: lowercase, the term regex,
    minimum 4 characters, the stopword list, capped in first-seen order."""
    words = TERM_RE.findall((prompt or "").lower())
    terms = []
    for w in words:
        w = w.strip(".-")
        if len(w) < 4 or w in STOPWORDS or w in terms:
            continue
        terms.append(w)
        if len(terms) >= max_terms:
            break
    return terms


def file_meta(conn, file_ids):
    """-> {file_id: {path, store, tier, type, title, mtime, modified, last_verified}}

    Unknown ids are simply absent from the mapping.
    """
    out = {}
    for fid in set(file_ids):
        if fid is None:
            continue
        row = conn.execute(
            "SELECT path, store, tier, type, title, mtime, modified, last_verified "
            "FROM files WHERE id = ?", (fid,)).fetchone()
        if row:
            out[fid] = dict(zip(("path", "store", "tier", "type", "title", "mtime",
                                 "modified", "last_verified"), row))
    return out


def fts_terms(terms):
    """Sanitize raw terms for FTS5: drop every operator character, then drop what
    is left if it is shorter than FTS_MIN_TERM. -> [str]."""
    out = []
    for term in terms or ():
        clean = FTS_SAFE_RE.sub(" ", str(term))
        clean = " ".join(clean.replace("-", " ").split()).strip(".-_")
        if len(clean) < FTS_MIN_TERM:
            continue
        if clean not in out:
            out.append(clean)
    return out


def fts_query(terms):
    """OR of double-quoted terms, so FTS5 operator characters cannot leak in.
    -> the MATCH string, or "" when nothing survives sanitizing."""
    safe = fts_terms(terms)
    return " OR ".join('"%s"' % t.replace('"', '""') for t in safe)


def bm25_list(conn, terms, limit):
    """FTS5 MATCH over chunks_fts, ranked by bm25() ascending, rolled up to one
    row per file keeping the single best chunk. -> [(file_id, chunk_id)].

    The sort carries an explicit `file_id, id` tiebreak: bm25 ties are common
    (a whole shelf of files can share one score) and the RANK of each row is what
    RRF fusion consumes downstream, so an arbitrary tie order would make fusion
    non-deterministic run to run.

    Empty (never an exception) when no term survives sanitizing, so a prompt of
    only stopwords or punctuation costs nothing and blocks nothing.
    """
    query = fts_query(terms)
    if not query:
        return []
    try:
        rows = conn.execute(
            "SELECT c.file_id, c.id, bm25(chunks_fts) AS score "
            "FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.rowid "
            "WHERE chunks_fts MATCH ? "
            "ORDER BY score ASC, c.file_id ASC, c.id ASC LIMIT ?",
            (query, limit * 20)).fetchall()
    except Exception:
        return []
    out, seen = [], set()
    for file_id, chunk_id, _score in rows:
        if file_id in seen:
            continue
        seen.add(file_id)
        out.append((file_id, chunk_id))
        if len(out) >= limit:
            break
    return out


def semantic_list(conn, cfg, prompt, limit, embedder=None, scores_out=None):
    """Embed the truncated prompt, dot it against every stored vector (they are
    L2-normalized at write, so a dot product IS the cosine), keep chunks at or
    above recall.semantic_min_score, roll up to one row per file.
    -> [(file_id, chunk_id)], best first.

    The gate is the vectors table plus the embedder, nothing else: [] when no
    vector row exists, and [] when `embedder` is None. The embedder is NEVER
    loaded here -- the model costs seconds to build, so the caller loads one per
    process and passes it down (kbindex.load_embedder returns None when
    fastembed or the model files are unavailable).

    Ties are ordered deterministically: the fetch is ordered by chunk_id and the
    sort is stable, so equal cosines always come back in the same order and the
    ranks handed to RRF fusion do not move between runs.

    `scores_out`, when a dict is passed, is filled with {file_id: best cosine}
    for every file that made the list. The followup emission gate needs the raw
    similarity and RRF has thrown it away by the time fusion is done, so it is
    handed back here rather than recomputed.
    """
    if embedder is None:
        return []
    rows = conn.execute(
        "SELECT v.chunk_id, c.file_id, v.vec FROM vectors v "
        "JOIN chunks c ON c.id = v.chunk_id ORDER BY v.chunk_id ASC").fetchall()
    if not rows:
        return []
    try:
        import numpy as np
        qvec = np.asarray(embedder.embed_query((prompt or "")[:QUERY_CHARS]),
                          dtype="float32")
        mat = kbindex.unpack_vectors([r[2] for r in rows], cfg["index"]["embed_dim"])
        sims = mat @ qvec
        order = np.argsort(-sims, kind="stable")
    except Exception:
        return []
    floor = cfg["recall"]["semantic_min_score"]
    out, seen = [], set()
    for idx in order:
        score = float(sims[int(idx)])
        if score < floor:
            break
        chunk_id, file_id, _blob = rows[int(idx)]
        if file_id in seen:
            continue
        seen.add(file_id)
        out.append((file_id, chunk_id))
        if scores_out is not None:
            scores_out[file_id] = score
        if len(out) >= limit:
            break
    return out


def graph_list(conn, seed_file_ids, hops, limit):
    """Breadth-first over `links` treated as UNDIRECTED, to `hops` hops. Seeds are
    excluded from the result. Ranked hop ascending, in-degree descending, tier
    ascending, path ascending. -> [file_id].

    Cross-store edges are followed: recall wants the neighbourhood of an idea
    wherever it lives. (`kb graph` restricts to one store; this does not.)

    INDEX FILES ARE NOT PART OF THE GRAPH. MEMORY.md, ARCHIVE.md, RULES.md and
    ANSWERS.md link to everything in their store, so an undirected walk through
    one of them connects every file to every other file and the graph list
    degenerates into "the whole store". Their edges are dropped before the walk,
    so they are neither traversed THROUGH nor returned. `files.type` carries the
    classification the indexer derived from schema.index_basenames, which is why
    graph_list needs no cfg.
    """
    seeds = [s for s in seed_file_ids if s is not None]
    if not seeds:
        return []
    hubs = {r[0] for r in conn.execute(
        "SELECT id FROM files WHERE type IN (%s)"
        % ",".join("?" * len(HUB_TYPES)), HUB_TYPES)}
    adj = {}
    for src, dst in conn.execute(
            "SELECT src_file_id, dst_file_id FROM links WHERE dst_file_id IS NOT NULL"):
        if src in hubs or dst in hubs:
            continue
        adj.setdefault(src, set()).add(dst)
        adj.setdefault(dst, set()).add(src)
    indeg = dict(conn.execute(
        "SELECT dst_file_id, COUNT(DISTINCT src_file_id) FROM links "
        "WHERE dst_file_id IS NOT NULL GROUP BY dst_file_id"))

    dist = {s: 0 for s in seeds}
    queue = list(seeds)
    while queue:
        cur = queue.pop(0)
        d = dist[cur]
        if d >= hops:
            continue
        for nxt in sorted(adj.get(cur, ())):
            if nxt not in dist:
                dist[nxt] = d + 1
                queue.append(nxt)

    reached = [fid for fid, d in dist.items() if d > 0 and fid not in hubs]
    if not reached:
        return []
    meta = file_meta(conn, reached)
    reached = [fid for fid in reached if fid in meta]
    reached.sort(key=lambda fid: (dist[fid], -indeg.get(fid, 0),
                                  meta[fid]["tier"], meta[fid]["path"]))
    return reached[:limit]


def id_list(conn, prompt, limit):
    """The fourth ranked list: the records whose id the prompt names.

    After kb.index's record mode, a registry record is one chunk whose heading
    is the record id, so "the prompt names a record id" is a heading match:
    the candidate ids are every contiguous n-gram of the prompt's lowercase
    tokens for n in 1..4, joined by "-" (a single token only when it is at
    least 3 characters), and one SQL query keeps the chunks whose heading is a
    candidate in a YAML file.

    Score per file = the sum over its matched chunks of
    (2 x the number of "-"-separated tokens in the matched id) + 1 for every
    query term from extract_terms(prompt) that appears in that chunk's text as
    a YAML field key, i.e. matches `term:` at the start of some line. Files
    sort by score descending, then path ascending; the chunk kept per file is
    its highest-scoring matched chunk. Cut to `limit` -> [(file_id, chunk_id)].

    No prompt tokens -> []. Never raises: a missing `chunks` table or a bad
    prompt -> [].
    """
    tokens = re.findall(r"[a-z0-9]+", (prompt or "").lower())
    if not tokens:
        return []
    ngrams = set()
    for n in range(1, 5):
        for i in range(len(tokens) - n + 1):
            gram = "-".join(tokens[i:i + n])
            if n == 1 and len(gram) < 3:
                continue
            ngrams.add(gram)
    if not ngrams:
        return []
    try:
        rows = conn.execute(
            "SELECT c.file_id, c.id, c.heading, c.text, f.path FROM chunks c "
            "JOIN files f ON f.id = c.file_id "
            "WHERE c.heading IN (%s) "
            "AND (f.path LIKE '%%.yaml' OR f.path LIKE '%%.yml')"
            % ",".join("?" * len(ngrams)), tuple(ngrams)).fetchall()
    except sqlite3.Error:
        return []
    if not rows:
        return []
    terms = extract_terms(prompt)
    # A term counts when the chunk carries it as a YAML field key: a line that
    # is the term followed by a colon ("gpus:" on the box-a record).
    key_res = [re.compile(r"^\s*%s:" % re.escape(t)) for t in terms]
    scores = {}
    best = {}
    path_of = {}
    for file_id, chunk_id, heading, text, path in rows:
        score = 2 * len(heading.split("-"))
        if key_res:
            lines = text.split("\n")
            for kre in key_res:
                if any(kre.match(line) for line in lines):
                    score += 1
        scores[file_id] = scores.get(file_id, 0) + score
        if best.get(file_id, (-1, None)) < (score, chunk_id):
            best[file_id] = (score, chunk_id)
        path_of[file_id] = path
    out = sorted(scores, key=lambda fid: (-scores[fid], path_of[fid]))[:limit]
    return [(fid, best[fid][1]) for fid in out]


# ------------------------------------------------------------- fusion ----

# Tie-break order for files whose RRF scores are equal (spec 3.5). Anything not
# listed sorts after every listed type, alphabetically among itself.
TYPE_RANK = {"answers": 0, "index": 1, "registry": 2, "fact": 3, "tracker": 4}


def _type_key(meta_row):
    t = meta_row.get("type", "") or ""
    return (TYPE_RANK.get(t, len(TYPE_RANK)), "" if t in TYPE_RANK else t)


def rrf_fuse(lists, k, meta, weights=None):
    """Weighted reciprocal rank fusion (spec 3.5).

    score(f) = sum over lists of w_list / (k + rank), rank 1-based. A file absent
    from a list contributes nothing. `weights` is parallel to `lists`; omit it
    (or pass None) and every list weighs 1.0, which is the original behaviour.
    Ties break on tier ascending, then type rank, then path ascending -- and on
    nothing else, so the order is stable run to run.
    -> [(file_id, score, {'ranks': {list_index: rank}})].

    A file id with no `meta` row sorts last rather than raising: the lists are
    built from live SQL and the caller filters unknown ids out itself.
    """
    scores, ranks = {}, {}
    for li, lst in enumerate(lists):
        try:
            w = float(weights[li]) if weights else 1.0
        except (IndexError, TypeError, ValueError):
            w = 1.0
        seen = set()
        for i, fid in enumerate(lst):
            if fid in seen:          # one rank per list per file
                continue
            seen.add(fid)
            scores[fid] = scores.get(fid, 0.0) + w / (k + i + 1)
            ranks.setdefault(fid, {})[li] = i + 1

    def sort_key(fid):
        row = meta.get(fid) or {}
        return ((-scores[fid], row.get("tier", 9)) + _type_key(row)
                + (row.get("path", ""),))

    return [(fid, scores[fid], {"ranks": ranks[fid]})
            for fid in sorted(scores, key=sort_key)]


# --------------------------------------------------------- byte budget ----

ELLIPSIS = "…"


def truncate_bytes(text, limit):
    """-> (text, was_truncated). Byte-aware: cut at the last whitespace boundary
    that fits, with a single-character ellipsis appended. Never splits a UTF-8
    sequence, so the result always round-trips through utf-8."""
    raw = (text or "").encode("utf-8")
    if len(raw) <= limit:
        return text or "", False
    room = limit - len(ELLIPSIS.encode("utf-8"))
    if room <= 0:
        # No budget even for the ellipsis; returning it would break the cap.
        return "", True
    cut = raw[:room]
    space = cut.rfind(b" ")
    if space > 0:
        cut = cut[:space]
    return cut.decode("utf-8", "ignore").rstrip() + ELLIPSIS, True


def pack_block(header, lines, max_bytes):
    """Add items top down against a UTF-8 byte budget that the header counts
    against. An item that does not fit is SKIPPED and the next one is tried
    (spec 3.7). -> (block, kept_indices). Header-only emits nothing at all."""
    used = len(header.encode("utf-8"))
    kept, body = [], []
    for i, line in enumerate(lines):
        b = len(line.encode("utf-8"))
        if used + b > max_bytes:
            continue
        body.append(line)
        kept.append(i)
        used += b
    if not kept:
        return "", []
    return header + "".join(body), kept


def snippet_for(conn, file_id, chunk_id, chars):
    """-> the best chunk's first `chars` characters, whitespace collapsed. Falls
    back to the file's first chunk, then to its title for a file with none."""
    row = None
    if chunk_id is not None:
        row = conn.execute("SELECT text FROM chunks WHERE id = ?",
                           (chunk_id,)).fetchone()
    if row is None:
        row = conn.execute(
            "SELECT text FROM chunks WHERE file_id = ? ORDER BY ordinal LIMIT 1",
            (file_id,)).fetchone()
    if row is None:
        got = conn.execute("SELECT title FROM files WHERE id = ?",
                           (file_id,)).fetchone()
        return (got[0] if got and got[0] else "")
    text = re.sub(r"\s+", " ", row[0]).strip()
    if len(text) > chars:
        return text[:chars - 1] + ELLIPSIS
    return text


# ---------------------------------------------------------- layer stop ----

POINTER_HEADER = ("KB auto-recall (first prompt of session): these KB files match "
                  "your topic - read the relevant ones before re-deriving past "
                  "decisions:\n")
ANSWER_HEADER = ("KB auto-recall (first prompt of session): a maintained answer "
                 "covers this topic.\n")

# Prompts after the first, in hook_mode "every-prompt". Shorter than the
# first-prompt header because it is paid on every single turn.
FOLLOWUP_POINTER_HEADER = ("KB auto-recall: these KB files match your topic - "
                           "read the relevant ones before re-deriving past "
                           "decisions:\n")
FOLLOWUP_ANSWER_HEADER = ("KB auto-recall: a maintained answer covers this "
                          "topic.\n")

# PreToolUse on the Agent tool. The point of this one is that the dispatch may
# not be needed at all, so the header says so.
AGENT_POINTER_HEADER = ("KB recall for this agent prompt \u2014 pass relevant hits to "
                        "the agent or use them instead of dispatching:\n")
AGENT_ANSWER_HEADER = ("KB recall for this agent prompt \u2014 pass relevant hits to "
                       "the agent or use them instead of dispatching: a "
                       "maintained answer covers this topic.\n")


def pick_answer(conn, cfg, store, terms):
    """Spec 3.6 steps 2 to 4, over one store. -> (row, overlap) or (None, 0).

    An answer with NO last-verified line is skipped outright, before the scope
    test: `answer_freshness` would call it stale and the stale branch forces it
    to pointer position 1, which is the wrong treatment for an entry that was
    never dated in the first place. `kb lint` is what reports those.

    Highest scope overlap wins; ties break on the most recent last-verified,
    then the EARLIEST line_start.
    """
    from kb import answers as kbanswers
    termset = set(t.casefold() for t in terms)
    best, best_key = None, None
    for row in kbanswers.load_answers(conn, store):
        if not row["last_verified"]:
            continue
        try:
            scope = set(json.loads(row["scope_terms"]))
        except (TypeError, ValueError):
            continue
        overlap = len(termset & scope)
        if overlap < cfg["recall"]["scope_match_terms"]:
            continue
        key = (overlap, row["last_verified"], -row["line_start"])
        if best_key is None or key > best_key:
            best, best_key = row, key
    return best, (best_key[0] if best_key else 0)


def _answer_sources(conn, row, store_index):
    """-> [abs path] for the answer's resolved sources, in declared order.
    Unresolvable sources are dropped; a stale answer never reaches here."""
    from kb import answers as kbanswers
    out = []
    for raw in json.loads(row["sources"]):
        dst = kbanswers.resolve_source(conn, row, raw, store_index)
        if dst is None:
            continue
        got = conn.execute("SELECT path FROM files WHERE id = ?", (dst,)).fetchone()
        if got:
            out.append(got[0])
    return out


def _render_answer(conn, cfg, row, max_bytes, store_index, header=ANSWER_HEADER):
    """-> (block, logged_paths) for answer mode (spec 3.7), or ("", []) when the
    question line and the body cannot both fit the byte cap."""
    body = re.sub(r"\n{2,}", "\n\n", row["body"] or "").strip()
    body, _cut = truncate_bytes(body, cfg["recall"]["answer_max_bytes"])
    head = "## %s (last-verified %s, store %s)\n" % (
        row["question"], row["last_verified"], row["store"])
    sources = _answer_sources(conn, row, store_index)
    lines = [head, body + "\n"]
    if sources:
        lines.append("sources: %s\n" % ", ".join(sources))
    block, kept = pack_block(header, lines, max_bytes)
    if 0 not in kept or 1 not in kept:
        return "", []
    return block, [row["path"]] + (sources if 2 in kept else [])


def build_block(conn, cfg, prompt, max_pointers, max_bytes, embedder=None,
                min_semantic=None, pointer_header=POINTER_HEADER,
                answer_header=ANSWER_HEADER):
    """-> (block, logged_paths, explain_rows). An empty block means emit nothing.

    `embedder` is an already-loaded kb.index.Embedder or None; it is never loaded
    here, so a caller that recalls twice in a process pays the model load once.
    None simply drops the cosine list and fusion runs over the other lists.

    `min_semantic` is the followup emission gate: when it is not None, a file is
    only allowed into the block if the cosine list scored it at or above that
    value -- or if it is in the id list, where a prompt that names a record id
    is about that record even though no cosine vouched for it. The FUSION sees
    all four lists -- BM25, the graph and the id list keep deciding the ORDER --
    but a file none of them vouched for is not emitted. That is what separates
    "this prompt is about something in the KB" from "this prompt merely shares a
    common word with half of it". None (the default, and what the first prompt of
    a session uses) emits the fused list as it stands.
    """
    terms = extract_terms(prompt, cfg["recall"]["max_query_terms"])
    if not terms:
        return "", [], []

    sem_scores = {}
    bm = bm25_list(conn, terms, cfg["recall"]["bm25_candidates"])
    sem = semantic_list(conn, cfg, prompt, cfg["recall"]["semantic_candidates"],
                        embedder=embedder, scores_out=sem_scores)
    seeds = ([f for f, _c in bm[:cfg["recall"]["graph_seeds"]]]
             + [f for f, _c in sem[:cfg["recall"]["graph_seeds"]]])
    gr = graph_list(conn, list(dict.fromkeys(seeds)),
                    cfg["recall"]["graph_hops"], cfg["recall"]["graph_candidates"])
    idl = id_list(conn, prompt, cfg["recall"]["id_candidates"])

    lists = [[f for f, _c in bm], [f for f, _c in sem], gr,
             [f for f, _c in idl]]
    all_ids = [fid for lst in lists for fid in lst]
    if not all_ids:
        return "", [], []
    meta = file_meta(conn, all_ids)
    weights = [cfg["recall"]["rrf_weight_bm25"],
               cfg["recall"]["rrf_weight_semantic"],
               cfg["recall"]["rrf_weight_graph"],
               cfg["recall"]["rrf_weight_id"]]
    fused = [row for row in rrf_fuse(lists, cfg["recall"]["rrf_k"], meta, weights)
             if row[0] in meta]
    if min_semantic is not None:
        # A file the id list named gets through even when no cosine vouched for
        # it: a prompt that names a record id is about that record.
        id_files = {f for f, _c in idl}
        fused = [row for row in fused
                 if row[0] in id_files
                 or sem_scores.get(row[0], 0.0) >= min_semantic]
    if not fused:
        return "", [], []

    # The chunk that earned each file its place, the named record first: the
    # record chunk is the snippet a record named by its id should show; then the
    # semantic hit, the one that knows what the prompt was ABOUT.
    chunk_by_file = {}
    for fid, cid in idl + sem + bm:
        chunk_by_file.setdefault(fid, cid)

    explain = [{"path": meta[fid]["path"], "score": score,
                "semantic": sem_scores.get(fid), "ranks": info["ranks"]}
               for fid, score, info in fused]

    forced_stale = None
    top_store = meta[fused[0][0]]["store"]
    if top_store:
        row, _overlap = pick_answer(conn, cfg, top_store, terms)
        if row is not None:
            from kb import answers as kbanswers
            # Built once and threaded: the freshness check and the sources line
            # both resolve links, and this sits in the prompt path.
            store_index = kbindex.build_store_index(conn)
            verdict, _reason = kbanswers.answer_freshness(conn, row, store_index)
            if verdict == "fresh":
                block, logged = _render_answer(conn, cfg, row, max_bytes,
                                               store_index, answer_header)
                if block:
                    return block, logged, explain
            else:
                forced_stale = row

    lines, paths = [], []
    if forced_stale is not None:
        lines.append("- %s - \"%s\" (stale answer, verify)\n"
                     % (forced_stale["path"],
                        snippet_for(conn, forced_stale["file_id"], None,
                                    cfg["recall"]["snippet_chars"])))
        paths.append(forced_stale["path"])
    for fid, _score, _info in fused:
        if len(lines) >= max_pointers:
            break
        path = meta[fid]["path"]
        if path in paths:
            continue
        lines.append("- %s - \"%s\"\n"
                     % (path, snippet_for(conn, fid, chunk_by_file.get(fid),
                                          cfg["recall"]["snippet_chars"])))
        paths.append(path)
    block, kept = pack_block(pointer_header, lines, max_bytes)
    return block, [paths[i] for i in kept], explain


# ------------------------------------------------------------- plumbing ----

def log_recall(cfg, paths):
    """Append 'epoch<TAB>abspath' per emitted pointer, then self-cap the file.
    Lifted from kb_recall_hook.py lines 98 to 117. Fail-open by contract: this
    runs AFTER the block is on stdout and every error is swallowed, so a broken
    log can never change what was emitted or the exit code."""
    try:
        if not paths:
            return
        path = cfg["recall"]["recall_log"]
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        now = int(time.time())
        with open(path, "a", encoding="utf-8") as fh:
            for p in paths:
                fh.write("%d\t%s\n" % (now, os.path.abspath(p)))
        if os.path.getsize(path) <= cfg["recall"]["recall_log_max_bytes"]:
            return
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
        with open(path, "w", encoding="utf-8") as fh:
            fh.writelines(lines[-cfg["recall"]["recall_log_keep_lines"]:])
    except Exception:
        pass


def maybe_refresh(cfg, conn):
    """Opportunistic refresh when meta.built_at is older than
    recall.refresh_after_hours (spec 2.8).

    Text pass only and hard-budgeted: this sits in the prompt path, so it is
    `no_embed=True` with recall.refresh_budget_seconds, and it silently skips
    when another process already holds the writer lock (timeout 0, never a wait).
    """
    try:
        built = kbindex.get_meta(conn, "built_at")
        if built and (time.time() - float(built)
                      < cfg["recall"]["refresh_after_hours"] * 3600):
            return
        lock = cfg["index"]["lock_path"]
        if not kbindex.acquire_lock(lock, timeout=0.0):
            return
        try:
            kbindex.refresh(conn, cfg, budget=cfg["recall"]["refresh_budget_seconds"],
                            no_embed=True, silent=True)
        finally:
            kbindex.release_lock(lock)
    except Exception:
        pass


# One embedder per process, built lazily. Loading the model costs seconds, and
# `kb recall` may run more than once inside a long-lived process (the tests do),
# so the result -- including a None from a missing fastembed -- is memoised.
_EMBEDDER = None
_EMBEDDER_LOADED = False


def get_embedder(cfg):
    """-> the process-lifetime Embedder, or None. Never raises."""
    global _EMBEDDER, _EMBEDDER_LOADED
    if not _EMBEDDER_LOADED:
        _EMBEDDER = kbindex.load_embedder(cfg)
        _EMBEDDER_LOADED = True
    return _EMBEDDER


def embedder_for(conn, cfg):
    """-> an Embedder only when there is something to compare against.

    With an empty `vectors` table the cosine list is empty whatever the model
    says, so loading one would buy nothing and cost a multi-second model load in
    the prompt path."""
    try:
        if conn.execute("SELECT 1 FROM vectors LIMIT 1").fetchone() is None:
            return None
    except Exception:
        return None
    return get_embedder(cfg)


def _session_marker(cfg, session_id):
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", str(session_id))
    return os.path.join(cfg["recall"]["session_dir"], safe)


def _prune_markers(cfg):
    """Drop session markers older than recall.session_marker_days. Lifted from
    kb_recall_hook.py lines 84 to 96."""
    try:
        cutoff = time.time() - cfg["recall"]["session_marker_days"] * 86400
        for name in os.listdir(cfg["recall"]["session_dir"]):
            p = os.path.join(cfg["recall"]["session_dir"], name)
            try:
                if os.path.getmtime(p) < cutoff:
                    os.unlink(p)
            except OSError:
                pass
    except OSError:
        pass


def cmd_recall(args, cfg):
    """`kb recall`. Always exits 0: recall is advisory, and in hook mode a
    non-zero exit would block the user's prompt."""
    if getattr(args, "agent_hook", False):
        agent_hook_main(cfg)
        return 0
    if getattr(args, "hook", False) or getattr(args, "hook_json", False):
        hook_main(cfg, as_json=bool(getattr(args, "hook_json", False)))
        return 0
    try:
        conn = kbindex.connect(cfg, create=False)
    except Exception:
        return 0
    maybe_refresh(cfg, conn)
    block, logged, explain = build_block(
        conn, cfg, args.prompt,
        # `is None`, not `or`: 0 is a legitimate ask (emit nothing), and
        # falling through to the config default answered it with eight
        # pointers.
        cfg["recall"]["max_pointers"] if args.max is None else args.max,
        cfg["recall"]["max_bytes"] if args.bytes is None else args.bytes,
        embedder=embedder_for(conn, cfg),
        min_semantic=getattr(args, "min_semantic", None))
    if args.json:
        print(json.dumps(explain, indent=2))
        return 0
    if block:
        sys.stdout.write(block)
        log_recall(cfg, logged)
    if args.explain:
        for row in explain:
            print("explain %s score=%.6f cos=%s ranks=%s"
                  % (row["path"], row["score"],
                     "-" if row["semantic"] is None else "%.4f" % row["semantic"],
                     row["ranks"]))
    return 0


HOOK_MODES = ("every-prompt", "first-prompt")


def _emit(block, as_json, event):
    """Write the hook's stdout. Both events accept
    hookSpecificOutput.additionalContext (verified against the shipped
    Claude Code 2.1.251 schema, where every PreToolUse field is optional --
    so a PreToolUse block carrying additionalContext and NO permissionDecision
    injects context and leaves the permission verdict undecided, i.e. the tool
    call proceeds exactly as it would have)."""
    if as_json:
        sys.stdout.write(json.dumps({
            "hookSpecificOutput": {"hookEventName": event,
                                   "additionalContext": block},
            "suppressOutput": True}))
    else:
        sys.stdout.write(block)


def _skill_pick_line(cfg, prompt, session_id, cwd):
    """-> the skill-pick line for this prompt, or "" (kb/skills.py). Fail-open:
    a missing section, a dead judge or a broken catalog all give ""."""
    try:
        from kb import skills
        if not cfg.get("skills", {}).get("enabled", True):
            return ""
        extra = (os.path.join(str(cwd), ".claude", "skills"),) if cwd else ()
        p = skills.pick(cfg, prompt, get_embedder(cfg), extra_roots=extra,
                        session_id=session_id)
        return skills.block(p) if p else ""
    except Exception:
        return ""


def hook_main(cfg, as_json=False):
    """UserPromptSubmit hook body (spec 3.2). Every path here is fail-open, and
    the caller guarantees exit 0.

    Two modes, recall.hook_mode:

      "first-prompt"  the legacy one shot per session, nothing after it.
      "every-prompt"  the first prompt emits the full block as before; every
                      later prompt runs recall again but emits only the hits
                      whose cosine clears recall.followup_min_semantic, capped
                      to followup_max_pointers / followup_max_bytes.

    Gating order matters: a slash command, a bang line, a short prompt or a
    missing index must all return WITHOUT writing the session marker, so the
    once-per-session shot is not burned on a prompt that emitted nothing.
    """
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    prompt = (data.get("prompt") or "").strip()
    session_id = str(data.get("session_id") or "")
    if not prompt or not session_id:
        return
    if prompt.startswith("/") or prompt.startswith("!"):
        return
    if not os.path.exists(cfg["index"]["path"]):
        return

    mode = cfg["recall"]["hook_mode"]
    if mode not in HOOK_MODES:
        mode = HOOK_MODES[0]

    os.makedirs(cfg["recall"]["session_dir"], exist_ok=True)
    marker = _session_marker(cfg, session_id)
    followup = os.path.exists(marker)

    if followup:
        if mode == "first-prompt":
            return
        # The word gate is the whole defence against trivial turns: "ok
        # thanks", "yes do it" and "please fix that" never reach the cosine.
        if len(prompt.split()) < cfg["recall"]["followup_min_prompt_words"]:
            return
        min_semantic = cfg["recall"]["followup_min_semantic"]
        max_pointers = cfg["recall"]["followup_max_pointers"]
        max_bytes = cfg["recall"]["followup_max_bytes"]
        headers = (FOLLOWUP_POINTER_HEADER, FOLLOWUP_ANSWER_HEADER)
    else:
        if len(prompt.split()) < cfg["recall"]["min_prompt_words"]:
            return
        with open(marker, "w", encoding="utf-8") as fh:
            fh.write(str(int(time.time())))
        _prune_markers(cfg)
        min_semantic = None
        max_pointers = cfg["recall"]["max_pointers"]
        max_bytes = cfg["recall"]["max_bytes"]
        headers = (POINTER_HEADER, ANSWER_HEADER)

    conn = kbindex.connect(cfg, create=False)
    maybe_refresh(cfg, conn)
    block, logged, _explain = build_block(
        conn, cfg, prompt, max_pointers, max_bytes,
        embedder=embedder_for(conn, cfg), min_semantic=min_semantic,
        pointer_header=headers[0], answer_header=headers[1])
    skill_line = _skill_pick_line(cfg, prompt, session_id, data.get("cwd"))
    if skill_line:
        block = (block + "\n" + skill_line) if block else skill_line
    if not block:
        return
    _emit(block, as_json, "UserPromptSubmit")
    log_recall(cfg, logged)


def agent_hook_main(cfg):
    """PreToolUse hook body for the Agent (subagent dispatch) tool.

    UNCONDITIONAL by design: no cosine gate and no word gate. A dispatch is
    expensive enough that always paying ~1.5 KB of pointers to sometimes avoid
    one is the cheap side of the trade -- the hits either go to the subagent or
    replace it.

    It NEVER blocks: the emitted envelope carries additionalContext and no
    permissionDecision, so the permission verdict stays undecided and the tool
    call proceeds. Fail-open like every other hook path -- exit 0, no output.
    """
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        return
    prompt = (tool_input.get("prompt") or "").strip()
    if not prompt:
        return
    if not os.path.exists(cfg["index"]["path"]):
        return
    conn = kbindex.connect(cfg, create=False)
    block, logged, _explain = build_block(
        conn, cfg, prompt,
        cfg["recall"]["agent_max_pointers"], cfg["recall"]["agent_max_bytes"],
        embedder=embedder_for(conn, cfg),
        pointer_header=AGENT_POINTER_HEADER, answer_header=AGENT_ANSWER_HEADER)
    if not block:
        return
    _emit(block, True, "PreToolUse")
    log_recall(cfg, logged)
