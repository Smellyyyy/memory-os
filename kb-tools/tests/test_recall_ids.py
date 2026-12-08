"""The fourth ranked list (recall.id_list): registry records whose id the
prompt names, and the record-per-chunk indexing they depend on.

The conftest `kbconfig` fixture globs only `*.md` under the head project's
references, so the fixture below extends `head.references_glob` to a list --
the live config shape corpus.discover accepts -- to admit the YAML registry
alongside the prose it sits next to.
"""

import os

import pytest

from kb import config, index, recall
from conftest import w

# Prose that mentions the record's words many times but never its id.
NOTES_MD = "\n".join([
    "# Box hardware notes",
    "",
    "The box fleet is documented here on purpose.",
    "box gpus box gpus box gpus box gpus",
    "box gpus box gpus box gpus box gpus",
    "box gpus box gpus box gpus box gpus",
    "box gpus box gpus box gpus box gpus",
    "box gpus box gpus box gpus box gpus",
    "box gpus box gpus box gpus box gpus",
    "box gpus box gpus box gpus box gpus",
])

# Three records, each ~20 words -- below chunk_min_words on its own. box-a
# carries a `gpus:` field line; box-n deliberately has none, so the box-a
# record is the file's highest-scoring match for a prompt that names it.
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


@pytest.fixture
def ontology_kbconfig(tmp_path):
    store = os.path.join(str(tmp_path), "projects", "-home-user-Demo", "memory")
    w(os.path.join(store, "notes.md"), NOTES_MD)
    w(os.path.join(store, "MEMORY.md"),
      "# Memory\n\n## Quick Reference\n- [[notes]] - box hardware notes\n")
    w(os.path.join(str(tmp_path), "Demo", "references", "ontology", "boxes.yaml"),
      BOXES_YAML)
    cfg = os.path.join(str(tmp_path), "ontology.toml")
    w(cfg, "\n".join([
        "[stores]",
        'roots = ["%s/projects/*/memory"]' % str(tmp_path),
        "[head]",
        'name = "Demo"',
        'path = "%s/Demo"' % str(tmp_path),
        # A list: the live config shape. The *.md pattern keeps the prose
        # registry files; the second pattern admits the YAML registry the
        # conftest fixture never would.
        'references_glob = ["%s/Demo/references/*.md", "%s/Demo/references/ontology/*.yaml"]'
        % (str(tmp_path), str(tmp_path)),
        "[index]",
        'path = "%s/ontology.sqlite"' % str(tmp_path),
        'lock_path = "%s/ontology.lock"' % str(tmp_path),
        "[recall]",
        'session_dir = "%s/ontology-sessions"' % str(tmp_path),
        'recall_log = "%s/ontology-recall-log.tsv"' % str(tmp_path),
        "[consolidate]",
        'overlap_out = "%s/ontology-overlap.tsv"' % str(tmp_path),
        "",
    ]))
    return cfg, {"KB_CONFIG": cfg}


def built(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    return cfg, conn


def test_index_uses_record_mode_for_yaml(ontology_kbconfig):
    """A .yaml file is chunked in record mode: after refresh the chunks table
    carries the box-a record as its own row, headed by its id."""
    _cfg, conn = built(ontology_kbconfig)
    row = conn.execute(
        "SELECT c.heading, c.text FROM chunks c JOIN files f ON f.id = c.file_id "
        "WHERE f.path LIKE '%boxes.yaml' AND c.heading = 'box-a'").fetchone()
    assert row is not None
    # The record is uncut: its own `gpus:` field line sits inside the chunk.
    assert "gpus:" in row[1]
    # The prose neighbour is still indexed like prose: one packed chunk, no
    # record headings, and the whole file is far short of the floor.
    n = conn.execute(
        "SELECT COUNT(*) FROM chunks c JOIN files f ON f.id = c.file_id "
        "WHERE f.path LIKE '%notes.md'").fetchone()[0]
    assert n == 1
    # All three records made it through as their own headings.
    heads = {r[0] for r in conn.execute(
        "SELECT c.heading FROM chunks c JOIN files f ON f.id = c.file_id "
        "WHERE f.path LIKE '%boxes.yaml'")}
    assert {"box-a", "box-n", "nas"} <= heads


def test_id_list_ranks_named_record(ontology_kbconfig):
    """A prompt that names a record id pulls that record's file to the front of
    the fourth list, keeping the named record's chunk; a prompt that names no
    record id names nothing."""
    _cfg, conn = built(ontology_kbconfig)
    got = recall.id_list(conn, "which gpus does box-a have", 8)
    assert got
    file_id, chunk_id = got[0]
    row = conn.execute(
        "SELECT f.path, c.heading FROM chunks c JOIN files f ON f.id = c.file_id "
        "WHERE c.id = ?", (chunk_id,)).fetchone()
    assert row[0].endswith("references/ontology/boxes.yaml")
    # The chunk kept for the file is the box-a record, not a neighbour's.
    assert row[1] == "box-a"
    assert recall.id_list(conn, "hello world", 8) == []


def test_named_record_outranks_prose(ontology_kbconfig):
    """Fusion: the record the prompt names beats the prose that merely mentions
    the words -- rank 1 on the id list, and the block's first pointer carries
    the record's snippet."""
    cfg, conn = built(ontology_kbconfig)
    block, _logged, explain = recall.build_block(
        conn, cfg, "which gpus does box-a have", 8, 1000,
        embedder=None)
    assert explain
    top = explain[0]
    assert top["path"].endswith("references/ontology/boxes.yaml")
    # ...vouched for by the id list (list index 3) at rank 1...
    assert top["ranks"].get(3) == 1
    # ...while the prose that mentions "gpus" and "box" the most often sits
    # behind it.
    paths = [row["path"] for row in explain]
    assert any(p.endswith("notes.md") for p in paths)
    # The block's first pointer line is the yaml file with the box-a snippet.
    lines = block.splitlines()
    assert lines[1].startswith("- %s" % top["path"])
    assert "box-a" in lines[1]


def test_followup_gate_lets_a_named_record_through(ontology_kbconfig):
    """The min_semantic followup gate: a file no cosine vouched for is still
    emitted when the id list named it -- the prompt names the record, so it is
    about the record even with no vectors at all."""
    cfg, conn = built(ontology_kbconfig)
    assert conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] == 0
    block, _logged, explain = recall.build_block(
        conn, cfg, "which gpus does box-a have", 8, 1000,
        embedder=None, min_semantic=0.30)
    assert explain
    assert explain[0]["path"].endswith("references/ontology/boxes.yaml")
    assert block


def test_config_has_id_weight(ontology_kbconfig):
    cfg = config.load_config(env=ontology_kbconfig[1])
    assert cfg["recall"]["rrf_weight_id"] == 3.0
    assert cfg["recall"]["id_candidates"] == 8
