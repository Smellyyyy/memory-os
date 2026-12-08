import datetime
import os
import random
import shutil
import subprocess
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# How far ahead of today the fixture's FRESH answer is dated. Any value that
# clears the fixture files' own mtimes works; 30 days is comfortably clear.
FRESH_DAYS = 30
# The fixture's STALE answer is dated well before the run, so it is always older
# than the mtime of fact_03.md, which build_store writes at run time.
STALE_DATE = "2026-07-01"


def fresh_date():
    """-> the fixture's fresh `last-verified`, computed at fixture-build time.

    Never a literal: a hard-coded future date silently turns into a past one and
    the freshness test would start passing for the wrong reason. Tests that need
    to assert against the value take the `answer_fresh_date` fixture below.
    """
    return (datetime.date.today() + datetime.timedelta(days=FRESH_DAYS)).isoformat()


def w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


def toml_text(lines):
    """Join fixture TOML lines. Backslashes become forward slashes: a Windows
    tmp_path inside a TOML basic string is otherwise read as escapes
    (`C:\\Users` -> Invalid hex value), and Python on Windows accepts C:/."""
    return "\n".join(lines).replace("\\", "/")


def fact(name, title, body, last_verified="2026-08-01", links=(), ftype=None):
    head = ["---", "name: %s" % title]
    if ftype:
        head += ["metadata:", "  type: %s" % ftype]
    head += ["modified: 2026-08-01", "---", ""]
    lines = head + ["# %s" % title, ""]
    if last_verified:
        lines.append("**last-verified: %s**" % last_verified)
        lines.append("")
    lines.append(body)
    lines.append("")
    for target in links:
        lines.append("See [[%s]] for more." % target)
    return "\n".join(lines) + "\n"


def build_store(root):
    """Plant the ~30 file fixture store described in spec 6.1."""
    os.makedirs(root, exist_ok=True)
    index_lines = []
    for i in range(20):
        name = "fact_%02d" % i
        nxt = "fact_%02d" % ((i + 1) % 20)
        body = "Topic %d covers widget calibration step %d and the torque table." % (i, i)
        if i == 3:
            body = ("The zebrafish protocol governs the sample handling lane. "
                    "It is unrelated in wording to every other file here.")
        w(os.path.join(root, name + ".md"),
          fact(name, "Fact %02d" % i, body, links=[nxt]))
        index_lines.append("- [[%s|Fact %02d]] - topic %d" % (name, i, i))

    w(os.path.join(root, "orphan_fact.md"),
      fact("orphan_fact", "Orphan Fact", "Nothing links here at all."))
    w(os.path.join(root, "undated_fact.md"),
      fact("undated_fact", "Undated Fact", "No last-verified line.", last_verified=None))
    index_lines.append("- [[undated_fact]] - undated")
    w(os.path.join(root, "dangler.md"),
      fact("dangler", "Dangler", "Points at [[missing-target]] which does not exist."))
    index_lines.append("- [[dangler]] - dangling case")

    dup = ("The Synology DS918plus NAS holds the canonical archive copy. "
           "Dedupe proves a match by size and sha256 before any delete. "
           "The archive path is fixed and the NAS is reached over ssh key auth.")
    w(os.path.join(root, "dup_a.md"), fact("dup_a", "Dup A", dup))
    w(os.path.join(root, "dup_b.md"), fact("dup_b", "Dup B", dup + " Nothing else."))
    index_lines.append("- [[dup_a]] - dup a")
    index_lines.append("- [[dup_b]] - dup b")

    w(os.path.join(root, "ANSWERS.md"), "\n".join([
        "# ANSWERS",
        "",
        "## Which fact covers widget calibration?",
        "last-verified: %s" % fresh_date(),
        "scope: widget, calibration, torque, table",
        "sources: [[fact_00]], [[fact_01]]",
        "",
        "Fact 00 and Fact 01 carry the calibration steps and the torque table.",
        "",
        "## Where does the zebrafish protocol live?",
        "last-verified: %s" % STALE_DATE,
        "scope: zebrafish, protocol, sample, handling",
        "sources: [[fact_03]]",
        "",
        "Fact 03 holds the zebrafish sample handling lane.",
        "",
        "## What is the archive path?",
        "last-verified: %s" % fresh_date(),
        "scope: archive, synology, dedupe, sha256",
        "sources: [[gone-forever]]",
        "",
        "The archive path is recorded in a file that no longer exists.",
        "",
        "## Undated question?",
        "scope: undated, question, placeholder, entry",
        "sources: [[fact_02]]",
        "",
        "This entry has no last-verified line at all.",
        "",
    ]))

    w(os.path.join(root, "MEMORY.md"),
      "# Project Memory\n\n## Quick Reference\n" + "\n".join(index_lines) +
      "\n\n## Pending\n- [[not-written-yet]] worth writing later\n")
    w(os.path.join(root, "ARCHIVE.md"), "# Archive\n\n- [[fact_00]] retired\n")
    w(os.path.join(root, "RULES.md"), "# Rules\n\n- Read before you write.\n")
    return root


