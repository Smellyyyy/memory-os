"""RRF fusion, the layer stop, byte-capped emission, the hook and the recall log.

The hook tests go through `python -m kb` on purpose: the fail-open contract is a
property of the PROCESS (exit 0, nothing on stdout), and only a subprocess can
prove the exit code.
"""

import json
import os
import subprocess
import sys

from kb import config, index, recall


def build(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    return cfg, conn


def run(env, *args, stdin=""):
    e = dict(os.environ)
    e.update(env)
    return subprocess.run([sys.executable, "-m", "kb"] + list(args),
                          input=stdin, capture_output=True, text=True, env=e)


# ------------------------------------------------------------- fusion ----

def test_rrf_matches_hand_computed_order():
    meta = {1: {"tier": 1, "type": "fact", "path": "/a"},
            2: {"tier": 1, "type": "fact", "path": "/b"}}
    # file 1 is rank 1 in one list only: 1/61 = 0.016393
    # file 2 is rank 12 in two lists:    2/72 = 0.027778
    lists = [[1] + [9] * 10 + [2], [8] * 11 + [2], []]
    fused = recall.rrf_fuse(lists, 60, meta)
    order = [fid for fid, _score, _info in fused if fid in meta]
    assert order[0] == 2
    assert order[1] == 1


def test_rrf_reports_the_rank_each_list_gave_a_file():
    meta = {1: {"tier": 1, "type": "fact", "path": "/a"}}
    fused = recall.rrf_fuse([[1], [7, 1]], 60, meta)
    info = dict((fid, i) for fid, _s, i in fused)[1]
    assert info["ranks"] == {0: 1, 1: 2}


def test_rrf_ties_break_on_tier_then_type_then_path():
    meta = {1: {"tier": 1, "type": "fact", "path": "/z"},
            2: {"tier": 0, "type": "index", "path": "/y"},
            3: {"tier": 1, "type": "fact", "path": "/a"}}
    # Each file is rank 1 of its own list, so all three scores are identical and
    # only the tie-breakers decide: tier ascending, then type rank, then path.
    fused = recall.rrf_fuse([[1], [2], [3]], 60, meta)
    assert [fid for fid, _s, _i in fused] == [2, 3, 1]


def test_rrf_unknown_type_sorts_after_every_known_type():
    meta = {1: {"tier": 1, "type": "zzz", "path": "/a"},
            2: {"tier": 1, "type": "tracker", "path": "/z"}}
    fused = recall.rrf_fuse([[1], [2]], 60, meta)
    assert [fid for fid, _s, _i in fused] == [2, 1]


# --------------------------------------------------------- byte budget ----

def test_truncate_bytes_is_utf8_safe():
    text = "alpha beta gamma " + "é" * 40
    got, cut = recall.truncate_bytes(text, 40)
    assert cut is True
    assert len(got.encode("utf-8")) <= 40
    got.encode("utf-8").decode("utf-8")


def test_truncate_bytes_never_exceeds_a_tiny_limit():
    for limit in (0, 1, 2, 3, 4):
        got, cut = recall.truncate_bytes("alpha beta gamma", limit)
        assert cut is True
        assert len(got.encode("utf-8")) <= limit


def test_truncate_bytes_leaves_short_text_alone():
    got, cut = recall.truncate_bytes("short", 40)
    assert (got, cut) == ("short", False)


def test_pack_block_skips_oversized_items_and_keeps_going():
    header = "H\n"
    lines = ["a" * 10 + "\n", "b" * 500 + "\n", "c" * 10 + "\n"]
    block, kept = recall.pack_block(header, lines, 40)
    assert kept == [0, 2]
    assert len(block.encode("utf-8")) <= 40


def test_pack_block_emits_nothing_when_only_header_fits():
    block, kept = recall.pack_block("H\n", ["x" * 100 + "\n"], 10)
    assert block == ""
    assert kept == []


# ------------------------------------------------------------- pointers ----

def test_pointer_block_shape_and_cap(kbconfig):
    cfg, conn = build(kbconfig)
    block, logged, _explain = recall.build_block(
        conn, cfg, "where is the zebrafish protocol handling lane", 8, 1000)
    assert block.startswith("KB auto-recall (first prompt of session): these KB files")
    assert len(block.encode("utf-8")) <= 1000
    for line in block.splitlines()[1:]:
        assert line.startswith("- /")
        assert ' - "' in line
    assert logged


def test_empty_prompt_emits_nothing(kbconfig):
    cfg, conn = build(kbconfig)
    assert recall.build_block(conn, cfg, "the and a", 8, 1000) == ("", [], [])


def test_explain_rows_carry_path_score_and_ranks(kbconfig):
    cfg, conn = build(kbconfig)
    _block, _logged, explain = recall.build_block(
        conn, cfg, "widget calibration torque steps", 8, 1000)
    assert explain
    assert set(explain[0]) == {"path", "score", "ranks", "semantic"}
    assert explain[0]["score"] > 0


# ------------------------------------------------------------ layer stop ----

def test_answer_mode_fires_on_two_scope_terms(kbconfig, answer_fresh_date):
    cfg, conn = build(kbconfig)
    block, logged, _explain = recall.build_block(
        conn, cfg, "explain the widget calibration torque table please", 8, 1000)
    assert "a maintained answer covers this topic" in block
    assert ("(last-verified %s, store -home-user-Demo)" % answer_fresh_date) in block
    assert "sources:" in block
    assert any(p.endswith("ANSWERS.md") for p in logged)


def test_stale_answer_forces_pointer_mode_with_answers_first(kbconfig):
    cfg, conn = build(kbconfig)
    block, _logged, _explain = recall.build_block(
        conn, cfg, "zebrafish protocol sample handling question", 8, 1000)
    lines = block.splitlines()
    assert lines[0].startswith("KB auto-recall (first prompt of session): these KB files")
    assert lines[1].endswith("(stale answer, verify)")
    assert "ANSWERS.md" in lines[1]


def test_forced_stale_answer_does_not_widen_the_pointer_cap(kbconfig):
    cfg, conn = build(kbconfig)
    block, _logged, _explain = recall.build_block(
        conn, cfg, "zebrafish protocol sample handling question", 3, 100000)
    assert len(block.splitlines()) == 1 + 3


def test_one_scope_term_falls_through_to_pointers(kbconfig):
    cfg, conn = build(kbconfig)
    block, _logged, _explain = recall.build_block(
        conn, cfg, "tell me something about calibration rigging generally", 8, 1000)
    assert "maintained answer" not in block


def test_undated_answer_is_never_picked(kbconfig):
    cfg, conn = build(kbconfig)
    terms = ["undated", "question", "placeholder", "entry"]
    row, overlap = recall.pick_answer(conn, cfg, "-home-user-Demo", terms)
    assert (row, overlap) == (None, 0)


def test_answer_with_a_dangling_source_is_stale_not_fresh(kbconfig):
    cfg, conn = build(kbconfig)
    row, overlap = recall.pick_answer(
        conn, cfg, "-home-user-Demo", ["archive", "synology", "dedupe", "sha256"])
    assert overlap == 4
    from kb import answers as kbanswers
    assert kbanswers.answer_freshness(conn, row)[0] == "stale"


# ------------------------------------------------------------------ log ----

def test_log_is_written_and_self_caps(kbconfig):
    cfg, conn = build(kbconfig)
    recall.log_recall(cfg, ["/one.md", "/two.md"])
    with open(cfg["recall"]["recall_log"], encoding="utf-8") as fh:
        assert len(fh.readlines()) == 2
    cfg["recall"]["recall_log_max_bytes"] = 10
    cfg["recall"]["recall_log_keep_lines"] = 1
    recall.log_recall(cfg, ["/three.md"])
    with open(cfg["recall"]["recall_log"], encoding="utf-8") as fh:
        assert len(fh.readlines()) == 1


def test_log_of_nothing_creates_no_file(kbconfig):
    cfg, _conn = build(kbconfig)
    recall.log_recall(cfg, [])
    assert not os.path.exists(cfg["recall"]["recall_log"])


def test_fusion_runs_over_two_lists_with_no_vectors(kbconfig):
    cfg, conn = build(kbconfig)
    assert conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] == 0
    block, _logged, _explain = recall.build_block(
        conn, cfg, "widget calibration torque steps", 8, 1000)
    assert block


