"""Tests for kb.code: chunking, the per-root SQLite index, fusion and the CLI.

The fixture is the brief's: a 20-line python file, a 17-line typescript file,
and three files that must NOT be indexed (wrong extension, excluded directory,
binary). Line numbers in the chunking assertions are the fixture's own 1-based
numbers, so an edit to the fixture text breaks a test loudly instead of silently
shifting every expected span.

The default run is lexical-only: every refresh passes embedder=None. Test 11 is
the semantic one and is marked slow, like the rest of the embedder suite.
"""

import copy
import os
import time
from argparse import Namespace

import pytest

from kb import code
from kb import config
from kb.index import load_embedder

USERS_PY = '''import os
from typing import Optional

MAX_RETRIES = 3


class UserService:
    """Looks users up by id."""

    def __init__(self, db):
        self.db = db

    def get_user_by_id(self, user_id: int) -> Optional[dict]:
        """Return the user row or None."""
        return self.db.get(user_id)


def build_refund_eligibility(order: dict) -> bool:
    """An order qualifies for a refund inside 30 days."""
    return order.get("age_days", 0) <= 30 and not order.get("final_sale")
'''

API_TS = '''import { Order } from "./types";

export const fetchOrders = async (url: string): Promise<Order[]> => {
  const res = await fetch(url);
  return res.json();
};

function parsePrice(s: string): number {
  return Number(s.replace("$", ""));
}

export class Cart {
  items: Order[] = [];
  addItem(o: Order): void {
    this.items.push(o);
  }
}
'''


def make_cfg(tmp_path):
    """The DEFAULTS config with the code index under tmp_path.

    `index.embed_cache_dir` stays at the real ~/.cache/kb/models: the slow test
    loads the model that is already cached there, and a test must never download
    or write model files into a temp dir.
    """
    cfg = copy.deepcopy(config.DEFAULTS)
    cfg["code"]["index_dir"] = str(tmp_path / "idx")
    cfg["index"]["embed_cache_dir"] = os.path.expanduser("~/.cache/kb/models")
    return cfg