@pytest.fixture
def bloat_stores(tmp_path):
    """Two single-file stores: one MEMORY.md over 16 KB, one with a 600 char
    index line. They live apart from the main fixture because a store holds only
    one MEMORY.md and the main fixture's must stay clean."""
    root = os.path.join(str(tmp_path), "bloat", "projects")
    big = os.path.join(root, "bloat-bytes", "memory")
    w(os.path.join(big, "MEMORY.md"),
      "# Memory\n\n" + ("- [[filler]] " + "x" * 100 + "\n") * 200)
    line = os.path.join(root, "bloat-line", "memory")
    w(os.path.join(line, "MEMORY.md"),
      "# Memory\n\n- [[longline]] " + "y" * 600 + "\n")
    cfg = os.path.join(str(tmp_path), "bloat.toml")
    w(cfg, toml_text([
        "[stores]",
        'roots = ["%s/*/memory"]' % root,
        "[head]",
        'name = "None"',
        'path = "%s/nohead"' % str(tmp_path),
        'registry = "%s/nohead/registry.md"' % str(tmp_path),
        'references_glob = "%s/nohead/*.md"' % str(tmp_path),
        "[index]",
        'path = "%s/bloat.sqlite"' % str(tmp_path),
        'lock_path = "%s/bloat.lock"' % str(tmp_path),
        "[recall]",
        'recall_log = "%s/bloat-log.tsv"' % str(tmp_path),
        # Not in the task brief's fixture. Added because lint's OVERLAP class
        # opens consolidate.overlap_out, and the default is the REAL
        # ~/.cache/kb/overlap.tsv -- no test may read outside tmp_path.
        "[consolidate]",
        'overlap_out = "%s/bloat-overlap.tsv"' % str(tmp_path),
        "",
    ]))
    return cfg, {"KB_CONFIG": cfg}


@pytest.fixture
def clean_store(tmp_path):
    """One store that produces NO lint finding of any class: two dated fact
    files, both linked from a small MEMORY.md, no ANSWERS.md, no dangling link,
    no recall log and no overlap.tsv. `kb lint --strict` must exit 0 on it."""
    root = os.path.join(str(tmp_path), "clean", "projects", "tidy", "memory")
    w(os.path.join(root, "alpha.md"),
      fact("alpha", "Alpha", "The alpha lane is documented here.", links=["beta"]))
    w(os.path.join(root, "beta.md"),
      fact("beta", "Beta", "The beta lane is documented here.", links=["alpha"]))
    w(os.path.join(root, "MEMORY.md"),
      "# Memory\n\n## Quick Reference\n- [[alpha]] - alpha\n- [[beta]] - beta\n")
    cfg = os.path.join(str(tmp_path), "clean.toml")
    w(cfg, toml_text([
        "[stores]",
        'roots = ["%s/clean/projects/*/memory"]' % str(tmp_path),
        "[head]",
        'name = "None"',
        'path = "%s/nohead"' % str(tmp_path),
        'registry = "%s/nohead/registry.md"' % str(tmp_path),
        'references_glob = "%s/nohead/*.md"' % str(tmp_path),
        "[index]",
        'path = "%s/clean.sqlite"' % str(tmp_path),
        'lock_path = "%s/clean.lock"' % str(tmp_path),
        "[recall]",
        'recall_log = "%s/clean-log.tsv"' % str(tmp_path),
        "[consolidate]",
        'overlap_out = "%s/clean-overlap.tsv"' % str(tmp_path),
        "",
    ]))
    return cfg, {"KB_CONFIG": cfg}


@pytest.fixture
def answer_fresh_date():
    """The `last-verified` build_store wrote on the fixture's fresh answers."""
    return fresh_date()


@pytest.fixture
def store(tmp_path):
    root = os.path.join(str(tmp_path), "projects", "-home-user-Demo", "memory")
    build_store(root)
    # Must be pruned by the default exclude globs.
    w(os.path.join(str(tmp_path), "projects",
                   "C--Users-x-AppData-Local-Temp-abc", "memory", "junk.md"),
      "# junk\n\nthrowaway widget calibration text\n")
    return root


