"""kb search: human-facing keyword, regex and graph search, served from the
index instead of a filesystem walk.

Output contract is unchanged from kb_search.py: 'path:lineno: line' with one
line of context either side and lines trimmed to 200 characters.

The prefilter is a plain SUBSTRING test (SQL LIKE over chunks.text, UNION the
files whose frontmatter matches), never FTS5 MATCH. FTS5 tokenizes and stems,
so it silently loses the substring semantics this command promises: MATCH
"calibration" does not find `recalibration`, and chunk text excludes the
frontmatter block entirely. The line-accurate match is still done afterwards
with the same matcher kb_search.py used, over the files the prefilter kept.
"""

import os
import re
import sys

from kb import corpus
from kb import index as kbindex
# The ONE type-precedence table, so `kb search` grouping and recall's tie-break
# cannot drift apart.
from kb.recall import _type_key

# spec 1.5's three tiers, spelled the way kb_search.py spelled them.
TIER_LABEL = {0: "index/registry", 1: "fact file", 2: "tracker/doc"}

LINE_TRIM = 200
LITERAL_RE = re.compile(r"[A-Za-z0-9_]{3,}")
# Characters that make a regex literal OPTIONAL or ALTERNATIVE rather than
# required. Any one of them, unescaped and outside a character class, means no
# substring can be proven mandatory, so the prefilter must be skipped entirely.
REGEX_UNSAFE = set("|?*{(")
# spec 3.10: --graph without --list prints each reached file's first 400
# characters, not the whole file.
GRAPH_PREVIEW = 400


def trim(text):
    """Lifted from kb_search.py lines 330 to 334."""
    text = text.rstrip("\n").rstrip("\r").replace("\t", " ")
    if len(text) > LINE_TRIM:
        return text[:LINE_TRIM - 1] + "\u2026"
    return text


def make_matcher(query, use_regex, case_sensitive):
    """Lifted from kb_search.py lines 315 to 327.

    The one deliberate change: an invalid regex raises re.error here instead of
    calling sys.exit, so cmd_search owns the exit code.
    """
    if use_regex:
        flags = 0 if case_sensitive else re.IGNORECASE
        rx = re.compile(query, flags)
        return lambda line: rx.search(line) is not None
    if case_sensitive:
        return lambda line: query in line
    needle = query.lower()
    return lambda line: needle in line.lower()


def has_unsafe_operator(pattern):
    """True when the pattern contains an unescaped |, ?, *, { or ( outside a
    character class.

    Those are exactly the constructs that make a run of literal characters
    something the input does NOT have to contain: `a|b` requires neither, `ab?c`
    does not require the b, `(ab)*c` does not require the ab. A prefilter built
    on such a literal drops real matches, so the caller must fall back to a full
    scan. `+` is deliberately absent: `abc+` still requires 'abc'.
    """
    escaped = False
    in_class = False
    for ch in pattern:
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if in_class:
            if ch == "]":
                in_class = False
            continue
        if ch == "[":
            in_class = True
            continue
        if ch in REGEX_UNSAFE:
            return True
    return False


def literal_from_regex(pattern):
    """-> a literal substring of 3 or more word characters the pattern REQUIRES,
    or None.

    None whenever an unescaped |, ?, *, { or ( appears (see
    has_unsafe_operator): the whole point of the return value is that a match
    must contain it, and those operators break that guarantee. Otherwise
    escapes, character classes and the remaining operator characters are blanked
    out and the longest surviving run of word characters is returned.
    """
    if has_unsafe_operator(pattern):
        return None
    stripped = re.sub(r"\\[dwsWDSbB]|\[[^\]]*\]|[.*+?(){}|^$]", " ", pattern)
    best = None
    for m in LITERAL_RE.finditer(stripped):
        if best is None or len(m.group(0)) > len(best):
            best = m.group(0)
    return best


def like_pattern(literal):
    """-> the LIKE operand for a substring test, with the wildcards escaped.

    LIKE treats % and _ as wildcards, so an unescaped literal would match more
    than it should -- and `_` is common in this KB's own filenames and facts.
    """
    escaped = (literal.replace("\\", "\\\\")
                      .replace("%", "\\%")
                      .replace("_", "\\_"))
    return "%" + escaped + "%"


