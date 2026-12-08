import os
import time

from kb import config, corpus, index


def build(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    stats = index.refresh(conn, cfg, no_embed=True)
    return cfg, conn, stats


def test_schema_tables_exist(kbconfig):
    _cfg, conn, _stats = build(kbconfig)
    names = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
    for t in ("meta", "files", "chunks", "chunks_fts", "vectors", "links", "answers"):
        assert t in names


def test_files_rows_have_classification(kbconfig):
    _cfg, conn, _stats = build(kbconfig)
    row = conn.execute(
        "SELECT store, tier, type, last_verified FROM files WHERE path LIKE '%fact_00.md'"
    ).fetchone()
    assert row[0] == "-home-user-Demo"
    assert row[1] == 1
    assert row[2] == "fact"
    assert row[3] == "2026-08-01"


def test_second_run_does_not_rehash(kbconfig, monkeypatch):
    cfg, conn, _stats = build(kbconfig)
    calls = []
    real = index.sha256_file
    monkeypatch.setattr(index, "sha256_file", lambda p: (calls.append(p), real(p))[1])
    stats = index.refresh(conn, cfg, no_embed=True)
    assert calls == []
    assert stats["reindexed"] == 0


def test_touching_a_file_reindexes_only_it(kbconfig):
    cfg, conn, _stats = build(kbconfig)
    target = conn.execute(
        "SELECT path FROM files WHERE path LIKE '%fact_01.md'").fetchone()[0]
    with open(target, "a", encoding="utf-8") as fh:
        fh.write("\nA newly added sentence about calibration.\n")
    os.utime(target, (time.time() + 5, time.time() + 5))
    stats = index.refresh(conn, cfg, no_embed=True)
    assert stats["reindexed"] == 1


def test_deleting_a_file_removes_its_rows(kbconfig):
    cfg, conn, _stats = build(kbconfig)
    target = conn.execute(
        "SELECT path FROM files WHERE path LIKE '%fact_02.md'").fetchone()[0]
    os.unlink(target)
    index.refresh(conn, cfg, no_embed=True)
    assert conn.execute("SELECT COUNT(*) FROM files WHERE path = ?",
                        (target,)).fetchone()[0] == 0


def test_schema_version_bump_forces_rebuild(kbconfig, monkeypatch):
    cfg, conn, _stats = build(kbconfig)
    index.set_meta(conn, "schema_version", "0")
    conn.commit()
    stats = index.refresh(conn, cfg, no_embed=True)
    assert stats["rebuilt"] is True


def test_budget_zero_stops_starting_new_files(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    total = len(corpus.discover(cfg, []))
    assert total > 1
    conn = index.connect(cfg)
    stats = index.refresh(conn, cfg, no_embed=True, budget=0)
    assert stats["partial"] is True
    assert stats["reindexed"] == 0
    assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 0
    # corpus_files is the corpus size, not the number of files reached.
    assert index.get_meta(conn, "corpus_files") == str(total)


def test_utime_without_content_change_does_not_reindex(kbconfig):
    cfg, conn, _stats = build(kbconfig)
    target = conn.execute(
        "SELECT path FROM files WHERE path LIKE '%fact_03.md'").fetchone()[0]
    # Far enough out that the size+mtime fast path cannot swallow it: the
    # sha-equality branch is the only way this ends as a skip.
    future = time.time() + 300
    os.utime(target, (future, future))
    stats = index.refresh(conn, cfg, no_embed=True)
    assert stats["reindexed"] == 0
    assert stats["deleted"] == 0
    stored = conn.execute("SELECT mtime FROM files WHERE path = ?",
                          (target,)).fetchone()[0]
    assert abs(stored - future) < 1.0


def test_lock_is_exclusive(kbconfig, tmp_path):
    lock = os.path.join(str(tmp_path), "x.lock")
    assert index.acquire_lock(lock, timeout=0.2) is True
    assert index.acquire_lock(lock, timeout=0.2) is False
    index.release_lock(lock)
    assert index.acquire_lock(lock, timeout=0.2) is True
    index.release_lock(lock)


def test_stale_lock_is_reclaimed(kbconfig, tmp_path):
    lock = os.path.join(str(tmp_path), "y.lock")
    assert index.acquire_lock(lock, timeout=0.2) is True
    old = time.time() - 7200
    os.utime(lock, (old, old))
    assert index.acquire_lock(lock, timeout=0.2) is True
    index.release_lock(lock)


def test_frontmatter_is_not_chunked_and_line_numbers_hold(kbconfig):
    _cfg, conn, _stats = build(kbconfig)
    rows = conn.execute(
        "SELECT c.line_start, c.text FROM chunks c JOIN files f ON f.id = c.file_id "
        "WHERE f.path LIKE '%fact_00.md' ORDER BY c.ordinal").fetchall()
    assert rows
    joined = "\n".join(r[1] for r in rows)
    assert "metadata:" not in joined
    assert "modified: 2026-08-01" not in joined
    # fact_00.md is front-mattered: lines 1-4 are the --- block, line 5 is blank,
    # line 6 is the '# Fact 00' heading. The first chunk must open on the body.
    assert rows[0][0] >= 6


def test_chunk_word_caps(kbconfig):
    cfg, conn, _stats = build(kbconfig)
    hi = conn.execute("SELECT MAX(word_count) FROM chunks").fetchone()[0]
    assert hi <= cfg["index"]["chunk_max_words"] + cfg["index"]["chunk_target_words"]


def test_fts_matches_planted_keyword(kbconfig):
    _cfg, conn, _stats = build(kbconfig)
    # Scoped to tier 1 so task 7's ANSWERS.md (tier 0, also mentions zebrafish)
    # cannot move this count.
    rows = conn.execute(
        "SELECT f.path FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.rowid "
        "JOIN files f ON f.id = c.file_id WHERE chunks_fts MATCH ? AND f.tier = 1",
        ('"zebrafish"',)).fetchall()
    assert len(rows) == 1
    assert rows[0][0].endswith("fact_03.md")


def test_reindex_replaces_fts_rows(kbconfig):
    cfg, conn, _stats = build(kbconfig)
    target = conn.execute(
        "SELECT path FROM files WHERE path LIKE '%fact_03.md'").fetchone()[0]
    with open(target, "w", encoding="utf-8") as fh:
        fh.write("# Fact 03\n\nNow it is only about torque tables.\n")
    index.refresh(conn, cfg, no_embed=True)
    # Counted straight off chunks_fts with only the tier != 1 chunk ids subtracted,
    # so an ORPHANED fts row -- one whose chunks row was deleted but whose fts row
    # was not -- is still counted. An inner JOIN through chunks would silently drop
    # exactly the rows this test exists to catch.
    rows = conn.execute(
        "SELECT COUNT(*) FROM chunks_fts WHERE chunks_fts MATCH ? AND rowid NOT IN "
        "(SELECT c.id FROM chunks c JOIN files f ON f.id = c.file_id WHERE f.tier != 1)",
        ('"zebrafish"',)).fetchone()[0]
    assert rows == 0


def test_one_bad_file_does_not_abort_refresh(kbconfig, monkeypatch):
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    real = index.chunk_lines

    def boom(lines, cfg_, skip_lines=0):
        if any("zebrafish" in line for line in lines):
            raise ValueError("malformed file")
        return real(lines, cfg_, skip_lines=skip_lines)

    monkeypatch.setattr(index, "chunk_lines", boom)
    stats = index.refresh(conn, cfg, no_embed=True)
    assert any(p.endswith("fact_03.md") for p in stats["errors"])
    # The bad file leaves no half-written rows, and the rest of the corpus is
    # still indexed: one malformed file cannot abort a 4,000-file refresh.
    assert conn.execute(
        "SELECT COUNT(*) FROM chunks c JOIN files f ON f.id = c.file_id "
        "WHERE f.path LIKE '%fact_03.md'").fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM chunks c JOIN files f ON f.id = c.file_id "
        "WHERE f.path LIKE '%fact_04.md'").fetchone()[0] > 0

    # A failed file is RETRIED, not dropped for good: the next refresh reindexes
    # it even though its bytes on disk never changed.
    monkeypatch.undo()
    stats2 = index.refresh(conn, cfg, no_embed=True)
    assert stats2["errors"] == []
    assert conn.execute(
        "SELECT COUNT(*) FROM chunks c JOIN files f ON f.id = c.file_id "
        "WHERE f.path LIKE '%fact_03.md'").fetchone()[0] > 0


def test_long_single_line_is_split_on_word_boundaries(kbconfig):
    """A thousand-word paragraph on ONE line must not survive as one chunk: the
    lifted line-only splitter never breaks inside a line, and the live KB has
    lines well over chunk_max_words."""
    cfg = config.load_config(env=kbconfig[1])
    words = ["word%03d" % i for i in range(1000)]
    chunks = index.chunk_lines([" ".join(words)], cfg)
    assert len(chunks) > 1
    for chunk in chunks:
        assert chunk.word_count <= cfg["index"]["chunk_max_words"]
        # Every piece of one physical line carries that line's own number.
        assert chunk.line_start == 1
    # Split on word boundaries, so nothing is lost and nothing is invented.
    assert " ".join(c.text for c in chunks).split() == words


def test_wikilinks_resolve_within_store(kbconfig):
    _cfg, conn, _stats = build(kbconfig)
    row = conn.execute(
        "SELECT l.dst_file_id, d.path FROM links l "
        "JOIN files s ON s.id = l.src_file_id "
        "LEFT JOIN files d ON d.id = l.dst_file_id "
        "WHERE s.path LIKE '%fact_00.md' AND l.dst_raw = 'fact_01'").fetchone()
    assert row is not None
    assert row[1].endswith("fact_01.md")


def test_unresolved_wikilink_is_null(kbconfig):
    _cfg, conn, _stats = build(kbconfig)
    row = conn.execute(
        "SELECT dst_file_id FROM links WHERE dst_raw = 'missing-target'").fetchone()
    assert row is not None
    assert row[0] is None


def test_markdown_link_resolves_by_path(kbconfig, tmp_path):
    cfg = config.load_config(env=kbconfig[1])
    root = os.path.join(str(tmp_path), "projects", "-home-user-Demo", "memory")
    with open(os.path.join(root, "mdlinker.md"), "w", encoding="utf-8") as fh:
        fh.write("# Md Linker\n\nSee [Fact 04](fact_04.md#anchor) and "
                 "[web](https://example.com).\n")
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    rows = conn.execute(
        "SELECT l.kind, l.dst_raw, d.path FROM links l "
        "JOIN files s ON s.id = l.src_file_id "
        "LEFT JOIN files d ON d.id = l.dst_file_id "
        "WHERE s.path LIKE '%mdlinker.md'").fetchall()
    assert len(rows) == 1
    assert rows[0][0] == "md"
    assert rows[0][2].endswith("fact_04.md")


def test_link_normalization_folds_dashes(kbconfig, tmp_path):
    cfg = config.load_config(env=kbconfig[1])
    root = os.path.join(str(tmp_path), "projects", "-home-user-Demo", "memory")
    with open(os.path.join(root, "dashlink.md"), "w", encoding="utf-8") as fh:
        fh.write("# Dash\n\nSee [[Fact-05|Five]].\n")
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    row = conn.execute(
        "SELECT d.path FROM links l JOIN files s ON s.id = l.src_file_id "
        "JOIN files d ON d.id = l.dst_file_id WHERE s.path LIKE '%dashlink.md'"
    ).fetchone()
    assert row[0].endswith("fact_05.md")


def test_wikilink_resolves_by_frontmatter_name(kbconfig, tmp_path):
    """A wikilink may name the frontmatter `name:` rather than the basename, so
    resolution must not be basename-only."""
    cfg = config.load_config(env=kbconfig[1])
    root = os.path.join(str(tmp_path), "projects", "-home-user-Demo", "memory")
    with open(os.path.join(root, "named_target.md"), "w", encoding="utf-8") as fh:
        fh.write("---\nname: Alias Target\n---\n\n# Alias Target\n\nBody text.\n")
    with open(os.path.join(root, "namelinker.md"), "w", encoding="utf-8") as fh:
        fh.write("# Name Linker\n\nSee [[Alias Target]].\n")
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    row = conn.execute(
        "SELECT d.path FROM links l JOIN files s ON s.id = l.src_file_id "
        "LEFT JOIN files d ON d.id = l.dst_file_id "
        "WHERE s.path LIKE '%namelinker.md'").fetchone()
    assert row is not None
    assert row[0] is not None and row[0].endswith("named_target.md")


def test_wikilink_from_outside_a_store_resolves_corpus_wide(kbconfig, tmp_path):
    """A tracker file has no store of its own; its links resolve against the
    whole corpus."""
    cfg = config.load_config(env=kbconfig[1])
    with open(os.path.join(str(tmp_path), "Demo", "CLAUDE.md"), "w",
              encoding="utf-8") as fh:
        fh.write("# Demo\n\nTracker text pointing at [[fact_06]].\n")
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    row = conn.execute(
        "SELECT s.store, d.path FROM links l JOIN files s ON s.id = l.src_file_id "
        "LEFT JOIN files d ON d.id = l.dst_file_id "
        "WHERE s.path LIKE '%Demo/CLAUDE.md' AND l.dst_raw = 'fact_06'").fetchone()
    assert row is not None
    assert row[0] == ""
    assert row[1] is not None and row[1].endswith("fact_06.md")


def test_ambiguous_wikilink_prefers_same_directory(kbconfig, tmp_path):
    """Two files in one store normalize to the same name: the one in the
    linking file's own directory wins."""
    cfg = config.load_config(env=kbconfig[1])
    root = os.path.join(str(tmp_path), "projects", "-home-user-Demo", "memory")
    sub = os.path.join(root, "dupname")
    os.makedirs(sub, exist_ok=True)
    with open(os.path.join(sub, "fact_00.md"), "w", encoding="utf-8") as fh:
        fh.write("---\nname: Nested Zero\n---\n\n# Nested Zero\n\nNested body.\n")
    with open(os.path.join(sub, "dupsrc.md"), "w", encoding="utf-8") as fh:
        fh.write("# Dup Src\n\nSee [[fact_00]].\n")
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    row = conn.execute(
        "SELECT d.path FROM links l JOIN files s ON s.id = l.src_file_id "
        "LEFT JOIN files d ON d.id = l.dst_file_id "
        "WHERE s.path LIKE '%dupsrc.md'").fetchone()
    assert row is not None
    assert row[0] == os.path.realpath(os.path.join(sub, "fact_00.md"))


# ------------------------------------------------- links inside code -------
# A fenced block or an inline backtick span is documentation ABOUT link syntax,
# not a link. Extracting from it produced DANGLING findings for targets that
# were never meant to resolve.

def test_links_inside_a_fenced_block_are_not_extracted():
    lines = ["Before [[real_one]].",
             "```",
             "See [[fenced_wiki]] and [label](fenced.md).",
             "```",
             "After [[real_two]]."]
    got = {raw for _kind, raw, _line in index.extract_links(lines)}
    assert got == {"real_one", "real_two"}


def test_links_inside_a_tilde_fence_are_not_extracted():
    lines = ["~~~markdown", "[[tilde_wiki]]", "~~~", "[[real_one]]"]
    got = {raw for _kind, raw, _line in index.extract_links(lines)}
    assert got == {"real_one"}


def test_links_inside_an_inline_backtick_span_are_not_extracted():
    lines = ["Write it as `[[filename|Display]]` when you mean a wikilink.",
             "A path is ``[a](b.md)`` in a double span.",
             "But [[real_one]] out here is a link."]
    got = {raw for _kind, raw, _line in index.extract_links(lines)}
    assert got == {"real_one"}


def test_a_triple_backtick_inline_span_is_not_a_fence():
    """```[[x]]``` on ONE line is a code span, not a fence opener: a backtick
    fence's info string may not contain a backtick."""
    lines = ["Inline ```[[triple_wiki]]``` stays code.",
             "And [[real_one]] is still a link."]
    got = {raw for _kind, raw, _line in index.extract_links(lines)}
    assert got == {"real_one"}


def test_an_unclosed_fence_swallows_the_rest_of_the_file():
    lines = ["[[real_one]]", "```sh", "kb search '[[never]]'", "[[also_never]]"]
    got = {raw for _kind, raw, _line in index.extract_links(lines)}
    assert got == {"real_one"}


def test_line_numbers_survive_the_code_mask():
    lines = ["`[[masked]]` and [[kept]] on line one."]
    assert index.extract_links(lines) == [("wiki", "kept", 1)]


def test_image_embeds_are_still_dropped_after_masking():
    lines = ["![alt](pic.png) but [text](real.md) counts."]
    got = [(k, raw) for k, raw, _line in index.extract_links(lines)]
    assert got == [("md", "real.md")]


def test_a_links_version_bump_re_extracts_every_file(kbconfig):
    """The fix is self-applying: an index built by an older extractor carries a
    stale links_version, and the next refresh rebuilds every links row even
    though no file changed on disk."""
    cfg, conn, _stats = build(kbconfig)
    fid = conn.execute("SELECT id FROM files LIMIT 1").fetchone()[0]
    conn.execute("INSERT INTO links(src_file_id, dst_file_id, dst_raw, kind, line) "
                 "VALUES(?, NULL, 'stale-extractor-artifact', 'wiki', 1)", (fid,))
    index.set_meta(conn, "links_version", "0")
    conn.commit()
    stats = index.refresh(conn, cfg, no_embed=True)
    assert stats["reindexed"] == 0, stats
    assert conn.execute(
        "SELECT COUNT(*) FROM links WHERE dst_raw = 'stale-extractor-artifact'"
    ).fetchone()[0] == 0
    assert index.get_meta(conn, "links_version") == str(index.LINKS_VERSION)


def test_a_current_links_version_is_left_alone(kbconfig):
    cfg, conn, _stats = build(kbconfig)
    assert index.get_meta(conn, "links_version") == str(index.LINKS_VERSION)
    before = conn.execute("SELECT COUNT(*) FROM links").fetchone()[0]
    index.refresh(conn, cfg, no_embed=True)
    assert conn.execute("SELECT COUNT(*) FROM links").fetchone()[0] == before


# ------------------------------------------------- embedder failure reason ---

class _Boom:
    """Stands in for Embedder when the model files are absent."""

    def __init__(self, _cfg):
        raise RuntimeError("model files missing from the cache dir")


def test_load_embedder_reports_why_it_failed(kbconfig, monkeypatch):
    cfg = config.load_config(env=kbconfig[1])
    monkeypatch.setattr(index, "Embedder", _Boom)
    reasons = []
    assert index.load_embedder(cfg, reasons) is None
    assert reasons and "model files missing from the cache dir" in reasons[0]


def test_the_unavailable_warning_carries_the_reason(kbconfig, monkeypatch):
    """'fastembed unavailable' alone does not say whether the package is
    missing, the model files are, or the cache dir is unwritable."""
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    monkeypatch.setattr(index, "Embedder", _Boom)
    stats = index.refresh(conn, cfg)
    hit = [w for w in stats["warnings"] if "fastembed unavailable" in w]
    assert hit, stats["warnings"]
    assert "model files missing from the cache dir" in hit[0]


def test_a_failure_warning_reaches_stderr_without_verbose(kbconfig, monkeypatch,
                                                          capsys):
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    monkeypatch.setattr(index, "Embedder", _Boom)
    index.refresh(conn, cfg)
    err = capsys.readouterr().err
    assert "fastembed unavailable" in err
    assert "model files missing from the cache dir" in err


def test_a_deferral_warning_stays_off_stderr(kbconfig, capsys):
    """A budgeted run defers embedding by design. That is not a failure and
    must not print on every hook-triggered refresh."""
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    stats = index.refresh(conn, cfg, budget=60.0)
    assert any("embedding deferred" in w for w in stats["warnings"])
    assert "embedding deferred" not in capsys.readouterr().err


def test_silent_suppresses_even_a_failure_warning(kbconfig, monkeypatch, capsys):
    """The prompt-path refresh writes nothing anywhere: stdout is the hook's
    output contract and stderr would land in the user's session on every
    24-hour rollover."""
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    monkeypatch.setattr(index, "Embedder", _Boom)
    index.refresh(conn, cfg, silent=True)
    out = capsys.readouterr()
    assert out.err == "" and out.out == ""


# ------------------------------------------------- record mode (YAML) -------
# A YAML registry is a list of records, each opening `- id: <slug>` with fields
# below it. Prose packing cuts such records apart and loses the id, so the
# indexer gives every record its own chunk, headed by the record id.

BOXES_YAML = "\n".join([
    "# boxes - typed hardware registry",
    "boxes:",
    "  - id: box-a",
    "    gpus: 2x A100",
    "    cpu: 64 cores",
    "    ram: 256 GB",
    "    rack: r12 slot 3",
    "    used for the training runs and the batch inference work",
    "    network: 200g to the storage fabric",
    "    notes: box-a carries the heavy training jobs",
    "  - id: box-n",
    "    role: inference",
    "    cpu: 96 cores",
    "    ram: 384 GB",
    "    rack: r12 slot 4",
    "    used for the nightly evaluation matrix",
    "    network: 200g to the storage fabric",
    "    notes: box-n is the fleet inference box",
    "  - id: nas",
    "    role: cold archive",
    "    disks: 8x 18tb",
    "    cpu: 16 cores",
    "    ram: 64 GB",
    "    used for the cold archive of the model weights",
    "    network: 25g to the rack switch",
    "    notes: nas holds the cold weight archive",
])


def test_yaml_record_chunks(kbconfig):
    """A record is small and self-contained: in record mode it is its own chunk,
    headed by its id, and is NOT packed up to the chunk_min_words floor. The
    lines before the first record form one leading chunk with the heading "".
    The same text with record_mode=False gives 1 chunk (today's packing)."""
    cfg = config.load_config(env=kbconfig[1])
    chunks = index.chunk_lines(BOXES_YAML.splitlines(), cfg, record_mode=True)
    assert [c.heading for c in chunks] == ["", "box-a", "box-n", "nas"]
    assert len(chunks) == 4
    # Every record is below the floor on its own: no packing happened.
    assert all(c.word_count < cfg["index"]["chunk_min_words"] for c in chunks)
    # The record's text is its own, uncut: the heading line is in the chunk
    # text (leading whitespace stripped, the id itself intact).
    assert "- id: box-a" in chunks[1].text
    # Non-record mode is the current packing behaviour: the whole file is one
    # chunk, headed by the first markdown heading line it contains.
    plain = index.chunk_lines(BOXES_YAML.splitlines(), cfg)
    assert len(plain) == 1
    assert plain[0].heading == "boxes - typed hardware registry"


def test_record_heading_is_the_id_and_only_record_chunks_split_on_yaml(kbconfig):
    """A record OVER chunk_max_words is still split (the cap holds in record
    mode too), and a .md file through the same code path is byte-for-byte the
    old behaviour."""
    cfg = config.load_config(env=kbconfig[1])
    long_record = ("  - id: big-box\n"
                   + "    note: " + " ".join("w%03d" % i for i in range(800)) + "\n")
    chunks = index.chunk_lines(["boxes:", long_record], cfg, record_mode=True)
    assert chunks[0].heading == ""
    assert all(c.heading in ("", "big-box") for c in chunks)
    assert all(c.word_count <= cfg["index"]["chunk_max_words"]
               for c in chunks)
    # A markdown file is never in record mode: heading splitting and packing
    # are unchanged.
    para = " ".join("m%03d" % i for i in range(70))
    md = ["# Title", "", para,
          "## More", "", para, "short tail"]
    got = index.chunk_lines(md, cfg)
    assert [c.heading for c in got] == ["Title", "More"]
    assert got[0].word_count >= cfg["index"]["chunk_min_words"]
    assert got[0].text.startswith("# Title")
