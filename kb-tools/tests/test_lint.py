import json
import os
import subprocess
import sys
import time

from kb import config, index, lint


def run(env, *args):
    e = dict(os.environ)
    e.update(env)
    return subprocess.run([sys.executable, "-m", "kb"] + list(args),
                          capture_output=True, text=True, env=e)


def build(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    return cfg, conn


def test_orphan_fires_on_planted_case(kbconfig):
    cfg, conn = build(kbconfig)
    got = [f for f in lint.run_lint(conn, cfg) if f.cls == "ORPHAN"]
    assert [f for f in got if f.path.endswith("orphan_fact.md")]


def test_dangling_fires_and_pending_does_not(kbconfig):
    cfg, conn = build(kbconfig)
    found = lint.run_lint(conn, cfg)
    dang = [f for f in found if f.cls == "DANGLING"]
    pend = [f for f in found if f.cls == "PENDING"]
    assert [f for f in dang if "missing-target" in f.message]
    assert [f for f in pend if "not-written-yet" in f.message]
    assert not [f for f in dang if "not-written-yet" in f.message]


def test_dangling_covers_an_unresolved_answer_source(kbconfig):
    """An ANSWERS.md `sources:` item that resolves to nothing is a dangling
    link like any other; the old kb_lint.py only ever looked at index files."""
    cfg, conn = build(kbconfig)
    got = [f for f in lint.run_lint(conn, cfg) if f.cls == "DANGLING"]
    assert [f for f in got
            if f.path.endswith("ANSWERS.md") and "gone-forever" in f.message]


def test_nodate_fires_on_undated_fact_and_undated_answer(kbconfig):
    cfg, conn = build(kbconfig)
    got = [f for f in lint.run_lint(conn, cfg) if f.cls == "NODATE"]
    assert [f for f in got if f.path.endswith("undated_fact.md")]
    assert [f for f in got if f.path.endswith("ANSWERS.md")]


def test_undated_answer_is_nodate_and_not_stale(kbconfig):
    """answer_freshness() calls a missing last-verified 'stale'. Lint does not:
    NODATE is its own class, and reporting the same entry twice would double
    count it (spec 4.5)."""
    cfg, conn = build(kbconfig)
    found = lint.run_lint(conn, cfg)
    assert [f for f in found
            if f.cls == "NODATE" and "Undated question?" in f.message]
    assert not [f for f in found
                if f.cls == "STALE" and "Undated question?" in f.message]


def test_stale_answer_is_reported(kbconfig):
    cfg, conn = build(kbconfig)
    got = [f for f in lint.run_lint(conn, cfg) if f.cls == "STALE"]
    assert [f for f in got if "zebrafish" in f.message.lower()]


def test_scope_fires_through_run_lint(kbconfig, tmp_path):
    """The fixture as built has no SCOPE conflict; plant one. This also proves
    run_lint's shared store_index reaches scope_conflicts."""
    cfg, conn = build(kbconfig)
    mem = os.path.join(str(tmp_path), "projects", "-home-user-Demo", "memory")
    with open(os.path.join(mem, "fact_21.md"), "w", encoding="utf-8") as fh:
        fh.write("# Fact 21\n\n**last-verified: 2026-08-01**\n\n"
                 "The zebrafish protocol also governs sample handling here.\n")
    index.refresh(conn, cfg, no_embed=True)
    got = [f for f in lint.run_lint(conn, cfg) if f.cls == "SCOPE"]
    assert [f for f in got if "fact_21.md" in f.message]


def test_bloat_fires_on_both_fixtures_and_no_bloat_clears_it(bloat_stores):
    cfg = config.load_config(env=bloat_stores[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    got = [f for f in lint.run_lint(conn, cfg) if f.cls == "BLOAT"]
    assert len({f.path for f in got}) == 2
    assert not [f for f in lint.run_lint(conn, cfg, bloat=False) if f.cls == "BLOAT"]


def test_exit_1_on_failure_classes(kbconfig):
    build(kbconfig)
    got = run(kbconfig[1], "lint")
    assert got.returncode == 1
    assert "ORPHAN" in got.stdout


def test_strict_promotes_warnings(kbconfig, tmp_path):
    cfg, conn = build(kbconfig)
    mem = os.path.join(str(tmp_path), "projects", "-home-user-Demo", "memory")
    os.unlink(os.path.join(mem, "orphan_fact.md"))
    with open(os.path.join(mem, "dangler.md"), "w", encoding="utf-8") as fh:
        fh.write("# Dangler\n\nNo links now.\n")
    # The planted [[gone-forever]] answer source stays in the fixture (tasks 14
    # and 15 read it), so name it on this store's pending list instead. The
    # test needs a store with NO failure class left, not a thinner fixture.
    with open(os.path.join(mem, "MEMORY.md"), "a", encoding="utf-8") as fh:
        fh.write("- [[gone-forever]] not written yet\n")
    index.refresh(conn, cfg, no_embed=True)
    assert not [f for f in lint.run_lint(conn, cfg)
                if f.cls in lint.FAILURE_CLASSES]
    plain = run(kbconfig[1], "lint")
    assert plain.returncode == 0
    strict = run(kbconfig[1], "lint", "--strict")
    assert strict.returncode == 1


def test_unrecalled_is_silent_on_a_fresh_log(kbconfig):
    cfg, conn = build(kbconfig)
    with open(cfg["recall"]["recall_log"], "w", encoding="utf-8") as fh:
        fh.write("%d\t/somewhere.md\n" % int(time.time()))
    assert not [f for f in lint.run_lint(conn, cfg) if f.cls == "UNRECALLED"]


def test_unrecalled_fires_on_a_backdated_log(kbconfig):
    cfg, conn = build(kbconfig)
    old = int(time.time()) - 61 * 86400
    path = conn.execute(
        "SELECT path FROM files WHERE path LIKE '%fact_00.md'").fetchone()[0]
    with open(cfg["recall"]["recall_log"], "w", encoding="utf-8") as fh:
        fh.write("%d\t%s\n" % (old, path))
    os.utime(cfg["recall"]["recall_log"], (old, old))
    got = [f for f in lint.run_lint(conn, cfg) if f.cls == "UNRECALLED"]
    assert got
    assert not [f for f in got if f.path.endswith("fact_00.md")]


def test_overlap_skip_is_a_note_not_a_finding(kbconfig):
    """A missing overlap.tsv means the check did not run. That is not a defect
    in the KB, so it stays out of the findings, the counts and --strict."""
    cfg, conn = build(kbconfig)
    notes = []
    found = lint.run_lint(conn, cfg, notes=notes)
    assert any("skipped" in n for n in notes)
    assert not [f for f in found if f.cls == "OVERLAP"]


def test_strict_exits_0_on_a_clean_store_with_no_overlap_tsv(clean_store):
    cfg = config.load_config(env=clean_store[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    notes = []
    assert lint.run_lint(conn, cfg, notes=notes) == []
    assert any("skipped" in n for n in notes)
    got = run(clean_store[1], "lint", "--strict")
    assert got.returncode == 0, got.stdout + got.stderr
    assert "kb lint: clean" in got.stdout


def test_overlap_skip_is_absent_from_counts_and_json(kbconfig):
    build(kbconfig)
    text = run(kbconfig[1], "lint")
    assert "note: OVERLAP: skipped" in text.stdout
    assert "OVERLAP" not in text.stdout.splitlines()[-1]
    payload = json.loads(run(kbconfig[1], "lint", "--json").stdout)
    assert not [r for r in payload["findings"] if r["class"] == "OVERLAP"]
    assert any("skipped" in n for n in payload["notes"])


def test_overlap_reads_a_fresh_tsv(kbconfig):
    cfg, conn = build(kbconfig)
    with open(cfg["consolidate"]["overlap_out"], "w", encoding="utf-8") as fh:
        fh.write("0.9412\t/a/dup_a.md\t/a/dup_b.md\n")
    got = [f for f in lint.run_lint(conn, cfg) if f.cls == "OVERLAP"]
    assert [f for f in got
            if f.path == "/a/dup_a.md" and "dup_b.md" in f.message]


def test_duplicate_answer_questions_are_overlap(clean_store, tmp_path):
    """Two entries under the SAME heading text are one OVERLAP finding on the
    second, naming the first one's line. Matching is exact-string: the
    differently-cased third entry is a different question."""
    root = os.path.join(str(tmp_path), "clean", "projects", "tidy", "memory")
    with open(os.path.join(root, "ANSWERS.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join([
            "# ANSWERS",
            "",
            "## Same question?",              # line 3
            "last-verified: 2099-01-01",
            "scope: alpha, lane",
            "sources: [[alpha]]",
            "",
            "First body.",
            "",
            "## Same question?",              # line 10
            "last-verified: 2099-01-01",
            "scope: beta, lane",
            "sources: [[beta]]",
            "",
            "Second body.",
            "",
            "## SAME QUESTION?",              # line 17, not a duplicate
            "last-verified: 2099-01-01",
            "scope: alpha, beta",
            "sources: [[alpha]]",
            "",
            "Third body.",
            "",
        ]))
    cfg = config.load_config(env=clean_store[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    got = [f for f in lint.run_lint(conn, cfg) if f.cls == "OVERLAP"]
    assert len(got) == 1, got
    assert got[0].line == 10
    assert "line 3" in got[0].message


def test_store_filter_narrows_the_run(kbconfig):
    cfg, conn = build(kbconfig)
    assert lint.run_lint(conn, cfg, store="Demo")
    assert lint.run_lint(conn, cfg, store="no-such-store") == []


def test_decay_is_accepted_as_a_no_op(kbconfig):
    """--decay stays parseable for one release (spec 5.1) so the kb_lint.py
    shim keeps working; it changes nothing."""
    build(kbconfig)
    plain = run(kbconfig[1], "lint")
    decay = run(kbconfig[1], "lint", "--decay")
    assert decay.returncode == plain.returncode
    assert decay.stdout == plain.stdout


def test_json_output_shape(kbconfig):
    build(kbconfig)
    got = run(kbconfig[1], "lint", "--json")
    payload = json.loads(got.stdout)
    assert set(payload) == {"findings", "notes"}
    rows = payload["findings"]
    assert rows
    assert set(rows[0]) >= {"class", "path", "line", "message"}


def test_missing_index_exits_1_with_one_stderr_line(kbconfig):
    got = run(kbconfig[1], "lint")
    assert got.returncode == 1
    assert got.stdout == ""
    assert len(got.stderr.strip().splitlines()) == 1


def test_overlap_marker_line_becomes_a_skip_note(kbconfig):
    """`kb consolidate` that compared 0 files writes a marker first line. Lint
    must read that as 'the check did not run', not as a fresh clean report."""
    cfg, conn = build(kbconfig)
    with open(cfg["consolidate"]["overlap_out"], "w", encoding="utf-8") as fh:
        fh.write("# 0 files compared, 23 without vectors\n")
    notes = []
    found = lint.run_lint(conn, cfg, notes=notes)
    assert any("OVERLAP: skipped, consolidate compared 0 files" in n for n in notes)
    assert not [f for f in found if f.cls == "OVERLAP"]


def test_overlap_comment_lines_are_not_findings(kbconfig):
    """A comment line alongside real pairs is provenance, not a pair."""
    cfg, conn = build(kbconfig)
    with open(cfg["consolidate"]["overlap_out"], "w", encoding="utf-8") as fh:
        fh.write("# 2 files compared, 0 without vectors\n"
                 "0.9412\t/a/dup_a.md\t/a/dup_b.md\n")
    got = [f for f in lint.run_lint(conn, cfg) if f.cls == "OVERLAP"]
    assert len(got) == 1, got
    assert got[0].path == "/a/dup_a.md"


# --------------------------------------------------------- --store guard ----

def test_store_matching_nothing_is_an_error(kbconfig):
    """A --store nobody matches silently linted the whole corpus and exited 0,
    which reads as 'that store is clean'."""
    build(kbconfig)
    got = run(kbconfig[1], "lint", "--store", "no-such-store")
    assert got.returncode == 1, got.stdout + got.stderr
    assert "no store matches 'no-such-store'" in got.stderr
    assert "known stores: -home-user-Demo" in got.stderr
    assert len(got.stderr.strip().splitlines()) == 1, got.stderr


def test_store_value_strips_one_leading_dash_when_the_raw_form_misses(kbconfig):
    """Store labels on this box start with '-', so --store=-x is the documented
    form; one leading dash is dropped only when the raw value matched nothing."""
    build(kbconfig)
    got = run(kbconfig[1], "lint", "--store=--home-user-Demo")
    assert got.returncode in (0, 1), got.stderr
    assert "no store matches" not in got.stderr
    assert "orphan_fact.md" in got.stdout


def test_check_overlap_honours_the_store_filter(kbconfig):
    cfg, conn = build(kbconfig)
    dup_a = conn.execute(
        "SELECT path FROM files WHERE path LIKE '%dup_a.md'").fetchone()[0]
    dup_b = conn.execute(
        "SELECT path FROM files WHERE path LIKE '%dup_b.md'").fetchone()[0]
    with open(cfg["consolidate"]["overlap_out"], "w", encoding="utf-8") as fh:
        fh.write("0.9412\t%s\t%s\n" % (dup_a, dup_b))
        fh.write("0.9100\t/elsewhere/x.md\t/elsewhere/y.md\n")
    assert len(lint.check_overlap(conn, cfg)) == 2
    kept = lint.check_overlap(conn, cfg, store="Demo")
    assert [f.path for f in kept] == [dup_a]
    assert lint.check_overlap(conn, cfg, store="-home-user-Other") == []


# ------------------------------------------------------------- UNSHARED ----

def test_unshared_is_off_until_shared_terms_is_seeded(kbconfig):
    """The list is per-machine, so the shipped default is empty and the check
    must SAY it skipped rather than report a clean corpus."""
    cfg, conn = build(kbconfig)
    assert cfg["lint"]["shared_terms"] == []
    notes = []
    got = lint.run_lint(conn, cfg, notes=notes)
    assert not [f for f in got if f.cls == "UNSHARED"]
    assert [n for n in notes if n.startswith("UNSHARED: skipped, "
                                             "lint.shared_terms is empty")]


def test_unshared_fires_on_a_vendor_fact_no_registry_points_at(kbconfig):
    """dup_a and dup_b both name Synology; only dup_b is cited by a registry
    under head.references_glob, so only dup_a is unmapped."""
    cfg, conn = build(kbconfig)
    cfg["lint"]["shared_terms"] = ["Synology", "GA4"]
    machine_facts = conn.execute(
        "SELECT path FROM files WHERE path LIKE '%machine-facts.md'").fetchone()[0]
    with open(machine_facts, "a", encoding="utf-8") as fh:
        fh.write("\n- Synology NAS -> `memory/dup_b.md`\n")
    got = [f for f in lint.run_lint(conn, cfg) if f.cls == "UNSHARED"]
    paths = [f.path for f in got]
    assert [p for p in paths if p.endswith("dup_a.md")]
    assert not [p for p in paths if p.endswith("dup_b.md")]
    assert "Synology" in [f for f in got if f.path.endswith("dup_a.md")][0].message


def test_unshared_needs_a_word_boundary_and_never_fails_the_build(kbconfig):
    """'Synol' must not match 'Synology', and UNSHARED is report-only: it is a
    warning class, so a corpus whose only defect is UNSHARED still exits 0."""
    cfg, conn = build(kbconfig)
    cfg["lint"]["shared_terms"] = ["Synol"]
    assert not [f for f in lint.run_lint(conn, cfg) if f.cls == "UNSHARED"]
    assert "UNSHARED" not in lint.FAILURE_CLASSES


def test_unshared_skips_when_no_registry_is_indexed(bloat_stores):
    """No registries indexed means nothing could be mapped; firing on every
    fact file would be noise, so the check reports that it did not run."""
    cfg = config.load_config(env=bloat_stores[1])
    cfg["lint"]["shared_terms"] = ["Synology"]
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    notes = []
    got = lint.run_lint(conn, cfg, notes=notes)
    assert not [f for f in got if f.cls == "UNSHARED"]
    assert [n for n in notes if "no registry files indexed" in n]
