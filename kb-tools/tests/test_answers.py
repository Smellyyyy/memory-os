import json

from kb import answers, config, index


def build(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    return cfg, conn


def test_parser_reads_metadata_in_any_order():
    lines = [
        "## Q one?",
        "sources: [[a]], [[b]]",
        "scope: alpha, Beta , ,gamma",
        "last_verified: 2026-01-02",
        "",
        "Body line one.",
        "",
        "Body line two.",
        "",
        "## Q two?",
        "last-verified: 2026-03-04",
        "",
        "Second body.",
    ]
    got = answers.parse_answers(lines)
    assert [e.question for e in got] == ["Q one?", "Q two?"]
    assert got[0].last_verified == "2026-01-02"
    assert got[0].scope_terms == ["alpha", "beta", "gamma"]
    assert got[0].sources == ["a", "b"]
    assert got[0].body == "Body line one.\n\nBody line two."
    assert "scope" in got[1].problems
    assert "sources" in got[1].problems


def test_answers_rows_are_indexed(kbconfig, answer_fresh_date):
    _cfg, conn = build(kbconfig)
    rows = answers.load_answers(conn)
    assert len(rows) == 4
    by_q = {r["question"]: r for r in rows}
    assert by_q["Undated question?"]["last_verified"] is None
    assert by_q["Which fact covers widget calibration?"]["last_verified"] == \
        answer_fresh_date
    assert json.loads(by_q["Which fact covers widget calibration?"]["scope_terms"]) == [
        "widget", "calibration", "torque", "table"]


def test_resolve_source_is_the_one_resolver(kbconfig):
    _cfg, conn = build(kbconfig)
    row = [r for r in answers.load_answers(conn)
           if r["question"] == "Which fact covers widget calibration?"][0]
    # A wikilink target, the same target written as a relative markdown path,
    # and a target that is in no store at all.
    assert answers.resolve_source(conn, row, "fact_00") is not None
    assert answers.resolve_source(conn, row, "./fact_00.md") == \
        answers.resolve_source(conn, row, "fact_00")
    # A bare `x.md` reads as a markdown path first and must still fall back to
    # the wikilink pass, which is what resolves it here.
    assert answers.resolve_source(conn, row, "fact_00.md") is not None
    assert answers.resolve_source(conn, row, "gone-forever") is None


def test_freshness_rule(kbconfig):
    _cfg, conn = build(kbconfig)
    verdicts = {r["question"]: answers.answer_freshness(conn, r)
                for r in answers.load_answers(conn)}
    assert verdicts["Which fact covers widget calibration?"][0] == "fresh"
    assert verdicts["Where does the zebrafish protocol live?"][0] == "stale"
    assert "source newer" in verdicts["Where does the zebrafish protocol live?"][1]
    assert verdicts["What is the archive path?"][0] == "stale"
    assert "unresolved source" in verdicts["What is the archive path?"][1]


def test_reindexing_answers_file_replaces_rows(kbconfig):
    cfg, conn = build(kbconfig)
    path = conn.execute(
        "SELECT path FROM files WHERE path LIKE '%ANSWERS.md'").fetchone()[0]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("# ANSWERS\n\n## Only one?\nlast-verified: 2026-09-01\n"
                 "scope: only, one, single, entry\nsources:\n\nJust one now.\n")
    index.refresh(conn, cfg, no_embed=True)
    assert len(answers.load_answers(conn)) == 1


import json as _json
import os
import subprocess
import sys


def run(env, *args):
    e = dict(os.environ)
    e.update(env)
    return subprocess.run([sys.executable, "-m", "kb"] + list(args),
                          capture_output=True, text=True, env=e)


def test_answers_list_shows_every_entry(kbconfig):
    build(kbconfig)
    got = run(kbconfig[1], "answers", "list")
    assert got.returncode == 0, got.stderr
    assert got.stdout.count("## ") == 4
    assert "-home-user-Demo" in got.stdout


def test_answers_check_verdicts_and_exit_codes(kbconfig):
    build(kbconfig)
    got = run(kbconfig[1], "answers", "check")
    assert got.returncode == 0
    assert "fresh" in got.stdout and "stale" in got.stdout
    strict = run(kbconfig[1], "answers", "check", "--strict")
    assert strict.returncode == 1


def test_answers_check_stale_only(kbconfig):
    build(kbconfig)
    got = run(kbconfig[1], "answers", "check", "--stale")
    assert got.returncode == 0
    assert "Which fact covers widget calibration?" not in got.stdout
    assert "Where does the zebrafish protocol live?" in got.stdout


def test_answers_json_output(kbconfig):
    build(kbconfig)
    got = run(kbconfig[1], "answers", "check", "--json")
    rows = _json.loads(got.stdout)
    assert len(rows) == 4
    assert {r["verdict"] for r in rows} == {"fresh", "stale"}


def test_scope_conflicts_ignore_declared_sources(kbconfig):
    cfg, conn = build(kbconfig)
    from kb import answers as kbanswers
    row = [r for r in kbanswers.load_answers(conn)
           if r["question"] == "Which fact covers widget calibration?"][0]
    hits = kbanswers.scope_conflicts(conn, cfg, row)
    assert all(not h.endswith("fact_00.md") for h in hits)
    assert all(not h.endswith("fact_01.md") for h in hits)
    assert all(not h.endswith("ANSWERS.md") for h in hits)


def test_scope_conflicts_reports_files_modified_after_last_verified(kbconfig):
    # The companion of the test above, which is vacuous on the fixture as
    # shipped: its fresh answer is dated in the FUTURE, so no file can be newer
    # and the returned list is empty. Backdating the same row to a date before
    # the fixture's own write time forces real hits, which is the only way to
    # prove the exclusion of the sources and of ANSWERS.md means anything.
    cfg, conn = build(kbconfig)
    from kb import answers as kbanswers
    row = dict([r for r in kbanswers.load_answers(conn)
                if r["question"] == "Which fact covers widget calibration?"][0])
    row["last_verified"] = "2026-07-01"
    hits = kbanswers.scope_conflicts(conn, cfg, row)
    assert hits, "expected in-store files newer than the backdated last-verified"
    assert len(hits) <= 3
    names = [os.path.basename(h) for h in hits]
    assert "fact_00.md" not in names and "fact_01.md" not in names
    assert "ANSWERS.md" not in names


def test_check_builds_one_store_index_per_invocation(kbconfig, monkeypatch):
    # answer_freshness rebuilds a store index per call by default (~16ms at 4k
    # files), so a loop over every answer must build one and pass it down.
    cfg, conn = build(kbconfig)
    from kb import answers as kbanswers, cli, index as kbindex
    rows = kbanswers.load_answers(conn)
    assert len(rows) == 4  # fixture guard: 4 answers, so 4 freshness calls
    calls = {"n": 0}
    real = kbindex.build_store_index

    def counted(conn_):
        calls["n"] += 1
        return real(conn_)

    monkeypatch.setattr(kbindex, "build_store_index", counted)
    args = cli.build_parser().parse_args(["answers", "check"])
    assert kbanswers.cmd_answers(args, cfg) == 0
    # Exactly one, whatever the store count: build_store_index is corpus-wide
    # (every store under "stores" plus an "all" fallback), so one build serves
    # the whole run and one per store would build N identical copies.
    assert calls["n"] == 1


def test_scope_conflicts_counts_only_fts_searched_terms(kbconfig):
    # A scope term below FTS_MIN_TERM is dropped from the MATCH, so it must also
    # be dropped from the per-file hit count. Here "a" is unsearchable and
    # "zebrafish" is the only real term: fact_03 matches "zebrafish" and
    # contains the substring "a", which is 2 hits if the raw terms are counted
    # and 1 -- below the threshold -- if the searched terms are.
    cfg, conn = build(kbconfig)
    from kb import answers as kbanswers
    row = dict([r for r in kbanswers.load_answers(conn)
                if r["question"] == "Which fact covers widget calibration?"][0])
    row["last_verified"] = "2026-07-01"
    row["scope_terms"] = json.dumps(["a", "zebrafish"])
    assert kbanswers.scope_conflicts(conn, cfg, row) == []


def test_check_notes_sourceless_answers(kbconfig, capsys):
    # Zero sources is FRESH by the hard rule (spec 4.3) because there is nothing
    # to compare against; check has to say so, or the verdict reads as verified.
    cfg, conn = build(kbconfig)
    from kb import answers as kbanswers, cli, index
    path = conn.execute(
        "SELECT path FROM files WHERE path LIKE '%ANSWERS.md'").fetchone()[0]
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("# ANSWERS\n\n## Only one?\nlast-verified: 2026-09-01\n"
                 "scope: only, one, single, entry\nsources:\n\nJust one now.\n")
    index.refresh(conn, cfg, no_embed=True)
    args = cli.build_parser().parse_args(["answers", "check"])
    assert kbanswers.cmd_answers(args, cfg) == 0
    out = capsys.readouterr().out
    assert "fresh" in out and "(no sources)" in out
