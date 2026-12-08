"""stores.report_exclude: hygiene reports skip named stores.

Reuses conftest's fact()/w() and the plant_fake/index_fake patterns from
test_consolidate.py. The lint rig plants two structurally identical stores
(one excluded, one not); the consolidate rig plants two stores with identical
hand-written vectors so no embedder is needed.

Key types: report_exclude holds store LABELS (str), compared for exact
equality against the `store` column of the `files` table (str).
"""

import os
import subprocess
import sys

import pytest

from kb import config, index, lint

np = pytest.importorskip("numpy")

from conftest import fact, w


def run(env, *args):
    e = dict(os.environ)
    e.update(env)
    return subprocess.run([sys.executable, "-m", "kb"] + list(args),
                          capture_output=True, text=True, env=e)


# ---------------------------------------------------------- lint rig --------

@pytest.fixture
def excl_stores(tmp_path):
    """Two structurally identical stores: `excl` (in report_exclude) and
    `keep` (not). Each carries an orphan fact (ORPHAN, not linked from its
    MEMORY.md) and an undated fact (NODATE), so any finding from `excl` is a
    leak, and the ORPHAN in `keep` proves the check still runs on the
    non-excluded store.

    -> (cfg_path, env, {label: root})."""
    excl = os.path.join(str(tmp_path), "proj", "excl", "memory")
    keep = os.path.join(str(tmp_path), "proj", "keep", "memory")
    for root in (excl, keep):
        w(os.path.join(root, "orphan.md"),
          fact("orphan", "Orphan", "Nothing links here at all."))
        w(os.path.join(root, "undated.md"),
          fact("undated", "Undated", "No last-verified line.", last_verified=None))
        w(os.path.join(root, "MEMORY.md"),
          "# Memory\n\n## Quick Reference\n- [[undated]] - undated\n")
    cfg = os.path.join(str(tmp_path), "excl.toml")
    w(cfg, "\n".join([
        "[stores]",
        'roots = ["%s/proj/*/memory"]' % str(tmp_path),
        'report_exclude = ["excl"]',
        "[head]",
        'name = "None"',
        'path = "%s/nohead"' % str(tmp_path),
        'registry = "%s/nohead/registry.md"' % str(tmp_path),
        'references_glob = "%s/nohead/*.md"' % str(tmp_path),
        "[index]",
        'path = "%s/excl.sqlite"' % str(tmp_path),
        'lock_path = "%s/excl.lock"' % str(tmp_path),
        "[recall]",
        'recall_log = "%s/excl-log.tsv"' % str(tmp_path),
        "[consolidate]",
        'overlap_out = "%s/excl-overlap.tsv"' % str(tmp_path),
        "",
    ]))
    return cfg, {"KB_CONFIG": cfg}, {"excl": excl, "keep": keep}


