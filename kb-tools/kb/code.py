"""kb code: per-repository code retrieval.

Usage:
    kb code [QUERY] [--index] [--full] [--root PATH] [--max N] [--bytes N] [--json] [--verbose]

One SQLite file per repository root, under ``cfg["code"]["index_dir"]``, named
after the sha1 of the root's realpath. The prose index (``cfg["index"]["path"]``)
is never touched: a 500k-line repo is tens of thousands of chunks and would
swamp `kb recall`'s brute-force cosine list and `kb consolidate`'s pair count.

Pipeline: `walk_root` picks source files by extension, `chunk_source` cuts a
file into one chunk per definition with tree-sitter (function, method, class
header, type, plus `module` chunks for the top-level lines no definition
covers; unsupported extension or failed parse -> overlapping line windows),
`refresh` stores them in FTS5 over an identifier-split `tokens` column and as
MiniLM vectors, and `query` answers a natural-language question with BM25 +
cosine fused by `kb.recall.rrf_fuse`, rendered by `render` as
`path:lines symbol kind | first line` under a byte cap.

Sibling reuse is deliberate, never copied: `kb.index` for the lock, the
embedder, the vector pack/unpack and the meta helpers (its `meta` table has the
same shape as ours), `kb.recall` for FTS term sanitizing and RRF fusion,
`kb.corpus.is_excluded` for the fnmatch exclude patterns.

The embedder is the caller's decision: `cmd_code` loads one with
``index.load_embedder(ccfg)`` where ccfg points cfg["index"] at the [code]
model, tests pass None and get a lexical-only index, and every semantic slot
degrades to lexical instead of raising.
"""

import dataclasses
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time

from kb import corpus
from kb import index
from kb import recall


class CodeError(Exception):
    """An unusable code index: busy lock, missing repo root, bad embedder."""


SCHEMA_VERSION = "1"

# Chunks per embed_documents() call. Keeps peak memory flat on a 100k-chunk
# first build instead of materialising one 100k x 384 float32 matrix.
EMBED_BATCH = 256
# Fused score multiplier for hits in test files: the function beats the test
# that calls it when both match, and tests still surface when nothing else does.
TEST_PATH_FACTOR = 0.6
TEST_PATH_RE = re.compile(
    r"(^|/)(tests?|__tests__|spec|fixtures)/|\.(test|spec)\.|_test\.[a-z]+$|(^|/)test_")
# Line prefixes that make a line a comment, per language family; a run of
# such lines directly above a definition belongs to that definition.
COMMENT_PREFIXES = {
    "python": ("#",), "ruby": ("#",), "sh": ("#",), "ps1": ("#",),
    "sql": ("--",),
}
DEFAULT_COMMENT_PREFIXES = ("//", "/*", "*", "*/", "///", "#")

# bm25() column weights, in schema order: tokens, text. An identifier hit is
# worth more than a prose hit -- `kb code getUserById` should find the function
# named getUserById, not a comment that happens to contain the word.
BM25_WEIGHTS = "2.0, 1.0"

FIRST_LINE_CHARS = 90

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    relpath TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    mtime REAL NOT NULL,
    size INTEGER NOT NULL,
    lang TEXT,
    indexed_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY,
    file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    symbol TEXT NOT NULL,
    kind TEXT NOT NULL,
    line_start INTEGER NOT NULL,
    line_end INTEGER NOT NULL,
    text TEXT NOT NULL,
    tokens TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_code_chunks_file ON chunks(file_id);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    tokens, text, content='chunks', content_rowid='id', tokenize='unicode61'
);

