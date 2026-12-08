"""Spec 6.3 performance gates on a synthetic 4,000 file store. Slow-marked.

The three gates are the spec's, at the spec's numbers:

  * a cold build of 4,000 files completes, and its wall time is reported;
  * an incremental refresh after touching 10 of those files is under 5.0s;
  * warm recall on the built store has a median under 1.0s and still honours
    the byte cap.

Two deliberate choices about embeddings, both measured rather than assumed:

  1. The builds run `no_embed=True`. Embedding is ~0.26s per chunk on this box
     (2,000 chunks measured at 520s), and the 4,000 file corpus makes 16,091
     chunks -- an embedded cold build is over an hour, which is not a test.
     The text pass is what the spec's build and refresh gates are about.
  2. The embedder is still loaded ONCE, before the timed recall loop, and passed
     into build_block, so the semantic slot is live inside the measurement
     rather than short-circuited -- and the test SKIPS rather than quietly
     measuring the text-only path when no embedder can be loaded. `_seed_vectors`
     fills the vectors table for every chunk for the same reason: with an empty
     table semantic_list returns before it ever embeds the query, and with a
     partly filled one the per-call scan is smaller than production's.
"""

import os
import statistics
import time

import pytest

from kb import config, index, recall

pytestmark = pytest.mark.slow

N_FILES = 4000
# Chunks embedded with the REAL model. Kept small on purpose (see note 1); the
# remaining chunks get synthetic unit vectors of the same width, so the scan the
# gate measures is the full-size one.
REAL_VECTORS = 64
QUERY = "calibration torque spindle throughput latency"


def _build(env):
    """Cold text-pass build of the store -> (cfg, conn, stats, seconds)."""
    cfg = config.load_config(env=env)
    conn = index.connect(cfg)
    t0 = time.time()
    stats = index.refresh(conn, cfg, no_embed=True)
    return cfg, conn, stats, time.time() - t0


def _seed_vectors(conn, cfg, embedder):
    """Fill the vectors table for EVERY chunk -> (real, synthetic) counts.

    The first REAL_VECTORS rows are genuine embeddings, so the query embed and
    the cosine arithmetic in the timed loop are the real thing. The rest are
    random unit vectors of the same width, written straight to the table:
    semantic_list reads EVERY vectors row on every call, so a partly filled
    table under-measures that scan by exactly the rows it is missing -- and
    filling all 16,091 with the real model costs ~70 minutes (docstring note 1).
    """
    np = pytest.importorskip("numpy")

    real_ids = [row[0] for row in conn.execute(
        "SELECT id FROM chunks ORDER BY id LIMIT ?", (REAL_VECTORS,))]
    real = index.embed_new_chunks(conn, cfg, real_ids, embedder=embedder)
    rest = [row[0] for row in conn.execute(
        "SELECT c.id FROM chunks c LEFT JOIN vectors v ON v.chunk_id = c.id "
        "WHERE v.chunk_id IS NULL ORDER BY c.id")]
    if rest:
        # L2-normalised, like every vector the real writer stores, so the dot
        # product is a cosine and the semantic_min_score floor behaves.
        rng = np.random.default_rng(20260827)
        mat = index._l2(rng.standard_normal((len(rest), cfg["index"]["embed_dim"]),
                                            dtype=np.float32))
        conn.executemany(
            "INSERT INTO vectors(chunk_id, vec) VALUES(?, ?)",
            [(cid, mat[i].astype("<f4").tobytes()) for i, cid in enumerate(rest)])
        conn.commit()
    return real, len(rest)


def test_cold_build_of_4000_files_reports_wall_time(big_store, capsys):
    _cfg_path, env, _root = big_store(N_FILES)
    _cfg, _conn, stats, elapsed = _build(env)
    assert stats["files"] >= N_FILES
    assert stats["chunks"] > 0
    assert stats["errors"] == []
    with capsys.disabled():
        print("\ncold build: %d files, %d chunks, %.1fs"
              % (stats["files"], stats["chunks"], elapsed))


def test_incremental_refresh_of_ten_touched_files_under_5s(big_store, capsys):
    _cfg_path, env, root = big_store(N_FILES)
    cfg, conn, _stats, _e = _build(env)
    for i in range(10):
        with open(os.path.join(root, "syn_%05d.md" % i), "a",
                  encoding="utf-8") as fh:
            fh.write("\nAn appended sentence about telemetry cadence.\n")
    t0 = time.time()
    stats = index.refresh(conn, cfg, no_embed=True)
    elapsed = time.time() - t0
    with capsys.disabled():
        print("\nincremental refresh: %d reindexed, %d skipped, %.2fs"
              % (stats["reindexed"], stats["skipped"], elapsed))
    # Exactly the touched files are rebuilt; the other 3,991 take the
    # size+mtime fast path without a hash. A number above 10 would mean the
    # fast path is broken, and the timing would be measuring the wrong thing.
    assert stats["reindexed"] == 10
    assert elapsed < 5.0


def test_warm_recall_median_under_1s_and_the_byte_cap_holds(big_store, capsys):
    _cfg_path, env, _root = big_store(N_FILES)
    cfg, conn, _stats, _e = _build(env)
    # index.load_embedder, not recall.get_embedder: the latter memoises one
    # Embedder (or one None) for the whole process, so a test that ran earlier
    # with a different embed_cache_dir would decide what this gate measures.
    embedder = index.load_embedder(cfg)
    if embedder is None:
        # Never measure the text-only path and call it the recall gate: with no
        # embedder semantic_list returns [] and a whole slot silently vanishes
        # from the timing. Same skip the other slow tests take.
        pytest.skip("fastembed or the model files are not available")
    real, synthetic = _seed_vectors(conn, cfg, embedder)
    assert real > 0
    assert real + synthetic == conn.execute(
        "SELECT COUNT(*) FROM chunks").fetchone()[0]
    max_bytes = cfg["recall"]["max_bytes"]
    # One warm-up: the gate is the WARM number, and the first call pays for
    # sqlite page cache and the FTS index that every later call reuses.
    recall.build_block(conn, cfg, QUERY, 8, max_bytes, embedder=embedder)
    times, sizes = [], []
    for _ in range(5):
        t0 = time.time()
        block, _logged, _explain = recall.build_block(
            conn, cfg, QUERY, 8, max_bytes, embedder=embedder)
        times.append(time.time() - t0)
        sizes.append(len(block.encode("utf-8")))
    median = statistics.median(times)
    with capsys.disabled():
        print("\nwarm recall: median %.3fs, max %.3fs, %d vectors scanned "
              "(%d real + %d synthetic), block %d bytes"
              % (median, max(times), real + synthetic, real, synthetic,
                 max(sizes)))
    assert median < 1.0
    assert max(sizes) <= max_bytes
