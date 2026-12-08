import os
import sys

import pytest

from kb import config, index

np = pytest.importorskip("numpy")


class FakeEmbedder:
    """Stands in for the fastembed wrapper so the write path is testable
    without the model files. Returns unit vectors of the configured dim."""

    def __init__(self, dim):
        self.dim = dim
        self.calls = 0

    def embed_documents(self, texts):
        self.calls += 1
        mat = np.zeros((len(texts), self.dim), dtype=np.float32)
        for i in range(len(texts)):
            mat[i][i % self.dim] = 1.0
        return mat

    def embed_query(self, text):
        vec = np.zeros(self.dim, dtype=np.float32)
        vec[0] = 1.0
        return vec


def test_no_embed_leaves_vectors_empty(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    assert conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0] > 0


def test_missing_fastembed_is_survivable(kbconfig, monkeypatch):
    cfg = config.load_config(env=kbconfig[1])
    monkeypatch.setattr(index, "load_embedder",
                        lambda _cfg, _reasons=None, warnings=None: None)
    conn = index.connect(cfg)
    stats = index.refresh(conn, cfg)
    assert stats["chunks"] > 0
    assert conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] == 0
    assert index.get_meta(conn, "embed_model") is None


def test_missing_fastembed_reports_zero_vectors_and_one_warning(kbconfig, monkeypatch):
    """Controller ruling 3: no import, no vectors, exactly one warning, no error."""
    cfg = config.load_config(env=kbconfig[1])
    monkeypatch.setitem(sys.modules, "fastembed", None)  # `from fastembed import` -> ImportError
    assert index.load_embedder(cfg) is None
    conn = index.connect(cfg)
    stats = index.refresh(conn, cfg)
    assert stats["vectors"] == 0
    assert stats["errors"] == []
    hits = [w for w in stats["warnings"] if "fastembed" in w]
    assert len(hits) == 1, stats["warnings"]


def test_vectors_key_is_always_present(kbconfig):
    """stats['vectors'] exists even when nothing was embedded."""
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    assert index.refresh(conn, cfg, no_embed=True)["vectors"] == 0
    # Second pass: nothing new to embed either.
    assert index.refresh(conn, cfg, no_embed=True)["vectors"] == 0


def test_no_embed_records_the_configured_model(kbconfig):
    """Controller ruling 1: a --no-embed run stamps the model when meta is absent."""
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    assert index.get_meta(conn, "embed_model") == cfg["index"]["embed_model"]
    assert index.get_meta(conn, "embed_dim") == str(cfg["index"]["embed_dim"])


def test_model_change_triggers_rebuild(kbconfig):
    """Controller ruling 1: the stamped model is what makes a swap detectable."""
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)  # first pass always rebuilds
    assert index.refresh(conn, cfg, no_embed=True)["rebuilt"] is False
    cfg["index"]["embed_model"] = "BAAI/bge-base-en-v1.5"
    second = index.refresh(conn, cfg, no_embed=True)
    assert second["rebuilt"] is True
    assert index.get_meta(conn, "embed_model") == "BAAI/bge-base-en-v1.5"


def test_shared_embedder_is_reused_not_reloaded(kbconfig, monkeypatch):
    """Controller ruling 2: callers may hand refresh an already-loaded embedder."""
    cfg = config.load_config(env=kbconfig[1])
    monkeypatch.setattr(index, "load_embedder",
                        lambda _cfg, _reasons=None, warnings=None: pytest.fail(
                            "load_embedder must not be called"))
    fake = FakeEmbedder(cfg["index"]["embed_dim"])
    conn = index.connect(cfg)
    stats = index.refresh(conn, cfg, embedder=fake)
    n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    assert stats["vectors"] == n_chunks
    assert conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] == n_chunks
    assert fake.calls == 1
    assert index.get_meta(conn, "embed_model") == cfg["index"]["embed_model"]
    assert index.get_meta(conn, "embed_dim") == str(cfg["index"]["embed_dim"])


def test_embed_new_chunks_takes_an_explicit_embedder(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    ids = [r[0] for r in conn.execute("SELECT id FROM chunks ORDER BY id LIMIT 5")]
    fake = FakeEmbedder(cfg["index"]["embed_dim"])
    assert index.embed_new_chunks(conn, cfg, ids, embedder=fake) == 5
    assert conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] == 5
    assert index.embed_new_chunks(conn, cfg, [], embedder=fake) == 0