# --------------------------------------------------------------- the CLI ----

def test_cli_recall_prints_the_block(kbconfig):
    _cfg_path, env = kbconfig
    assert run(env, "index", "--no-embed").returncode == 0
    got = run(env, "recall", "where is the zebrafish protocol handling lane")
    assert got.returncode == 0
    assert "KB auto-recall" in got.stdout


def test_cli_recall_json_lists_the_ranked_items(kbconfig):
    _cfg_path, env = kbconfig
    assert run(env, "index", "--no-embed").returncode == 0
    got = run(env, "recall", "widget calibration torque steps", "--json")
    assert got.returncode == 0
    rows = json.loads(got.stdout)
    assert rows and "ranks" in rows[0]


def test_cli_recall_max_zero_means_zero_not_the_default(kbconfig):
    """`--max 0` used to fall through to recall.max_pointers, so asking for
    nothing printed eight pointers."""
    _cfg_path, env = kbconfig
    assert run(env, "index", "--no-embed").returncode == 0
    full = run(env, "recall", "calibration steps in topic files")
    assert full.stdout.count("\n- /") >= 1, full.stdout
    got = run(env, "recall", "calibration steps in topic files", "--max", "0")
    assert got.returncode == 0
    assert got.stdout == "", got.stdout


def test_cli_recall_bytes_zero_means_zero_not_the_default(kbconfig):
    _cfg_path, env = kbconfig
    assert run(env, "index", "--no-embed").returncode == 0
    got = run(env, "recall", "calibration steps in topic files", "--bytes", "0")
    assert got.returncode == 0
    assert got.stdout == "", got.stdout


