import os

from kb import config, corpus


def load(kbconfig):
    return config.load_config(env=kbconfig[1])


def test_temp_store_is_excluded(kbconfig):
    cfg = load(kbconfig)
    recs = corpus.discover(cfg, [])
    assert not [r for r in recs if "Temp" in r.path]
    assert [r for r in recs if r.path.endswith("fact_00.md")]


def test_tiers_and_types(kbconfig):
    cfg = load(kbconfig)
    by = {os.path.basename(r.path): r for r in corpus.discover(cfg, [])}
    assert (by["MEMORY.md"].tier, by["MEMORY.md"].type) == (0, "index")
    assert (by["machine-facts.md"].tier, by["machine-facts.md"].type) == (0, "registry")
    assert (by["fact_00.md"].tier, by["fact_00.md"].type) == (1, "fact")
    assert (by["CLAUDE.md"].tier, by["CLAUDE.md"].type) == (2, "tracker")
    assert by["MEMORY.md"].store == "-home-user-Demo"
    assert by["CLAUDE.md"].store == ""


def test_frontmatter_type_overrides_derived(kbconfig, tmp_path):
    root = os.path.join(str(tmp_path), "projects", "-home-user-Demo", "memory")
    with open(os.path.join(root, "typed.md"), "w", encoding="utf-8") as fh:
        fh.write("---\nname: Typed\nmetadata:\n  type: opinion\n---\n\n# Typed\n\nbody\n")
    cfg = load(kbconfig)
    rec = [r for r in corpus.discover(cfg, []) if r.path.endswith("typed.md")][0]
    assert rec.type == "opinion"
    assert rec.title == "Typed"
    assert rec.tier == 1


def test_last_verified_from_body_form(kbconfig):
    cfg = load(kbconfig)
    rec = [r for r in corpus.discover(cfg, []) if r.path.endswith("fact_00.md")][0]
    assert rec.last_verified == "2026-08-01"
    und = [r for r in corpus.discover(cfg, []) if r.path.endswith("undated_fact.md")][0]
    assert und.last_verified is None


def test_malformed_frontmatter_does_not_raise():
    lines = ["---", "name: [unclosed", "  : : :", "---", "body"]
    fm, start = corpus.parse_frontmatter(lines)
    assert start == 4
    assert isinstance(fm, dict)


def test_oversized_file_is_skipped(kbconfig, tmp_path):
    root = os.path.join(str(tmp_path), "projects", "-home-user-Demo", "memory")
    with open(os.path.join(root, "huge.md"), "w", encoding="utf-8") as fh:
        fh.write("x" * 3000000)
    cfg = load(kbconfig)
    cfg["stores"]["max_file_bytes"] = 2097152
    assert not [r for r in corpus.discover(cfg, []) if r.path.endswith("huge.md")]


def test_registry_parser_reads_backticked_path(kbconfig, tmp_path):
    cfg = load(kbconfig)
    got = corpus.parse_registry_projects(cfg["head"]["registry"], [])
    assert got == [("Demo", os.path.join(str(tmp_path), "Demo")),
                   ("Widget", os.path.join(str(tmp_path), "Widget"))]


def test_nested_store_roots_longest_wins(kbconfig, tmp_path):
    """The controller's amendment: when two store roots match a path, the
    LONGEST matching root owns it -- whatever order the roots are listed in."""
    outer = os.path.join(str(tmp_path), "nest", "outer")
    inner = os.path.join(outer, "inner")
    os.makedirs(inner, exist_ok=True)
    with open(os.path.join(outer, "top.md"), "w", encoding="utf-8") as fh:
        fh.write("# Top\n")
    with open(os.path.join(inner, "deep.md"), "w", encoding="utf-8") as fh:
        fh.write("# Deep\n")

    def stores(roots):
        cfg = load(kbconfig)
        cfg["stores"]["roots"] = roots
        by = {os.path.basename(r.path): r for r in corpus.discover(cfg, [])}
        return by["top.md"].store, by["deep.md"].store

    assert stores([outer, inner]) == ("outer", "inner")
    assert stores([inner, outer]) == ("outer", "inner")