def test_backfill_after_a_no_embed_run(kbconfig):
    """The embedding pass covers every chunk with no vector row, not just the
    ones this run indexed."""
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    assert conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] == 0

    fake = FakeEmbedder(cfg["index"]["embed_dim"])
    stats = index.refresh(conn, cfg, embedder=fake)
    assert stats["reindexed"] == 0  # nothing on disk changed
    assert stats["vectors"] == n_chunks
    assert conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] == n_chunks

    # Third pass: the gap is closed, so nothing is re-embedded.
    assert index.refresh(conn, cfg, embedder=fake)["vectors"] == 0


def test_budget_defers_the_embedding_pass(kbconfig):
    """Controller ruling: the embedding backfill is NOT bounded by the budget, so
    a budgeted (hook-style) run skips it outright and the nightly unbudgeted run
    fills the gap."""
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    fake = FakeEmbedder(cfg["index"]["embed_dim"])

    stats = index.refresh(conn, cfg, budget=60, embedder=fake)
    assert stats["chunks"] > 0
    assert stats["partial"] is False  # 60s is ample for the fixture store
    assert stats["vectors"] == 0
    assert fake.calls == 0
    assert conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] == 0
    hits = [w for w in stats["warnings"] if "embedding deferred" in w]
    assert len(hits) == 1, stats["warnings"]

    n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    later = index.refresh(conn, cfg, embedder=fake)
    assert later["vectors"] == n_chunks
    assert conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] == n_chunks


def test_backfill_after_fastembed_arrives(kbconfig, monkeypatch):
    """Installing fastembed later must fill the gap the earlier run left."""
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    monkeypatch.setattr(index, "load_embedder",
                        lambda _cfg, _reasons=None, warnings=None: None)
    index.refresh(conn, cfg)
    n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    assert conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] == 0

    fake = FakeEmbedder(cfg["index"]["embed_dim"])
    monkeypatch.setattr(index, "load_embedder",
                        lambda _cfg, _reasons=None, warnings=None: fake)
    stats = index.refresh(conn, cfg)
    assert stats["vectors"] == n_chunks
    assert conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] == n_chunks
    assert index.get_meta(conn, "embed_model") == cfg["index"]["embed_model"]


def test_dim_mismatch_is_reported_not_raised_out_of_refresh(kbconfig):
    """A model wider than embed_dim would corrupt every later reshape. refresh
    turns it into stats, because the text pass is already committed."""
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    stats = index.refresh(conn, cfg, embedder=FakeEmbedder(768))
    assert stats["chunks"] > 0
    assert stats["vectors"] == 0
    assert stats["errors"] == ["embed"]
    assert any("embed_dim" in w for w in stats["warnings"]), stats["warnings"]
    assert conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] == 0


def test_dim_mismatch_raises_from_embed_new_chunks(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    ids = [r[0] for r in conn.execute("SELECT id FROM chunks ORDER BY id LIMIT 3")]
    with pytest.raises(ValueError):
        index.embed_new_chunks(conn, cfg, ids, embedder=FakeEmbedder(768))
    conn.rollback()
    assert conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] == 0


def test_pack_roundtrip_is_l2_normalized():
    raw = np.array([[3.0, 4.0]], dtype=np.float32)
    blob = index.pack_vector(raw[0] / np.linalg.norm(raw[0]))
    back = index.unpack_vectors([blob], 2)
    assert back.shape == (1, 2)
    assert abs(float(np.linalg.norm(back[0])) - 1.0) < 1e-5


def test_unpack_of_nothing_is_an_empty_matrix():
    mat = index.unpack_vectors([], 384)
    assert mat.shape == (0, 384)