def test_cli_recall_max_one_prints_one_pointer(kbconfig):
    _cfg_path, env = kbconfig
    assert run(env, "index", "--no-embed").returncode == 0
    got = run(env, "recall", "calibration steps in topic files", "--max", "1")
    assert got.returncode == 0
    assert got.stdout.count("\n- /") == 1, got.stdout


def test_cli_recall_without_an_index_exits_0_silently(tmp_path):
    cfg = os.path.join(str(tmp_path), "kb.toml")
    with open(cfg, "w", encoding="utf-8") as fh:
        fh.write('[index]\npath = "%s/none.sqlite"\n' % str(tmp_path))
    got = run({"KB_CONFIG": cfg}, "recall", "some words about a missing index")
    assert got.returncode == 0
    assert got.stdout == ""


# -------------------------------------------------------------- the hook ----

HOOK_IN = json.dumps({"prompt": "where is the zebrafish protocol handling lane",
                      "session_id": "sess-1"})


def test_hook_emits_once_per_session(kbconfig):
    _cfg_path, env = kbconfig
    assert run(env, "index", "--no-embed").returncode == 0
    first = run(env, "recall", "--hook", stdin=HOOK_IN)
    assert first.returncode == 0
    assert "KB auto-recall" in first.stdout
    second = run(env, "recall", "--hook", stdin=HOOK_IN)
    assert second.returncode == 0
    assert second.stdout == ""