def build_fixture(root):
    """Plant the fixture tree and return its root."""
    os.makedirs(str(root), exist_ok=True)
    for rel, text in (("pkg/users.py", USERS_PY), ("web/api.ts", API_TS),
                      ("README.md", "# readme\n"),
                      ("node_modules/x/index.js", "module.exports = 1;\n")):
        path = os.path.join(str(root), rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
    with open(os.path.join(str(root), "data.bin"), "wb") as fh:
        fh.write(b"\x00\x01binary")
    os.makedirs(os.path.join(str(root), ".git"), exist_ok=True)
    return str(root)


@pytest.fixture
def fixture_root(tmp_path):
    return build_fixture(tmp_path / "repo")


@pytest.fixture
def indexed(tmp_path, fixture_root):
    """(cfg, conn, root) after one lexical refresh."""
    cfg = make_cfg(tmp_path)
    conn = code.connect(cfg, fixture_root)
    stats = code.refresh(conn, cfg, fixture_root, embedder=None)
    return cfg, conn, fixture_root, stats


def shapes(chunks):
    return [(c.symbol, c.kind, c.line_start, c.line_end) for c in chunks]


# ----------------------------------------------------------------- 1, 2 ----

def test_lang_for_is_by_extension():
    assert code.lang_for("a/b.py") == "python"
    assert code.lang_for("x.TSX") == "tsx"
    assert code.lang_for("x.md") is None


def test_split_identifiers_covers_camel_snake_and_joined():
    got = code.split_identifiers(
        "getUserById refund_eligibility HTTPServer parsePrice")
    for want in ("get", "user", "by", "id", "getuserbyid", "refund", "eligibility",
                 "refund_eligibility", "http", "server", "httpserver", "parse",
                 "price", "parseprice"):
        assert want in got, want
    assert len(got) == len(set(got))


# --------------------------------------------------------------- 3, 4, 5, 6 ----

def test_python_chunks_are_one_per_definition(tmp_path):
    cfg = make_cfg(tmp_path)
    assert shapes(code.chunk_source(USERS_PY, "python", cfg["code"])) == [
        ("", "module", 1, 4),
        ("UserService", "class", 7, 9),
        ("UserService.__init__", "method", 10, 11),
        ("UserService.get_user_by_id", "method", 13, 15),
        ("build_refund_eligibility", "function", 18, 20),
    ]


def test_typescript_chunks_follow_the_export_and_the_arrow(tmp_path):
    cfg = make_cfg(tmp_path)
    assert shapes(code.chunk_source(API_TS, "typescript", cfg["code"])) == [
        ("", "module", 1, 1),
        ("fetchOrders", "function", 3, 6),
        ("parsePrice", "function", 8, 10),
        ("Cart", "class", 12, 13),
        ("Cart.addItem", "method", 14, 16),
    ]


def test_unknown_language_falls_back_to_windows(tmp_path):
    cfg = make_cfg(tmp_path)
    text = "\n".join("line %d" % i for i in range(1, 151))
    chunks = code.chunk_source(text, None, cfg["code"])
    assert [(c.line_start, c.line_end) for c in chunks] == [(1, 60), (51, 110),
                                                            (101, 150)]
    assert all(c.kind == "window" and c.symbol == "" for c in chunks)


def test_empty_source_chunks_to_nothing(tmp_path):
    cfg = make_cfg(tmp_path)
    assert code.chunk_source("", "python", cfg["code"]) == []


# -------------------------------------------------------------- 7, 8 ----

def test_refresh_is_incremental_and_cleans_up(tmp_path, fixture_root, indexed):
    cfg, conn, root, stats = indexed
    assert stats["files_seen"] == 2          # README.md, node_modules, data.bin
    assert stats["files_changed"] == 2
    assert stats["chunks_added"] == 10
    assert stats["vectors_added"] == 0       # embedder=None: lexical only

    again = code.refresh(conn, cfg, root, embedder=None)
    assert again["files_changed"] == 0
    assert again["chunks_added"] == 0

    target = os.path.join(root, "pkg", "users.py")
    with open(target, "a", encoding="utf-8") as fh:
        fh.write("\n\ndef archive_user(uid):\n    return uid\n")
    stamp = os.path.getmtime(target) + 2
    os.utime(target, (stamp, stamp))
    third = code.refresh(conn, cfg, root, embedder=None)
    assert third["files_changed"] == 1
    assert conn.execute("SELECT count(*) FROM chunks").fetchone()[0] == 11
    # An external-content FTS5 table does not cascade: a stale row here MATCHes
    # and resolves to nothing.
    assert conn.execute("SELECT count(*) FROM chunks_fts").fetchone()[0] == 11
    assert conn.execute("SELECT count(*) FROM chunks WHERE symbol = 'archive_user'"
                        ).fetchone()[0] == 1

    os.unlink(os.path.join(root, "web", "api.ts"))
    fourth = code.refresh(conn, cfg, root, embedder=None)
    assert fourth["files_removed"] == 1
    assert conn.execute("SELECT count(*) FROM chunks").fetchone()[0] == 6


def top_symbol(conn, cfg, root, text):
    """The best lexical hit's symbol. Asserting on the symbol and not the whole
    hit keeps the expectation about retrieval quality, not about dict shape."""
    hits = code.query(conn, cfg, root, text, embedder=None)
    assert hits, text
    return hits[0]["symbol"]


def test_query_ranks_the_definition_the_words_are_in(indexed):
    _cfg, conn, root, _stats = indexed
    assert top_symbol(conn, _cfg, root, "refund eligibility") == \
        "build_refund_eligibility"
    assert top_symbol(conn, _cfg, root, "parsePrice") == "parsePrice"


# ------------------------------------------------------------------ 9, 10 ----

def test_render_caps_bytes_and_always_keeps_the_footer():
    hits = [{"path": "a/b.py", "line_start": i, "line_end": i + 3,
             "symbol": "fn%d" % i, "kind": "function",
             "first_line": "def fn%d():" % i} for i in range(50)]
    stats = {"files": 2, "chunks": 10, "built_at": time.time() - 300}
    out = code.render(hits, stats, 400)
    assert len(out.encode("utf-8")) <= 400
    lines = out.rstrip("\n").split("\n")
    assert lines[-1].startswith("kb code: ")
    assert "2 files / 10 chunks" in lines[-1]
    assert "5m old" in lines[-1]
    assert out.endswith("\n")


def test_resolve_root_walks_up_to_git(tmp_path, fixture_root):
    assert code.resolve_root(None, str(fixture_root + "/pkg")) == \
        os.path.realpath(fixture_root)
    os.makedirs(str(tmp_path / "nowhere_without_git"), exist_ok=True)
    with pytest.raises(code.CodeError):
        code.resolve_root(None, str(tmp_path / "nowhere_without_git"))
    assert code.resolve_root(fixture_root, "/") == os.path.realpath(fixture_root)


# ---------------------------------------------------------------------- 11 ----

@pytest.mark.slow
def test_semantic_hit_names_the_method_it_describes(tmp_path, fixture_root):
    cfg = make_cfg(tmp_path)
    ccfg = code.code_embedder_config(cfg)
    emb = load_embedder(ccfg)
    if emb is None:
        pytest.skip("embedder unavailable (no fastembed or no cached model)")
    conn = code.connect(cfg, fixture_root)
    stats = code.refresh(conn, cfg, fixture_root, embedder=emb)
    assert stats["vectors_added"] == stats["chunks_added"]
    hits = code.query(conn, cfg, fixture_root, "find a user from its identifier",
                      embedder=emb)
    assert "UserService.get_user_by_id" in [h["symbol"] for h in hits[:2]]
    assert (conn.execute("SELECT count(*) FROM vectors").fetchone()[0]
            == conn.execute("SELECT count(*) FROM chunks").fetchone()[0])


# ---------------------------------------------------------------------- 12 ----

def test_cmd_code_indexes_then_answers(tmp_path, fixture_root, capsys):
    cfg = make_cfg(tmp_path)
    rc = code.cmd_code(Namespace(query=None, index=True, full=False,
                                 root=str(fixture_root), max=None, bytes=None,
                                 json=False, verbose=False), cfg)
    out = capsys.readouterr().out
    assert rc == 0
    assert "'files_seen': 2" in out

    rc = code.cmd_code(Namespace(query="refund eligibility", index=False,
                                 full=False, root=str(fixture_root), max=None,
                                 bytes=None, json=False, verbose=False), cfg)
    out = capsys.readouterr().out
    assert rc == 0
    lines = out.rstrip("\n").split("\n")
    assert "build_refund_eligibility" in lines[0]
    assert lines[-1].startswith("kb code: ")


# ---------------------------------------------------------------------- 13 ----

def test_form_feed_does_not_shift_line_numbers(tmp_path):
    """str.splitlines() breaks on \\x0c; tree-sitter does not. Spans and chunk
    text must agree with the parser (review Important 3)."""
    cfg = make_cfg(tmp_path)
    text = "def a():\n    return 1\n\x0c\ndef b():\n    return 2\n"
    chunks = code.chunk_source(text, "python", cfg["code"])
    b = [c for c in chunks if c.symbol == "b"][0]
    assert (b.line_start, b.line_end) == (4, 5)
    assert b.text == "def b():\n    return 2"


# ---------------------------------------------------------------------- 14 ----

class _FakeEmbedder:
    """384-dim zeros: enough to exercise the width guards without a model."""

    def embed_documents(self, texts):
        import numpy as np
        return np.zeros((len(texts), 384), dtype=np.float32)

    def embed_query(self, text):
        import numpy as np
        return np.zeros(384, dtype=np.float32)


def test_wrong_width_vectors_degrade_then_reembed(tmp_path, fixture_root):
    """A vector stored at another width never raises in query (lexical only)
    and is dropped and re-embedded by the next refresh (review Important 2)."""
    import struct
    cfg = make_cfg(tmp_path)
    root = str(fixture_root)
    conn = code.connect(cfg, root)
    code.refresh(conn, cfg, root, embedder=None)
    cid = conn.execute("SELECT id FROM chunks ORDER BY id LIMIT 1").fetchone()[0]
    conn.execute("INSERT INTO vectors(chunk_id, vec) VALUES(?, ?)",
                 (cid, struct.pack("<8f", *([0.1] * 8))))
    conn.commit()
    hits = code.query(conn, cfg, root, "refund eligibility",
                      embedder=_FakeEmbedder())
    assert hits and hits[0]["symbol"] == "build_refund_eligibility"
    stats = code.refresh(conn, cfg, root, embedder=_FakeEmbedder())
    n_chunks = conn.execute("SELECT count(*) FROM chunks").fetchone()[0]
    assert stats["vectors_added"] == n_chunks
    assert conn.execute("SELECT count(*) FROM vectors WHERE length(vec) != ?",
                        (384 * 4,)).fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM vectors").fetchone()[0] == n_chunks


# ---------------------------------------------------------------------- 15 ----

def test_leading_comment_block_belongs_to_the_definition(tmp_path):
    """A docblock directly above a definition is part of its chunk, not a
    separate module chunk; a blank line ends the block."""
    cfg = make_cfg(tmp_path)
    py = "import x\n\n# Looks a path up.\n# Two lines.\ndef f():\n    return 1\n"
    chunks = code.chunk_source(py, "python", cfg["code"])
    assert [(c.symbol, c.kind, c.line_start, c.line_end) for c in chunks] == [
        ("", "module", 1, 1), ("f", "function", 3, 6)]
    assert chunks[1].text.startswith("# Looks a path up.")
    ts = "// Parses a price.\nexport function g() {}\n"
    chunks = code.chunk_source(ts, "typescript", cfg["code"])
    assert [(c.symbol, c.line_start, c.line_end) for c in chunks] == [("g", 1, 2)]


# ---------------------------------------------------------------------- 16 ----

def test_walk_root_follows_gitignore_inside_a_checkout(tmp_path):
    import shutil
    import subprocess
    if shutil.which("git") is None:
        pytest.skip("git not installed")
    cfg = make_cfg(tmp_path)
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "build").mkdir()
    (root / "src" / "a.ts").write_text("export const a = 1;\n")
    (root / "build" / "gen.ts").write_text("export const gen = 1;\n")
    (root / ".gitignore").write_text("build/\n")
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
    found = code.walk_root(str(root), cfg["code"])
    rel = sorted(os.path.relpath(p, str(root)) for p in found)
    assert rel == [os.path.join("src", "a.ts")]
    # Without a .git the directory walk applies, and only the exclude globs
    # prune (build/ is in the default exclude list, so the result is the same).
    shutil.rmtree(str(root / ".git"))
    found = code.walk_root(str(root), cfg["code"])
    rel = sorted(os.path.relpath(p, str(root)) for p in found)
    assert rel == [os.path.join("src", "a.ts")]


# ---------------------------------------------------------------------- 17 ----

def test_source_outranks_its_test_file(tmp_path):
    cfg = make_cfg(tmp_path)
    root = tmp_path / "repo2"
    (root / "src").mkdir(parents=True)
    (root / ".git").mkdir()
    (root / "src" / "price.ts").write_text(
        "export function parsePrice(s: string): number {\n"
        "  return Number(s);\n}\n")
    (root / "src" / "price.test.ts").write_text(
        'import { parsePrice } from "./price";\n'
        'test("parsePrice", () => {\n  parsePrice("1");\n  parsePrice("2");\n'
        '  parsePrice("3");\n});\n')
    conn = code.connect(cfg, str(root))
    code.refresh(conn, cfg, str(root), embedder=None)
    hits = code.query(conn, cfg, str(root), "parsePrice")
    assert hits
    assert hits[0]["path"] == "src/price.ts"
    assert hits[0]["symbol"] == "parsePrice"
