"""kb.skills: scan/dedupe, the catalog cache, the cosine shortlist, the judge
answer (parsed against a faked lane), the cosine fallback, the block text and the
pick log. No network and no embedding model: the lane is monkeypatched and the
embedder is a keyword one-hot.
"""

import json
import os

import numpy as np

from kb import skills

# (keyword, unit vector). The order is the precedence: a text naming several
# keywords takes the first, which is all the tests below depend on.
KEYWORDS = (
    ("render", (1.0, 0.0, 0.0, 0.0)),
    ("brief", (0.0, 1.0, 0.0, 0.0)),
    ("tickets", (0.0, 0.0, 1.0, 0.0)),
)
OTHER = (0.0, 0.0, 0.0, 1.0)


def w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path


class FakeEmbedder:
    """Keyword one-hot embedder with a call counter (the cache test needs it)."""

    def __init__(self):
        self.calls = 0
        self.texts = []

    def _vec(self, text):
        low = (text or "").lower()
        for keyword, vec in KEYWORDS:
            if keyword in low:
                return np.array(vec, dtype=np.float32)
        return np.array(OTHER, dtype=np.float32)

    def embed_documents(self, texts):
        self.calls += 1
        self.texts = list(texts)
        return np.asarray([self._vec(t) for t in texts], dtype=np.float32)

    def embed_query(self, text):
        return self._vec(text)


class BrokenEmbedder:
    """Documents fine, dies on the query: the prompt path is the one that must
    stay silent."""

    def embed_documents(self, texts):
        return np.zeros((len(texts), 4), dtype=np.float32)

    def embed_query(self, text):
        raise RuntimeError("model gone")


def skill_md(name, description=None, extra=()):
    head = ["---", "name: %s" % name]
    if description is not None:
        head.append("description: %s" % description)
    head += list(extra) + ["---", ""]
    return "\n".join(head) + "# %s\n\nbody\n" % name


def build(tmp_path):
    """The fixture tree + a cfg pointing at it. -> (cfg, root)."""
    root = str(tmp_path / "root")
    w(os.path.join(root, "render-clips", "SKILL.md"),
      skill_md("render-clips", "Render video clips on the box"))
    w(os.path.join(root, "legal", "deep", "legal-writing", "SKILL.md"),
      skill_md("legal-writing", "Draft a brief",
               extra=["when_to_use: appellant brief, motion"]))
    w(os.path.join(root, "no-desc", "SKILL.md"), skill_md("no-desc"))
    first = os.path.join(root, "dup-a", "tickets", "SKILL.md")
    second = os.path.join(root, "dup-b", "tickets", "SKILL.md")
    w(first, skill_md("delegate-tickets", "Submit tickets"))
    w(second, skill_md("delegate-tickets", "Submit tickets v2"))
    newer = os.path.getmtime(first) + 100
    os.utime(second, (newer, newer))
    cfg = {"skills": {
        "roots": [root],
        "cache": str(tmp_path / "cat.json"),
        "log": str(tmp_path / "picks.tsv"),
        "judge_url": "http://127.0.0.1:9/v1/chat/completions",
        "judge_key_file": str(tmp_path / "nokey"),
        "judge_timeout": 0.2,
    }}
    return cfg, root


def touch(path, seconds=100):
    stamp = os.path.getmtime(path) + seconds
    os.utime(path, (stamp, stamp))


class Resp:
    """The minimal context-manager response urllib.request.urlopen is documented
    to hand back."""

    def __init__(self, payload):
        self._payload = payload

    def read(self, _limit=-1):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def chat_payload(content):
    return json.dumps({"choices": [{"message": {"content": content}}]}).encode()


def log_lines(cfg):
    with open(cfg["skills"]["log"], encoding="utf-8") as fh:
        return [line for line in fh.read().split("\n") if line.strip()]