CREATE TABLE IF NOT EXISTS vectors (
    chunk_id INTEGER PRIMARY KEY REFERENCES chunks(id) ON DELETE CASCADE,
    vec BLOB NOT NULL
);
"""

# DROP order honours the foreign keys: derived rows before the row they point at.
TABLES = ("vectors", "chunks_fts", "chunks", "files", "meta")


@dataclasses.dataclass
class CodeChunk:
    symbol: str      # "" for module and window chunks; "Class.method" for methods
    kind: str        # "function" | "method" | "class" | "type" | "module" | "window"
    line_start: int  # 1-based, inclusive
    line_end: int    # 1-based, inclusive
    text: str        # the source lines joined with "\n", no trailing newline


# --------------------------------------------------------------- languages ----

LANG_BY_EXT = {
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cs": "csharp",
    ".java": "java",
    ".go": "go",
    ".rs": "rust",
    ".rb": "ruby",
    ".php": "php",
    ".kt": "kotlin",
    ".swift": "swift",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cc": "cpp",
}

# node type -> emitted kind, per tree-sitter grammar. A type absent from this
# table is never emitted; the walker still descends into it, which is exactly
# what a namespace (csharp), a `module` (ruby) or a `mod_item` (rust) wants.
KIND_BY_TYPE = {
    "python": {
        "function_definition": "function",
        "class_definition": "class",
    },
    "typescript": {
        "function_declaration": "function",
        "class_declaration": "class",
        "abstract_class_declaration": "class",
        "method_definition": "method",
        "interface_declaration": "type",
        "type_alias_declaration": "type",
        "enum_declaration": "type",
    },
    "csharp": {
        "class_declaration": "class",
        "struct_declaration": "class",
        "record_declaration": "class",
        "interface_declaration": "type",
        "enum_declaration": "type",
        "method_declaration": "method",
        "constructor_declaration": "method",
    },
    "java": {
        "class_declaration": "class",
        "interface_declaration": "type",
        "enum_declaration": "type",
        "method_declaration": "method",
        "constructor_declaration": "method",
    },
    "go": {
        "function_declaration": "function",
        "method_declaration": "method",
        "type_declaration": "type",
    },
    "rust": {
        "function_item": "function",
        "struct_item": "type",
        "enum_item": "type",
        "trait_item": "type",
    },
    "c": {
        "function_definition": "function",
        "struct_specifier": "type",
        "enum_specifier": "type",
    },
    "ruby": {
        "method": "function",
        "class": "class",
    },
    "php": {
        "function_definition": "function",
        "method_declaration": "method",
        "class_declaration": "class",
    },
    "kotlin": {
        "function_declaration": "function",
        "class_declaration": "class",
    },
    "swift": {
        "function_declaration": "function",
        "class_declaration": "class",
        "struct_declaration": "class",
        "protocol_declaration": "class",
    },
}
KIND_BY_TYPE["tsx"] = KIND_BY_TYPE["typescript"]
KIND_BY_TYPE["javascript"] = KIND_BY_TYPE["typescript"]
# C++ is the C grammar plus class_specifier.
KIND_BY_TYPE["cpp"] = dict(KIND_BY_TYPE["c"], class_specifier="type")

# Languages whose one function node type means "method" once it sits inside a
# class/type/impl body. The others (csharp, java, php, go) name methods with
# their own node type and need no upgrade; ruby keeps "function" for a class's
# methods, which is what its grammar spells and what a ruby reader greps for.
METHOD_UPGRADE_LANGS = frozenset(("python", "rust", "kotlin", "swift"))

# Node types whose text is a name. The first four cover python, TS/JS, csharp,
# java, go, rust and c; `constant`, `simple_identifier` and `name` are the same
# slot in the ruby, kotlin/swift and php grammars, and without them every ruby
# class and kotlin function would come back named "anon".
NAME_TYPES = ("identifier", "property_identifier", "type_identifier",
              "field_identifier", "constant", "simple_identifier", "name")

# A `struct`/`class`/`enum` specifier only names a type when it carries a name;
# an anonymous one is a field's type, not a definition worth a chunk.
ANON_TYPE_OK = ("struct_specifier", "class_specifier", "enum_specifier")

_PARSERS = {}


def _get_parser(lang):
    """-> the tree-sitter parser for `lang`, or None when it cannot be loaded.

    Cached per language, failures included: a repo of 2,500 files must not pay
    for a failed grammar lookup 2,500 times.
    """
    if lang not in _PARSERS:
        try:
            from tree_sitter_language_pack import get_parser
            parser = get_parser(lang)
        except Exception:
            parser = None
        _PARSERS[lang] = parser
    return _PARSERS[lang]


def lang_for(path):
    """-> the tree-sitter language name for a path's extension, else None."""
    return LANG_BY_EXT.get(os.path.splitext(str(path))[1].lower())


# ------------------------------------------------------------- identifiers ----

IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z0-9]+|[A-Z]+")

# Words that carry no retrieval signal in ANY of the supported languages. The
# full identifier is always kept, so dropping `self` from `self.db.get` costs
# nothing a real query would have needed.
KEYWORDS = frozenset("""
def class return import from const let var function export async await self this
new if else for while in of is not and or none true false null void int str
string number public private static
""".split())


def split_identifiers(text):
    """-> camelCase/snake_case aware tokens, lowercased, first appearance first.

    `getUserById` -> get, user, by, id, getuserbyid. The joined form is what
    makes `kb code getUserById` work: FTS5's unicode61 tokenizer sees the whole
    identifier as one token, so the query has to be split the same way the
    indexed text was.
    """
    out = []
    for ident in IDENT_RE.findall(text or ""):
        low = ident.lower()
        parts = []
        for piece in ident.split("_"):
            parts.extend(m.lower() for m in CAMEL_RE.findall(piece))
        parts.append(low)
        for part in parts:
            if len(part) < 2 or part in KEYWORDS:
                continue
            if part not in out:
                out.append(part)
    return out


# ----------------------------------------------------------------- chunking ----

def _windows(start, end, window_lines, window_overlap):
    """-> [(line_start, line_end)] over [start, end], 1-based and inclusive."""
    width = max(2, int(window_lines))
    step = max(1, width - max(0, int(window_overlap)))
    out = []
    s = start
    while s <= end:
        out.append((s, min(s + width - 1, end)))
        s += step
    return out


def _text_of(lines, start, end):
    return "\n".join(lines[start - 1:end])