def ordered_candidates(conn, query, use_regex, store, project, case_sensitive=False):
    """Substring prefilter -> [(path, tier, type, store)] in reading order.

    Reading order is (tier, type_rank, path): the index and registry files
    first, then facts, then trackers -- the same precedence recall's tie-break
    uses, imported from there so the two cannot drift. Path order alone put a
    project tracker above the registry that indexes it, which is the wrong end
    of the KB to read first.

    The predicate is SQL LIKE (or instr() under -s) over chunks.text, UNION the
    files whose raw frontmatter contains the literal -- chunk text deliberately
    excludes the frontmatter block, so a `name:` or `type:` value would
    otherwise be unfindable. Case folding under LIKE is SQLite's ASCII-only
    lower(), so a non-ASCII literal skips the prefilter rather than risk
    dropping a file Python's Unicode-aware .lower() would have matched.
    """
    sql_all = "SELECT path, store, tier, type FROM files"
    rows = conn.execute(sql_all).fetchall()
    if store:
        rows = [r for r in rows if store.lower() in (r[1] or "").lower()]
    if project:
        rows = [r for r in rows if project.lower() in r[0].lower()]
    rows.sort(key=lambda r: (r[2],) + _type_key({"type": r[3]}) + (r[0],))
    universe = [(r[0], r[2], r[3], r[1] or "") for r in rows]

    literal = literal_from_regex(query) if use_regex else query
    if not literal or len(literal) < 3:
        return universe
    if not case_sensitive and not literal.isascii():
        return universe

    if case_sensitive:
        sql = ("SELECT path FROM files WHERE id IN "
               "(SELECT DISTINCT file_id FROM chunks WHERE instr(text, ?) > 0) "
               "UNION "
               "SELECT path FROM files WHERE instr(IFNULL(frontmatter, ''), ?) > 0")
        params = (literal, literal)
    else:
        sql = ("SELECT path FROM files WHERE id IN "
               "(SELECT DISTINCT file_id FROM chunks "
               " WHERE lower(text) LIKE ? ESCAPE '\\') "
               "UNION "
               "SELECT path FROM files "
               "WHERE lower(IFNULL(frontmatter, '')) LIKE ? ESCAPE '\\'")
        pat = like_pattern(literal.lower())
        params = (pat, pat)
    try:
        hits = {r[0] for r in conn.execute(sql, params)}
    except Exception:
        return universe
    narrowed = [row for row in universe if row[0] in hits]
    return narrowed or universe


def candidate_paths(conn, query, use_regex, store, project, case_sensitive=False):
    """ordered_candidates, paths only."""
    return [row[0] for row in ordered_candidates(
        conn, query, use_regex, store, project, case_sensitive)]


def cmd_search(args, cfg):
    if args.graph:
        return cmd_graph(args, cfg)
    try:
        conn = kbindex.connect(cfg, create=False)
    except Exception as exc:
        print("kb search: no usable index (%s); run 'kb index' first" % exc,
              file=sys.stderr)
        return 1
    try:
        matcher = make_matcher(args.query, args.regex, args.case_sensitive)
    except re.error as exc:
        print("kb search: invalid regex %r: %s" % (args.query, exc), file=sys.stderr)
        return 1
    store = args.store
    if store:
        known = corpus.known_stores(conn)
        matched, store = corpus.store_matches(store, known)
        if not matched:
            print(corpus.store_mismatch_line("kb search", args.store, known),
                  file=sys.stderr)
            return 1

    printed = 0
    total = 0
    matched_files = 0
    group = None
    for path, tier, _ftype, fstore in ordered_candidates(
            conn, args.query, args.regex, store, args.project, args.case_sensitive):
        lines = corpus.read_lines(path)
        if lines is None:
            continue
        hits = [i for i, line in enumerate(lines) if matcher(line)]
        if not hits:
            continue
        # Emitted lazily, so a group whose files all missed prints no header.
        label = (tier, fstore)
        if label != group:
            group = label
            print("=== %s:%s" % (TIER_LABEL.get(tier, "tier %s" % tier),
                                 fstore or cfg["head"]["name"] or "head"))
        matched_files += 1
        total += len(hits)
        last_shown = -1
        for i in hits:
            if printed >= args.max:
                break
            if i - 1 > last_shown and i > 0:
                print("  %s:%d- %s" % (path, i, trim(lines[i - 1])))
            print("  %s:%d: %s" % (path, i + 1, trim(lines[i])))
            if i + 1 < len(lines):
                print("  %s:%d- %s" % (path, i + 2, trim(lines[i + 1])))
                last_shown = i + 1
            else:
                last_shown = i
            printed += 1
    if total > printed:
        print("\u2026%d more suppressed (raise --max to see them)" % (total - printed))
    if total == 0:
        print("no matches for %r" % args.query)
    print("kb search: %d file(s) matched, %d match(es)" % (matched_files, total))
    return 0