def test_excluded_store_yields_zero_findings_other_kept(excl_stores):
    cfg = config.load_config(env=excl_stores[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    found = lint.run_lint(conn, cfg)
    # Nothing of any class for the excluded store.
    assert not [f for f in found if f.store == "excl"], found
    # The second store still yields its ORPHAN ...
    assert [f for f in found
            if f.cls == "ORPHAN" and f.store == "keep"
            and f.path.endswith("orphan.md")]
    # ... and its undated fact still fires NODATE.
    assert [f for f in found
            if f.cls == "NODATE" and f.store == "keep"
            and f.path.endswith("undated.md")]


def test_overlap_line_with_excluded_path_is_not_reported(excl_stores):
    """A line with one path in an excluded store is dropped; a line between
    two non-excluded files is reported."""
    cfg = config.load_config(env=excl_stores[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    excl_orphan = conn.execute(
        "SELECT path FROM files WHERE store='excl' AND path LIKE '%orphan.md'"
    ).fetchone()[0]
    keep_a = conn.execute(
        "SELECT path FROM files WHERE store='keep' AND path LIKE '%orphan.md'"
    ).fetchone()[0]
    keep_b = conn.execute(
        "SELECT path FROM files WHERE store='keep' AND path LIKE '%undated.md'"
    ).fetchone()[0]
    with open(cfg["consolidate"]["overlap_out"], "w", encoding="utf-8") as fh:
        fh.write("0.9412\t%s\t%s\n" % (excl_orphan, keep_a))  # excluded path
        fh.write("0.9100\t%s\t%s\n" % (keep_a, keep_b))        # both non-excluded
    got = [f for f in lint.check_overlap(conn, cfg) if f.cls == "OVERLAP"]
    assert len(got) == 1, got
    assert got[0].path == keep_a


# ------------------------------------------------------ consolidate rig ----

FACT = ("---\nname: %s\nmodified: 2026-08-01\n---\n\n# %s\n\n"
        "**last-verified: 2026-08-01**\n\n"
        "The NAS holds the canonical archive copy, and dedupe proves a match by "
        "size and sha256 before any delete.\n")


def _plant(tmp_path, exclude=()):
    """Store `fake` holds dup_a.md and dup_b.md; store `other` holds twin.md.
    Every file is later given the SAME hand-written vector. `exclude` is the
    report_exclude list. -> (roots dict, env)."""
    fake = os.path.join(str(tmp_path), "projects", "fake", "memory")
    other = os.path.join(str(tmp_path), "projects", "other", "memory")
    for root, names in ((fake, ("dup_a", "dup_b")), (other, ("twin",))):
        for name in names:
            w(os.path.join(root, name + ".md"), FACT % (name, name))
        w(os.path.join(root, "MEMORY.md"),
          "# Memory\n\n## Quick Reference\n"
          + "".join("- [[%s]] - fact\n" % n for n in names))
    cfg_path = os.path.join(str(tmp_path), "cfg.toml")
    w(cfg_path, "\n".join([
        "[stores]",
        'roots = ["%s/projects/*/memory"]' % str(tmp_path),
        "report_exclude = [%s]" % ", ".join('"%s"' % e for e in exclude),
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
        "",
    ]))
    return {"fake": fake, "other": other,
            "overlap": os.path.join(str(tmp_path), "fake-overlap.tsv")}, \
        {"KB_CONFIG": cfg_path}


def _index_vectors(env):
    """Text-index the planted store, then hand-write identical unit vectors."""
    cfg = config.load_config(env=env)
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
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


def test_excluded_store_pair_is_not_compared(tmp_path):
    roots, env = _plant(tmp_path, exclude=("fake",))
    _index_vectors(env)
    got = run(env, "consolidate")
    assert got.returncode == 0, got.stderr
    assert "0 pair(s)" in got.stdout
    # The excluded store's pair is absent from the report.
    assert open(roots["overlap"], encoding="utf-8").read() == ""


def test_non_excluded_store_pair_is_compared(tmp_path):
    roots, env = _plant(tmp_path, exclude=())
    _index_vectors(env)
    got = run(env, "consolidate")
    assert got.returncode == 0, got.stderr
    rows = [ln.split("\t") for ln in
            open(roots["overlap"], encoding="utf-8").read().splitlines() if ln]
    assert len(rows) == 1, rows
    assert {os.path.basename(rows[0][1]), os.path.basename(rows[0][2])} \
        == {"dup_a.md", "dup_b.md"}


def test_store_argument_naming_an_excluded_store_gets_no_rows(tmp_path):
    """Exclusion wins: an explicit --store naming an excluded store still
    yields no rows."""
    roots, env = _plant(tmp_path, exclude=("fake",))
    _index_vectors(env)
    got = run(env, "consolidate", "--store", "fake")
    assert got.returncode == 0, got.stderr
    assert "0 file(s) compared" in got.stdout
    assert open(roots["overlap"], encoding="utf-8").read() == ""


# ------------------------------------------------------- default config -----

def test_default_report_exclude_is_empty_and_unchanged(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    assert cfg["stores"]["report_exclude"] == []
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    # Behaviour unchanged: the fixture's planted orphan still fires.
    got = [f for f in lint.run_lint(conn, cfg) if f.cls == "ORPHAN"]
    assert [f for f in got if f.path.endswith("orphan_fact.md")]
