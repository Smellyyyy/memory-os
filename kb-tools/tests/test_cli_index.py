import os
import subprocess
import sys

from kb import cli, config, index

KB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "kb")


def run(env, *args):
    e = dict(os.environ)
    e.update(env)
    return subprocess.run([sys.executable, "-m", "kb"] + list(args),
                          capture_output=True, text=True, env=e)


def test_index_then_status(kbconfig):
    cfg_path, env = kbconfig
    got = run(env, "index", "--no-embed")
    assert got.returncode == 0, got.stderr
    st = run(env, "index", "--status")
    assert st.returncode == 0
    assert "files" in st.stdout
    assert "chunks" in st.stdout
    assert "schema_version" in st.stdout
    assert "corpus_files" in st.stdout
    assert "embed_model" in st.stdout


def test_status_without_index_exits_1(tmp_path):
    cfg = os.path.join(str(tmp_path), "kb.toml")
    with open(cfg, "w", encoding="utf-8") as fh:
        fh.write('[index]\npath = "%s/none.sqlite"\n' % str(tmp_path))
    got = run({"KB_CONFIG": cfg}, "index", "--status")
    assert got.returncode == 1


def test_garbage_config_exits_1(tmp_path):
    cfg = os.path.join(str(tmp_path), "bad.toml")
    with open(cfg, "w", encoding="utf-8") as fh:
        fh.write("= = not toml\n")
    got = run({"KB_CONFIG": cfg}, "index", "--status")
    assert got.returncode == 1
    assert "cannot parse" in got.stderr


def test_held_lock_exits_0_with_message(kbconfig):
    cfg_path, env = kbconfig
    cfg = config.load_config(env=env)
    assert index.acquire_lock(cfg["index"]["lock_path"], timeout=0.2)
    try:
        got = run(env, "index", "--no-embed")
        assert got.returncode == 0
        assert "lock" in got.stderr.lower()
        # Exactly one line: a hook caller must not get a wall of text.
        lines = [l for l in got.stderr.splitlines() if l.strip()]
        assert len(lines) == 1, got.stderr
    finally:
        index.release_lock(cfg["index"]["lock_path"])


def test_budget_sets_partial_refresh(kbconfig):
    cfg_path, env = kbconfig
    got = run(env, "index", "--no-embed", "--budget", "0")
    assert got.returncode == 0
    cfg = config.load_config(env=env)
    conn = index.connect(cfg)
    assert index.get_meta(conn, "partial_refresh_at") is not None
    assert index.get_meta(conn, "built_at") is None


def test_full_rebuild_flag(kbconfig):
    cfg_path, env = kbconfig
    run(env, "index", "--no-embed")
    got = run(env, "index", "--no-embed", "--full")
    assert got.returncode == 0
    assert "rebuilt" in got.stdout


# --- unknown kb.toml keys reach stderr, except in hook mode ----------------


def _add_unknown_key(cfg_path):
    """Plant the real defect: `db =` inside the existing [index] section."""
    with open(cfg_path, encoding="utf-8") as fh:
        text = fh.read()
    assert "[index]\n" in text
    text = text.replace("[index]\n", '[index]\ndb = "/tmp/typo.sqlite"\n', 1)
    with open(cfg_path, "w", encoding="utf-8") as fh:
        fh.write(text)


def test_unknown_config_key_warns_on_stderr(kbconfig):
    cfg_path, env = kbconfig
    _add_unknown_key(cfg_path)
    got = run(env, "index", "--no-embed")
    assert got.returncode == 0, got.stderr
    assert "kb: unknown config key: index.db (ignored)" in got.stderr
    assert got.stderr.count("unknown config key") == 1


def test_unknown_config_key_warns_for_other_subcommands(kbconfig):
    cfg_path, env = kbconfig
    assert run(env, "index", "--no-embed").returncode == 0
    _add_unknown_key(cfg_path)
    for argv in (["search", "torque"], ["lint"], ["answers", "list"],
                 ["consolidate", "--dry-run"], ["recall", "where is the torque table"]):
        got = run(env, *argv)
        assert got.stderr.count(
            "kb: unknown config key: index.db (ignored)") == 1, (argv, got.stderr)


def test_hook_mode_stays_silent_about_unknown_keys(kbconfig):
    cfg_path, env = kbconfig
    assert run(env, "index", "--no-embed").returncode == 0
    _add_unknown_key(cfg_path)
    e = dict(os.environ)
    e.update(env)
    for flag in ("--hook", "--hook-json"):
        got = subprocess.run(
            [sys.executable, "-m", "kb", "recall", flag],
            input='{"prompt": "where is the torque table for widget calibration"}',
            capture_output=True, text=True, env=e)
        assert got.returncode == 0
        assert "unknown config key" not in got.stderr
        assert "unknown config key" not in got.stdout