def test_scan_skips_dedupes_and_appends_when_to_use(tmp_path):
    cfg, root = build(tmp_path)
    got = skills.scan(cfg)
    by = {e["name"]: e for e in got}
    assert len(got) == 3
    assert sorted(by) == ["delegate-tickets", "legal-writing", "render-clips"]
    assert "no-desc" not in by
    # The newer of the two delegate-tickets files wins.
    assert by["delegate-tickets"]["description"] == "Submit tickets v2"
    assert by["delegate-tickets"]["path"] == os.path.join(root, "dup-b", "tickets",
                                                          "SKILL.md")
    # when_to_use is appended to the description, so the trigger phrases are
    # searchable text and not a key only this module can see.
    assert "appellant brief" in by["legal-writing"]["description"]
    assert by["legal-writing"]["description"].startswith("Draft a brief ")
    assert by["render-clips"]["path"] == os.path.join(root, "render-clips",
                                                      "SKILL.md")
    assert by["render-clips"]["mtime"] > 0
    # max_depth 4 default: three levels below the root still counts.
    assert skills.scan(cfg, extra_roots=[os.path.join(root, "no-desc")]) == got


def test_catalog_caches_and_rebuilds_on_mtime(tmp_path):
    cfg, root = build(tmp_path)
    emb = FakeEmbedder()
    first = skills.catalog(cfg, emb)
    assert emb.calls == 1
    assert len(first) == 3
    assert all(len(e["vec"]) == 4 for e in first)
    assert os.path.exists(cfg["skills"]["cache"])

    second = skills.catalog(cfg, emb)
    assert emb.calls == 1, "an untouched tree must cost no embedding"
    assert [(e["name"], e["vec"]) for e in second] == [(e["name"], e["vec"])
                                                       for e in first]

    touch(os.path.join(root, "render-clips", "SKILL.md"))
    third = skills.catalog(cfg, emb)
    assert emb.calls == 2, "a touched SKILL.md has to rebuild the vectors"
    assert [(e["name"], e["vec"]) for e in third] == [(e["name"], e["vec"])
                                                      for e in first]
    # No embedder and no cache is a silent catalog, not a crash.
    os.unlink(cfg["skills"]["cache"])
    assert skills.catalog(cfg, None) == []


def test_shortlist_orders_by_cosine(tmp_path):
    cfg, _root = build(tmp_path)
    emb = FakeEmbedder()
    entries = skills.catalog(cfg, emb)
    top = skills.shortlist(emb.embed_query("render it"), entries, 3)
    assert len(top) == 3
    assert top[0][1]["name"] == "render-clips"
    assert top[0][0] == 1.0
    assert [e["name"] for _s, e in top][0] == "render-clips"
    assert skills.shortlist(emb.embed_query("render it"), [], 3) == []


def test_pick_uses_judge_answer(tmp_path):
    cfg, _root = build(tmp_path)
    emb = FakeEmbedder()
    # The cosine likes render-clips (1.0) and the judge likes legal-writing (0.0);
    # the judge's word is what gets emitted.
    got = skills.pick(cfg, "render the brief", emb,
                      judge=lambda cfg, prompt, entries: "legal-writing")
    assert got["name"] == "legal-writing"
    assert got["source"] == "judge"
    assert got["cosine"] == 0.0
    assert got["path"].endswith(os.path.join("legal-writing", "SKILL.md"))
    fields = log_lines(cfg)[0].split("\t")
    assert fields[4] == "legal-writing"
    assert fields[5] == "legal-writing"
    assert fields[6] == "judge"


def test_pick_none_from_judge_is_silent(tmp_path):
    cfg, _root = build(tmp_path)
    emb = FakeEmbedder()
    assert skills.pick(cfg, "render a clip", emb,
                       judge=lambda cfg, prompt, entries: "none") is None
    lines = log_lines(cfg)
    assert len(lines) == 1
    fields = lines[0].split("\t")
    assert fields[4] == "none"
    assert fields[5] == "-"
    assert fields[6] == "-"
    assert fields[3].startswith("render-clips:1.00")


