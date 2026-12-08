import os
import re
import subprocess
import sys

import pytest

from kb import config, index, search


def run(env, *args):
    e = dict(os.environ)
    e.update(env)
    return subprocess.run([sys.executable, "-m", "kb"] + list(args),
                          capture_output=True, text=True, env=e)


def indexed(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    return cfg


def indexed_conn(kbconfig):
    cfg = indexed(kbconfig)
    return cfg, index.connect(cfg, create=False)


def indexed_paths(conn):
    return [r[0] for r in conn.execute("SELECT path FROM files")]


def scan(paths, pattern, use_regex=False, case_sensitive=False):
    """Independent grep-style scan of the indexed files. Deliberately does NOT
    touch the index, so it can be compared against what kb search reports."""
    out = set()
    if use_regex:
        rx = re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)
        hit = lambda line: rx.search(line) is not None  # noqa: E731
    elif case_sensitive:
        hit = lambda line: pattern in line              # noqa: E731
    else:
        needle = pattern.lower()
        hit = lambda line: needle in line.lower()       # noqa: E731
    for path in paths:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            if any(hit(line) for line in fh.read().splitlines()):
                out.add(path)
    return out


def summary(stdout):
    """-> (file count, match count) from kb search's summary line."""
    m = re.search(r"kb search: (\d+) file\(s\) matched, (\d+) match\(es\)", stdout)
    assert m, stdout
    return int(m.group(1)), int(m.group(2))


def w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


# ------------------------------------------------------------ plain search --

def test_plain_query_prints_path_line_contract(kbconfig):
    indexed(kbconfig)
    got = run(kbconfig[1], "search", "zebrafish")
    assert got.returncode == 0, got.stderr
    hit = [l for l in got.stdout.splitlines() if "fact_03.md" in l and ":" in l]
    assert hit
    assert hit[0].lstrip().startswith("/")


def test_case_sensitive_flag(kbconfig):
    indexed(kbconfig)
    lower = run(kbconfig[1], "search", "ZEBRAFISH")
    assert "fact_03.md" in lower.stdout
    upper = run(kbconfig[1], "search", "ZEBRAFISH", "-s")
    assert "no matches" in upper.stdout


def test_max_caps_output_and_reports_the_suppressed_rest(kbconfig):
    """The fixture has 20+ 'calibration' files, so --max 2 genuinely bites."""
    _cfg, conn = indexed_conn(kbconfig)
    expected = scan(indexed_paths(conn), "calibration")
    assert len(expected) > 5, "fixture must have enough matches for the cap to bite"

    got = run(kbconfig[1], "search", "calibration", "--max", "2")
    body = [l for l in got.stdout.splitlines() if l.strip().startswith("/")]
    assert 0 < len(body) <= 6
    files, total = summary(got.stdout)
    assert files == len(expected)
    m = re.search(r"…(\d+) more suppressed", got.stdout)
    assert m, got.stdout
    assert int(m.group(1)) == total - 2


def test_max_zero_prints_no_body_and_does_not_claim_no_matches(kbconfig):
    indexed(kbconfig)
    got = run(kbconfig[1], "search", "calibration", "--max", "0")
    assert got.returncode == 0, got.stderr
    assert [l for l in got.stdout.splitlines() if l.strip().startswith("/")] == []
    assert "no matches" not in got.stdout
    files, total = summary(got.stdout)
    assert files > 0 and total > 0


def test_no_matches_exits_zero(kbconfig):
    indexed(kbconfig)
    got = run(kbconfig[1], "search", "nothingmatchesthisatall")
    assert got.returncode == 0, got.stderr
    assert "no matches for" in got.stdout


# ------------------------------------------------------------- prefilter ----

def test_prefilter_finds_sub_token_and_frontmatter_only_matches(kbconfig, store):
    """FTS5 MATCH loses both of these: 'calibration' does not match the token
    'recalibration', and chunk text excludes the frontmatter block."""
    w(os.path.join(store, "sub_token.md"),
      "---\nname: Sub Token\nmodified: 2026-08-01\n---\n\n# Sub Token\n\n"
      "The recalibration lane was rerun after the swap.\n")
    w(os.path.join(store, "fm_cal.md"),
      "---\nname: Calibration Ledger\nmodified: 2026-08-01\n---\n\n# Ledger\n\n"
      "Nothing in the body says the word.\n")

    _cfg, conn = indexed_conn(kbconfig)
    paths = indexed_paths(conn)
    expected = scan(paths, "calibration")
    assert any(p.endswith("sub_token.md") for p in expected)
    assert any(p.endswith("fm_cal.md") for p in expected)

    got = run(kbconfig[1], "search", "calibration", "--max", "500")
    files, _total = summary(got.stdout)
    assert files == len(expected)
    assert "sub_token.md" in got.stdout
    assert "fm_cal.md" in got.stdout

    # The prefilter itself must keep both -- not the full-scan fallback.
    cands = set(search.candidate_paths(conn, "calibration", False, None, None))
    assert cands == expected
    assert len(cands) < len(paths)


