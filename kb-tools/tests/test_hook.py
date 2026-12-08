"""The UserPromptSubmit hook, exercised end to end through the `bin/kb` wrapper.

tests/test_recall_fusion.py already proves the hook's gates and its fail-open
contract through `python -m kb`. This file covers what that cannot:

  * the shipped `bin/kb` shim itself -- the command a settings.json hook line
    actually runs, and a layer that can break (a bad interpreter path, a lost
    exec bit) without a single `python -m kb` test noticing;
  * the byte cap and the session marker on a real emitted block;
  * a CORRUPT index, which no other test covers and which is the nastiest of the
    fail-open cases: the file exists so the hook's existence gate lets it
    through, connect() succeeds because sqlite opens lazily, and the failure
    only surfaces mid-query, after the marker has been written.

Every assertion here is on the PROCESS -- exit code and stdout -- because that
is what the hook contract is: exit 0, and never a traceback in the transcript.
"""

import json
import os
import subprocess

from kb import config, index

KB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                  "bin", "kb")

PROMPT = "where is the zebrafish sample handling protocol"


def hook(env, payload, argv=("recall", "--hook"), raw=None):
    """Run `bin/kb <argv>` with `payload` (or `raw` text) on stdin."""
    e = dict(os.environ)
    e.update(env)
    stdin = raw if raw is not None else json.dumps(payload)
    return subprocess.run([KB] + list(argv), input=stdin,
                          capture_output=True, text=True, env=e)


def built(kbconfig):
    """Build the fixture index in-process (text pass only) -> cfg."""
    cfg = config.load_config(env=kbconfig[1])
    conn = index.connect(cfg)
    index.refresh(conn, cfg, no_embed=True)
    conn.close()
    return cfg


def test_wrapper_emits_a_capped_block_and_burns_the_session_shot(kbconfig):
    cfg = built(kbconfig)
    env = kbconfig[1]
    got = hook(env, {"prompt": PROMPT, "session_id": "s1"})
    assert got.returncode == 0
    assert got.stderr == ""
    assert got.stdout.startswith("KB auto-recall (first prompt of session):")
    assert len(got.stdout.encode("utf-8")) <= cfg["recall"]["max_bytes"]
    assert os.path.exists(os.path.join(cfg["recall"]["session_dir"], "s1"))
    # The marker is not decoration: the second prompt of the same session is
    # silent, which is the whole point of writing it.
    again = hook(env, {"prompt": PROMPT, "session_id": "s1"})
    assert again.returncode == 0
    assert again.stdout == ""


def test_wrapper_hook_json_envelope(kbconfig):
    built(kbconfig)
    got = hook(kbconfig[1], {"prompt": PROMPT, "session_id": "s2"},
               argv=("recall", "--hook-json"))
    assert got.returncode == 0
    data = json.loads(got.stdout)
    assert data["suppressOutput"] is True
    assert data["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert data["hookSpecificOutput"]["additionalContext"].startswith(
        "KB auto-recall")


def test_wrapper_gates_and_garbage_stdin_are_silent_and_keep_the_shot(kbconfig):
    cfg = built(kbconfig)
    env = kbconfig[1]
    cases = [
        # (label, payload, raw stdin)
        ("slash command", {"prompt": "/status of things here",
                           "session_id": "s3"}, None),
        ("bang line", {"prompt": "!ls -la in the tree", "session_id": "s3"}, None),
        ("under min words", {"prompt": "three word prompt",
                             "session_id": "s3"}, None),
        ("no session id", {"prompt": PROMPT}, None),
        ("garbage stdin", None, "{not json"),
        ("empty stdin", None, ""),
    ]
    for label, payload, raw in cases:
        got = hook(env, payload, raw=raw)
        assert got.returncode == 0, label
        assert got.stdout == "", label
    assert not os.path.exists(os.path.join(cfg["recall"]["session_dir"], "s3"))
    # None of the above consumed session s3's one shot.
    real = hook(env, {"prompt": PROMPT, "session_id": "s3"})
    assert real.stdout.startswith("KB auto-recall")