def _mk(lines, start, end, symbol, kind):
    return CodeChunk(symbol, kind, start, end, _text_of(lines, start, end))


def _node_text(node):
    raw = node.text
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace")
    return str(raw)


def _name_for(node):
    """-> the definition's own name: field `name`, else the first named
    name-shaped node under it, else "anon"."""
    named = node.child_by_field_name("name")
    if named is not None:
        return _node_text(named)
    stack = list(reversed(node.children))
    while stack:
        child = stack.pop()
        if not child.is_named:
            continue
        if child.type in NAME_TYPES:
            return _node_text(child)
        stack.extend(reversed(child.children))
    return "anon"


def _end_line(node):
    """1-based last line of a node. tree-sitter's end_point is exclusive, so a
    column of 0 means the node stopped at the end of the PREVIOUS line."""
    row, col = node.end_point[0], node.end_point[1]
    return row + 1 if col else row


@dataclasses.dataclass
class _Def:
    kind: str        # "function" | "method" | "class" | "type"
    symbol: str      # own name; go methods arrive as "Receiver.name"
    span: object     # node whose lines the chunk covers (wrapper included)
    body: object     # node to descend into for nested definitions


_ARROW_TYPES = ("arrow_function", "function_expression")


def _definition(node, lang, in_type):
    """-> _Def for a definition node, else None.

    `in_type` is True inside a class/type/impl body, which is how python, rust,
    kotlin and swift get a method out of their single function node. Wrappers --
    python's decorated_definition, TS/JS's export_statement, a
    `const f = () => {}` declaration -- resolve to the inner definition and keep
    the WRAPPER's span: the decorators and the `export` keyword belong to the
    chunk the reader wants.
    """
    table = KIND_BY_TYPE.get(lang)
    if not table:
        return None
    if not node.is_named:
        # A `class` KEYWORD token has type "class", and ruby spells its class
        # node type "class" too; only named nodes are ever definitions.
        return None

    if lang == "python" and node.type == "decorated_definition":
        inner = node.child_by_field_name("definition")
        if inner is None:
            return None
        d = _definition(inner, lang, in_type)
        if d is None:
            return None
        return _Def(d.kind, d.symbol, node, inner)

    if lang in ("typescript", "tsx", "javascript"):
        if node.type == "export_statement":
            decl = node.child_by_field_name("declaration")
            if decl is None:
                return None
            d = _definition(decl, lang, in_type)
            if d is None:
                return None
            return _Def(d.kind, d.symbol, node, decl)
        if node.type == "public_field_definition":
            value = node.child_by_field_name("value")
            if value is not None and value.type in _ARROW_TYPES:
                return _Def("method", _name_for(node), node, value)
            return None
        d = _arrow_declaration(node)
        if d is not None:
            return d

    if lang == "go" and node.type == "method_declaration":
        return _Def("method", "%s.%s" % (_receiver_type(node), _name_for(node)),
                    node, node)

    kind = table.get(node.type)
    if kind is None:
        return None
    if lang in ("c", "cpp") and node.type in ANON_TYPE_OK:
        # `struct { int x; } foo;` names nothing; no chunk, no symbol.
        if node.child_by_field_name("name") is None:
            return None
    if kind == "function" and in_type and lang in METHOD_UPGRADE_LANGS:
        kind = "method"
    return _Def(kind, _name_for(node), node, node)


def _arrow_declaration(node):
    """`const fetchOrders = async (url) => {...}` -> a function named by the
    declarator. The declaration node's span is the chunk, so the trailing
    semicolon line belongs to it."""
    if node.type not in ("lexical_declaration", "variable_declaration"):
        return None
    for declarator in node.children:
        if declarator.type != "variable_declarator":
            continue
        value = declarator.child_by_field_name("value")
        if value is not None and value.type in _ARROW_TYPES:
            return _Def("function", _name_for(declarator), node, value)
    return None


def _receiver_type(node):
    """go: the receiver parameter's type identifier, `*` stripped. The `name`
    field (`func (c *Cart) Add`) is the receiver VARIABLE, so read `type`."""
    receiver = node.child_by_field_name("receiver")
    if receiver is None:
        return "anon"
    for param in receiver.children:
        if not param.is_named:
            continue
        typed = param.child_by_field_name("type")
        probes = ((typed,) if typed is not None else ()) + tuple(param.children)
        for probe in probes:
            if probe.type in ("type_identifier", "identifier"):
                return _node_text(probe).lstrip("*")
            for grandchild in probe.children:
                if grandchild.type in ("type_identifier", "identifier"):
                    return _node_text(grandchild).lstrip("*")
    return "anon"


def _container_prefix(node, lang):
    """-> the name a recurse-only container contributes to the qualified
    symbol, or None. rust's `impl Foo` is the case that matters: its methods
    are `Foo::bar`, and we want `Foo.bar`."""
    if lang == "rust" and node.type == "impl_item":
        target = node.child_by_field_name("type")
        return _node_text(target) if target is not None else None
    return None