@pytest.mark.slow
def test_real_embedder_writes_unit_vectors(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    # The fixture points embed_cache_dir at tmp_path so the fast tests never
    # touch the real HOME; the model files only exist in the real cache, and
    # this is the one test that wants them.
    cfg["index"]["embed_cache_dir"] = os.path.expanduser("~/.cache/kb/models")
    if index.load_embedder(cfg) is None:
        pytest.skip("fastembed or the model files are not available")
    conn = index.connect(cfg)
    index.refresh(conn, cfg)
    n_chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    blobs = [r[0] for r in conn.execute("SELECT vec FROM vectors")]
    assert len(blobs) == n_chunks
    mat = index.unpack_vectors(blobs, cfg["index"]["embed_dim"])
    assert np.allclose(np.linalg.norm(mat, axis=1), 1.0, atol=1e-4)
    assert index.get_meta(conn, "embed_model") == cfg["index"]["embed_model"]


# ------------------------------------------ int8 model on a CPU without VNNI ---
#
# fastembed maps BAAI/bge-small-en-v1.5 to an int8-quantised ONNX file. int8
# matmul only has a fast path on a CPU with VNNI; without it the same model runs
# roughly ten times slower than an fp32 one, which is the difference between a
# nightly build of minutes and one of hours. The CPU is cheap to look up, so it
# gets looked up and the operator gets told.
#
# The SHIPPED default is fp32 (sentence-transformers/all-MiniLM-L6-v2), so this
# warning cannot fire on a default config. Every test below that expects it
# therefore opts the config into the int8 model first -- QUANTISED_MODEL -- and
# the silence tests do the same, so they prove the other half of the condition
# rather than passing because the default is fp32 anyway.

QUANTISED_MODEL = "BAAI/bge-small-en-v1.5"

VNNI_CPUINFO = (
    "processor\t: 0\n"
    "model name\t: Fake Xeon\n"
    "flags\t\t: fpu vme avx2 avx512f avx512_vnni bmi2\n"
)
NO_VNNI_CPUINFO = (
    "processor\t: 0\n"
    "model name\t: AMD Ryzen 9 5950X 16-Core Processor\n"
    "flags\t\t: fpu vme avx2 bmi2 sse4_2\n"
)

EXPECTED_WARNING = (
    "embedding model 'BAAI/bge-small-en-v1.5' is int8-quantised and this CPU "
    "has no VNNI; expect ~3 chunks/s. Set index.embed_model back to the fp32 "
    'default "sentence-transformers/all-MiniLM-L6-v2" (measured ~150 chunks/s '
    "on a CPU without VNNI); the next "
    "'kb index' rebuilds vectors automatically."
)


def fake_cpuinfo(text):
    return lambda: text


def test_cpu_has_vnni_true_when_the_flag_is_present():
    assert index.cpu_has_vnni(fake_cpuinfo(VNNI_CPUINFO)) is True


def test_cpu_has_vnni_true_for_the_avx_vnni_spelling():
    text = NO_VNNI_CPUINFO.replace("bmi2", "avx_vnni bmi2")
    assert index.cpu_has_vnni(fake_cpuinfo(text)) is True


def test_cpu_has_vnni_false_when_the_flags_line_lacks_it():
    assert index.cpu_has_vnni(fake_cpuinfo(NO_VNNI_CPUINFO)) is False


def test_cpu_has_vnni_is_unknown_without_a_readable_cpuinfo():
    """Not Linux, or a container that hides it. Unknown must never warn."""
    assert index.cpu_has_vnni(fake_cpuinfo(None)) is None


def test_cpu_has_vnni_is_unknown_when_there_is_no_flags_line():
    assert index.cpu_has_vnni(fake_cpuinfo("processor\t: 0\n")) is None


def test_the_int8_opt_in_model_is_quantised():
    assert index.model_is_quantised(QUANTISED_MODEL) is True


def test_the_fp32_models_are_not_quantised():
    """The first of these is the shipped default."""
    assert index.model_is_quantised("sentence-transformers/all-MiniLM-L6-v2") is False
    assert index.model_is_quantised("BAAI/bge-small-en") is False


def test_the_shipped_default_model_is_fp32(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    assert cfg["index"]["embed_model"] == "sentence-transformers/all-MiniLM-L6-v2"
    assert cfg["index"]["embed_dim"] == 384
    assert index.model_is_quantised(cfg["index"]["embed_model"]) is False


def test_an_unknown_model_name_falls_back_to_the_name_heuristic():
    assert index.model_is_quantised("some-vendor/whatever-v1.5") is True
    assert index.model_is_quantised("some-vendor/whatever") is False


def test_quantisation_warning_fires_only_on_quantised_plus_no_vnni(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    cfg["index"]["embed_model"] = QUANTISED_MODEL
    assert index.quantisation_warning(cfg, fake_cpuinfo(NO_VNNI_CPUINFO)) == \
        EXPECTED_WARNING


def test_quantisation_warning_is_silent_when_the_cpu_has_vnni(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    cfg["index"]["embed_model"] = QUANTISED_MODEL
    assert index.quantisation_warning(cfg, fake_cpuinfo(VNNI_CPUINFO)) is None


def test_quantisation_warning_is_silent_for_an_fp32_model(kbconfig):
    """Including the shipped default, which is why it is checked unmodified."""
    cfg = config.load_config(env=kbconfig[1])
    assert index.quantisation_warning(cfg, fake_cpuinfo(NO_VNNI_CPUINFO)) is None
    cfg["index"]["embed_model"] = "BAAI/bge-small-en"
    assert index.quantisation_warning(cfg, fake_cpuinfo(NO_VNNI_CPUINFO)) is None


def test_quantisation_warning_is_silent_when_vnni_is_unknown(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    cfg["index"]["embed_model"] = QUANTISED_MODEL
    assert index.quantisation_warning(cfg, fake_cpuinfo(None)) is None


class _Fake384:
    """A loadable Embedder, so load_embedder reaches its post-load checks."""

    def __init__(self, _cfg):
        self._inner = FakeEmbedder(384)

    def embed_documents(self, texts):
        return self._inner.embed_documents(texts)

    def embed_query(self, text):
        return self._inner.embed_query(text)


def test_refresh_warns_once_and_on_stderr_without_verbose(kbconfig, monkeypatch,
                                                          capsys):
    """Classed as a failure-style warning, not a deferral: it prints unasked."""
    cfg = config.load_config(env=kbconfig[1])
    cfg["index"]["embed_model"] = QUANTISED_MODEL
    monkeypatch.setattr(index, "Embedder", _Fake384)
    monkeypatch.setattr(index, "read_cpuinfo", lambda: NO_VNNI_CPUINFO)
    conn = index.connect(cfg)
    stats = index.refresh(conn, cfg)
    hits = [w for w in stats["warnings"] if "no VNNI" in w]
    assert hits == [EXPECTED_WARNING], stats["warnings"]
    assert EXPECTED_WARNING in capsys.readouterr().err


def test_refresh_does_not_warn_on_a_vnni_cpu(kbconfig, monkeypatch, capsys):
    cfg = config.load_config(env=kbconfig[1])
    cfg["index"]["embed_model"] = QUANTISED_MODEL
    monkeypatch.setattr(index, "Embedder", _Fake384)
    monkeypatch.setattr(index, "read_cpuinfo", lambda: VNNI_CPUINFO)
    conn = index.connect(cfg)
    stats = index.refresh(conn, cfg)
    assert [w for w in stats["warnings"] if "VNNI" in w] == []
    assert "VNNI" not in capsys.readouterr().err


def test_the_vnni_warning_never_reaches_a_hook_run(kbconfig, monkeypatch, capsys):
    """silent=True is the prompt path. Nothing may land in the session there."""
    cfg = config.load_config(env=kbconfig[1])
    cfg["index"]["embed_model"] = QUANTISED_MODEL
    monkeypatch.setattr(index, "Embedder", _Fake384)
    monkeypatch.setattr(index, "read_cpuinfo", lambda: NO_VNNI_CPUINFO)
    conn = index.connect(cfg)
    index.refresh(conn, cfg, silent=True)
    out = capsys.readouterr()
    assert out.err == "" and out.out == ""


def test_status_reports_the_cpu_and_the_model_quantisation(kbconfig, monkeypatch):
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    conn.close()
    monkeypatch.setattr(index, "read_cpuinfo", lambda: NO_VNNI_CPUINFO)
    # The shipped default is fp32, so `no` is what a default config reports.
    assert "embed_model_quantised : no" in index.status_report(cfg)[1]
    cfg["index"]["embed_model"] = QUANTISED_MODEL
    code, text = index.status_report(cfg)
    assert code == 0
    assert "cpu_vnni        : no" in text
    assert "embed_model_quantised : yes" in text
    monkeypatch.setattr(index, "read_cpuinfo", lambda: VNNI_CPUINFO)
    assert "cpu_vnni        : yes" in index.status_report(cfg)[1]
    monkeypatch.setattr(index, "read_cpuinfo", lambda: None)
    assert "cpu_vnni        : unknown" in index.status_report(cfg)[1]
