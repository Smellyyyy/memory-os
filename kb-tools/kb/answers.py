"""ANSWERS.md parsing, source resolution, and the freshness rule.

An answer is FRESH when every one of its sources resolves to an indexed file and
modified_date(source) <= last_verified for all of them. Otherwise it is STALE.
An answer with zero sources is fresh by this rule, which is why `kb lint` reports
a sourceless entry as NODATE: an unsourced answer cannot be reverified. This is
the only staleness signal that changes recall behaviour (spec 4.3).
"""

import datetime
import json
import re
import sys
from dataclasses import dataclass, field

HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
META_RE = re.compile(r"^([A-Za-z_-]+):\s*(.*)$")
WIKI_SOURCE_RE = re.compile(r"^\[\[([^\[\]|]+?)(?:\|[^\[\]]*)?\]\]$")
MD_SOURCE_RE = re.compile(r"^\[[^\]]*\]\(([^)]+)\)$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

META_KEYS = {"last-verified": "last_verified", "last_verified": "last_verified",
             "scope": "scope", "sources": "sources"}


@dataclass
class AnswerEntry:
    question: str
    last_verified: object
    scope_terms: list
    sources: list
    line_start: int
    body: str
    problems: list = field(default_factory=list)


def _source_target(item):
    """-> the raw link target for one comma-separated sources item."""
    item = item.strip()
    if not item:
        return None
    m = WIKI_SOURCE_RE.match(item)
    if m:
        return m.group(1).strip()
    m = MD_SOURCE_RE.match(item)
    if m:
        return m.group(1).strip()
    return item.strip("`")


def parse_answers(lines):
    """-> [AnswerEntry] for one ANSWERS.md. Content before the first '## ' is
    ignored. Metadata lines are the column-0 'key: value' lines that follow the
    heading, before the first blank line; order does not matter."""
    out = []
    i = 0
    n = len(lines)
    while i < n:
        m = HEADING_RE.match(lines[i])
        if not m:
            i += 1
            continue
        question = m.group(1).strip()
        start = i + 1
        meta = {}
        j = start
        while j < n and lines[j].strip():
            mm = META_RE.match(lines[j])
            if not mm:
                break
            key = META_KEYS.get(mm.group(1).strip().lower())
            if key:
                meta[key] = mm.group(2).strip()
            j += 1
        body_lines = []
        k = j
        while k < n and not HEADING_RE.match(lines[k]):
            body_lines.append(lines[k])
            k += 1
        while body_lines and not body_lines[0].strip():
            body_lines.pop(0)
        while body_lines and not body_lines[-1].strip():
            body_lines.pop()

        problems = []
        lv = meta.get("last_verified", "")
        if not DATE_RE.match(lv or ""):
            # Stored NULL rather than defaulted: recall excludes an undated
            # entry and lint reports it, and both need to tell it apart from a
            # real date (spec 4.1).
            lv = None
            problems.append("last-verified")
        scope = [t.strip().casefold() for t in (meta.get("scope") or "").split(",")]
        scope = [t for t in scope if t]
        if not scope:
            problems.append("scope")
        sources = []
        for item in (meta.get("sources") or "").split(","):
            target = _source_target(item)
            if target:
                sources.append(target)
        if not sources:
            problems.append("sources")

        out.append(AnswerEntry(question=question, last_verified=lv,
                               scope_terms=scope, sources=sources,
                               line_start=i + 1, body="\n".join(body_lines),
                               problems=problems))
        i = k
    return out


def modified_date(mtime, modified):
    """-> 'YYYY-MM-DD', the LATER of the filesystem mtime's date and the
    frontmatter 'modified' date (spec 4.2)."""
    fs = datetime.date.fromtimestamp(mtime).isoformat()
    if modified and DATE_RE.match(modified):
        return max(fs, modified)
    return fs


def load_answers(conn, store=None):
    """-> [dict] of answers rows, optionally restricted to one store."""
    sql = ("SELECT a.id, a.file_id, a.store, a.question, a.last_verified, "
           "a.scope_terms, a.sources, a.line_start, a.body, f.path "
           "FROM answers a JOIN files f ON f.id = a.file_id")
    params = ()
    if store:
        sql += " WHERE a.store = ?"
        params = (store,)
    sql += " ORDER BY a.store, a.line_start"
    cols = ("id", "file_id", "store", "question", "last_verified", "scope_terms",
            "sources", "line_start", "body", "path")
    return [dict(zip(cols, row)) for row in conn.execute(sql, params)]


def _resolve(conn, store_index, kind, raw, src_path, store):
    # Imported here, not at module scope: kb.index reaches back into this module
    # from _index_one, and a top-level import in both directions is a cycle.
    from kb import index as kbindex
    if store_index is None:
        return kbindex.resolve_link(conn, kind, raw, src_path, store)
    return kbindex.resolve_link_cached(conn, store_index, kind, raw, src_path,
                                       store)


def resolve_source(conn, row, raw, store_index=None):
    """-> files.id for one `sources:` item of an answers row, or None.

    The ONE implementation of answer-source resolution; recall and lint call
    this rather than repeating the guess. A sources item carries no link kind,
    so the kind is guessed from its shape -- a '/' or a '.md' tail reads as a
    markdown path, anything else as a wikilink -- and a failed md guess is
    retried as a wikilink, because `some_fact.md` is also a legal wikilink
    target.

    `store_index` is an optional prebuilt build_store_index(); pass one when
    resolving many sources, since the single-shot path rebuilds it per call.
    """
    kind = "md" if ("/" in raw or raw.lower().endswith(".md")) else "wiki"
    dst = _resolve(conn, store_index, kind, raw, row["path"], row["store"])
    if dst is None and kind == "md":
        dst = _resolve(conn, store_index, "wiki", raw, row["path"], row["store"])
    return dst


def answer_freshness(conn, row, store_index=None):
    """-> ('fresh', '') or ('stale', reason). Reason is 'no last-verified',
    'unresolved source: X', or 'source newer: X (YYYY-MM-DD)'.

    `store_index` is an optional prebuilt build_store_index(); a caller looping
    over many answers should build one and pass it down.
    """
    if not row["last_verified"]:
        return "stale", "no last-verified"
    sources = json.loads(row["sources"])
    if sources and store_index is None:
        from kb import index as kbindex
        store_index = kbindex.build_store_index(conn)
    for raw in sources:
        dst = resolve_source(conn, row, raw, store_index)
        if dst is None:
            return "stale", "unresolved source: %s" % raw
        got = conn.execute(
            "SELECT path, mtime, modified FROM files WHERE id = ?", (dst,)).fetchone()
        when = modified_date(got[1], got[2])
        if when > row["last_verified"]:
            return "stale", "source newer: %s (%s)" % (got[0], when)
    return "fresh", ""


def scope_conflicts(conn, cfg, row, store_index=None):
    """SCOPE, the soft lint-only rule (spec 4.4). -> up to three example paths of
    in-store files that match at least 2 scope terms and were modified after the
    answer's last-verified date. The ANSWERS.md itself and the declared sources
    are excluded, since the hard rule already covers them.

    Never changes recall, and never an exception: a scope term set that does not
    survive FTS sanitizing, or a MATCH the engine rejects, reads as no conflict.

    `cfg` is unused today and is in the signature because `kb lint` is the only
    caller and already holds it; `store_index` is an optional prebuilt
    build_store_index(), which a loop over many answers should pass.
    """
    from kb import recall
    # The SAME term set FTS searched is what the per-file hit count uses. Count
    # against the raw scope terms and a file could reach the 2-term threshold on
    # a term shorter than FTS_MIN_TERM, which the MATCH never looked for -- the
    # file would then be in the result set only because some OTHER term matched.
    terms = recall.fts_terms(json.loads(row["scope_terms"]))
    if not row["last_verified"] or len(terms) < 2:
        return []
    query = recall.fts_query(terms)
    if not query:
        return []
    excluded = {row["path"]}
    for raw in json.loads(row["sources"]):
        dst = resolve_source(conn, row, raw, store_index)
        if dst is None:
            continue
        got = conn.execute("SELECT path FROM files WHERE id = ?", (dst,)).fetchone()
        if got:
            excluded.add(got[0])
    try:
        rows = conn.execute(
            "SELECT f.path, f.mtime, f.modified, c.text FROM chunks_fts "
            "JOIN chunks c ON c.id = chunks_fts.rowid "
            "JOIN files f ON f.id = c.file_id "
            "WHERE chunks_fts MATCH ? AND f.store = ?",
            (query, row["store"])).fetchall()
    except Exception:
        return []
    # Rolled up per FILE, not per chunk: the rule counts distinct scope terms a
    # file matches anywhere in it, and one file is many chunks_fts rows.
    per_file = {}
    for path, mtime, modified, text in rows:
        if path in excluded:
            continue
        low = text.casefold()
        hit = {t for t in terms if t in low}
        cur = per_file.setdefault(path, [set(), mtime, modified])
        cur[0] |= hit
    out = []
    for path, (hits, mtime, modified) in sorted(per_file.items()):
        if len(hits) < 2:
            continue
        if modified_date(mtime, modified) > row["last_verified"]:
            out.append(path)
        if len(out) >= 3:
            break
    return out


def cmd_answers(args, cfg):
    """`kb answers list` / `kb answers check` (spec 4.6). -> exit code.

    Writes nothing: editing ANSWERS.md is a human act.
    """
    from kb import index as kbindex
    try:
        conn = kbindex.connect(cfg, create=False)
    except Exception as exc:
        print("kb answers: no usable index (%s); run 'kb index' first" % exc,
              file=sys.stderr)
        return 1
    rows = load_answers(conn, args.store)
    if args.action == "list":
        return _answers_list(rows, args)
    return _answers_check(conn, rows, args)


def _answers_list(rows, args):
    payload = []
    for row in rows:
        payload.append({
            "store": row["store"], "path": row["path"],
            "question": row["question"], "last_verified": row["last_verified"],
            "scope_terms": len(json.loads(row["scope_terms"])),
            "sources": len(json.loads(row["sources"])),
            "body_bytes": len(row["body"].encode("utf-8"))})
    if args.json:
        print(json.dumps(payload, indent=2))
        return 0
    store = None
    for item in payload:
        if item["store"] != store:
            store = item["store"]
            print("\nstore %s" % store)
        print("## %s | last-verified %s | %d scope term(s) | %d source(s) | %d bytes"
              % (item["question"], item["last_verified"] or "MISSING",
                 item["scope_terms"], item["sources"], item["body_bytes"]))
    return 0


def _answers_check(conn, rows, args):
    from kb import index as kbindex
    # ONE index for the whole invocation, passed into every freshness call. The
    # default path inside answer_freshness rebuilds it per call, which at the
    # 4,000-file target is ~16ms of table scan per answer. build_store_index is
    # corpus-wide -- it returns every store keyed under "stores" plus an "all"
    # fallback -- so building one per store would build N identical copies.
    cache = {}

    def store_index():
        if "idx" not in cache:
            cache["idx"] = kbindex.build_store_index(conn)
        return cache["idx"]

    payload = []
    stale = 0
    for row in rows:
        verdict, reason = answer_freshness(conn, row, store_index())
        if verdict == "stale":
            stale += 1
        if args.stale and verdict != "stale":
            continue
        # Zero sources is fresh by the hard rule (spec 4.3) because there is
        # nothing to compare against. Say so, or the verdict reads as verified.
        note = "" if json.loads(row["sources"]) else "no sources"
        payload.append({"store": row["store"], "path": row["path"],
                        "question": row["question"],
                        "last_verified": row["last_verified"],
                        "verdict": verdict, "reason": reason, "note": note})
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        for item in payload:
            print("%-6s %s | %s%s%s"
                  % (item["verdict"], item["store"], item["question"],
                     (" | " + item["reason"]) if item["reason"] else "",
                     (" (%s)" % item["note"]) if item["note"] else ""))
        print("kb answers: %d entr(ies), %d stale" % (len(rows), stale))
    return 1 if (args.strict and stale) else 0