def _first_def_line(node, lang):
    """1-based line of the first definition in `node`'s subtree, in document
    order; the line a class HEADER chunk stops one before."""
    for child in node.children:
        d = _definition(child, lang, False)
        if d is not None:
            return d.span.start_point[0] + 1
        found = _first_def_line(child, lang)
        if found is not None:
            return found
    return None


def _emit(out, lines, start, end, symbol, kind, cc):
    """Append one chunk, split into windows when it runs past max_chunk_lines.

    The span keeps its symbol and kind through the split: half of a 400-line
    function is still that function, and a reader needs to see which.
    """
    if end - start + 1 > int(cc["max_chunk_lines"]):
        for s, e in _windows(start, end, cc["window_lines"], cc["window_overlap"]):
            out.append(_mk(lines, s, e, symbol, kind))
    else:
        out.append(_mk(lines, start, end, symbol, kind))


def _lead_comment_start(lines, start, lang, covered):
    """-> the first line of the comment run sitting directly above `start`,
    or `start` when there is none. Stops at a blank line, at a line that is
    not a comment, and at any line another definition already covers, so a
    docblock belongs to the one definition it introduces."""
    prefixes = COMMENT_PREFIXES.get(lang, DEFAULT_COMMENT_PREFIXES)
    taken = set()
    for s, e in covered:
        taken.update(range(s, e + 1))
    line = start - 1
    while line >= 1 and line not in taken:
        stripped = lines[line - 1].strip()
        if not stripped or not stripped.startswith(prefixes):
            break
        line -= 1
    return line + 1


def _walk(node, lang, lines, prefix, in_type, out, covered, cc):
    for child in node.children:
        d = _definition(child, lang, in_type)
        if d is not None:
            start = d.span.start_point[0] + 1
            start = _lead_comment_start(lines, start, lang, covered)
            end = _end_line(d.span)
            symbol = ".".join(prefix + (d.symbol,))
            # Coverage is the FULL span, not the emitted header: a class's
            # closing brace is not top-level code and must not become a module
            # chunk.
            covered.append((start, end))
            if d.kind in ("class", "type"):
                first = _first_def_line(d.body, lang)
                header = (first - 1) if first is not None else end
                if header >= start:
                    _emit(out, lines, start, header, symbol, d.kind, cc)
                _walk(d.body, lang, lines, prefix + (d.symbol,), True, out,
                      covered, cc)
            else:
                _emit(out, lines, start, end, symbol, d.kind, cc)
            continue
        name = _container_prefix(child, lang)
        if name is not None:
            _walk(child, lang, lines, prefix + (name,), True, out, covered, cc)
            continue
        _walk(child, lang, lines, prefix, in_type, out, covered, cc)


def _module_chunks(lines, covered, cc):
    """Every line no definition covers, as `module` chunks: imports, constants,
    module-level calls. Runs are trimmed of blank-only edges and dropped when
    nothing is left."""
    taken = [False] * (len(lines) + 1)
    for start, end in covered:
        for line in range(max(1, start), min(len(lines), end) + 1):
            taken[line] = True
    out = []
    run = None
    for line in range(1, len(lines) + 1):
        if not taken[line]:
            run = line if run is None else run
        if taken[line] or line == len(lines):
            if run is None:
                continue
            last = line - 1 if taken[line] else line
            while run <= last and not lines[run - 1].strip():
                run += 1
            while last >= run and not lines[last - 1].strip():
                last -= 1
            if run <= last:
                _emit(out, lines, run, last, "", "module", cc)
            run = None
    return out


def chunk_source(text, lang, cfg_code):
    """-> [CodeChunk], sorted by line_start. One chunk per definition.

    WINDOW mode -- no language, a grammar that will not load, a parse that
    raises -- emits `window_lines` windows with `window_overlap` lines of
    overlap, so retrieval degrades to plain prose chunks instead of nothing.
    """
    # split("\n"), not splitlines(): tree-sitter counts rows on "\n" alone,
    # while splitlines() also breaks on \x0c, \x1c-\x1e, \x85, \u2028, so a
    # form feed would shift every later span off the file an editor shows.
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    lines = [line.rstrip("\r") for line in lines]
    if not lines:
        return []
    cc = cfg_code

    def windows():
        return [_mk(lines, s, e, "", "window")
                for s, e in _windows(1, len(lines), cc["window_lines"],
                                     cc["window_overlap"])]

    parser = _get_parser(lang) if lang else None
    if parser is None:
        return windows()
    out, covered = [], []
    try:
        tree = parser.parse(text.encode("utf-8"))
        _walk(tree.root_node, lang, lines, (), False, out, covered, cc)
        out.extend(_module_chunks(lines, covered, cc))
    except Exception:
        # A grammar that throws mid-parse is a grammar we do not get a second
        # chance with: keep the file retrievable as windows.
        return windows()
    out.sort(key=lambda c: c.line_start)
    return out