def test_hook_json_wraps_the_block_in_the_envelope(kbconfig):
    _cfg_path, env = kbconfig
    assert run(env, "index", "--no-embed").returncode == 0
    got = run(env, "recall", "--hook-json", stdin=json.dumps(
        {"prompt": "where is the zebrafish protocol handling lane",
         "session_id": "sess-json"}))
    assert got.returncode == 0
    payload = json.loads(got.stdout)
    assert payload["suppressOutput"] is True
    assert payload["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert "KB auto-recall" in payload["hookSpecificOutput"]["additionalContext"]


def test_hook_ignores_slash_and_short_prompts_without_burning_the_shot(kbconfig):
    _cfg_path, env = kbconfig
    cfg = config.load_config(env=env)
    assert run(env, "index", "--no-embed").returncode == 0
    for prompt in ("/compact now please friend", "!ls -la here now",
                   "zebrafish protocol lane"):
        got = run(env, "recall", "--hook", stdin=json.dumps(
            {"prompt": prompt, "session_id": "sess-gate"}))
        assert got.returncode == 0
        assert got.stdout == ""
    assert not os.path.exists(
        os.path.join(cfg["recall"]["session_dir"], "sess-gate"))
    real = run(env, "recall", "--hook", stdin=json.dumps(
        {"prompt": "where is the zebrafish protocol handling lane",
         "session_id": "sess-gate"}))
    assert "KB auto-recall" in real.stdout


def test_hook_without_a_session_id_emits_nothing(kbconfig):
    _cfg_path, env = kbconfig
    assert run(env, "index", "--no-embed").returncode == 0
    got = run(env, "recall", "--hook", stdin=json.dumps(
        {"prompt": "where is the zebrafish protocol handling lane"}))
    assert got.returncode == 0
    assert got.stdout == ""


def test_hook_with_no_index_exits_0_and_builds_nothing(kbconfig):
    cfg_path, env = kbconfig
    cfg = config.load_config(env=env)
    got = run(env, "recall", "--hook", stdin=HOOK_IN)
    assert got.returncode == 0
    assert got.stdout == ""
    assert not os.path.exists(cfg["index"]["path"])


def test_hook_survives_garbage_stdin(kbconfig):
    _cfg_path, env = kbconfig
    assert run(env, "index", "--no-embed").returncode == 0
    got = run(env, "recall", "--hook", stdin="not json at all")
    assert got.returncode == 0
    assert got.stdout == ""


def test_hook_survives_an_unusable_config(tmp_path):
    bad = os.path.join(str(tmp_path), "bad.toml")
    with open(bad, "w", encoding="utf-8") as fh:
        fh.write("this is not = = toml\n")
    got = run({"KB_CONFIG": bad}, "recall", "--hook", stdin=HOOK_IN)
    assert got.returncode == 0
    assert got.stdout == ""
    # ...while the same broken config is still a hard error off the hook path.
    assert run({"KB_CONFIG": bad}, "index", "--status").returncode == 1


def test_hook_logs_every_emitted_pointer(kbconfig):
    _cfg_path, env = kbconfig
    cfg = config.load_config(env=env)
    assert run(env, "index", "--no-embed").returncode == 0
    got = run(env, "recall", "--hook", stdin=json.dumps(
        {"prompt": "where is the zebrafish protocol handling lane",
         "session_id": "sess-log"}))
    emitted = [ln.split(' - "')[0][2:] for ln in got.stdout.splitlines()[1:]]
    with open(cfg["recall"]["recall_log"], encoding="utf-8") as fh:
        logged = [ln.rstrip("\n").split("\t")[1] for ln in fh]
    assert logged == emitted


def test_marker_pruning_drops_stale_markers(kbconfig):
    cfg, _conn = build(kbconfig)
    os.makedirs(cfg["recall"]["session_dir"], exist_ok=True)
    old = os.path.join(cfg["recall"]["session_dir"], "ancient")
    new = os.path.join(cfg["recall"]["session_dir"], "recent")
    for p in (old, new):
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("0")
    stale = 8 * 86400
    os.utime(old, (0, __import__("time").time() - stale))
    recall._prune_markers(cfg)
    assert not os.path.exists(old)
    assert os.path.exists(new)