def _resolve_start(conn, name):
    """-> (file_id, path, store) or (None, None, message)."""
    if os.path.isfile(name):
        row = conn.execute("SELECT id, path, store FROM files WHERE path = ?",
                           (os.path.realpath(name),)).fetchone()
        if row:
            return row
        return None, None, "%s is not in the index" % name
    key = corpus.norm_name(name)
    hits = [r for r in conn.execute("SELECT id, path, store FROM files")
            if corpus.norm_name(os.path.basename(r[1])) == key]
    if not hits:
        return None, None, "no indexed file named %r" % name
    if len(hits) > 1:
        return None, None, ("%r exists in several stores: %s"
                            % (name, ", ".join(h[2] for h in hits)))
    return hits[0]


def _stem(path):
    """Basename without the .md extension, for node labels."""
    base = os.path.basename(path)
    return base[:-3] if base.lower().endswith(".md") else base


def cmd_graph(args, cfg):
    try:
        conn = kbindex.connect(cfg, create=False)
    except Exception as exc:
        print("kb search: no usable index (%s); run 'kb index' first" % exc,
              file=sys.stderr)
        return 1
    start_id, start_path, store = _resolve_start(conn, args.query)
    if start_id is None:
        print("kb search --graph: %s" % store, file=sys.stderr)
        return 1

    # Traversal follows outgoing links only, and only within the start file's
    # OWN store: a corpus-wide or undirected walk would drag in every file the
    # store's MEMORY.md hub points at on the first hop.
    adj = {}
    for src, dst in conn.execute(
            "SELECT l.src_file_id, l.dst_file_id FROM links l "
            "JOIN files f ON f.id = l.src_file_id "
            "WHERE l.dst_file_id IS NOT NULL AND f.store = ?", (store,)):
        adj.setdefault(src, []).append(dst)

    order = [(start_id, 0)]
    seen = {start_id}
    queue = [(start_id, 0)]
    while queue:
        cur, depth = queue.pop(0)
        if depth >= args.depth:
            continue
        for nxt in sorted(set(adj.get(cur, ()))):
            if nxt in seen:
                continue
            seen.add(nxt)
            order.append((nxt, depth + 1))
            queue.append((nxt, depth + 1))

    unresolved = conn.execute(
        "SELECT f.path, l.dst_raw, l.line FROM links l "
        "JOIN files f ON f.id = l.src_file_id "
        "WHERE l.dst_file_id IS NULL AND l.src_file_id IN (%s) ORDER BY f.path, l.line"
        % ",".join("?" * len(seen)), tuple(seen)).fetchall()

    paths = {fid: conn.execute("SELECT path FROM files WHERE id = ?", (fid,)).fetchone()[0]
             for fid, _d in order}
    print("kb search --graph: store %s | start %s | depth %d | %d node(s)"
          % (store, os.path.basename(start_path), args.depth, len(order)))
    if args.list_only:
        for fid, depth in order:
            print("%s%s (depth %d)  %s"
                  % ("  " * depth, _stem(paths[fid]), depth, paths[fid]))
        for src, raw, line in unresolved:
            print("  unresolved link [[%s]] at %s:%d" % (raw, src, line))
        return 0

    budget = max(1, args.max_kb) * 1024
    used = 0
    for i, (fid, depth) in enumerate(order):
        lines = corpus.read_lines(paths[fid])
        if lines is None:
            print("\n=== %s (depth %d) === UNREADABLE" % (paths[fid], depth))
            continue
        # spec 3.10: the FIRST 400 CHARACTERS of each reached file, not the file.
        preview = "\n".join(lines)[:GRAPH_PREVIEW]
        # The cap is on BYTES, so a preview of 400 non-ASCII characters is
        # charged what it actually costs, not 400.
        size = len(preview.encode("utf-8", "replace"))
        if used + size > budget and used > 0:
            rest = ["%s (depth %d)" % (os.path.basename(paths[f]), d)
                    for f, d in order[i:]]
            # Bytes, not KB: 400-character previews mean the running total is
            # usually under 1 KB, and "TRUNCATED at 0 KB" reads like a bug.
            print("\n--- TRUNCATED at %d bytes of the %d KB budget: "
                  "%d node(s) not inlined: %s"
                  % (used, args.max_kb, len(rest), ", ".join(rest)))
            break
        over_cap = used == 0 and size > budget
        if over_cap:
            # A 400-character preview can still be over a tiny --max-kb when the
            # text is multi-byte. Trim by CHARACTER until the encoded form fits,
            # so the cap holds without ever cutting a codepoint in half.
            while preview and len(preview.encode("utf-8", "replace")) > budget:
                preview = preview[:-1]
            size = budget
        print("\n=== %s (depth %d) === %s" % (_stem(paths[fid]), depth, paths[fid]))
        print(preview)
        if over_cap:
            print("--- TRUNCATED: start file alone exceeds --max-kb %d" % args.max_kb)
        used += size
    for src, raw, line in unresolved:
        print("--- unresolved link [[%s]] at %s:%d" % (raw, src, line))
    return 0