def embed_text(relpath, chunk, cfg_code):
    """The embedded string: where it is and what it is, then the source head.

    The path and symbol go in because a MiniLM query for "find a user by id"
    matches `pkg/users.py UserService.get_user_by_id method` far better than it
    matches the signature line alone.
    """
    return "%s %s %s\n%s" % (relpath, chunk.symbol, chunk.kind,
                             chunk.text[:int(cfg_code["embed_chars"])])


# ------------------------------------------------------------------ storage ----

def index_path(cfg, root):
    """-> this root's SQLite path. One file per repo, keyed by realpath so two
    checkouts of the same tree share one index and a moved tree does not."""
    key = hashlib.sha1(os.path.realpath(root).encode("utf-8", "replace"))
    return os.path.join(cfg["code"]["index_dir"], key.hexdigest()[:12] + ".sqlite")


def lock_path(cfg, root):
    """The refresh lock sits beside the database it protects."""
    return index_path(cfg, root) + ".lock"


def connect(cfg, root, create=True):
    """Open this root's index with the prose index's pragmas. -> sqlite3."""
    path = index_path(cfg, root)
    if create:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    elif not os.path.exists(path):
        raise CodeError("kb code: no index at %s (run kb code --index)" % path)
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


def read_text(path, errors="replace"):
    """Source as text. `replace` keeps an undecodable byte as U+FFFD rather than
    dropping the whole file from the index."""
    with open(path, "rb") as fh:
        return fh.read().decode("utf-8", errors)


def walk_root(root, cfg_code):
    """-> sorted absolute paths of indexable files under `root`.

    Excluded directories are pruned, not walked-and-skipped: descending into
    node_modules to reject 40,000 files one at a time is how an index build
    becomes a minute. A NUL byte in the first 8 KiB means binary.
    """
    exclude = cfg_code["exclude"]
    exts = {e.lower() for e in cfg_code["include_ext"]}
    max_bytes = int(cfg_code["max_file_bytes"])
    out = []
    for path in _candidate_files(root, exclude):
        if os.path.splitext(path)[1].lower() not in exts:
            continue
        if corpus.is_excluded(path, exclude):
            continue
        try:
            if os.path.getsize(path) > max_bytes:
                continue
            with open(path, "rb") as fh:
                head = fh.read(8192)
        except OSError:
            continue
        if b"\x00" in head:
            continue
        out.append(path)
    return sorted(out)


def _git_files(root):
    """-> absolute paths git would track (tracked plus untracked-not-ignored),
    or None when `root` is not a git checkout or git is unavailable. The
    .gitignore is the repo's own statement of what is build output."""
    if not os.path.exists(os.path.join(root, ".git")):
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", root, "ls-files", "-z", "--cached", "--others",
             "--exclude-standard"],
            capture_output=True, timeout=120, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return [os.path.join(root, p.decode("utf-8", "replace"))
            for p in proc.stdout.split(b"\x00") if p]


def _candidate_files(root, exclude):
    """Every path worth filtering: git's view inside a checkout, otherwise a
    directory walk that prunes excluded directories instead of descending
    into node_modules to reject 40,000 files one at a time."""
    git_paths = _git_files(root)
    if git_paths is not None:
        return [p for p in git_paths if os.path.isfile(p)]
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        if corpus.is_excluded(dirpath, exclude):
            dirnames[:] = []
            continue
        dirnames[:] = sorted(d for d in dirnames
                             if not corpus.is_excluded(os.path.join(dirpath, d),
                                                       exclude))
        for name in filenames:
            found.append(os.path.join(dirpath, name))
    return found


def _purge(conn, file_id):
    """Delete a file's derived rows. chunks_fts is external-content: it does NOT
    cascade, so its rows go first or the FTS index keeps ghost chunks that
    MATCH and resolve to nothing."""
    conn.execute("DELETE FROM chunks_fts WHERE rowid IN "
                 "(SELECT id FROM chunks WHERE file_id = ?)", (file_id,))
    conn.execute("DELETE FROM vectors WHERE chunk_id IN "
                 "(SELECT id FROM chunks WHERE file_id = ?)", (file_id,))
    conn.execute("DELETE FROM chunks WHERE file_id = ?", (file_id,))


def _index_file(conn, cfg, root, path, lang, old_id):
    """(Re)index one file: drop its old rows, chunk it, insert the file row, its
    chunks and their FTS rows. -> number of chunks written."""
    if old_id is not None:
        _purge(conn, old_id)
        conn.execute("DELETE FROM files WHERE id = ?", (old_id,))
    stat = os.stat(path)
    chunks = chunk_source(read_text(path, errors="replace"), lang, cfg["code"])
    tokens = [" ".join(split_identifiers(c.symbol + " " + c.text)) for c in chunks]
    cur = conn.execute(
        "INSERT INTO files(path, relpath, sha256, mtime, size, lang, indexed_at)"
        " VALUES(?, ?, ?, ?, ?, ?, ?)",
        (path, os.path.relpath(path, root).replace(os.sep, "/"),
         index.sha256_file(path), stat.st_mtime, stat.st_size, lang, time.time()))
    file_id = cur.lastrowid
    for chunk, token_text in zip(chunks, tokens):
        ccur = conn.execute(
            "INSERT INTO chunks(file_id, symbol, kind, line_start, line_end,"
            " text, tokens) VALUES(?, ?, ?, ?, ?, ?, ?)",
            (file_id, chunk.symbol, chunk.kind, chunk.line_start,
             chunk.line_end, chunk.text, token_text))
        conn.execute("INSERT INTO chunks_fts(rowid, tokens, text) VALUES(?, ?, ?)",
                     (ccur.lastrowid, token_text, chunk.text))
    conn.commit()
    return len(chunks)