# ---------------------------------------------------------------- regex -----

@pytest.mark.parametrize("pattern, expected", [
    ("zebra|torque", None),
    ("foo(bar)?calibration", None),
    (r"calibration\d+", "calibration"),
    ("calibration", "calibration"),
    ("zebrafish|torque", None),
    ("colou?r calibration", None),
    ("cal.*bration", None),
    ("a{2,3}bration", None),
    (r"cal\|ibration", "ibration"),
    ("[abc]calibration", "calibration"),
    ("[?*|]calibration", "calibration"),
    ("ab", None),
])
def test_literal_from_regex(pattern, expected):
    assert search.literal_from_regex(pattern) == expected


def test_regex_query_uses_the_prefilter(kbconfig):
    """A pattern whose literal actually narrows: the candidate set must be
    strictly smaller than the indexed corpus, and still find the file."""
    _cfg, conn = indexed_conn(kbconfig)
    paths = indexed_paths(conn)
    pattern = r"zebrafish\s+protocol"
    assert search.literal_from_regex(pattern) == "zebrafish"
    cands = search.candidate_paths(conn, pattern, True, None, None)
    assert 0 < len(cands) < len(paths)

    got = run(kbconfig[1], "search", pattern, "--regex")
    assert got.returncode == 0, got.stderr
    assert "fact_03.md" in got.stdout
    files, _total = summary(got.stdout)
    assert files == len(scan(paths, pattern, use_regex=True))


def test_regex_alternation_scans_everything(kbconfig):
    """The Critical case: an alternation's literals are NOT required, so the
    prefilter must be skipped and every file scanned. The expected file count is
    computed independently with re."""
    _cfg, conn = indexed_conn(kbconfig)
    paths = indexed_paths(conn)
    pattern = "zebrafish|torque"
    assert search.literal_from_regex(pattern) is None
    assert set(search.candidate_paths(conn, pattern, True, None, None)) == set(paths)

    expected = scan(paths, pattern, use_regex=True)
    assert len(expected) > 5, "alternation must reach far more than one branch"

    got = run(kbconfig[1], "search", pattern, "--regex", "--max", "500")
    files, _total = summary(got.stdout)
    assert files == len(expected)


def test_invalid_regex_exits_one(kbconfig):
    indexed(kbconfig)
    got = run(kbconfig[1], "search", "[unclosed", "--regex")
    assert got.returncode == 1
    assert "invalid regex" in got.stderr


# ---------------------------------------------------------------- graph -----

def test_graph_list_mode(kbconfig):
    indexed(kbconfig)
    got = run(kbconfig[1], "search", "fact_00", "--graph", "--depth", "2", "--list")
    assert got.returncode == 0, got.stderr
    assert "fact_01" in got.stdout
    assert "fact_02" in got.stdout
    assert "fact_04" not in got.stdout


def plant_big_chain(store, n=4, body_chars=1200):
    """n linked files whose bodies are far longer than the 400-char preview."""
    texts = {}
    for i in range(n):
        name = "big_%02d" % i
        filler = ("HEADMARKER%d " % i) + ("filler%02d " % i) * 200
        body = filler[:body_chars] + " TAILMARKER%d" % i
        link = "\nSee [[big_%02d]] for more.\n" % (i + 1) if i + 1 < n else "\n"
        path = w(os.path.join(store, name + ".md"),
                 "---\nname: Big %02d\nmodified: 2026-08-01\n---\n\n# Big %02d\n\n%s\n%s"
                 % (i, i, body, link))
        with open(path, encoding="utf-8") as fh:
            texts[name] = "\n".join(fh.read().splitlines())
    return texts


def test_graph_inlines_only_the_first_400_chars(kbconfig, store):
    texts = plant_big_chain(store)
    indexed(kbconfig)
    got = run(kbconfig[1], "search", "big_00", "--graph", "--depth", "1", "--max-kb", "64")
    assert got.returncode == 0, got.stderr
    for name in ("big_00", "big_01"):
        assert "=== %s" % name in got.stdout
        assert texts[name][:search.GRAPH_PREVIEW] in got.stdout
        assert texts[name][:search.GRAPH_PREVIEW + 1] not in got.stdout
    # Never the whole file.
    assert "HEADMARKER0" in got.stdout
    assert "TAILMARKER0" not in got.stdout


