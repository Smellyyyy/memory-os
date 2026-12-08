"""kb lint: ORPHAN DANGLING BLOAT (failures) and PENDING UNRECALLED STALE SCOPE
NODATE OVERLAP UNSHARED (warnings).

--strict promotes every warning class to a failure. Output is grouped by class,
then by store, then by path; each finding is one line.
"""

import json
import os
import re
import sys
import time
from dataclasses import dataclass

from kb import corpus
from kb import index as kbindex

FAILURE_CLASSES = frozenset({"ORPHAN", "DANGLING", "BLOAT"})
# An index line OPENS with its wikilink. Lifted from kb_lint.py line 83.
INDEX_LINE_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)]|\|)\s*\**\s*\[\[")
PENDING_HEADING_RE = re.compile(r"^#{1,6}\s*.*(pending|planned|to write)", re.I)
HEADING_ANY_RE = re.compile(r"^#{1,6}\s")
# kb consolidate writes this as overlap.tsv's first line when it compared
# nothing. See kb/consolidate.py:write_overlap.
OVERLAP_MARKER_RE = re.compile(r"^#\s*0 files compared,\s*(\d+) without vectors")


@dataclass
class Finding:
    cls: str
    store: str
    path: str
    line: int
    message: str


def _stores(conn, cfg, store):
    # report_exclude holds LABELS (str), matched for exact equality against the
    # files.store column (str). An excluded store is dropped here, so no
    # per-store check runs for it.
    exclude = set(cfg["stores"]["report_exclude"])
    rows = [r[0] for r in conn.execute(
        "SELECT DISTINCT store FROM files WHERE store != '' ORDER BY store")]
    return [s for s in rows
            if s not in exclude and (not store or store.lower() in s.lower())]


def pending_names(conn, store):
    """-> {normalized name} listed under a pending/planned/to-write heading in
    that store's MEMORY.md.

    Names are normalized through corpus.norm_name, the same fold wikilink
    resolution uses, so `[[Not Written Yet]]` on the list silences
    `[[not-written-yet]]` in a fact file.
    """
    row = conn.execute(
        "SELECT path FROM files WHERE store = ? AND path LIKE '%/MEMORY.md'",
        (store,)).fetchone()
    if not row:
        return set()
    lines = corpus.read_lines(row[0]) or []
    out, active = set(), False
    for line in lines:
        if HEADING_ANY_RE.match(line):
            active = bool(PENDING_HEADING_RE.match(line))
            continue
        if not active:
            continue
        for m in kbindex.WIKILINK_RE.finditer(line):
            out.add(corpus.norm_name(m.group(1)))
    return out


def check_orphans(conn, cfg, store):
    """A tier 1 file in a non-empty store with no inbound links row from any file
    in that same store."""
    out = []
    for fid, path in conn.execute(
            "SELECT id, path FROM files WHERE store = ? AND tier = 1 ORDER BY path",
            (store,)):
        n = conn.execute(
            "SELECT COUNT(*) FROM links l JOIN files s ON s.id = l.src_file_id "
            "WHERE l.dst_file_id = ? AND s.store = ? AND s.id != ?",
            (fid, store, fid)).fetchone()[0]
        if n == 0:
            out.append(Finding("ORPHAN", store, path, 0,
                               "no inbound link from any file in this store"))
    return out


def check_links(conn, cfg, store):
    """Unresolved links: DANGLING unless the target is on the store's pending
    list, in which case PENDING (informational).

    EVERY unresolved link row in the store counts, not just the ones in index
    files -- which is where this differs from kb_lint.py, whose DANGLING_SOURCES
    limited it to MEMORY.md and ARCHIVE.md. An ANSWERS.md `sources:` item that
    resolves to nothing is a dangling link too, and it is the one that matters
    most: an answer that cannot be reverified.
    """
    pend = pending_names(conn, store)
    out = []
    for path, dst_raw, line in conn.execute(
            "SELECT f.path, l.dst_raw, l.line FROM links l "
            "JOIN files f ON f.id = l.src_file_id "
            "WHERE l.dst_file_id IS NULL AND f.store = ? ORDER BY f.path, l.line",
            (store,)):
        cls = "PENDING" if corpus.norm_name(dst_raw) in pend else "DANGLING"
        out.append(Finding(cls, store, path, line,
                           "link target %r does not resolve" % dst_raw))
    return out


def check_bloat(conn, cfg, store):
    """MEMORY.md only. Lifted from kb_lint.py lines 208 to 231: it is the
    always-loaded index, so every char is paid for on every session start.
    ARCHIVE.md is allowed to be long and RULES.md is not an index at all."""
    out = []
    for path, size in conn.execute(
            "SELECT path, size FROM files WHERE store = ? AND path LIKE '%/MEMORY.md'",
            (store,)):
        if size > cfg["lint"]["bloat_file_bytes"]:
            out.append(Finding("BLOAT", store, path, 0,
                               "MEMORY.md is %.1f KB (cap %d KB)"
                               % (size / 1024.0,
                                  cfg["lint"]["bloat_file_bytes"] // 1024)))
        for lineno, line in enumerate(corpus.read_lines(path) or [], 1):
            if INDEX_LINE_RE.match(line) and len(line) > cfg["lint"]["bloat_line_chars"]:
                out.append(Finding("BLOAT", store, path, lineno,
                                   "index line is %d chars (cap %d)"
                                   % (len(line), cfg["lint"]["bloat_line_chars"])))
    return out


def recall_log_seen(cfg):
    """-> {realpath} of every file the recall log has ever surfaced, or None
    when the log is missing or NOT YET MATURE.

    Maturity: the log's oldest line must be at least lint.decay_days old, or the
    log itself must have stopped being written that long ago. Silence in a young
    log means nothing (lifted from kb_lint.py lines 162 to 203).

    Read once per `kb lint` invocation, not once per store -- the log is a
    single corpus-wide file and re-parsing it per store is pure waste.
    """
    path = cfg["recall"]["recall_log"]
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    cutoff = time.time() - cfg["lint"]["decay_days"] * 86400
    seen, oldest = set(), None
    for line in lines:
        parts = line.split("\t")
        if len(parts) < 2 or not parts[1].strip():
            continue
        try:
            ts = int(float(parts[0]))
        except ValueError:
            continue
        seen.add(os.path.realpath(parts[1].strip()))
        if oldest is None or ts < oldest:
            oldest = ts
    mature = mtime < cutoff or (oldest is not None and oldest < cutoff)
    return seen if mature else None


def check_unrecalled(conn, cfg, store, seen=None):
    """UNRECALLED replaces kb_lint.py --decay: a tier 1 file the recall log has
    never surfaced. Silent until the log matures.

    `seen` is a prebuilt recall_log_seen(cfg); run_lint builds one for the whole
    invocation. Passing None parses the log here, which is the standalone path.
    """
    if seen is None:
        seen = recall_log_seen(cfg)
        if seen is None:
            return []
    out = []
    for fpath in [r[0] for r in conn.execute(
            "SELECT path FROM files WHERE store = ? AND tier = 1 ORDER BY path",
            (store,))]:
        if os.path.realpath(fpath) not in seen:
            out.append(Finding("UNRECALLED", store, fpath, 0,
                               "never surfaced by auto-recall in %d+ days"
                               % cfg["lint"]["decay_days"]))
    return out


def check_answers(conn, cfg, store, store_index=None):
    """The answer side of the warning classes: STALE (spec 4.3), SCOPE (4.4),
    NODATE for a malformed entry per 4.1, and a duplicate question as OVERLAP.
    The file side of NODATE (4.5) is check_nodate_facts.

    answer_freshness() calls a missing `last-verified` stale, because recall has
    only the two verdicts. Lint has nine classes and NODATE is one of them, so a
    dateless entry is reported ONCE, as NODATE -- reporting it as both would
    double count the same defect and make `--strict` output twice as long.

    `store_index` is a prebuilt index.build_store_index(); it is corpus-wide, so
    run_lint builds one for the whole invocation and passes it to every store.
    """
    from kb import answers as kbanswers
    rows = kbanswers.load_answers(conn, store)
    if not rows:
        return []
    if store_index is None:
        store_index = kbindex.build_store_index(conn)
    out = []
    seen_questions = {}
    for row in rows:
        if row["last_verified"]:
            verdict, reason = kbanswers.answer_freshness(conn, row, store_index)
            if verdict == "stale":
                out.append(Finding("STALE", store, row["path"], row["line_start"],
                                   "%s: %s" % (row["question"], reason)))
        else:
            out.append(Finding("NODATE", store, row["path"], row["line_start"],
                               "%s: no last-verified" % row["question"]))
        if not json.loads(row["scope_terms"]):
            out.append(Finding("NODATE", store, row["path"], row["line_start"],
                               "%s: no scope" % row["question"]))
        if not json.loads(row["sources"]):
            out.append(Finding("NODATE", store, row["path"], row["line_start"],
                               "%s: no sources, cannot be reverified"
                               % row["question"]))
        for example in kbanswers.scope_conflicts(conn, cfg, row, store_index):
            out.append(Finding("SCOPE", store, row["path"], row["line_start"],
                               "%s: in-scope file modified after last-verified: %s"
                               % (row["question"], example)))
        prev = seen_questions.get(row["question"])
        if prev is not None:
            out.append(Finding("OVERLAP", store, row["path"], row["line_start"],
                               "duplicate answer question (also at line %d)" % prev))
        else:
            seen_questions[row["question"]] = row["line_start"]
    return out


def check_nodate_facts(conn, cfg, store):
    """Spec 4.5 for the FILE side of NODATE: a tier 1 fact file with no
    last-verified. Its own function rather than a tail on check_answers, so a
    store with no ANSWERS.md is still checked."""
    return [Finding("NODATE", store, path, 0,
                    "fact file has no last-verified date (global rule 12)")
            for path, in conn.execute(
                "SELECT path FROM files WHERE store = ? AND tier = 1 "
                "AND type = 'fact' AND last_verified IS NULL ORDER BY path",
                (store,))]


def check_overlap(conn, cfg, notes=None, store=None):
    """Read consolidate.overlap_out when it exists and is fresh. kb lint never
    computes vectors itself -- that is `kb consolidate`'s job, and a lint run
    must stay cheap enough for a pre-commit.

    A missing or stale overlap.tsv is a NOTE, not a finding: it says the check
    did not run, which is not a defect in the KB. Appending it to `notes` rather
    than to the findings keeps it out of the summary counts, out of the --json
    findings array, and -- the reason it matters -- out of --strict's exit code,
    which would otherwise be 1 on every clean corpus until `kb consolidate`
    ships.
    """
    path = cfg["consolidate"]["overlap_out"]
    max_age = cfg["lint"]["overlap_max_age_days"] * 86400
    try:
        age = time.time() - os.path.getmtime(path)
    except OSError:
        if notes is not None:
            notes.append("OVERLAP: skipped, no fresh overlap.tsv at %s "
                         "(run 'kb consolidate')" % path)
        return []
    if age > max_age:
        if notes is not None:
            notes.append("OVERLAP: skipped, %s is %.1f days old (max %d)"
                         % (path, age / 86400.0,
                            cfg["lint"]["overlap_max_age_days"]))
        return []
    # overlap.tsv carries paths, not store labels, so --store is honoured by
    # looking each path back up in `files`. A path the index does not know sits
    # in no store and is dropped whenever a filter is given.
    path_store = dict(conn.execute("SELECT path, store FROM files"))
    # report_exclude holds LABELS; overlap.tsv carries paths, so membership is
    # looked up by path in `files` (exact store match, built once -- no string
    # prefix). A line with EITHER path in an excluded store is skipped.
    excluded = set(cfg["stores"]["report_exclude"])
    excluded_paths = set()
    if excluded:
        ph = ",".join("?" for _ in excluded)
        excluded_paths = {r[0] for r in conn.execute(
            "SELECT path FROM files WHERE store IN (%s)" % ph, sorted(excluded))}
    out = []
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if line.startswith("#"):
                # kb consolidate's never-computed marker (see write_overlap).
                # A FRESH file that compared nothing is not a clean report, and
                # this line is the only thing that tells the two apart.
                m = OVERLAP_MARKER_RE.match(line)
                if m and notes is not None:
                    notes.append("OVERLAP: skipped, consolidate compared 0 files "
                                 "(%s without vectors; run 'kb index' to embed "
                                 "them)" % m.group(1))
                continue
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            if parts[1] in excluded_paths or parts[2] in excluded_paths:
                continue
            owner = path_store.get(parts[1], "")
            if store and not (owner and store.lower() in owner.lower()):
                continue
            out.append(Finding("OVERLAP", "", parts[1], 0,
                               "cosine %s with %s" % (parts[0], parts[2])))
    return out


def shared_term_patterns(terms):
    """-> [(term, compiled)] for lint.shared_terms, each anchored on a
    non-alphanumeric boundary so 'GA4' does not match 'GA400' and 'BOX-A' still
    matches across its hyphen (\\b would not, '-' is already a boundary)."""
    out = []
    for raw in terms or ():
        term = str(raw).strip()
        if not term:
            continue
        out.append((term, re.compile(
            r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(term), re.I)))
    return out


def fold_text(text):
    """corpus.norm_name's fold applied to a whole document: lowercase, then runs
    of '-' and whitespace to '_'. A wikilink [[reference-foo-bar]], a backticked
    `reference_foo_bar`, and an absolute path ending reference-foo-bar.md all
    reduce to the same token, so ONE substring test covers every citation form a
    registry actually uses. The links table cannot: it carries wikilinks and
    markdown links only, and the registries under references/ cite bare
    backticked paths."""
    return re.sub(r"[\s\-]+", "_", (text or "").lower())


def shared_map_text(conn, cfg, notes=None):
    """-> the folded text of every registry file (type 'registry', i.e. the
    head.references_glob matches, which is where shared-facts.md and its sibling
    registries live), or None when the check cannot run.

    None means SKIPPED, not clean: with no registries indexed every fact file
    would look unmapped and UNSHARED would fire on the whole corpus.
    """
    if not cfg["lint"]["shared_terms"]:
        if notes is not None:
            notes.append("UNSHARED: skipped, lint.shared_terms is empty "
                         "(seed it from the shared-facts registry's rows)")
        return None
    paths = [r[0] for r in conn.execute(
        "SELECT path FROM files WHERE type = 'registry' ORDER BY path")]
    if not paths:
        if notes is not None:
            notes.append("UNSHARED: skipped, no registry files indexed "
                         "(set head.references_glob and run 'kb index')")
        return None
    parts = []
    for path in paths:
        lines = corpus.read_lines(path)
        if lines:
            parts.append("\n".join(lines))
    return fold_text("\n".join(parts))


def check_unshared(conn, cfg, store, patterns, mapped):
    """UNSHARED: global rule 9 bucket (b). A tier 1 fact file that names a
    vendor, API, service or box from lint.shared_terms is a SHARED fact -- more
    than one project will want it -- so some registry under references/ has to
    point at it. This fires when none does, which is the state where the next
    project re-probes the vendor instead of reading the file.

    Report-only by design: the fix is an editorial call (write the row, or
    decide the mention is incidental), so it is a warning class, never a
    failure. `mapped` is a prebuilt shared_map_text(); None means the check did
    not run at all.
    """
    if mapped is None or not patterns:
        return []
    out = []
    for path, title in conn.execute(
            "SELECT path, title FROM files WHERE store = ? AND tier = 1 "
            "AND type = 'fact' ORDER BY path", (store,)):
        lines = corpus.read_lines(path)
        if lines is None:
            continue
        text = "%s\n%s" % (title or "", "\n".join(lines))
        hits = [term for term, pat in patterns if pat.search(text)]
        if not hits:
            continue
        if corpus.norm_name(os.path.basename(path)) in mapped:
            continue
        out.append(Finding("UNSHARED", store, path, 0,
                           "names %s but no references/ registry points at it "
                           "(global rule 9 bucket b)" % ", ".join(hits[:4])))
    return out


CLASS_ORDER = ("ORPHAN", "DANGLING", "BLOAT", "STALE", "SCOPE", "NODATE",
               "OVERLAP", "UNRECALLED", "UNSHARED", "PENDING")


def run_lint(conn, cfg, store=None, bloat=True, notes=None):
    """-> [Finding]. `notes` is an optional out-list for informational lines
    (checks that did not run); it never affects the exit code."""
    # ONE corpus-wide store index for the whole invocation. build_store_index
    # returns every store keyed under "stores" plus an "all" fallback, so
    # building one per store would build N identical copies; the default path
    # inside answer_freshness rebuilds it per ANSWER.
    store_index = None
    if conn.execute("SELECT COUNT(*) FROM answers").fetchone()[0]:
        store_index = kbindex.build_store_index(conn)
    # Same reasoning for the recall log: one corpus-wide file, parsed once.
    seen = recall_log_seen(cfg)
    # And for the shared-facts map: every registry under references/ is read
    # once for the whole invocation, not once per store.
    patterns = shared_term_patterns(cfg["lint"]["shared_terms"])
    mapped = shared_map_text(conn, cfg, notes)
    out = []
    for name in _stores(conn, cfg, store):
        out.extend(check_orphans(conn, cfg, name))
        out.extend(check_links(conn, cfg, name))
        if bloat:
            out.extend(check_bloat(conn, cfg, name))
        out.extend(check_nodate_facts(conn, cfg, name))
        out.extend(check_answers(conn, cfg, name, store_index))
        if seen is not None:
            out.extend(check_unrecalled(conn, cfg, name, seen))
        out.extend(check_unshared(conn, cfg, name, patterns, mapped))
    out.extend(check_overlap(conn, cfg, notes, store=store))
    out.sort(key=lambda f: (CLASS_ORDER.index(f.cls) if f.cls in CLASS_ORDER else 99,
                            f.store, f.path, f.line))
    return out


def cmd_lint(args, cfg):
    try:
        conn = kbindex.connect(cfg, create=False)
    except Exception as exc:
        print("kb lint: no usable index (%s); run 'kb index' first" % exc,
              file=sys.stderr)
        return 1
    store = args.store
    if store:
        known = corpus.known_stores(conn)
        matched, store = corpus.store_matches(store, known)
        if not matched:
            print(corpus.store_mismatch_line("kb lint", args.store, known),
                  file=sys.stderr)
            return 1
    notes = []
    found = run_lint(conn, cfg, store=store, bloat=args.bloat, notes=notes)
    if args.json:
        print(json.dumps(
            {"findings": [{"class": f.cls, "store": f.store, "path": f.path,
                           "line": f.line, "message": f.message} for f in found],
             "notes": notes}, indent=2))
    else:
        for note in notes:
            print("note: %s" % note)
        for f in found:
            where = "%s:%d" % (f.path, f.line) if f.line else f.path
            print("%-10s %s  %s  %s" % (f.cls, f.store or "-", where, f.message))
        counts = {}
        for f in found:
            counts[f.cls] = counts.get(f.cls, 0) + 1
        print("kb lint: %s" % (", ".join("%d %s" % (counts[c], c)
                                         for c in CLASS_ORDER if c in counts)
                               or "clean"))
    if args.strict:
        return 1 if found else 0
    return 1 if any(f.cls in FAILURE_CLASSES for f in found) else 0