def _embed_missing(conn, cfg, embedder):
    """One embed_documents() pass over every chunk with no vector, in batches of
    EMBED_BATCH. -> vectors written. Raises CodeError on a dim mismatch: a
    vector stored under the wrong width reads back as garbage forever."""
    if embedder is None:
        return 0
    cc = cfg["code"]
    dim = int(cc["embed_dim"])
    # Vectors written under another model width are garbage for this one:
    # drop them so they are re-embedded below instead of breaking every query.
    stale = conn.execute("SELECT count(*) FROM vectors WHERE length(vec) != ?",
                         (dim * 4,)).fetchone()[0]
    if stale:
        conn.execute("DELETE FROM vectors WHERE length(vec) != ?", (dim * 4,))
        conn.commit()
        print("kb code: dropped %d vectors of another width, re-embedding"
              % stale, file=sys.stderr)
    written = 0
    last_id = 0
    while True:
        # One window at a time, so a 100k-chunk first build never holds every
        # chunk text in one Python list.
        batch = conn.execute(
            "SELECT c.id, f.relpath, c.symbol, c.kind, c.text FROM chunks c"
            " JOIN files f ON f.id = c.file_id"
            " LEFT JOIN vectors v ON v.chunk_id = c.id"
            " WHERE v.chunk_id IS NULL AND c.id > ? ORDER BY c.id LIMIT ?",
            (last_id, EMBED_BATCH)).fetchall()
        if not batch:
            break
        last_id = batch[-1][0]
        texts = [embed_text(r[1], CodeChunk(r[2], r[3], 0, 0, r[4]), cc)
                 for r in batch]
        vecs = embedder.embed_documents(texts)
        if len(vecs) and len(vecs[0]) != dim:
            raise CodeError("kb code: %s returned %d dims, code.embed_dim is %d"
                            % (cc["embed_model"], len(vecs[0]), dim))
        for row, vec in zip(batch, vecs):
            conn.execute("INSERT INTO vectors(chunk_id, vec) VALUES(?, ?)"
                         " ON CONFLICT(chunk_id) DO UPDATE SET vec = excluded.vec",
                         (row[0], index.pack_vector(vec)))
            written += 1
        conn.commit()
    return written


def refresh(conn, cfg, root, full=False, embedder=None, verbose=False):
    """Bring this root's index up to date. -> stats dict.

    A file whose (size, mtime) pair is unchanged is skipped without hashing; one
    that changed is re-chunked whole, because a definition's span moves when a
    line above it is added. Locking is the prose index's O_EXCL lock: two
    concurrent `kb code --index` runs on one repo would interleave deletes and
    inserts, so the loser raises instead of trying.
    """
    cc = cfg["code"]
    root = os.path.realpath(root)
    lock = lock_path(cfg, root)
    started = time.time()
    if not index.acquire_lock(lock):
        raise CodeError("kb code: index busy (%s)" % lock)
    try:
        if full:
            drop_all(conn)
        stats = {"files_seen": 0, "files_changed": 0, "files_removed": 0,
                 "chunks_added": 0, "vectors_added": 0, "seconds": 0.0}
        known = {row[0]: row for row in conn.execute(
            "SELECT path, id, sha256, mtime, size FROM files")}
        seen = set()
        for path in walk_root(root, cc):
            seen.add(path)
            stats["files_seen"] += 1
            try:
                stat = os.stat(path)
            except OSError:
                continue
            row = known.get(path)
            if row is not None and row[3] == stat.st_mtime and row[4] == stat.st_size:
                continue                       # cheap check says unchanged
            sha = index.sha256_file(path)
            if row is not None and row[2] == sha:
                conn.execute("UPDATE files SET mtime = ? WHERE id = ?",
                             (stat.st_mtime, row[1]))
                continue                       # touched, not edited
            stats["chunks_added"] += _index_file(conn, cfg, root, path,
                                                 lang_for(path),
                                                 None if row is None else row[1])
            stats["files_changed"] += 1
            if verbose:
                print("kb code: %s" % os.path.relpath(path, root).replace(os.sep, "/"),
                  file=sys.stderr)
        for path, row in known.items():
            if path in seen:
                continue
            _purge(conn, row[1])
            conn.execute("DELETE FROM files WHERE id = ?", (row[1],))
            stats["files_removed"] += 1
        conn.commit()
        stats["vectors_added"] = _embed_missing(conn, cfg, embedder)
        index.set_meta(conn, "kb_code_schema", SCHEMA_VERSION)
        index.set_meta(conn, "root", root)
        index.set_meta(conn, "built_at", time.time())
        # The model this index is BUILT FOR, written on every refresh including
        # a lexical-only one: it records the width the vectors table has to be
        # filled at, so a later `--index` with an embedder and a changed
        # code.embed_model is detectable. Whether vectors exist at all is a
        # question `query` answers by counting rows, not by trusting this key.
        index.set_meta(conn, "embed_model", cc["embed_model"])
        index.set_meta(conn, "embed_dim", cc["embed_dim"])
        conn.commit()
        stats["seconds"] = round(time.time() - started, 3)
        return stats
    finally:
        index.release_lock(lock)