@pytest.fixture
def kbconfig(tmp_path, store):
    """Write a fixture kb.toml and return (config_path, env dict)."""
    cfg = os.path.join(str(tmp_path), "kb.toml")
    w(cfg, toml_text([
        "[stores]",
        'roots = ["%s/projects/*/memory"]' % str(tmp_path),
        "[head]",
        'name = "Demo"',
        'path = "%s/Demo"' % str(tmp_path),
        'registry = "%s/Demo/references/project-registry.md"' % str(tmp_path),
        'references_glob = "%s/Demo/references/*.md"' % str(tmp_path),
        "[index]",
        'path = "%s/index.sqlite"' % str(tmp_path),
        'lock_path = "%s/index.lock"' % str(tmp_path),
        # Kept inside tmp_path so no test creates or writes the real
        # ~/.cache/kb/models. The slow embedder test overrides this to the real
        # cache, which is where the model files actually live.
        'embed_cache_dir = "%s/models"' % str(tmp_path),
        "[recall]",
        'session_dir = "%s/sessions"' % str(tmp_path),
        'recall_log = "%s/recall-log.tsv"' % str(tmp_path),
        "[skills]",
        "enabled = false",
        "roots = []",
        'cache = "%s/skills-catalog.json"' % str(tmp_path),
        'log = "%s/skill-pick-log.tsv"' % str(tmp_path),
        "[consolidate]",
        'overlap_out = "%s/overlap.tsv"' % str(tmp_path),
        "",
    ]))
    # Row 1 is the head project (skipped by the registry tree loop); row 2 is a
    # NON-head project, so its tree_files + tree_globs go through that loop.
    w(os.path.join(str(tmp_path), "Demo", "references", "project-registry.md"),
      "| Project | Path | Purpose |\n|---|---|---|\n"
      "| Demo | `%s/Demo` | demo |\n"
      "| Widget | `%s/Widget` | non-head project |\n"
      % (str(tmp_path), str(tmp_path)))
    w(os.path.join(str(tmp_path), "Demo", "CLAUDE.md"), "# Demo\n\nTracker text.\n")
    w(os.path.join(str(tmp_path), "Demo", "references", "machine-facts.md"),
      "# Machine facts\n\nThe box runs Ubuntu.\n")
    w(os.path.join(str(tmp_path), "Widget", "CLAUDE.md"),
      "# Widget\n\nWidget project tracker.\n")
    w(os.path.join(str(tmp_path), "Widget", "references", "notes.md"),
      "# Widget notes\n\nThe widget lane uses its own torque table.\n")
    return cfg, {"KB_CONFIG": cfg}


@pytest.fixture
def big_store(tmp_path):
    """FACTORY -> big_store(n_files) -> (cfg_path, env, root).

    Generates a synthetic store of `n_files` fact files, roughly 400 words each,
    with realistic heading structure and about three wikilinks per file, plus the
    MEMORY.md index line for every one of them. Used only by the slow perf suite
    (spec 6.3), which is why it is a factory: the file count is the variable
    under test, and generating 4,000 files costs seconds that the fast suite must
    not pay.

    The vocabulary is deliberately tiny, so the perf query matches EVERY file --
    the worst case for BM25 ranking rather than a flattering one. The RNG is
    seeded, so the same corpus comes back on every run and timings compare.

    `index.embed_cache_dir` is left at its default (~/.cache/kb/models) so the
    perf suite can load the real embedder from the existing cache, as the other
    slow tests do; nothing is written there. Everything else stays in tmp_path.
    """

    def _make(n_files=4000):
        rng = random.Random(20260827)
        root = os.path.join(str(tmp_path), "projects", "-big-store", "memory")
        os.makedirs(root, exist_ok=True)
        vocab = ["calibration", "torque", "spindle", "throughput", "latency",
                 "archive", "checksum", "rollout", "budget", "cadence",
                 "regression", "telemetry", "quantile", "handover", "runbook"]
        index_lines = []
        for i in range(n_files):
            name = "syn_%05d" % i
            parts = ["---", "name: Synthetic %05d" % i, "modified: 2026-08-01",
                     "---", "", "# Synthetic %05d" % i, "",
                     "**last-verified: 2026-08-01**", ""]
            for h in range(4):
                parts.append("## Section %d" % h)
                parts.append("")
                words = [rng.choice(vocab) for _ in range(100)]
                parts.append(" ".join(words))
                parts.append("")
            for _ in range(3):
                parts.append("See [[syn_%05d]] for context." % rng.randrange(n_files))
            w(os.path.join(root, name + ".md"), "\n".join(parts) + "\n")
            index_lines.append("- [[%s]] - synthetic %d" % (name, i))
        w(os.path.join(root, "MEMORY.md"),
          "# Memory\n\n## Quick Reference\n" + "\n".join(index_lines) + "\n")
        cfg = os.path.join(str(tmp_path), "big.toml")
        w(cfg, toml_text([
            "[stores]",
            'roots = ["%s/projects/*/memory"]' % str(tmp_path),
            "[head]",
            'name = "None"',
            'path = "%s/nohead"' % str(tmp_path),
            'registry = "%s/nohead/registry.md"' % str(tmp_path),
            'references_glob = "%s/nohead/*.md"' % str(tmp_path),
            "[index]",
            'path = "%s/big.sqlite"' % str(tmp_path),
            'lock_path = "%s/big.lock"' % str(tmp_path),
            "[recall]",
            'session_dir = "%s/big-sessions"' % str(tmp_path),
            'recall_log = "%s/big-log.tsv"' % str(tmp_path),
            # Kept in tmp_path for the same reason the other fixtures do it: no
            # test may write the real ~/.cache/kb/overlap.tsv.
            "[consolidate]",
            'overlap_out = "%s/big-overlap.tsv"' % str(tmp_path),
            "",
        ]))
        return cfg, {"KB_CONFIG": cfg}, root

    return _make
