"""kb consolidate: report mode, and --propose against a stubbed endpoint.

No test here touches the network. --propose is pointed at a stdlib HTTP server
running in a thread. The fast tests hand-write vectors into the index so the
cosine geometry is exact and fastembed is never needed; the slow ones use the
real embedder and skip themselves when its model files are absent.
"""

import glob as globmod
import hashlib
import http.server
import json
import os
import re
import subprocess
import sys
import threading

import pytest

from kb import config, consolidate, index

np = pytest.importorskip("numpy")


def run(env, *args):
    e = dict(os.environ)
    e.update(env)
    return subprocess.run([sys.executable, "-m", "kb"] + list(args),
                          capture_output=True, text=True, env=e)


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


class StubHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        payload = json.dumps({"choices": [
            {"message": {"content": "# Merged\n\nBoth facts, kept.\n"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_a):
        pass


class EmptyChoicesHandler(StubHandler):
    """A syntactically valid completion with an empty choices list. Seen from
    real endpoints under load; it must fail one pair, not the run."""

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        payload = json.dumps({"choices": []}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class ErrorHandler(StubHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.send_response(500)
        self.send_header("Content-Length", "0")
        self.end_headers()


def _serve(handler):
    srv = http.server.HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


@pytest.fixture
def stub_llm():
    srv = _serve(StubHandler)
    yield "http://127.0.0.1:%d/v1" % srv.server_address[1]
    srv.shutdown()


@pytest.fixture
def stub_llm_empty():
    srv = _serve(EmptyChoicesHandler)
    yield "http://127.0.0.1:%d/v1" % srv.server_address[1]
    srv.shutdown()


@pytest.fixture
def stub_llm_500():
    srv = _serve(ErrorHandler)
    yield "http://127.0.0.1:%d/v1" % srv.server_address[1]
    srv.shutdown()


def build_with_vectors(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    if index.load_embedder(cfg) is None:
        pytest.skip("fastembed or the model files are not available")
    index.refresh(conn, cfg)
    return cfg, conn


# --------------------------------------------------------------- fast rig ---

FACT = ("---\nname: %s\nmodified: 2026-08-01\n---\n\n# %s\n\n"
        "**last-verified: 2026-08-01**\n\n"
        "The NAS holds the canonical archive copy, and dedupe proves a match by "
        "size and sha256 before any delete.\n")


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


def plant_fake(tmp_path, extra_consolidate=()):
    """Two stores, no embedder. -> (roots dict, env).

    Store `-home-user-Fake` holds dup_a.md and dup_b.md; store
    `-home-user-Other` holds twin.md. Every one of those files, plus both
    MEMORY.md index files, is later given the SAME vector, so any pair the
    command reports that is not (dup_a, dup_b) is a filtering bug.
    """
    fake = os.path.join(str(tmp_path), "projects", "-home-user-Fake", "memory")
    other = os.path.join(str(tmp_path), "projects", "-home-user-Other", "memory")
    for root, names in ((fake, ("dup_a", "dup_b")), (other, ("twin",))):
        for name in names:
            write(os.path.join(root, name + ".md"), FACT % (name, name))
        write(os.path.join(root, "MEMORY.md"),
              "# Memory\n\n## Quick Reference\n"
              + "".join("- [[%s]] - fact\n" % n for n in names))
    cfg_path = os.path.join(str(tmp_path), "fake.toml")
    write(cfg_path, "\n".join([
        "[stores]",
        'roots = ["%s/projects/*/memory"]' % str(tmp_path),
        "[head]",
        'name = "None"',
        'path = "%s/nohead"' % str(tmp_path),
        'registry = "%s/nohead/registry.md"' % str(tmp_path),
        'references_glob = "%s/nohead/*.md"' % str(tmp_path),
        "[index]",
        'path = "%s/fake.sqlite"' % str(tmp_path),
        'lock_path = "%s/fake.lock"' % str(tmp_path),
        "[recall]",
        'recall_log = "%s/fake-log.tsv"' % str(tmp_path),
        "[consolidate]",
        'overlap_out = "%s/fake-overlap.tsv"' % str(tmp_path),
    ] + list(extra_consolidate)) + "\n")
    return {"fake": fake, "other": other,
            "overlap": os.path.join(str(tmp_path), "fake-overlap.tsv")}, \
        {"KB_CONFIG": cfg_path}


def index_fake(env, with_vectors=True):
    """Text-index the planted store, then hand-write identical unit vectors."""
    cfg = config.load_config(env=env)
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    if with_vectors:
        vec = np.zeros(cfg["index"]["embed_dim"], dtype=np.float32)
        vec[0] = 1.0
        blob = index.pack_vector(vec)
        for (cid,) in conn.execute("SELECT id FROM chunks").fetchall():
            conn.execute("INSERT OR REPLACE INTO vectors(chunk_id, vec) "
                         "VALUES(?, ?)", (cid, blob))
        index.set_meta(conn, "embed_model", cfg["index"]["embed_model"])
        index.set_meta(conn, "embed_dim", cfg["index"]["embed_dim"])
        conn.commit()
    return cfg, conn


# ------------------------------------------------------------ report mode ---

@pytest.mark.slow
def test_duplicate_pair_appears_above_threshold(kbconfig):
    cfg, conn = build_with_vectors(kbconfig)
    rows, mat = consolidate.file_vectors(conn, cfg)
    pairs = consolidate.pair_scores(rows, mat, 0.80)
    names = {(os.path.basename(a), os.path.basename(b)) for _s, a, b in pairs}
    assert ("dup_a.md", "dup_b.md") in names or ("dup_b.md", "dup_a.md") in names


@pytest.mark.slow
def test_index_basenames_are_excluded(kbconfig):
    cfg, conn = build_with_vectors(kbconfig)
    rows, _mat = consolidate.file_vectors(conn, cfg)
    assert not [r for r in rows
                if os.path.basename(r["path"]) in cfg["schema"]["index_basenames"]]


def test_overlap_holds_the_same_store_pair_only(tmp_path):
    roots, env = plant_fake(tmp_path)
    index_fake(env)
    got = run(env, "consolidate")
    assert got.returncode == 0, got.stderr
    rows = [ln.split("\t") for ln in
            open(roots["overlap"], encoding="utf-8").read().splitlines()]
    assert len(rows) == 1, rows
    score, a, b = rows[0]
    assert float(score) >= 0.80
    assert {os.path.basename(a), os.path.basename(b)} == {"dup_a.md", "dup_b.md"}


def test_dry_run_does_not_write_overlap(tmp_path):
    roots, env = plant_fake(tmp_path)
    index_fake(env)
    got = run(env, "consolidate", "--dry-run")
    assert got.returncode == 0, got.stderr
    assert "dup_a.md" in got.stdout
    assert not os.path.exists(roots["overlap"])


def test_store_filter_narrows_the_comparison(tmp_path):
    roots, env = plant_fake(tmp_path)
    index_fake(env)
    got = run(env, "consolidate", "--store", "Other")
    assert got.returncode == 0, got.stderr
    assert "1 file(s) compared, 0 pair(s)" in got.stdout
    assert open(roots["overlap"], encoding="utf-8").read() == ""


def test_store_matching_nothing_is_an_error(tmp_path):
    """It used to compare zero files, report '0 pair(s)' and exit 0, which
    reads as 'that store is clean'."""
    roots, env = plant_fake(tmp_path)
    index_fake(env)
    got = run(env, "consolidate", "--store", "no-such-store")
    assert got.returncode == 1, got.stdout + got.stderr
    assert "no store matches 'no-such-store'" in got.stderr
    assert "known stores: -home-user-Fake, -home-user-Other" in got.stderr
    assert not os.path.exists(roots["overlap"])


def test_store_value_strips_one_leading_dash_when_the_raw_form_misses(tmp_path):
    roots, env = plant_fake(tmp_path)
    index_fake(env)
    got = run(env, "consolidate", "--store=--home-user-Other")
    assert got.returncode == 0, got.stderr
    assert "1 file(s) compared" in got.stdout


def test_no_vectors_reports_zero_pairs_and_exits_0(tmp_path):
    roots, env = plant_fake(tmp_path)
    index_fake(env, with_vectors=False)
    got = run(env, "consolidate")
    assert got.returncode == 0, got.stderr
    assert "0 pair(s)" in got.stdout
    assert "without vectors" in got.stdout


def test_zero_files_compared_writes_a_marker_not_an_empty_file(tmp_path):
    """An empty overlap.tsv is indistinguishable from a clean corpus, so a run
    that compared NOTHING must say so in the file itself; kb lint turns that
    first line into a skip note instead of reporting fresh-and-clean."""
    roots, env = plant_fake(tmp_path)
    index_fake(env, with_vectors=False)
    got = run(env, "consolidate")
    assert got.returncode == 0, got.stderr
    text = open(roots["overlap"], encoding="utf-8").read()
    first = text.splitlines()[0]
    assert re.match(r"^# 0 files compared, [1-9]\d* without vectors$", first), text
    assert len(text.splitlines()) == 1, text


def test_a_real_comparison_writes_no_marker_line(tmp_path):
    """The marker is only for the never-computed case. A run that did compare
    files writes the plain score/path/path rows and nothing else."""
    roots, env = plant_fake(tmp_path)
    index_fake(env)
    got = run(env, "consolidate")
    assert got.returncode == 0, got.stderr
    text = open(roots["overlap"], encoding="utf-8").read()
    assert not text.startswith("#"), text


# ----------------------------------------------------------- propose mode ---

def test_propose_without_llm_url_exits_2(kbconfig, tmp_path):
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    got = run(kbconfig[1], "consolidate", "--propose")
    assert got.returncode == 2
    assert "report-only" in got.stdout + got.stderr
    assert not os.path.exists(os.path.join(
        str(tmp_path), "projects", "-home-user-Demo", "memory", ".proposals"))


def test_a_proposals_dir_outside_the_store_is_refused(tmp_path, stub_llm):
    """The proposals directory name is the only attacker-controlled component
    that reaches the target path, so that is what drives the escape."""
    _roots, env = plant_fake(tmp_path, ['proposals_dirname = "../../.."'])
    index_fake(env)
    env = dict(env, KB_LLM_URL=stub_llm, KB_LLM_MODEL="stub-model")
    got = run(env, "consolidate", "--propose")
    assert got.returncode == 1, got.stdout + got.stderr
    assert "escapes" in got.stdout + got.stderr
    assert not globmod.glob(os.path.join(str(tmp_path), "**", "*dup_a__dup_b*"),
                            recursive=True)


def test_endpoint_failure_counts_as_failed_and_exits_1(tmp_path, stub_llm_500):
    roots, env = plant_fake(tmp_path)
    index_fake(env)
    env = dict(env, KB_LLM_URL=stub_llm_500, KB_LLM_MODEL="stub-model")
    before = {n: sha(os.path.join(roots["fake"], n))
              for n in ("dup_a.md", "dup_b.md")}
    got = run(env, "consolidate", "--propose")
    assert got.returncode == 1, got.stdout + got.stderr
    assert "0 proposal(s) written, 1 failed" in got.stdout
    assert not os.path.exists(os.path.join(roots["fake"], ".proposals"))
    assert before == {n: sha(os.path.join(roots["fake"], n))
                      for n in ("dup_a.md", "dup_b.md")}


def test_empty_choices_fails_the_pair_and_keeps_going(tmp_path, stub_llm_empty):
    """A 200 with choices == [] used to be an uncaught IndexError, which
    abandoned every remaining pair. Three pairs, three failures, one summary."""
    roots, env = plant_fake(tmp_path)
    write(os.path.join(roots["fake"], "dup_c.md"), FACT % ("dup_c", "dup_c"))
    index_fake(env)
    env = dict(env, KB_LLM_URL=stub_llm_empty, KB_LLM_MODEL="stub-model")
    got = run(env, "consolidate", "--propose")
    assert got.returncode == 1, got.stdout + got.stderr
    assert "Traceback" not in got.stderr
    assert got.stderr.count("no choices[0].message.content") == 3
    assert "0 proposal(s) written, 3 failed" in got.stdout
    assert not os.path.exists(os.path.join(roots["fake"], ".proposals"))


def test_propose_writes_under_proposals_and_leaves_originals(tmp_path, stub_llm):
    roots, env = plant_fake(tmp_path)
    index_fake(env)
    env = dict(env, KB_LLM_URL=stub_llm, KB_LLM_MODEL="stub-model")
    before = {n: sha(os.path.join(roots["fake"], n))
              for n in ("dup_a.md", "dup_b.md")}
    got = run(env, "consolidate", "--propose", "--max-pairs", "1")
    assert got.returncode == 0, got.stdout + got.stderr
    made = os.listdir(os.path.join(roots["fake"], ".proposals"))
    assert len(made) == 1
    body = open(os.path.join(roots["fake"], ".proposals", made[0]),
                encoding="utf-8").read()
    assert "source A:" in body and "Both facts, kept." in body
    assert before == {n: sha(os.path.join(roots["fake"], n))
                      for n in ("dup_a.md", "dup_b.md")}
    run(env, "consolidate", "--propose", "--max-pairs", "1")
    made2 = sorted(os.listdir(os.path.join(roots["fake"], ".proposals")))
    assert len(made2) == 2
    assert any(n.endswith("-2.md") for n in made2)


@pytest.mark.slow
def test_propose_writes_a_file_and_leaves_originals_untouched(kbconfig, stub_llm, tmp_path):
    cfg, conn = build_with_vectors(kbconfig)
    root = os.path.join(str(tmp_path), "projects", "-home-user-Demo", "memory")
    before = {n: sha(os.path.join(root, n)) for n in ("dup_a.md", "dup_b.md")}
    env = dict(kbconfig[1])
    env["KB_LLM_URL"] = stub_llm
    env["KB_LLM_MODEL"] = "stub-model"
    got = run(env, "consolidate", "--propose", "--max-pairs", "1")
    assert got.returncode == 0, got.stderr
    made = os.listdir(os.path.join(root, ".proposals"))
    assert len(made) == 1
    after = {n: sha(os.path.join(root, n)) for n in ("dup_a.md", "dup_b.md")}
    assert before == after
    run(env, "consolidate", "--propose", "--max-pairs", "1")
    made2 = sorted(os.listdir(os.path.join(root, ".proposals")))
    assert len(made2) == 2
    assert any(n.endswith("-2.md") for n in made2)


def test_max_pairs_zero_proposes_nothing(tmp_path, stub_llm):
    """`--max-pairs 0` used to fall through to consolidate.max_pairs and
    generate ten proposals."""
    roots, env = plant_fake(tmp_path)
    index_fake(env)
    env = dict(env, KB_LLM_URL=stub_llm, KB_LLM_MODEL="stub-model")
    got = run(env, "consolidate", "--propose", "--max-pairs", "0")
    assert got.returncode == 0, got.stdout + got.stderr
    assert "0 proposal(s) written, 0 failed" in got.stdout
    assert not os.path.exists(os.path.join(roots["fake"], ".proposals"))


def test_per_pair_failures_go_to_stderr_not_stdout(tmp_path, stub_llm_500):
    """stdout is the report: what was written, and the summary. A pair that
    failed is diagnostics, so a shell pipeline reading stdout is not fed a
    'failed' line it will mistake for a proposal path."""
    _roots, env = plant_fake(tmp_path)
    index_fake(env)
    env = dict(env, KB_LLM_URL=stub_llm_500, KB_LLM_MODEL="stub-model")
    got = run(env, "consolidate", "--propose")
    assert got.returncode == 1, got.stdout + got.stderr
    assert got.stdout.strip() == "kb consolidate: 0 proposal(s) written, 1 failed"
    assert got.stderr.count("failed ") == 1, got.stderr
    assert "dup_a.md" in got.stderr


def test_over_size_skip_lines_go_to_stderr_not_stdout(tmp_path, stub_llm):
    _roots, env = plant_fake(tmp_path, ["max_source_chars = 10"])
    index_fake(env)
    env = dict(env, KB_LLM_URL=stub_llm, KB_LLM_MODEL="stub-model")
    got = run(env, "consolidate", "--propose")
    assert got.returncode == 0, got.stdout + got.stderr
    assert "over max_source_chars" in got.stderr
    assert "over max_source_chars" not in got.stdout
    assert got.stdout.strip() == "kb consolidate: 0 proposal(s) written, 0 failed"