# -------------------------------------------------------------------- query ----

def _first_line(text):
    for line in (text or "").split("\n"):
        stripped = line.strip()
        if stripped:
            return stripped[:FIRST_LINE_CHARS]
    return ""


def _bm25_ids(conn, match, limit):
    if not match:
        return []
    try:
        rows = conn.execute(
            "SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH ?"
            " ORDER BY bm25(chunks_fts, %s) LIMIT ?" % BM25_WEIGHTS,
            (match, limit)).fetchall()
    except sqlite3.Error:
        # A MATCH string FTS5 dislikes is a lexical miss, not a crash: the
        # semantic list still runs.
        return []
    return [r[0] for r in rows]


def _semantic_ids(conn, cfg, text, embedder):
    """Brute-force cosine over every stored vector. Under ~100k chunks (a
    500k-line repo) this is milliseconds; an ANN index is not worth the moving
    part yet -- see SPEC.md's `kb-no-ann-under-100k`."""
    if embedder is None:
        return []
    rows = conn.execute("SELECT chunk_id, vec FROM vectors").fetchall()
    if not rows:
        return []
    import numpy as np
    cc = cfg["code"]
    dim = int(cc["embed_dim"])
    if any(len(r[1]) != dim * 4 for r in rows):
        print("kb code: stored vectors are not %d-dim, lexical only until"
              " the next --index" % dim, file=sys.stderr)
        return []
    mat = index.unpack_vectors([r[1] for r in rows], dim)
    q = np.asarray(embedder.embed_query(text), dtype=np.float32).reshape(-1)
    if q.shape[0] != dim:
        raise CodeError("kb code: query vector is %d dims, code.embed_dim is %d"
                        % (q.shape[0], dim))
    scores = mat @ q
    order = sorted(range(len(rows)), key=lambda i: -float(scores[i]))
    return [rows[i][0] for i in order[:int(cc["semantic_candidates"])]
            if float(scores[i]) >= float(cc["semantic_min_score"])]


def query(conn, cfg, root, text, max_hits=None, embedder=None):
    """-> ranked hits. Lexical-only when `embedder` is None.

    `root` is in the signature for symmetry with refresh; relpaths are stored on
    the files row at index time, so nothing here re-derives them.
    """
    cc = cfg["code"]
    limit = int(cc["max_hits"] if max_hits is None else max_hits)
    terms = recall.fts_terms(split_identifiers(text) + (text or "").lower().split())
    match = " OR ".join('"%s"' % t.replace('"', '""') for t in terms)
    bm25_ids = _bm25_ids(conn, match, int(cc["bm25_candidates"]))
    sem_ids = _semantic_ids(conn, cfg, text, embedder)

    ids = list(dict.fromkeys(list(bm25_ids) + list(sem_ids)))
    if not ids:
        return []
    rows = conn.execute(
        "SELECT c.id, f.relpath, c.symbol, c.kind, c.line_start, c.line_end,"
        " c.text FROM chunks c JOIN files f ON f.id = c.file_id WHERE c.id IN (%s)"
        % ",".join("?" * len(ids)), ids).fetchall()
    rows_by_id = {r[0]: r for r in rows}
    # rrf_fuse breaks ties on tier, then type, then path. A code index has one
    # tier; the kind goes in `type` so a class header and its method never tie
    # silently, and the path is the last, deterministic, tiebreaker.
    meta = {r[0]: {"tier": 0, "type": r[3], "path": r[1]} for r in rows}
    fused = recall.rrf_fuse([bm25_ids, sem_ids], cc["rrf_k"], meta,
                            weights=[cc["rrf_weight_bm25"],
                                     cc["rrf_weight_semantic"]])
    # A stable re-sort: test files keep their relative order but drop below
    # the source that matched equally well.
    fused = sorted(
        fused,
        key=lambda item: -(item[1] * (TEST_PATH_FACTOR if TEST_PATH_RE.search(
            (meta.get(item[0]) or {}).get("path", "")) else 1.0)))
    per_file, hits = {}, []
    for chunk_id, score, info in fused:
        row = rows_by_id.get(chunk_id)
        if row is None:
            continue
        relpath = row[1]
        # Up to max_per_file chunks per file: one file rarely needs four hits,
        # and eight hits from one file starve the reader of the repo's shape.
        used = per_file.get(relpath, 0)
        if used >= int(cc["max_per_file"]):
            continue
        per_file[relpath] = used + 1
        hits.append({"path": relpath, "line_start": row[4], "line_end": row[5],
                     "symbol": row[2], "kind": row[3],
                     "first_line": _first_line(row[6]), "score": float(score),
                     "ranks": info["ranks"]})
        if len(hits) >= limit:
            break
    return hits


