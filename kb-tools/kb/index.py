"""SQLite schema, the writer lock, incremental indexing, chunking, links,
answers rows, and the embedder wrapper.

Prose chunks split at markdown headings; in record mode (YAML registries)
each `- id:` record becomes its own chunk, headed by the record id and not
packed up to the chunk_min_words floor.

The embedder lives here rather than in its own module because its only two
consumers are this indexer and the recall query path.
"""

import hashlib
import json
import os
import re
import sqlite3
import struct
import sys
import time
from dataclasses import dataclass

from kb import corpus

SCHEMA_VERSION = 3
# Bumped whenever extract_links changes what it extracts. Links are derived
# data, so a bump costs one re-read of the corpus, not a reindex -- refresh()
# rebuilds every links row when meta.links_version is behind, which makes an
# extractor fix self-applying instead of waiting for each file to be touched.
LINKS_VERSION = 2
LOCK_STALE_SECONDS = 3600

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS files (
  id            INTEGER PRIMARY KEY,
  path          TEXT NOT NULL UNIQUE,
  sha256        TEXT NOT NULL,
  mtime         REAL NOT NULL,
  size          INTEGER NOT NULL,
  store         TEXT NOT NULL,
  tier          INTEGER NOT NULL,
  type          TEXT NOT NULL,
  title         TEXT,
  last_verified TEXT,
  modified      TEXT,
  -- Raw frontmatter block, verbatim. Chunk text deliberately excludes it, so
  -- without this column a literal that appears ONLY in frontmatter (a `name:`
  -- or a `type:`) is invisible to every prefilter built on chunks.
  frontmatter   TEXT,
  indexed_at    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_files_store ON files(store);
CREATE INDEX IF NOT EXISTS idx_files_type  ON files(type);

CREATE TABLE IF NOT EXISTS chunks (
  id          INTEGER PRIMARY KEY,
  file_id     INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  ordinal     INTEGER NOT NULL,
  heading     TEXT,
  line_start  INTEGER NOT NULL,
  word_count  INTEGER NOT NULL,
  text        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_file ON chunks(file_id);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
  text,
  content='chunks', content_rowid='id',
  tokenize='porter unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS vectors (
  chunk_id INTEGER PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
  vec      BLOB NOT NULL
);

CREATE TABLE IF NOT EXISTS links (
  src_file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  dst_file_id INTEGER,
  dst_raw     TEXT NOT NULL,
  kind        TEXT NOT NULL,
  line        INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_links_src ON links(src_file_id);
CREATE INDEX IF NOT EXISTS idx_links_dst ON links(dst_file_id);

CREATE TABLE IF NOT EXISTS answers (
  id            INTEGER PRIMARY KEY,
  file_id       INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  store         TEXT NOT NULL,
  question      TEXT NOT NULL,
  last_verified TEXT,
  scope_terms   TEXT NOT NULL,
  sources       TEXT NOT NULL,
  line_start    INTEGER NOT NULL,
  body          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_answers_store ON answers(store);
"""

TABLES = ("answers", "links", "vectors", "chunks_fts", "chunks", "files", "meta")


def connect(cfg, create=True):
    """Open the index database with the pragmas from spec 2.1."""
    path = cfg["index"]["path"]
    if create:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    elif not os.path.exists(path):
        raise FileNotFoundError(path)
    conn = sqlite3.connect(path, timeout=5.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    if create:
        create_schema(conn)
    return conn


def create_schema(conn):
    conn.executescript(SCHEMA_SQL)
    conn.commit()


def drop_all(conn):
    for table in TABLES:
        conn.execute("DROP TABLE IF EXISTS %s" % table)
    conn.commit()
    create_schema(conn)


def acquire_lock(lock_path, timeout=5.0):
    """Exclusive advisory lock via O_CREAT|O_EXCL. -> True when taken."""
    os.makedirs(os.path.dirname(lock_path) or ".", exist_ok=True)
    deadline = time.time() + timeout
    while True:
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            os.write(fd, str(os.getpid()).encode("ascii"))
            os.close(fd)
            return True
        except FileExistsError:
            try:
                if time.time() - os.path.getmtime(lock_path) > LOCK_STALE_SECONDS:
                    os.unlink(lock_path)
                    continue
            except OSError:
                pass
        if time.time() >= deadline:
            return False
        time.sleep(0.1)


def release_lock(lock_path):
    try:
        os.unlink(lock_path)
    except OSError:
        pass


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def set_meta(conn, key, value):
    conn.execute("INSERT INTO meta(key, value) VALUES(?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (key, str(value)))


def _row_for(rec):
    return (rec.path, "", rec.mtime, rec.size, rec.store, rec.tier, rec.type,
            rec.title, rec.last_verified, rec.modified, time.time())


def _purge_file(conn, file_id):
    """Drop every derived row for one file, FTS included, in the caller's txn."""
    conn.execute("DELETE FROM chunks_fts WHERE rowid IN "
                 "(SELECT id FROM chunks WHERE file_id = ?)", (file_id,))
    conn.execute("DELETE FROM vectors WHERE chunk_id IN "
                 "(SELECT id FROM chunks WHERE file_id = ?)", (file_id,))
    conn.execute("DELETE FROM chunks WHERE file_id = ?", (file_id,))
    conn.execute("DELETE FROM links WHERE src_file_id = ?", (file_id,))
    conn.execute("DELETE FROM answers WHERE file_id = ?", (file_id,))


HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+\S")
# A registry record: a list item whose first field is `id`, e.g.
# `  - id: box-a`. The capture is the record id and, in record mode, the
# heading of the chunk the record becomes.
RECORD_RE = re.compile(r"^\s*-\s+id:\s*['\"]?([A-Za-z0-9][A-Za-z0-9._:-]*)")


@dataclass
class Chunk:
    ordinal: int
    heading: str
    line_start: int
    word_count: int
    text: str


def _segments(lines, record_mode=False):
    """Split lines into (start_line, [lines]) segments at markdown headings.
    In record mode a record line (RECORD_RE) also starts a new segment, so a
    YAML registry's records each get their own segment; the lines before the
    first record (the file comment, the top-level key) form their own leading
    segment.
    Lifted from kb_semantic.py lines 92 to 105."""
    segs, cur, start = [], [], 1
    for i, line in enumerate(lines, 1):
        if (HEADING_RE.match(line)
                or (record_mode and RECORD_RE.match(line))) and cur:
            segs.append((start, cur))
            cur, start = [line], i
        else:
            if not cur:
                start = i
            cur.append(line)
    if cur:
        segs.append((start, cur))
    return segs


def _wc(lines):
    return sum(len(l.split()) for l in lines)


def _split_line(line, target):
    """-> [str], the line broken on WORD boundaries into <= target word pieces.

    kb_semantic.py only ever split BETWEEN lines, so a long paragraph written on
    one physical line came back as a single oversized chunk. The live KB has
    lines well over chunk_max_words, so the splitter must be able to cut inside
    one.
    """
    words = line.split()
    if len(words) <= target:
        return [line]
    return [" ".join(words[i:i + target]) for i in range(0, len(words), target)]


def _split_big(start, lines, target):
    """Split one oversized segment into ~target word pieces, keeping line numbers.
    Lifted from kb_semantic.py lines 112 to 124, extended with _split_line so an
    over-long single line is cut too. Every piece of one physical line carries
    that line's own number, so line_start stays true to the file on disk."""
    units = []
    for off, line in enumerate(lines):
        for part in _split_line(line, target):
            units.append((start + off, part))

    out, cur, cur_start, n = [], [], start, 0
    for lineno, part in units:
        w = len(part.split())
        if n + w > target and cur:
            out.append((cur_start, cur))
            cur, cur_start, n = [], lineno, 0
        cur.append(part)
        n += w
    if cur:
        out.append((cur_start, cur))
    return out


def _open_at_first_body_line(start, seg):
    """-> (start, seg) with leading all-blank lines dropped.

    Only ever applied when OPENING a chunk. Frontmatter is blanked rather than
    removed so 1-based line numbers stay true to the file on disk; without this
    a front-mattered file's first chunk would claim line_start = 1.
    """
    off = 0
    while off < len(seg) and not seg[off].strip():
        off += 1
    return start + off, seg[off:]


def chunk_lines(lines, cfg, skip_lines=0, record_mode=False):
    """-> [Chunk]. The first `skip_lines` lines are blanked, not removed, so the
    frontmatter block is excluded from chunk text while 1-based line numbers stay
    true to the file on disk.

    Record mode is for YAML registries: every record -- a line matching
    RECORD_RE -- becomes its own chunk with the record id as its heading, and
    records are NOT packed up to the chunk_min_words floor (a record is small
    and self-contained). The chunk_max_words split of an oversized record still
    applies. A leading non-record segment (the file comment, the top-level key)
    gets the heading "". Non-record mode is the byte-for-byte current behaviour.
    """
    target = cfg["index"]["chunk_target_words"]
    hard = cfg["index"]["chunk_max_words"]
    lines = [""] * skip_lines + list(lines[skip_lines:])

    pieces = []
    for start, seg in _segments(lines, record_mode):
        if _wc(seg) > hard:
            pieces.extend(_split_big(start, seg, target))
        else:
            pieces.append((start, seg))

    if record_mode:
        packed = pieces
    else:
        floor = cfg["index"]["chunk_min_words"]
        packed, cur, cur_start = [], [], None
        for start, seg in pieces:
            if cur_start is None:
                start, seg = _open_at_first_body_line(start, seg)
                if not seg:
                    continue
                cur_start = start
            cur.extend(seg)
            if _wc(cur) >= floor:
                packed.append((cur_start, cur))
                cur, cur_start = [], None
        if cur:
            if packed and _wc(cur) < floor:
                packed[-1][1].extend(cur)
            else:
                packed.append((cur_start, cur))

    out = []
    for start, body in packed:
        text = "\n".join(body).strip()
        if not text:
            continue
        if record_mode:
            # The record id, when the piece opens on a record line; a leading
            # non-record segment gets the heading "".
            m = RECORD_RE.match(body[0])
            heading = m.group(1) if m else ""
        else:
            heading = ""
            for line in body:
                if HEADING_RE.match(line):
                    heading = line.lstrip("# ").strip()
                    break
        out.append(Chunk(ordinal=len(out), heading=heading, line_start=start,
                         word_count=_wc(body), text=text))
    return out


def embed_text_for(rel_path, title, chunk):
    """Prefix the path and heading so a chunk still smells of its file's subject.
    Lifted from kb_semantic.py lines 164 to 174. This is the EMBEDDING text only;
    chunks.text holds the plain chunk so FTS5 is not polluted by the prefix."""
    pretty = rel_path.replace("/", " / ").replace("_", " ").replace("-", " ")
    return "%s | %s\n%s" % (pretty, chunk.heading or title, chunk.text)


WIKILINK_RE = re.compile(r"\[\[([^\[\]|\n]+?)(?:\|([^\[\]\n]*))?\]\]")
MDLINK_RE = re.compile(r"\[[^\]\n]*\]\(([^)\s]+)\)")
SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
BACKTICK_RUN_RE = re.compile(r"`+")


def mask_code_spans(line):
    """-> the line with every inline code span blanked to spaces.

    A backtick run of length N opens a span that the next run of EXACTLY length
    N closes (CommonMark). Blanking rather than deleting keeps every column
    where it was, so line numbers and the '!' image test upstream still line up.
    An unmatched run is left alone: it is a literal backtick, not a span.
    """
    runs = list(BACKTICK_RUN_RE.finditer(line))
    if len(runs) < 2:
        return line
    chars = list(line)
    i = 0
    while i < len(runs):
        want = len(runs[i].group(0))
        j = i + 1
        while j < len(runs) and len(runs[j].group(0)) != want:
            j += 1
        if j >= len(runs):
            i += 1
            continue
        for k in range(runs[i].start(), runs[j].end()):
            chars[k] = " "
        i = j + 1
    return "".join(chars)


def extract_links(lines):
    """-> [(kind, dst_raw, line_number)] for both link forms (spec 2.5).

    Markdown links with a scheme (https:, mailto:), ones starting with '#', and
    image embeds are not links into the corpus and are dropped here.

    Link syntax inside CODE is documentation about links, not a link: a fenced
    block (``` or ~~~) and an inline backtick span are both skipped. Without
    this, every file that shows a reader how to write `[[target|Label]]` earned
    a DANGLING finding for a target that was never meant to resolve.
    """
    out = []
    fence = None  # (char, length) of the open fence, or None
    for lineno, line in enumerate(lines, 1):
        m = FENCE_RE.match(line)
        if m:
            marker, rest = m.group(1), m.group(2)
            if fence is None:
                # A BACKTICK fence's info string may not contain a backtick, so
                # ```[[x]]``` on one line is a code span, not a fence opener.
                if marker[0] != "`" or "`" not in rest:
                    fence = (marker[0], len(marker))
                    continue
            elif marker[0] == fence[0] and len(marker) >= fence[1] and not rest.strip():
                fence = None
                continue
        if fence is not None:
            continue
        line = mask_code_spans(line)
        for m in WIKILINK_RE.finditer(line):
            target = m.group(1).strip()
            if target:
                out.append(("wiki", target, lineno))
        for m in MDLINK_RE.finditer(line):
            if m.start() and line[m.start() - 1] == "!":
                continue
            target = m.group(1).strip()
            if not target or target.startswith("#") or SCHEME_RE.match(target):
                continue
            out.append(("md", target, lineno))
    return out


def build_store_index(conn):
    """-> the in-memory index wikilink resolution reads.

    {"stores": {store: {key: [(rank, path, file_id)]}}, "all": {key: [...]}}

    A file is keyed by its normalized BASENAME (rank 0) and, when different, by
    its normalized title (rank 1) -- the title is the frontmatter `name:` when
    the file has one. Both forms are written as wikilinks in this KB, so both
    have to resolve. Entries are appended in path order, which is what makes the
    "first by path" tie-break below deterministic.

    Built once per refresh: resolving straight off `files` would re-read the
    table on every one of the ~20,000 links at the 4,000-file target.
    """
    idx = {"stores": {}, "all": {}}
    for fid, path, store, title in conn.execute(
            "SELECT id, path, store, title FROM files ORDER BY path"):
        keys = [corpus.norm_name(os.path.basename(path))]
        tkey = corpus.norm_name(title or "")
        if tkey and tkey not in keys:
            keys.append(tkey)
        for rank, key in enumerate(keys):
            if not key:
                continue
            entry = (rank, path, fid)
            idx["all"].setdefault(key, []).append(entry)
            if store:
                idx["stores"].setdefault(store, {}).setdefault(key, []).append(entry)
    return idx


def _pick(cands, src_path):
    """-> file_id, applying the ambiguity rule: a basename match beats a title
    match, then a file in the SAME directory as the source wins, else the first
    by path."""
    if not cands:
        return None
    best = min(c[0] for c in cands)
    cands = [c for c in cands if c[0] == best]
    src_dir = os.path.dirname(src_path)
    for _rank, path, fid in cands:
        if os.path.dirname(path) == src_dir:
            return fid
    return cands[0][2]


def resolve_link_md(conn, dst_raw, src_path):
    """A markdown link resolves by path existence relative to the linking file,
    fragment stripped. -> files.id or None."""
    target = dst_raw.split("#", 1)[0].strip()
    if not target:
        return None
    cand = os.path.realpath(os.path.join(os.path.dirname(src_path), target))
    row = conn.execute("SELECT id FROM files WHERE path = ?", (cand,)).fetchone()
    return row[0] if row else None


def resolve_link_cached(conn, store_index, kind, dst_raw, src_path, store):
    """resolve_link over a prebuilt build_store_index(). -> files.id or None."""
    if kind != "wiki":
        return resolve_link_md(conn, dst_raw, src_path)
    key = corpus.norm_name(dst_raw)
    if not key:
        return None
    hit = None
    if store:
        hit = _pick(store_index["stores"].get(store, {}).get(key, []), src_path)
    if hit is None:
        # Corpus-wide fallback, which is also the only pass for a tracker file:
        # those sit outside every store and still link into them.
        hit = _pick(store_index["all"].get(key, []), src_path)
    return hit


def resolve_link(conn, kind, dst_raw, src_path, store):
    """-> files.id or None. A wikilink resolves by normalized name inside the
    SAME store first, then across the whole corpus; a markdown link resolves by
    path existence. Unresolved is None, and the caller keeps dst_raw so `kb lint`
    can classify it (DANGLING).

    Single-shot form. refresh() uses resolve_link_cached() instead so the file
    table is read once per run rather than once per link.
    """
    if kind != "wiki":
        return resolve_link_md(conn, dst_raw, src_path)
    return resolve_link_cached(conn, build_store_index(conn), kind, dst_raw,
                               src_path, store)


def _resolve_links(conn):
    """Second pass over EVERY link row, run after the file loop so a forward
    reference to a file indexed later in the same run still resolves. Rows that
    do not resolve keep dst_file_id NULL and their dst_raw."""
    store_index = build_store_index(conn)
    for lid, dst_id, dst_raw, kind, src_path, store in conn.execute(
            "SELECT l.rowid, l.dst_file_id, l.dst_raw, l.kind, f.path, f.store "
            "FROM links l JOIN files f ON f.id = l.src_file_id").fetchall():
        dst = resolve_link_cached(conn, store_index, kind, dst_raw, src_path, store)
        if dst != dst_id:
            conn.execute("UPDATE links SET dst_file_id = ? WHERE rowid = ?",
                         (dst, lid))


def _index_one(conn, cfg, rec, file_id):
    """Write chunks, FTS rows, link rows and -- for a store's ANSWERS.md --
    answers rows for one file. Links are inserted unresolved; refresh() resolves
    them in one pass at the end.

    YAML registries are chunked in record mode: every record is its own chunk,
    headed by its id, and is not packed up to the chunk_min_words floor."""
    lines = corpus.read_lines(rec.path)
    if lines is None:
        return 0
    _fm, body_start = corpus.parse_frontmatter(lines)
    conn.execute("UPDATE files SET frontmatter = ? WHERE id = ?",
                 ("\n".join(lines[:body_start]), file_id))
    made = 0
    if rec.path.endswith((".yaml", ".yml")):
        chunks = chunk_lines(lines, cfg, skip_lines=body_start, record_mode=True)
    else:
        chunks = chunk_lines(lines, cfg, skip_lines=body_start)
    for chunk in chunks:
        cur = conn.execute(
            "INSERT INTO chunks(file_id, ordinal, heading, line_start, word_count, text) "
            "VALUES(?,?,?,?,?,?)",
            (file_id, chunk.ordinal, chunk.heading, chunk.line_start,
             chunk.word_count, chunk.text))
        conn.execute("INSERT INTO chunks_fts(rowid, text) VALUES(?, ?)",
                     (cur.lastrowid, chunk.text))
        made += 1
    for kind, dst_raw, lineno in extract_links(lines):
        conn.execute(
            "INSERT INTO links(src_file_id, dst_file_id, dst_raw, kind, line) "
            "VALUES(?, NULL, ?, ?, ?)", (file_id, dst_raw, kind, lineno))
    # One ANSWERS.md per store (spec 4.1). Answers rows are per-store, so a
    # stray ANSWERS.md outside every store is chunked and linked like any other
    # file but contributes no answers.
    if (os.path.basename(rec.path) == cfg["schema"]["answers_basename"]
            and rec.store):
        from kb import answers as kbanswers
        for entry in kbanswers.parse_answers(lines):
            conn.execute(
                "INSERT INTO answers(file_id, store, question, last_verified, "
                "scope_terms, sources, line_start, body) VALUES(?,?,?,?,?,?,?,?)",
                (file_id, rec.store, entry.question, entry.last_verified,
                 json.dumps(entry.scope_terms), json.dumps(entry.sources),
                 entry.line_start, entry.body))
    return made


class Embedder:
    """Thin wrapper over fastembed's TextEmbedding. Loaded at most once per
    process; the model files live under cfg['index']['embed_cache_dir'].
    Lifted from kb_semantic.py lines 182 to 189."""

    def __init__(self, cfg):
        os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
        os.makedirs(cfg["index"]["embed_cache_dir"], exist_ok=True)
        from fastembed import TextEmbedding
        self.dim = cfg["index"]["embed_dim"]
        self.model_name = cfg["index"]["embed_model"]
        self._model = TextEmbedding(model_name=self.model_name,
                                    cache_dir=cfg["index"]["embed_cache_dir"])

    def embed_documents(self, texts):
        import numpy as np
        vecs = np.asarray(list(self._model.embed(texts, batch_size=64)),
                          dtype=np.float32)
        return _l2(vecs)

    def embed_query(self, text):
        import numpy as np
        vec = np.asarray(list(self._model.query_embed([text]))[0], dtype=np.float32)
        n = float(np.linalg.norm(vec))
        return vec / n if n else vec


def _l2(mat):
    """L2-normalize row-wise so cosine similarity is a plain dot product.
    Lifted from kb_semantic.py lines 292 to 295."""
    import numpy as np
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (mat / norms).astype(np.float32)


QUANTISED_WARNING = (
    "embedding model '%s' is int8-quantised and this CPU has no VNNI; expect "
    "~3 chunks/s. Set index.embed_model back to the fp32 default "
    '"sentence-transformers/all-MiniLM-L6-v2" (measured ~150 chunks/s on a '
    "CPU without VNNI); the next "
    "'kb index' rebuilds vectors automatically."
)


def read_cpuinfo():
    """-> the text of /proc/cpuinfo, or None when there is no readable one.

    Split out from cpu_has_vnni so the tests can substitute a fake CPU without
    depending on whatever silicon the suite happens to run on.
    """
    try:
        with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def cpu_has_vnni(reader=None):
    """-> True, False, or None for unknown.

    VNNI is the instruction set that gives int8 matmul a fast path. Without it
    a quantised ONNX model falls back to a slow route: about 3 chunks/s on this
    class of CPU against roughly ten times that for an fp32 model of the same
    dimension, which is the difference between a nightly build of minutes and
    one of hours.

    Unknown means no readable /proc/cpuinfo -- not Linux, or a container that
    hides it -- and unknown never warns. Guessing wrong in the loud direction
    would put a permanent false alarm on every index run.
    """
    text = (reader or read_cpuinfo)()
    if text is None:
        return None
    for line in text.splitlines():
        if not line.startswith("flags"):
            continue
        flags = line.split(":", 1)[-1].split()
        return "avx512_vnni" in flags or "avx_vnni" in flags
    return None


def model_is_quantised(model_name):
    """-> True when the configured model resolves to an int8 ONNX file.

    fastembed's own table is the authority: its quantised entries point at a
    source repo whose id ends in `-q` (BAAI/bge-small-en-v1.5 resolves to
    `qdrant/bge-small-en-v1.5-onnx-q`), while the fp32 ones do not. When the
    table cannot be read -- fastembed is an optional dependency, and the config
    is inspectable without it -- the name is the fallback, because every
    `-v1.5` entry fastembed ships is a quantised build.
    """
    try:
        from fastembed import TextEmbedding
        for entry in TextEmbedding.list_supported_models():
            if entry.get("model") != model_name:
                continue
            hf = str((entry.get("sources") or {}).get("hf") or "").lower()
            model_file = str(entry.get("model_file") or "").lower()
            return (hf.endswith("-q") or "quantiz" in hf
                    or "quantiz" in model_file)
    except Exception:
        pass
    return model_name.endswith("-v1.5")


def quantisation_warning(cfg, reader=None):
    """-> one warning string when the configured model is int8-quantised and
    this CPU has no VNNI, else None. Both halves have to be true: an fp32 model
    does not care about VNNI, and a VNNI CPU does not care about int8.
    """
    if cpu_has_vnni(reader) is not False:
        return None
    name = cfg["index"]["embed_model"]
    if not model_is_quantised(name):
        return None
    return QUANTISED_WARNING % name


def load_embedder(cfg, reasons=None, warnings=None):
    """-> Embedder, or None when fastembed or the model files are unavailable.
    Never raises: every caller treats None as 'skip the semantic slot'.

    `reasons` is an optional out-list; the failure is appended to it. Callers
    report it, because "fastembed unavailable" on its own does not say whether
    the package is missing, the model files are, or the cache dir is
    unwritable -- three problems with three different fixes.

    `warnings` is an optional out-list for the CPU/model mismatch check, which
    runs only AFTER a successful load: a model that never loaded has no speed
    problem worth reporting, and the reason it failed is the useful line. It is
    opt-in per caller so the prompt path stays silent -- recall builds its
    embedder without a list, so a hook run can never print this.

    Callers that embed more than once in a process (recall, the perf tests)
    build ONE of these and pass it down, so the model loads at most once.
    """
    try:
        embedder = Embedder(cfg)
    except Exception as exc:
        if reasons is not None:
            reasons.append("%s: %s" % (type(exc).__name__, exc))
        return None
    if warnings is not None:
        note = quantisation_warning(cfg)
        if note:
            warnings.append(note)
    return embedder


def pack_vector(vec):
    """float32 little-endian bytes for one already-normalized vector."""
    return struct.pack("<%df" % len(vec), *[float(x) for x in vec])


def unpack_vectors(blobs, dim):
    """-> an (len(blobs), dim) float32 matrix over the packed blobs."""
    import numpy as np
    if not blobs:
        return np.zeros((0, dim), dtype=np.float32)
    return np.frombuffer(b"".join(blobs), dtype="<f4").reshape(len(blobs), dim)


def embed_new_chunks(conn, cfg, chunk_ids, embedder=None):
    """One batch over every new chunk, so the model loads at most once per
    invocation. -> number of vectors written. Zero when the embedder is
    unavailable; meta.embed_model is then left unset and every semantic slot
    downstream is skipped rather than erroring.

    `embedder` lets a caller that already loaded one reuse it.
    """
    if not chunk_ids:
        return 0
    rows = []
    for cid in chunk_ids:
        row = conn.execute(
            "SELECT c.id, c.heading, c.line_start, c.word_count, c.text, c.ordinal, "
            "f.path, f.title FROM chunks c JOIN files f ON f.id = c.file_id "
            "WHERE c.id = ?", (cid,)).fetchone()
        if row:
            rows.append(row)
    if not rows:
        return 0
    if embedder is None:
        embedder = load_embedder(cfg)
    if embedder is None:
        return 0
    texts = []
    for row in rows:
        chunk = Chunk(ordinal=row[5], heading=row[1], line_start=row[2],
                      word_count=row[3], text=row[4])
        texts.append(embed_text_for(row[6], row[7], chunk))
    mat = embedder.embed_documents(texts)
    # Guard the blob width at write time. vectors.vec is a flat float32 blob
    # with no width of its own, so a model whose dim disagrees with the config
    # would otherwise only surface as an opaque reshape error inside recall.
    if len(mat) and len(mat[0]) != cfg["index"]["embed_dim"]:
        raise ValueError(
            "embed_dim is %d in config but %s returned %d dimensions"
            % (cfg["index"]["embed_dim"], cfg["index"]["embed_model"], len(mat[0])))
    for row, vec in zip(rows, mat):
        conn.execute("INSERT OR REPLACE INTO vectors(chunk_id, vec) VALUES(?, ?)",
                     (row[0], pack_vector(vec)))
    # Stamped on EVERY successful pass: refresh() compares these against the
    # config to decide whether a model swap forces a full rebuild.
    set_meta(conn, "embed_model", cfg["index"]["embed_model"])
    set_meta(conn, "embed_dim", cfg["index"]["embed_dim"])
    conn.commit()
    return len(rows)


def reextract_links(conn):
    """Drop and rebuild every links row from disk. -> number of files re-read.

    Only for a LINKS_VERSION bump: an unchanged file is never re-chunked or
    re-hashed here, just re-read for its links.
    """
    conn.execute("DELETE FROM links")
    n = 0
    for fid, path in conn.execute("SELECT id, path FROM files ORDER BY path").fetchall():
        lines = corpus.read_lines(path)
        if lines is None:
            continue
        n += 1
        for kind, dst_raw, lineno in extract_links(lines):
            conn.execute(
                "INSERT INTO links(src_file_id, dst_file_id, dst_raw, kind, line) "
                "VALUES(?, NULL, ?, ?, ?)", (fid, dst_raw, kind, lineno))
    return n


# A warning that says a step was SKIPPED BY DESIGN, not that anything failed.
# These stay off stderr on a normal run; everything else is a real problem and
# is reported whether or not --verbose was asked for.
DEFERRAL_PREFIXES = ("embedding deferred:",)


def refresh(conn, cfg, full=False, budget=None, no_embed=False, verbose=False,
            embedder=None, silent=False):
    """Incremental refresh. -> stats dict.

    Fast path: a candidate already in `files` with matching size and an mtime
    within 1 second is skipped WITHOUT hashing.

    `embedder` is an already-loaded Embedder to reuse; when it is None and the
    semantic pass is wanted, one is loaded here.
    """
    t0 = time.time()
    deadline = (t0 + budget) if budget is not None else None
    warnings = []
    records = corpus.discover(cfg, warnings)

    rebuilt = False
    if (full
            or get_meta(conn, "schema_version") != str(SCHEMA_VERSION)
            or get_meta(conn, "embed_model") not in (None, cfg["index"]["embed_model"])
            or get_meta(conn, "embed_dim") not in (None, str(cfg["index"]["embed_dim"]))):
        drop_all(conn)
        rebuilt = True

    existing = {row[0]: row for row in conn.execute(
        "SELECT path, id, sha256, mtime, size FROM files")}

    stats = {"files": 0, "reindexed": 0, "skipped": 0, "deleted": 0,
             "chunks": 0, "vectors": 0, "rebuilt": rebuilt, "partial": False,
             "warnings": warnings, "errors": []}
    seen = set()

    for rec in records:
        if deadline is not None and time.time() > deadline:
            stats["partial"] = True
            break
        seen.add(rec.path)
        stats["files"] += 1
        prev = existing.get(rec.path)
        if prev and prev[4] == rec.size and abs(prev[3] - rec.mtime) <= 1.0:
            stats["skipped"] += 1
            continue
        try:
            sha = sha256_file(rec.path)
        except OSError:
            warnings.append("unhashable: %s" % rec.path)
            continue
        if prev and prev[2] == sha:
            conn.execute("UPDATE files SET mtime = ?, size = ? WHERE id = ?",
                         (rec.mtime, rec.size, prev[1]))
            stats["skipped"] += 1
            continue
        row = _row_for(rec)
        if prev:
            file_id = prev[1]
            _purge_file(conn, file_id)
            conn.execute(
                "UPDATE files SET sha256=?, mtime=?, size=?, store=?, tier=?, type=?, "
                "title=?, last_verified=?, modified=?, indexed_at=? WHERE id=?",
                (sha, rec.mtime, rec.size, rec.store, rec.tier, rec.type, rec.title,
                 rec.last_verified, rec.modified, time.time(), file_id))
        else:
            cur = conn.execute(
                "INSERT INTO files(path, sha256, mtime, size, store, tier, type, "
                "title, last_verified, modified, indexed_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (row[0], sha) + row[2:])
            file_id = cur.lastrowid
        try:
            made = _index_one(conn, cfg, rec, file_id)
        except Exception as exc:  # one malformed file must not abort the run
            # Drop whatever _index_one managed to write, so the file is either
            # fully indexed or not indexed at all.
            _purge_file(conn, file_id)
            # Poison the identity columns so the NEXT refresh retries this file
            # instead of dropping it for good. sha256='' alone is not enough:
            # the size+mtime fast path above would skip the row before it ever
            # hashed, so mtime is cleared too.
            conn.execute("UPDATE files SET sha256 = '', mtime = 0 WHERE id = ?",
                         (file_id,))
            stats["errors"].append(rec.path)
            warnings.append("index failed (%s): %s" % (rec.path, exc))
            continue
        stats["chunks"] += made
        stats["reindexed"] += 1

    if not stats["partial"]:
        for path, row in existing.items():
            if path in seen:
                continue
            _purge_file(conn, row[1])
            conn.execute("DELETE FROM files WHERE id = ?", (row[1],))
            stats["deleted"] += 1

    # An extractor fix has to reach files that did NOT change on disk, or the
    # old rows sit there until each file is next touched. A budgeted run skips
    # it (it is a corpus-wide re-read and this is the prompt path) and leaves
    # meta.links_version behind, so the next unbudgeted pass does the work.
    if not rebuilt and get_meta(conn, "links_version") != str(LINKS_VERSION):
        if budget is None:
            reextract_links(conn)
            set_meta(conn, "links_version", LINKS_VERSION)
    else:
        set_meta(conn, "links_version", LINKS_VERSION)

    _resolve_links(conn)

    set_meta(conn, "schema_version", SCHEMA_VERSION)
    set_meta(conn, "corpus_files", len(records))
    if stats["partial"]:
        set_meta(conn, "partial_refresh_at", time.time())
    else:
        set_meta(conn, "built_at", time.time())
    conn.commit()

    # A budget bounds only the file loop above. The backfill below embeds EVERY
    # vector-less chunk, which on a cold index is the whole corpus -- minutes of
    # work against a 2-second hook budget. So a budgeted run is a text-only run
    # by definition, and the nightly unbudgeted pass closes the vector gap.
    if budget is not None and not no_embed:
        warnings.append("embedding deferred: budgeted run")
    if no_embed or budget is not None:
        # Stamp the model the index was built AGAINST even though nothing was
        # embedded, so a later model swap still trips the rebuild branch above.
        # Only when it is absent: never overwrite what a real pass recorded.
        if get_meta(conn, "embed_model") is None:
            set_meta(conn, "embed_model", cfg["index"]["embed_model"])
            set_meta(conn, "embed_dim", cfg["index"]["embed_dim"])
            conn.commit()
    else:
        # EVERY chunk without a vector row, not just this run's new ones. A
        # --no-embed run, a run made before fastembed was installed, or an
        # aborted embedding pass all leave gaps, and the next embedding run is
        # what closes them. This run's new chunks are a subset of it, so no
        # separate new-id list is collected during the file loop.
        pending = [r[0] for r in conn.execute(
            "SELECT c.id FROM chunks c LEFT JOIN vectors v ON v.chunk_id = c.id "
            "WHERE v.chunk_id IS NULL ORDER BY c.id")]
        if pending:
            reasons = []
            if embedder is None:
                embedder = load_embedder(cfg, reasons, warnings=warnings)
            if embedder is None:
                # No fastembed and no model files: the text pass stands, the
                # semantic slot is simply skipped downstream. The REASON is
                # carried through: the three ways this fails have three
                # different fixes, and the warning is the only place they show.
                warnings.append(
                    "fastembed unavailable (%s): %d chunks left unembedded"
                    % (reasons[0] if reasons else "no reason recorded",
                       len(pending)))
            else:
                try:
                    stats["vectors"] = embed_new_chunks(conn, cfg, pending,
                                                        embedder=embedder)
                except Exception as exc:
                    # The text pass is committed and correct at this point; a
                    # broken embedder or a dim/config mismatch must not take it
                    # down with it, and must not leave half a vector set behind.
                    conn.rollback()
                    stats["errors"].append("embed")
                    warnings.append("embedding failed: %s" % exc)
    stats["seconds"] = time.time() - t0
    if silent:
        # The prompt-path refresh: stdout is the hook's output contract and
        # stderr would land in the user's session on every 24-hour rollover.
        pass
    elif verbose:
        for w in warnings:
            print("warning: %s" % w)
    else:
        # A failure is reported without being asked for. Only a by-design
        # deferral is quiet.
        for w in warnings:
            if not w.startswith(DEFERRAL_PREFIXES):
                print("warning: %s" % w, file=sys.stderr)
    return stats


def status_report(cfg):
    """-> (exit_code, text). Reads only; indexes nothing."""
    path = cfg["index"]["path"]
    try:
        conn = connect(cfg, create=False)
    except (OSError, sqlite3.Error) as exc:
        return 1, "kb index: no usable index at %s (%s)" % (path, exc)
    try:
        counts = {}
        for table in ("files", "chunks", "vectors", "links", "answers"):
            counts[table] = conn.execute(
                "SELECT COUNT(*) FROM %s" % table).fetchone()[0]
    except sqlite3.Error as exc:
        return 1, "kb index: index at %s is unreadable (%s)" % (path, exc)

    def when(key):
        raw = get_meta(conn, key)
        if not raw:
            return "never"
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(raw)))

    lines = [
        "index path      : %s" % path,
        "schema_version  : %s" % get_meta(conn, "schema_version", "unset"),
        "embed_model     : %s" % get_meta(conn, "embed_model", "unset"),
        "embed_dim       : %s" % get_meta(conn, "embed_dim", "unset"),
        # The two lines the int8/VNNI warning is built from, printed whether or
        # not it fired, so `--status` answers "is this box on the right model?"
        # without waiting for the next index run to say so. Both describe the
        # CONFIGURED model, which is what the next build will use -- the
        # embed_model line above is what the last one actually used.
        "embed_model_quantised : %s"
        % ("yes" if model_is_quantised(cfg["index"]["embed_model"]) else "no"),
        "cpu_vnni        : %s"
        % {True: "yes", False: "no", None: "unknown"}[cpu_has_vnni()],
        "built_at        : %s" % when("built_at"),
        "partial_refresh_at : %s" % when("partial_refresh_at"),
        # corpus_files is what the last refresh DISCOVERED; the files count
        # below is what the index actually holds. They differ after a budgeted
        # (partial) run, which is the whole reason both are printed.
        "corpus_files    : %s" % get_meta(conn, "corpus_files", "unset"),
        "files           : %d" % counts["files"],
        "chunks          : %d" % counts["chunks"],
        "vectors         : %d" % counts["vectors"],
        "links           : %d" % counts["links"],
        "answers         : %d" % counts["answers"],
    ]
    return 0, "\n".join(lines)


def cmd_index(args, cfg):
    """`kb index`. -> exit code. refresh() takes no lock of its own, so the
    writer lock is held here around the whole pass."""
    if args.status:
        code, text = status_report(cfg)
        print(text, file=sys.stderr if code else sys.stdout)
        return code
    lock = cfg["index"]["lock_path"]
    if not acquire_lock(lock, timeout=5.0):
        # Another writer is mid-refresh: not an error, there is simply nothing
        # for this process to do. Exit 0 so a hook caller is never disrupted.
        print("kb index: another writer holds the lock at %s, nothing to do" % lock,
              file=sys.stderr)
        return 0
    try:
        try:
            conn = connect(cfg)
        except (OSError, sqlite3.Error) as exc:
            print("kb index: cannot open %s (%s)" % (cfg["index"]["path"], exc),
                  file=sys.stderr)
            return 1
        stats = refresh(conn, cfg, full=args.full, budget=args.budget,
                        no_embed=args.no_embed, verbose=args.verbose)
    finally:
        release_lock(lock)
    if not args.quiet:
        print("kb index: %d files (%d reindexed, %d unchanged, %d deleted), "
              "%d chunks, %d vectors, %.1fs%s%s"
              % (stats["files"], stats["reindexed"], stats["skipped"],
                 stats["deleted"], stats["chunks"], stats.get("vectors", 0),
                 stats["seconds"],
                 ", rebuilt" if stats["rebuilt"] else "",
                 ", partial" if stats["partial"] else ""))
    # Outside the --quiet guard on purpose: quiet suppresses the stdout summary
    # only, never a failure. These go to stderr.
    for err in stats["errors"]:
        # "embed" is a sentinel for a failed embedding pass, not a path.
        if err == "embed":
            print("kb index: embedding pass failed; text index is intact",
                  file=sys.stderr)
        else:
            print("kb index: failed to index %s" % err, file=sys.stderr)
    return 0