def test_wrapper_with_no_index_exits_0_and_creates_nothing(kbconfig):
    cfg = config.load_config(env=kbconfig[1])
    got = hook(kbconfig[1], {"prompt": PROMPT, "session_id": "s4"})
    assert got.returncode == 0
    assert got.stdout == ""
    # The hook must never be the thing that builds the index: that would put a
    # multi-second cold build in the prompt path.
    assert not os.path.exists(cfg["index"]["path"])


def test_wrapper_with_a_corrupt_index_exits_0(kbconfig):
    cfg = built(kbconfig)
    with open(cfg["index"]["path"], "wb") as fh:
        fh.write(b"this is not a sqlite database at all\n" * 64)
    got = hook(kbconfig[1], {"prompt": PROMPT, "session_id": "s5"})
    assert got.returncode == 0
    assert got.stdout == ""
    assert got.stderr == ""


def test_wrapper_with_an_unparseable_config_exits_0(tmp_path):
    bad = os.path.join(str(tmp_path), "bad.toml")
    with open(bad, "w", encoding="utf-8") as fh:
        fh.write("= = not toml\n")
    got = hook({"KB_CONFIG": bad}, {"prompt": PROMPT, "session_id": "s6"})
    assert got.returncode == 0
    assert got.stdout == ""
    # ...and the same wrapper still fails loudly off the hook path.
    assert hook({"KB_CONFIG": bad}, None, argv=("index", "--status"),
                raw="").returncode == 1


# ------------------------------------- every-prompt mode + the Agent hook ----

def _set(kbconfig, **recall_keys):
    """Set [recall] keys in the fixture kb.toml -> cfg.

    The keys go directly under an EXISTING [recall] header when the fixture
    already has one: a second `[recall]` table is a TOML redeclaration error,
    not an override.
    """
    path = kbconfig[0]
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    block = "".join("%s = %r\n" % (k, v) for k, v in recall_keys.items())
    if "[recall]" in text:
        text = text.replace("[recall]\n", "[recall]\n" + block, 1)
    else:
        text += "\n[recall]\n" + block
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return config.load_config(env=kbconfig[1])


def test_every_prompt_mode_keeps_recalling_after_the_first_prompt(kbconfig):
    """The whole point of hook_mode 'every-prompt': prompt two is not silent.

    The followup gate is set wide open here (min_semantic 0.0) because this test
    is about the MODE, not the threshold -- and the fixture index is built with
    no_embed, so there are no vectors and no cosine to gate on.
    """
    _set(kbconfig, hook_mode="every-prompt", followup_min_semantic=0.0)
    built(kbconfig)
    env = kbconfig[1]
    first = hook(env, {"prompt": PROMPT, "session_id": "e1"})
    assert first.stdout.startswith("KB auto-recall (first prompt of session):")
    second = hook(env, {"prompt": PROMPT, "session_id": "e1"})
    assert second.returncode == 0
    assert second.stdout.startswith("KB auto-recall:")
    assert "first prompt of session" not in second.stdout


def test_every_prompt_followup_respects_the_byte_cap(kbconfig):
    cfg = _set(kbconfig, hook_mode="every-prompt", followup_min_semantic=0.0,
               followup_max_bytes=400)
    built(kbconfig)
    env = kbconfig[1]
    hook(env, {"prompt": PROMPT, "session_id": "e2"})
    got = hook(env, {"prompt": PROMPT, "session_id": "e2"})
    assert 0 < len(got.stdout.encode("utf-8")) <= cfg["recall"]["followup_max_bytes"]


def test_every_prompt_followup_skips_short_prompts(kbconfig):
    """Trivial turns never reach the cosine: the word gate stops them. Four
    words clears the FIRST-prompt gate (min_prompt_words 4) and is still under
    the followup gate, so this also proves the two gates are separate."""
    _set(kbconfig, hook_mode="every-prompt", followup_min_semantic=0.0,
         followup_min_prompt_words=5)
    built(kbconfig)
    env = kbconfig[1]
    hook(env, {"prompt": PROMPT, "session_id": "e3"})
    for short in ("ok thanks", "yes do it", "please just fix that"):
        got = hook(env, {"prompt": short, "session_id": "e3"})
        assert got.returncode == 0, short
        assert got.stdout == "", short