# ------------------------------------------------------------------- output ----

def _age(built_at, now=None):
    """"5m" under two hours, "3h" after. Coarse on purpose: the reader is
    deciding whether to trust the index, not auditing a build."""
    now = time.time() if now is None else now
    minutes = int(max(0.0, now - float(built_at)) / 60.0)
    return "%dm" % minutes if minutes < 120 else "%dh" % (minutes // 60)


def render(hits, stats, max_bytes):
    """-> the hit lines plus the footer, capped at max_bytes of UTF-8, newline
    terminated.

    The footer is never cut: a truncated answer that does not say it is
    truncated reads as a complete one. An absent stats["built_at"] reports 0m --
    the caller does not know how old the index is, and inventing an age is worse.
    """
    lines = ["%s:%d-%d  %s  %s  | %s" % (h["path"], h["line_start"], h["line_end"],
                                         h["symbol"] or "-", h["kind"],
                                         h["first_line"]) for h in hits]
    footer = "kb code: %d hits, %d files / %d chunks, index %s old" % (
        len(hits), stats.get("files", 0), stats.get("chunks", 0),
        _age(stats.get("built_at") or time.time()))
    body, used = [], len(footer.encode("utf-8")) + 1
    for line in lines:
        cost = len(line.encode("utf-8")) + 1
        if used + cost > int(max_bytes):
            break
        body.append(line)
        used += cost
    return "".join(l + "\n" for l in body) + footer + "\n"


# ------------------------------------------------------------------ command ----

def resolve_root(arg_root, cwd):
    """-> the repo root to index. An explicit --root wins; else the nearest
    ancestor of `cwd` holding .git, file included (worktrees keep a .git file)."""
    if arg_root:
        root = os.path.realpath(os.path.expanduser(str(arg_root)))
        if not os.path.isdir(root):
            raise CodeError("kb code: not a directory: %s" % root)
        return root
    current = os.path.realpath(cwd)
    while True:
        if os.path.exists(os.path.join(current, ".git")):
            return current
        parent = os.path.dirname(current)
        if parent == current:
            raise CodeError("kb code: no repo root (pass --root PATH or run"
                            " inside a git checkout)")
        current = parent


def code_embedder_config(cfg):
    """cfg["index"] repointed at the [code] model, so kb.index.load_embedder --
    which only reads cfg["index"] -- builds the code embedder."""
    ccfg = dict(cfg)
    ccfg["index"] = dict(cfg["index"],
                         embed_model=cfg["code"]["embed_model"],
                         embed_dim=cfg["code"]["embed_dim"])
    return ccfg


def cmd_code(args, cfg):
    """`kb code`. -> exit status. CodeError is a 1 with its own message, never a
    traceback: this runs inside a coding agent's tool call."""
    cc = cfg["code"]
    try:
        root = resolve_root(getattr(args, "root", None), os.getcwd())
        conn = connect(cfg, root)
        reasons = []
        embedder = index.load_embedder(code_embedder_config(cfg), reasons=reasons)
        if embedder is None:
            print("kb code: embedder unavailable, lexical only (%s)"
                  % "; ".join(reasons[:2]), file=sys.stderr)

        if getattr(args, "index", False) or getattr(args, "full", False):
            stats = refresh(conn, cfg, root, full=bool(getattr(args, "full", False)),
                            embedder=embedder,
                            verbose=bool(getattr(args, "verbose", False)))
            print(stats)
            return 0

        text = (getattr(args, "query", None) or "").strip()
        if not text:
            print("kb code: give a query or --index", file=sys.stderr)
            return 2

        raw_built_at = index.get_meta(conn, "built_at")
        try:
            built_at = float(raw_built_at) if raw_built_at else None
        except ValueError:
            built_at = None                 # a corrupt meta row means "rebuild"
        if (built_at is None
                or time.time() - built_at > int(cc["refresh_after_minutes"]) * 60):
            stats = refresh(conn, cfg, root, full=False, embedder=embedder,
                            verbose=bool(getattr(args, "verbose", False)))
            if stats["files_changed"]:
                print("kb code: index refreshed (%d files changed)"
                      % stats["files_changed"], file=sys.stderr)
            built_at = time.time()

        hits = query(conn, cfg, root, text,
                     max_hits=getattr(args, "max", None), embedder=embedder)
        stats = {
            "files": conn.execute("SELECT COUNT(*) FROM files").fetchone()[0],
            "chunks": conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0],
            "built_at": built_at if built_at is not None else time.time(),
        }
        if getattr(args, "json", False):
            print(json.dumps(hits))
        else:
            print(render(hits, stats,
                         getattr(args, "bytes", None) or cc["max_bytes"]))
        return 0
    except CodeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
