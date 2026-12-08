import os

import pytest

from kb import config, index, recall


def build(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    return cfg, conn


class StubEmbedder:
    """Stands in for the fastembed model so the cosine path is exercised
    without downloading anything. Returns one fixed unit vector."""

    def __init__(self, vec):
        self.vec = vec

    def embed_query(self, text):
        return self.vec


def test_extract_terms_drops_stopwords_and_short_words():
    terms = recall.extract_terms(
        "Where did we decide the zebrafish protocol lives and what about it", 8)
    assert "zebrafish" in terms
    assert "protocol" in terms
    assert "about" not in terms
    assert "did" not in terms
    assert len(terms) <= 8


def test_extract_terms_is_capped_and_first_seen_order():
    prompt = " ".join("alpha%02d" % i for i in range(20))
    terms = recall.extract_terms(prompt, 8)
    assert terms == ["alpha%02d" % i for i in range(8)]


def test_extract_terms_of_only_stopwords_and_punctuation_is_empty():
    assert recall.extract_terms("the and this that with -- !!! ( * )", 8) == []


def test_bm25_list_finds_the_planted_keyword(kbconfig):
    _cfg, conn = build(kbconfig)
    rows = recall.bm25_list(conn, ["zebrafish"], 20)
    assert rows
    meta = recall.file_meta(conn, [r[0] for r in rows])
    assert meta[rows[0][0]]["path"].endswith("fact_03.md")


def test_bm25_list_is_one_row_per_file(kbconfig):
    _cfg, conn = build(kbconfig)
    rows = recall.bm25_list(conn, ["calibration", "torque"], 20)
    ids = [r[0] for r in rows]
    assert len(ids) == len(set(ids))
    assert len(ids) <= 20


def test_bm25_list_survives_operator_characters(kbconfig):
    _cfg, conn = build(kbconfig)
    assert recall.bm25_list(conn, ["torque", "and-or", "near"], 20) is not None


def test_bm25_list_survives_a_hostile_prompt(kbconfig):
    """Controller ruling 3: FTS operator characters must never reach the parser.
    A hostile prompt yields a result list, never an OperationalError."""
    _cfg, conn = build(kbconfig)
    hostile = '"foo" OR * NEAR ( -'
    # Assert on the sanitized MATCH string itself, not only on the empty result:
    # every operator character is gone and one quoted literal is what is left,
    # so there is nothing for the FTS5 parser to read as an operator.
    assert recall.fts_query([hostile]) == '"foo OR NEAR"'
    assert recall.fts_query(['*', '-', '^', '"']) == ""
    assert recall.fts_query(["torque", "and-or", "near"]) == \
        '"torque" OR "and or" OR "near"'
    assert recall.bm25_list(conn, [hostile], 20) == []
    assert recall.bm25_list(conn, recall.extract_terms(hostile, 8), 20) is not None
    assert recall.bm25_list(conn, ['*', '-', '^', '"'], 20) == []


def test_bm25_list_with_no_terms_is_empty(kbconfig):
    _cfg, conn = build(kbconfig)
    assert recall.bm25_list(conn, [], 20) == []


def test_bm25_list_returns_a_real_chunk_id(kbconfig):
    _cfg, conn = build(kbconfig)
    rows = recall.bm25_list(conn, ["zebrafish"], 20)
    file_id, chunk_id = rows[0]
    row = conn.execute("SELECT file_id, text FROM chunks WHERE id = ?",
                       (chunk_id,)).fetchone()
    assert row[0] == file_id
    assert "zebrafish" in row[1].lower()


def test_bm25_list_rolls_a_multi_chunk_file_up_to_its_best_chunk(kbconfig):
    """Every fixture file is a single chunk, so plant a second matching chunk on
    fact_03 and prove the rollup: one row for the file, carrying whichever of the
    two chunks FTS5 itself scores best."""
    _cfg, conn = build(kbconfig)
    file_id, first_chunk = conn.execute(
        "SELECT c.file_id, c.id FROM chunks c JOIN files f ON f.id = c.file_id "
        "WHERE f.path LIKE '%fact_03.md'").fetchone()
    weak = ("A long trailing passage that mentions zebrafish exactly once and "
            "otherwise pads itself out with unrelated filler words so the "
            "ranking function has a longer document to divide through. " * 3)
    conn.execute(
        "INSERT INTO chunks (file_id, ordinal, heading, line_start, word_count, text) "
        "VALUES (?, 99, 'Tail', 40, 60, ?)", (file_id, weak))
    second_chunk = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    # chunks_fts is external-content, so the shadow row is written by hand.
    conn.execute("INSERT INTO chunks_fts (rowid, text) VALUES (?, ?)",
                 (second_chunk, weak))
    conn.commit()

    scored = dict(conn.execute(
        "SELECT chunks_fts.rowid, bm25(chunks_fts) FROM chunks_fts "
        "WHERE chunks_fts MATCH '\"zebrafish\"' AND chunks_fts.rowid IN (?, ?)",
        (first_chunk, second_chunk)).fetchall())
    assert set(scored) == {first_chunk, second_chunk}, "both chunks must match"
    best = min(scored, key=lambda cid: scored[cid])

    rows = recall.bm25_list(conn, ["zebrafish"], 20)
    hits = [r for r in rows if r[0] == file_id]
    assert len(hits) == 1
    assert hits[0][1] == best
    assert scored[best] < scored[second_chunk if best == first_chunk else first_chunk]


def test_bm25_list_order_is_deterministic_under_ties(kbconfig):
    """bm25 ties are common; the rank is what RRF consumes, so repeated calls
    must return the same order."""
    _cfg, conn = build(kbconfig)
    terms = ["calibration", "torque"]
    first = recall.bm25_list(conn, terms, 20)
    for _ in range(3):
        assert recall.bm25_list(conn, terms, 20) == first
    scored = conn.execute(
        "SELECT c.file_id, bm25(chunks_fts) AS score FROM chunks_fts "
        "JOIN chunks c ON c.id = chunks_fts.rowid WHERE chunks_fts MATCH ? "
        "ORDER BY score ASC, c.file_id ASC", (recall.fts_query(terms),)).fetchall()
    scores = [round(s, 9) for _fid, s in scored]
    assert len(scores) > len(set(scores)), "fixture must actually produce ties"
    # Inside one tie band the file_ids must ascend -- that is the tiebreak.
    band = {}
    for fid, score in scored:
        band.setdefault(round(score, 9), []).append(fid)
    for ids in band.values():
        assert ids == sorted(ids)


def test_graph_list_reaches_two_hops(kbconfig):
    _cfg, conn = build(kbconfig)
    seed = conn.execute(
        "SELECT id FROM files WHERE path LIKE '%fact_00.md'").fetchone()[0]
    got = recall.graph_list(conn, [seed], 2, 12)
    meta = recall.file_meta(conn, got)
    reached = {os.path.basename(meta[i]["path"]) for i in got}
    assert "fact_02.md" in reached
    assert "fact_00.md" not in reached


def test_graph_list_respects_hop_limit(kbconfig):
    _cfg, conn = build(kbconfig)
    seed = conn.execute(
        "SELECT id FROM files WHERE path LIKE '%fact_00.md'").fetchone()[0]
    got = recall.graph_list(conn, [seed], 1, 12)
    meta = recall.file_meta(conn, got)
    reached = {os.path.basename(meta[i]["path"]) for i in got}
    assert "fact_03.md" not in reached


def test_graph_list_is_undirected(kbconfig):
    """fact_19 links TO fact_00 and fact_00 never links back, so an undirected
    walk reaches it at one hop while a directed one never would."""
    _cfg, conn = build(kbconfig)
    seed = conn.execute(
        "SELECT id FROM files WHERE path LIKE '%fact_00.md'").fetchone()[0]
    got = recall.graph_list(conn, [seed], 1, 12)
    meta = recall.file_meta(conn, got)
    reached = {os.path.basename(meta[i]["path"]) for i in got}
    assert "fact_19.md" in reached
    assert "fact_01.md" in reached


def test_graph_list_obeys_the_cap_and_drops_seeds(kbconfig):
    _cfg, conn = build(kbconfig)
    seeds = [r[0] for r in conn.execute(
        "SELECT id FROM files WHERE path LIKE '%fact_0%.md' ORDER BY path").fetchall()]
    got = recall.graph_list(conn, seeds, 2, 12)
    assert len(got) <= 12
    assert not set(got) & set(seeds)


def test_graph_list_does_not_traverse_or_return_index_files(kbconfig):
    """Controller ruling: MEMORY.md / ARCHIVE.md / RULES.md / ANSWERS.md are link
    hubs. A walk must neither pass THROUGH one nor return one, or every file in a
    store becomes two hops from every other file."""
    _cfg, conn = build(kbconfig)

    def fid(name):
        return conn.execute("SELECT id FROM files WHERE path LIKE ?",
                            ("%" + name,)).fetchone()[0]

    fact_a, fact_b = fid("orphan_fact.md"), fid("dup_b.md")
    memory = fid("MEMORY.md")
    assert conn.execute("SELECT type FROM files WHERE id = ?",
                        (memory,)).fetchone()[0] == "index"
    # Plant the two edges of the hub path explicitly: fact_a -> MEMORY -> fact_b.
    conn.execute("INSERT INTO links (src_file_id, dst_file_id, dst_raw, kind, line) "
                 "VALUES (?, ?, 'MEMORY', 'wikilink', 1)", (fact_a, memory))
    conn.execute("INSERT INTO links (src_file_id, dst_file_id, dst_raw, kind, line) "
                 "VALUES (?, ?, 'dup_b', 'wikilink', 2)", (memory, fact_b))
    conn.commit()

    got = recall.graph_list(conn, [fact_a], 2, 12)
    assert memory not in got
    assert fact_b not in got
    meta = recall.file_meta(conn, got)
    assert not [i for i in got if meta[i]["type"] in ("index", "answers")]

    # A hub used as a seed expands to nothing rather than to the whole store.
    assert recall.graph_list(conn, [memory], 2, 12) == []


def test_graph_list_with_no_seeds_is_empty(kbconfig):
    _cfg, conn = build(kbconfig)
    assert recall.graph_list(conn, [], 2, 12) == []
    assert recall.graph_list(conn, [None], 2, 12) == []


def test_semantic_list_is_empty_without_vectors(kbconfig):
    cfg, conn = build(kbconfig)
    assert recall.semantic_list(conn, cfg, "widget calibration", 12) == []


def test_semantic_list_is_empty_without_an_embedder(kbconfig):
    """Controller ruling 2: vectors present but no embedder still yields []."""
    cfg, conn = build(kbconfig)
    _plant_vectors(conn, cfg)
    assert recall.semantic_list(conn, cfg, "widget calibration", 12,
                                embedder=None) == []


def test_semantic_list_ranks_by_cosine_and_honours_the_floor(kbconfig):
    np = pytest.importorskip("numpy")
    cfg, conn = build(kbconfig)
    hot_chunk, cold_chunk, hot_file, cold_file = _plant_vectors(conn, cfg)
    dim = cfg["index"]["embed_dim"]
    query = np.zeros(dim, dtype="float32")
    query[0] = 1.0
    got = recall.semantic_list(conn, cfg, "anything", 12,
                               embedder=StubEmbedder(query))
    assert got == [(hot_file, hot_chunk)]
    assert cold_file not in [g[0] for g in got]
    assert cold_chunk not in [g[1] for g in got]


def test_semantic_list_order_is_deterministic_under_ties(kbconfig):
    """Two identical vectors on two files tie exactly; the stable sort over a
    chunk_id-ordered fetch must break that tie the same way every call."""
    np = pytest.importorskip("numpy")
    cfg, conn = build(kbconfig)
    dim = cfg["index"]["embed_dim"]
    vec = np.zeros(dim, dtype="float32")
    vec[0] = 1.0
    rows = conn.execute(
        "SELECT c.id, c.file_id FROM chunks c JOIN files f ON f.id = c.file_id "
        "WHERE f.path LIKE '%fact_07.md' OR f.path LIKE '%fact_08.md'").fetchall()
    assert len(rows) == 2
    for cid, _fid in rows:
        conn.execute("INSERT OR REPLACE INTO vectors (chunk_id, vec) VALUES (?, ?)",
                     (cid, index.pack_vector(vec)))
    conn.commit()
    got = recall.semantic_list(conn, cfg, "anything", 12, embedder=StubEmbedder(vec))
    assert len(got) == 2
    assert [g[1] for g in got] == sorted(g[1] for g in got)
    for _ in range(3):
        assert recall.semantic_list(conn, cfg, "anything", 12,
                                    embedder=StubEmbedder(vec)) == got


def test_semantic_list_is_one_row_per_file(kbconfig):
    np = pytest.importorskip("numpy")
    cfg, conn = build(kbconfig)
    dim = cfg["index"]["embed_dim"]
    vec = np.zeros(dim, dtype="float32")
    vec[0] = 1.0
    # Every fixture file is short enough to be a single chunk, so plant a second
    # chunk on one of them: the rollup only matters for a multi-chunk file.
    file_id, first_chunk = conn.execute(
        "SELECT c.file_id, c.id FROM chunks c JOIN files f ON f.id = c.file_id "
        "WHERE f.path LIKE '%fact_05.md'").fetchone()
    conn.execute(
        "INSERT INTO chunks (file_id, ordinal, heading, line_start, word_count, text) "
        "VALUES (?, 99, 'Second', 1, 3, 'a second chunk')", (file_id,))
    ids = [first_chunk, conn.execute("SELECT last_insert_rowid()").fetchone()[0]]
    for cid in ids[:2]:
        conn.execute("INSERT OR REPLACE INTO vectors (chunk_id, vec) VALUES (?, ?)",
                     (cid, index.pack_vector(vec)))
    conn.commit()
    got = recall.semantic_list(conn, cfg, "anything", 12,
                               embedder=StubEmbedder(vec))
    assert [g[0] for g in got] == [file_id]


def _plant_vectors(conn, cfg):
    """Two vectors: one identical to the probe query, one orthogonal to it."""
    np = pytest.importorskip("numpy")
    dim = cfg["index"]["embed_dim"]
    hot = np.zeros(dim, dtype="float32")
    hot[0] = 1.0
    cold = np.zeros(dim, dtype="float32")
    cold[1] = 1.0
    rows = []
    for name in ("fact_00.md", "fact_01.md"):
        rows.append(conn.execute(
            "SELECT c.id, c.file_id FROM chunks c JOIN files f ON f.id = c.file_id "
            "WHERE f.path LIKE ? ORDER BY c.ordinal LIMIT 1",
            ("%" + name,)).fetchone())
    assert all(rows) and rows[0][1] != rows[1][1]
    conn.execute("INSERT OR REPLACE INTO vectors (chunk_id, vec) VALUES (?, ?)",
                 (rows[0][0], index.pack_vector(hot)))
    conn.execute("INSERT OR REPLACE INTO vectors (chunk_id, vec) VALUES (?, ?)",
                 (rows[1][0], index.pack_vector(cold)))
    conn.commit()
    return rows[0][0], rows[1][0], rows[0][1], rows[1][1]


@pytest.mark.slow
def test_semantic_list_with_the_real_embedder_finds_the_planted_topic(kbconfig):
    """The first exercise of Embedder.embed_query anywhere in the suite: it must
    produce a vector that dots against the stored document vectors, and the
    query has to land on the file whose wording is unlike every other file."""
    cfg = config.load_config(env=kbconfig[1])
    cfg["index"]["embed_cache_dir"] = os.path.expanduser("~/.cache/kb/models")
    embedder = index.load_embedder(cfg)
    if embedder is None:
        pytest.skip("fastembed or the model files are not available")
    conn = index.connect(cfg)
    index.refresh(conn, cfg, embedder=embedder)
    got = recall.semantic_list(conn, cfg, "where does the zebrafish protocol live",
                               12, embedder=embedder)
    assert got
    meta = recall.file_meta(conn, [g[0] for g in got])
    paths = [os.path.basename(meta[g[0]]["path"]) for g in got]
    assert "fact_03.md" in paths


def test_file_meta_returns_the_columns_the_emitter_needs(kbconfig):
    _cfg, conn = build(kbconfig)
    fid = conn.execute(
        "SELECT id FROM files WHERE path LIKE '%fact_03.md'").fetchone()[0]
    meta = recall.file_meta(conn, [fid, fid, -1])
    assert -1 not in meta
    for key in ("path", "store", "tier", "type", "title", "mtime", "modified",
                "last_verified"):
        assert key in meta[fid]
    assert meta[fid]["last_verified"] == "2026-08-01"