def test_graph_max_kb_caps_total_output(kbconfig, store):
    plant_big_chain(store)
    indexed(kbconfig)
    got = run(kbconfig[1], "search", "big_00", "--graph", "--depth", "3", "--max-kb", "1")
    assert got.returncode == 0, got.stderr
    assert "4 node(s)" in got.stdout
    assert re.search(r"TRUNCATED at \d+ bytes of the 1 KB budget", got.stdout), got.stdout
    # 400-byte previews against a 1 KB budget: two fit, the rest are named only.
    assert "=== big_00" in got.stdout and "=== big_01" in got.stdout
    assert "=== big_02" not in got.stdout and "=== big_03" not in got.stdout
    assert "2 node(s) not inlined" in got.stdout
    assert "big_02.md (depth 2)" in got.stdout and "big_03.md (depth 3)" in got.stdout
    assert len(got.stdout.encode("utf-8")) < 2048


def test_graph_notes_unresolved_links(kbconfig):
    indexed(kbconfig)
    got = run(kbconfig[1], "search", "dangler", "--graph", "--list")
    assert got.returncode == 0
    assert "missing-target" in got.stdout
    assert "unresolved" in got.stdout.lower()


def test_store_matching_nothing_is_an_error(kbconfig):
    indexed(kbconfig)
    got = run(kbconfig[1], "search", "calibration", "--store", "no-such-store")
    assert got.returncode == 1, got.stdout + got.stderr
    assert "no store matches 'no-such-store'" in got.stderr
    assert "known stores: -home-user-Demo" in got.stderr
    assert "no matches" not in got.stdout


def test_store_value_strips_one_leading_dash_when_the_raw_form_misses(kbconfig):
    indexed(kbconfig)
    got = run(kbconfig[1], "search", "calibration", "--store=--home-user-Demo")
    assert got.returncode == 0, got.stderr
    assert "fact_00.md" in got.stdout


# ------------------------------------------------------------- ordering ----

def plant_order_probes(tmp_path):
    """One 'orderprobe' hit per tier, planted so PATH order is the WRONG order.

    By path: Widget/references/aaa-notes.md (tracker) sorts first, then
    projects/-home-user-Demo/.../aaa_probe.md (fact), then
    projects/zz-store/memory/MEMORY.md (index). The required output order is
    the exact reverse, so a run that still sorts by path cannot pass.
    """
    root = str(tmp_path)
    w(os.path.join(root, "projects", "zz-store", "memory", "MEMORY.md"),
      "# Memory\n\n- [[aaa_probe]] orderprobe index line\n")
    w(os.path.join(root, "projects", "-home-user-Demo", "memory", "aaa_probe.md"),
      "# Probe\n\norderprobe fact body\n")
    w(os.path.join(root, "Widget", "references", "aaa-notes.md"),
      "# Notes\n\norderprobe tracker body\n")


def first_appearances(stdout, needles):
    order = []
    for line in stdout.splitlines():
        for tag, needle in needles:
            if needle in line and tag not in order:
                order.append(tag)
    return order


def test_results_are_ordered_by_tier_then_type_then_path(kbconfig, tmp_path):
    plant_order_probes(tmp_path)
    indexed(kbconfig)
    got = run(kbconfig[1], "search", "orderprobe")
    assert got.returncode == 0, got.stderr
    order = first_appearances(got.stdout, [("index", "zz-store"),
                                           ("fact", "aaa_probe.md"),
                                           ("tracker", "aaa-notes.md")])
    assert order == ["index", "fact", "tracker"], got.stdout


def test_a_group_header_is_printed_when_the_group_changes(kbconfig, tmp_path):
    plant_order_probes(tmp_path)
    indexed(kbconfig)
    got = run(kbconfig[1], "search", "orderprobe")
    assert got.returncode == 0, got.stderr
    heads = [ln for ln in got.stdout.splitlines() if ln.startswith("=== ")]
    assert heads == ["=== index/registry:zz-store",
                     "=== fact file:-home-user-Demo",
                     "=== tracker/doc:Demo"], got.stdout


def test_one_header_per_group_not_per_file(kbconfig):
    """Every fact file matches 'calibration'; they are one group and get one
    header between them."""
    indexed(kbconfig)
    got = run(kbconfig[1], "search", "calibration", "--max", "200")
    heads = [ln for ln in got.stdout.splitlines() if ln.startswith("=== ")]
    assert len(heads) == len(set(heads)), heads
    assert "=== fact file:-home-user-Demo" in heads