def test_registry_project_tree_is_discovered(kbconfig, tmp_path):
    """tree_files + tree_globs are walked for NON-head registry projects, and
    the head project is skipped by that loop rather than discovered twice."""
    cfg = load(kbconfig)
    recs = corpus.discover(cfg, [])
    by_path = {r.path: r for r in recs}
    assert len(by_path) == len(recs), "a path was recorded more than once"

    wc = os.path.realpath(os.path.join(str(tmp_path), "Widget", "CLAUDE.md"))
    wn = os.path.realpath(
        os.path.join(str(tmp_path), "Widget", "references", "notes.md"))
    assert (by_path[wc].tier, by_path[wc].type, by_path[wc].store) == (2, "tracker", "")
    assert (by_path[wn].tier, by_path[wn].type, by_path[wn].store) == (2, "tracker", "")

    dc = os.path.realpath(os.path.join(str(tmp_path), "Demo", "CLAUDE.md"))
    mf = os.path.realpath(
        os.path.join(str(tmp_path), "Demo", "references", "machine-facts.md"))
    assert len([r for r in recs if r.path == dc]) == 1
    assert (by_path[mf].tier, by_path[mf].type) == (0, "registry")


def test_discover_with_empty_head_yields_only_store_files(tmp_path, store, kbconfig):
    """The shipped DEFAULTS name no head project. With `head.path` empty the
    registry parse, the references glob and the head tree files are all skipped,
    so the corpus is exactly the store files -- and no registry warning is
    raised for the head that was never configured."""
    p = os.path.join(str(tmp_path), "nohead.toml")
    with open(p, "w", encoding="utf-8") as fh:
        fh.write("\n".join([
            "[stores]",
            'roots = ["%s/projects/*/memory"]' % str(tmp_path),
            "[index]",
            'path = "%s/nohead.sqlite"' % str(tmp_path),
            'lock_path = "%s/nohead.lock"' % str(tmp_path),
            "",
        ]))
    cfg = config.load_config(env={"KB_CONFIG": p})
    assert cfg["head"] == {"name": "", "path": "", "registry": "",
                           "references_glob": ""}

    warnings = []
    recs = corpus.discover(cfg, warnings)
    assert warnings == []
    assert recs, "the fixture store should still be discovered"
    root = os.path.realpath(store)
    outside = [r.path for r in recs if not r.path.startswith(root + os.sep)]
    assert outside == []
    # The kbconfig fixture planted a head tree (Demo/, Widget/) next door; with
    # no head configured none of it may appear, and nothing is tier 0 registry.
    assert not [r for r in recs if r.type == "registry"]
    assert all(r.store == "-home-user-Demo" for r in recs)


def test_references_glob_accepts_list(tmp_path, kbconfig):
    """head.references_glob may be a list; a YAML ontology file matched by the
    second pattern is discovered and classified tier 0 registry."""
    cfg_path, env = kbconfig
    onto = os.path.join(str(tmp_path), "Demo", "references", "ontology")
    os.makedirs(onto)
    with open(os.path.join(onto, "boxes.yaml"), "w", encoding="utf-8") as fh:
        fh.write("boxes:\n  - id: box-a\n    os: ubuntu\n    status: live\n")
    text = open(cfg_path, encoding="utf-8").read()
    text = text.replace(
        'references_glob = "%s/Demo/references/*.md"' % str(tmp_path),
        'references_glob = ["%s/Demo/references/*.md", '
        '"%s/Demo/references/ontology/*.yaml"]' % (str(tmp_path), str(tmp_path)))
    with open(cfg_path, "w", encoding="utf-8") as fh:
        fh.write(text)
    cfg = config.load_config(env=env)
    assert isinstance(cfg["head"]["references_glob"], list)
    warnings = []
    recs = corpus.discover(cfg, warnings)
    hit = [r for r in recs if r.path.endswith("ontology/boxes.yaml")]
    assert len(hit) == 1 and hit[0].type == "registry", hit
    md = [r for r in recs if r.path.endswith("references/project-registry.md")]
    assert md and md[0].type == "registry"


def test_registry_parser_reads_yaml(tmp_path):
    p = os.path.join(str(tmp_path), "projects.yaml")
    with open(p, "w", encoding="utf-8") as fh:
        fh.write("projects:\n"
                 "  - id: alpha\n"
                 "    path: %s\n"
                 "    status: active\n"
                 "  - id: beta\n"
                 "    path: null\n"
                 "    status: retired\n"
                 "  - id: gamma\n"
                 "    path: null\n"
                 "    status: active\n" % os.path.join(str(tmp_path), "Alpha"))
    warnings = []
    got = corpus.parse_registry_projects(p, warnings)
    assert got == [("alpha", os.path.join(str(tmp_path), "Alpha"))]
    assert [w for w in warnings if "no usable path" in w] == \
        ['registry row %r has no usable path' % "gamma"]
