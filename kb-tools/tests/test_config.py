import os
import pytest
from kb import config


def test_defaults_are_used_when_no_file(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg = config.load_config(env={})
    assert cfg["recall"]["max_bytes"] == 1000
    assert cfg["recall"]["rrf_k"] == 10
    assert cfg["recall"]["hook_mode"] == "every-prompt"
    assert cfg["index"]["embed_dim"] == 384
    assert cfg["stores"]["max_file_bytes"] == 2097152


def test_env_config_wins_and_list_replaces(tmp_path):
    p = tmp_path / "kb.toml"
    p.write_text('[stores]\nroots = ["/one"]\n[recall]\nmax_bytes = 500\n')
    cfg = config.load_config(env={"KB_CONFIG": str(p)})
    assert cfg["stores"]["roots"] == ["/one"]
    assert cfg["recall"]["max_bytes"] == 500
    assert cfg["recall"]["max_pointers"] == 8


def test_unparseable_env_config_raises(tmp_path):
    p = tmp_path / "bad.toml"
    p.write_text("this is not = = toml\n")
    with pytest.raises(config.ConfigError):
        config.load_config(env={"KB_CONFIG": str(p)})


def test_missing_env_config_raises(tmp_path):
    with pytest.raises(config.ConfigError):
        config.load_config(env={"KB_CONFIG": str(tmp_path / "nope.toml")})


def test_llm_env_overrides_file(tmp_path):
    p = tmp_path / "kb.toml"
    p.write_text('[consolidate]\nllm_url = "http://file"\nllm_model = "m"\n')
    cfg = config.load_config(env={"KB_CONFIG": str(p), "KB_LLM_URL": "http://env"})
    assert cfg["consolidate"]["llm_url"] == "http://env"
    assert cfg["consolidate"]["llm_model"] == "m"


def test_paths_are_expanded_absolute(tmp_path):
    p = tmp_path / "kb.toml"
    p.write_text('[index]\npath = "sub/index.sqlite"\n')
    cfg = config.load_config(env={"KB_CONFIG": str(p)})
    assert cfg["index"]["path"] == os.path.join(str(tmp_path), "sub", "index.sqlite")


def test_load_config_does_not_mutate_defaults(monkeypatch, tmp_path):
    """Path expansion must not write back into the module-level DEFAULTS.

    If it does, a second load_config -- under a different HOME or a different
    config base -- sees the first call's absolute paths and never re-expands.
    """
    monkeypatch.setenv("HOME", str(tmp_path))
    config.load_config(env={})
    assert config.DEFAULTS["index"]["path"] == "~/.cache/kb/index.sqlite"
    assert config.DEFAULTS["stores"]["roots"] == [
        "~/.claude/projects/*/memory",
        "~/claude-home/projects/*",
    ]


def test_second_load_reexpands_under_new_home(monkeypatch, tmp_path):
    first = tmp_path / "h1"
    second = tmp_path / "h2"
    monkeypatch.setenv("HOME", str(first))
    assert config.load_config(env={})["index"]["path"].startswith(str(first))
    monkeypatch.setenv("HOME", str(second))
    assert config.load_config(env={})["index"]["path"].startswith(str(second))


def test_example_covers_every_default_key():
    """kb.toml.example is the documented surface of DEFAULTS: every key must
    appear in both, and every value must match -- EXCEPT [head], which ships
    empty in the code and carries a worked example in the file, and the two
    optional `consolidate` keys the example leaves commented out."""
    import tomllib

    repo = os.path.dirname(os.path.dirname(os.path.abspath(config.__file__)))
    example_path = os.path.join(repo, "kb.toml.example")
    with open(example_path, "rb") as fh:
        example = tomllib.load(fh)
    text = open(example_path, "r", encoding="utf-8").read()

    assert set(example) == set(config.DEFAULTS)
    for section, defaults in config.DEFAULTS.items():
        shown = example[section]
        assert set(shown) <= set(defaults), "unknown key in %s" % section
        for key in defaults:
            if key in shown:
                continue
            # Commented-out optional keys still count as present.
            assert ("# %s =" % key) in text, "%s.%s missing from the example" % (
                section, key)
        if section == "head":
            continue
        for key, val in shown.items():
            assert val == defaults[key], "%s.%s differs from DEFAULTS" % (section, key)


def test_head_defaults_are_empty():
    """No machine, operator or store name ships in the code (spec 7.3 step 4)."""
    assert config.DEFAULTS["head"] == {
        "name": "", "path": "", "registry": "", "references_glob": ""}


# --- unknown-key warnings -------------------------------------------------
# A typo'd key was accepted in silence: a verification run wrote `[index] db =`
# instead of `path =`, the section merged cleanly, and the run then indexed to
# the DEFAULT path and clobbered the live index. Unknown keys are still ignored
# (a config file must stay forward-compatible), but never in silence.


def _cfg_with(tmp_path, text):
    p = tmp_path / "kb.toml"
    p.write_text(text)
    return config.load_config(env={"KB_CONFIG": str(p)})


def test_unknown_key_in_known_section_warns(tmp_path):
    cfg = _cfg_with(tmp_path, '[index]\ndb = "/tmp/wrong.sqlite"\n')
    assert cfg["_warnings"] == ["unknown config key: index.db (ignored)"]
    # Still ignored: the real key keeps its default.
    assert cfg["index"]["path"].endswith(".cache/kb/index.sqlite")


def test_unknown_section_warns_once_for_the_section(tmp_path):
    cfg = _cfg_with(tmp_path, '[bogus]\na = 1\nb = 2\n')
    assert cfg["_warnings"] == ["unknown config key: bogus (ignored)"]


def test_unknown_top_level_scalar_warns(tmp_path):
    cfg = _cfg_with(tmp_path, 'stray = 1\n')
    assert cfg["_warnings"] == ["unknown config key: stray (ignored)"]


def test_known_keys_produce_no_warning(tmp_path):
    cfg = _cfg_with(tmp_path, "\n".join([
        "[stores]",
        'roots = ["/one"]',
        "[recall]",
        "max_bytes = 500",
        "[index]",
        'path = "/tmp/i.sqlite"',
        "[consolidate]",
        'llm_url = "http://x"',
        "",
    ]))
    assert cfg["_warnings"] == []


def test_top_level_llm_keys_are_known(tmp_path):
    cfg = _cfg_with(tmp_path, 'llm_url = "http://x"\nllm_model = "m"\n')
    assert cfg["_warnings"] == []


def test_no_config_file_has_no_warnings(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert config.load_config(env={})["_warnings"] == []


def test_warnings_key_is_not_a_config_section(tmp_path):
    """`_warnings` rides on the returned dict; it must not leak into DEFAULTS."""
    _cfg_with(tmp_path, '[index]\ndb = 1\n')
    assert "_warnings" not in config.DEFAULTS


def test_multiple_unknown_keys_are_all_reported(tmp_path):
    cfg = _cfg_with(tmp_path, '[index]\ndb = 1\n[recall]\nmax_byte = 2\n')
    assert cfg["_warnings"] == [
        "unknown config key: index.db (ignored)",
        "unknown config key: recall.max_byte (ignored)",
    ]