def test_pick_falls_back_to_cosine_when_judge_down(tmp_path):
    cfg, _root = build(tmp_path)
    emb = FakeEmbedder()
    down = lambda cfg, prompt, entries: None  # noqa: E731 - the dead-lane stub
    got = skills.pick(cfg, "render a clip", emb, judge=down)
    assert got["name"] == "render-clips"
    assert got["source"] == "cosine"
    assert got["cosine"] == 1.0
    # A floor above every score makes even a perfect cosine silent: the floor is
    # the only thing standing between an unrecognisable prompt and a bad pick.
    cfg["skills"]["fallback_min_cosine"] = 1.5
    assert skills.pick(cfg, "render a clip", emb, judge=down) is None


def test_ask_judge_parses_and_fails_open(tmp_path, monkeypatch):
    cfg, _root = build(tmp_path)
    cfg["skills"]["judge_model"] = "m"   # no /v1/models discovery GET
    entries = skills.scan(cfg)

    def send(content):
        monkeypatch.setattr(skills.urllib.request, "urlopen",
                            lambda req, timeout=None: Resp(chat_payload(content)))

    send("`Legal-Writing`.")
    assert skills.ask_judge(cfg, "draft the brief", entries) == "legal-writing"
    send("nothing fits")
    assert skills.ask_judge(cfg, "draft the brief", entries) is None
    send("none")
    assert skills.ask_judge(cfg, "draft the brief", entries) == "none"

    def boom(req, timeout=None):
        raise OSError("lane unreachable")

    monkeypatch.setattr(skills.urllib.request, "urlopen", boom)
    assert skills.ask_judge(cfg, "draft the brief", entries) is None
    # The body the lane sees: the shortlist as one line per skill, the setting's
    # model id, and no thinking block.
    seen = {}

    def capture(req, timeout=None):
        seen["body"] = json.loads(req.data.decode("utf-8"))
        seen["timeout"] = timeout
        return Resp(chat_payload("none"))

    monkeypatch.setattr(skills.urllib.request, "urlopen", capture)
    assert skills.ask_judge(cfg, "draft the brief", entries) == "none"
    assert seen["body"]["model"] == "m"
    assert seen["timeout"] == 0.2
    assert "- legal-writing: Draft a brief" in seen["body"]["messages"][1]["content"]
    assert "draft the brief" in seen["body"]["messages"][1]["content"]


def test_block_text():
    assert skills.block(None) == ""
    text = skills.block({"name": "x", "path": "/p/SKILL.md", "source": "judge",
                         "cosine": 0.5})
    assert "`x`" in text
    assert "(judge)" in text
    assert "/p/SKILL.md" in text


def test_pick_never_raises(tmp_path):
    cfg, _root = build(tmp_path)
    assert skills.pick(cfg, "render a clip", BrokenEmbedder()) is None
    # A catalog that cannot be built and a disabled section are equally silent.
    assert skills.pick(cfg, "render a clip", None) is None
    cfg["skills"]["enabled"] = False
    assert skills.pick(cfg, "render a clip", FakeEmbedder()) is None
    assert skills.block(skills.pick(cfg, "render a clip", FakeEmbedder())) == ""


def test_judge_sees_whole_catalog_in_name_order(tmp_path):
    cfg, _root = build(tmp_path)
    seen = []

    def judge(cfg, prompt, entries):
        seen.append([e["name"] for e in entries])
        return "none"

    assert skills.pick(cfg, "render a clip", FakeEmbedder(), judge=judge) is None
    assert seen == [["delegate-tickets", "legal-writing", "render-clips"]]


def test_scan_reads_folded_description_block(tmp_path):
    root = tmp_path / "root2"
    w(os.path.join(str(root), "lazy", "SKILL.md"),
      "---\n"
      "name: lazy\n"
      "description: >\n"
      "  Lazy senior dev mode: the smallest change\n"
      "  that fully solves the task.\n"
      "\n"
      "  Levels: lite, full, ultra.\n"
      "---\n"
      "# Lazy\n")
    entries = skills.scan({"skills": {"roots": [str(root)]}})
    assert [e["name"] for e in entries] == ["lazy"]
    assert entries[0]["description"] == (
        "Lazy senior dev mode: the smallest change that fully solves the task. "
        "Levels: lite, full, ultra.")