def test_every_prompt_followup_gate_can_silence_a_followup(kbconfig):
    """A followup_min_semantic no vector can reach emits nothing. With the
    fixture's no_embed index there is no cosine at all, so ANY positive
    threshold must be silent -- which is the fail-safe direction."""
    _set(kbconfig, hook_mode="every-prompt", followup_min_semantic=0.99)
    built(kbconfig)
    env = kbconfig[1]
    hook(env, {"prompt": PROMPT, "session_id": "e4"})
    got = hook(env, {"prompt": PROMPT, "session_id": "e4"})
    assert got.returncode == 0
    assert got.stdout == ""


def test_first_prompt_mode_is_still_available(kbconfig):
    _set(kbconfig, hook_mode="first-prompt")
    built(kbconfig)
    env = kbconfig[1]
    assert hook(env, {"prompt": PROMPT, "session_id": "f1"}).stdout.startswith(
        "KB auto-recall")
    assert hook(env, {"prompt": PROMPT, "session_id": "f1"}).stdout == ""


AGENT_HOOK = os.path.join(os.path.dirname(KB), "kb-agent-recall")


def agent_hook(env, payload, raw=None):
    e = dict(os.environ)
    e.update(env)
    stdin = raw if raw is not None else json.dumps(payload)
    return subprocess.run([AGENT_HOOK], input=stdin, capture_output=True,
                          text=True, env=e)


def AGENT_PAYLOAD(prompt, session="a1"):
    return {"session_id": session, "hook_event_name": "PreToolUse",
            "tool_name": "Agent", "tool_use_id": "toolu_01",
            "tool_input": {"prompt": prompt, "description": "find it",
                           "subagent_type": "Explore"}}


def test_agent_hook_injects_context_without_blocking(kbconfig):
    cfg = built(kbconfig)
    got = agent_hook(kbconfig[1], AGENT_PAYLOAD(PROMPT))
    assert got.returncode == 0
    assert got.stderr == ""
    data = json.loads(got.stdout)
    out = data["hookSpecificOutput"]
    assert out["hookEventName"] == "PreToolUse"
    assert out["additionalContext"].startswith("KB recall for this agent prompt")
    # Not blocking is the binding half of the contract: no permission verdict
    # at all, so the dispatch proceeds exactly as it would have.
    assert "permissionDecision" not in out
    assert len(out["additionalContext"].encode("utf-8")) \
        <= cfg["recall"]["agent_max_bytes"]


def test_agent_hook_is_unconditional_and_ignores_the_session_marker(kbconfig):
    """No word gate, no cosine gate, and no once-per-session shot: the same
    dispatch prompt must recall every single time it is dispatched."""
    built(kbconfig)
    env = kbconfig[1]
    hook(env, {"prompt": PROMPT, "session_id": "a2"})       # burn the marker
    for _ in range(2):
        got = agent_hook(env, AGENT_PAYLOAD(PROMPT, session="a2"))
        assert got.returncode == 0
        assert json.loads(got.stdout)["hookSpecificOutput"]["additionalContext"]


def test_agent_hook_is_silent_and_exit_0_on_junk(kbconfig):
    built(kbconfig)
    env = kbconfig[1]
    cases = [("no tool_input", {"tool_name": "Agent"}, None),
             ("empty prompt", AGENT_PAYLOAD(""), None),
             ("tool_input not a dict", {"tool_input": "nope"}, None),
             ("garbage stdin", None, "{not json"),
             ("empty stdin", None, "")]
    for label, payload, raw in cases:
        got = agent_hook(env, payload, raw=raw)
        assert got.returncode == 0, label
        assert got.stdout == "", label
        assert got.stderr == "", label
