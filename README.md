# Memory OS - an operating standard for Claude Code

A personal operating system for Claude Code, built for a solo operator running many projects on one
machine. `CLAUDE.md` is installed as your **global** Claude instructions and applies in every repo.
Around it sits a fixed structure: one head project that holds the map, typed registries, one memory
store per project, two tiers of skills, a local-AI ticket queue that does the executor work, a gate
dispatcher that enforces rules mechanically, a knowledge-base index that recalls facts on every
prompt, and one end-session protocol.

This is a template. Every `<ANGLE_BRACKET>` is a placeholder. Fill them per `ADAPT.md`.

## Recall runs on your CPU: check it before you change the model

The knowledge-base index embeds every chunk with a small local model. It needs no GPU, no embedding
API and no key. The default is `sentence-transformers/all-MiniLM-L6-v2` as fp32 ONNX, about 90 MB,
downloaded on the first `kb index`. It is fast on every x86 CPU, so a fresh install needs no
hardware check.

The check matters the moment you pick a different model. An int8-quantised model has a fast path
only on a CPU with VNNI. Without VNNI the smaller file is the slower one. Measured on a 16-core
desktop CPU without VNNI, over a real index:

| Model | Build | Chunks per second |
|---|---|---|
| `sentence-transformers/all-MiniLM-L6-v2` (default) | fp32 | 154 |
| `BAAI/bge-small-en` | fp32 | 30 |
| `BAAI/bge-small-en-v1.5` | int8 | 3.2 |

On that machine the int8 model made a full index build take about 28 minutes. The fp32 default
does it in 22 seconds, and it also retrieved better on a ten-query probe of a real KB (hit@1 of 9
against 7 for both bge builds).

See what your CPU has:

    grep -o -m1 -E 'avx512_vnni|avx_vnni' /proc/cpuinfo

No output means no VNNI: keep the default. A match means the int8 `BAAI/bge-small-en-v1.5` is an
option. It is also 384-dim, so only `embed_model` in `kb.toml` changes.

Nothing switches the model for you. `kb index --status` prints `cpu_vnni` and
`embed_model_quantised`, and `kb index` warns when an int8 model is set on a CPU without VNNI.
Changing the model rebuilds every stored vector, so decide before the first build. The full notes
are in `skills/kb-search/SKILL.md` and `kb-tools/kb.toml.example`.

## Files here

| Path | What it is |
|---|---|
| `CLAUDE.md` | The Global Operating Standard, 14 rules. Goes in your Claude config dir. |
| `ADAPT.md` | Every placeholder, what you must create yourself, the hook wiring. |
| `NEW_PROJECT_BOOTSTRAP.md` | The canonical setup run for every new project (rule 9). |
| `docs/how-it-fits.md` | One session, start to end, and which piece acts when. Read this first. |
| `docs/memory.md` | The memory store: layout, fact-file format, index lines, current-state-only, recall. |
| `docs/skills.md` | Two tiers of skills and the four-bucket placement test. |
| `docs/delegation.md` | The ticket queue: kinds, briefs, overlays, checks, grading, lessons. |
| `docs/gates.md` | The gate dispatcher: rules as YAML rows, check types, shadow to deny, selfcheck. |
| `docs/ontology.md` | Typed YAML registries in the head project: schema, records, lint. |
| `docs/end-session.md` | The end-session protocol, step by step. |
| `docs/splitting-a-monolith.md` | Taking one oversized project apart into a head project plus work projects. |
| `references/ontology/schema.yaml` | The registry schema (copy into your head project). |
| `references/ontology/*.example.yaml` | Example registry records to start from. |
| `references/gates/10-global.yaml` | Starter gate rules (copy into your head project; most start in shadow). |
| `tools/` | Head-project tools: gate dispatcher + `gates/` package, ontology lint, tools-index builder, PreCompact guard, delegation judge hook. |
| `skills/` | Menu-tier skills shipped with the template (`kb-search`, `code-search`, `humanizer`, `ai-tell-gate`, `comfyui-operator`). |
| `kb-tools/` | The `kb` CLI: one SQLite index over every memory store, registry and tracker; the recall hooks; `kb code`, symbol-aware search over a source repo (`windows/install.sh` for a Windows box). |

## Architecture

**Head project.** One project sits at the top and holds the map, never the content. It owns
`references/ontology/` (typed registries: projects, boxes, services, accounts, assets, actions,
rules, facts), `references/gates/` (gate rules), `references/tools-index.md` (generated), and the
`tools/` that every other project's hooks call. The head project never copies live sub-project
state: a project record is a path, a purpose, a memory store, a tracker, a status.

**Typed registries, not prose.** Anything more than one project needs is a YAML record with a fixed
field contract (`schema.yaml`), linked by id, one id in exactly one file, `last-verified` on every
record, checked by `tools/ontology_lint.py`. A record is about 50 tokens; a prose registry row was
about 230, and prose registries turn into logs. `docs/ontology.md`.

**Per-project memory stores.** Claude Code keeps auto-memory per project under
`<CLAUDE_CONFIG_DIR>/projects/<PROJECT_ID>/memory/`. Each store is `MEMORY.md` (the index, always
loaded), `RULES.md` (standing rules, on demand), `ARCHIVE.md` (index lines of finished work), plus one
file per fact with YAML frontmatter. A fact file holds current state only; history lives in dated
registry records, archives and git. Each store is a git repo. `docs/memory.md`.

**KB recall on every prompt.** `kb-tools` indexes every memory store, registry, tracker and
CLAUDE.md into one SQLite database (BM25 + embeddings + graph; the embedding model runs on the CPU,
see the section at the top). A `UserPromptSubmit` hook prints up
to eight matching file pointers under the prompt; a `PreToolUse` hook on `Agent` does the same for
every subagent dispatch. A nightly timer reindexes and lints (orphans, dangling links, bloat).

**Two tiers of skills.** The menu (`<SKILLS_MENU_DIR>`) is loaded every session and kept tiny:
routers and the few skills that must fire on their own. The shelf (`<SKILLS_SHELF_DIR>`) holds every
universal playbook and is NOT in the menu; a project CLAUDE.md or a ticket points at one when needed.
Project skills live in `.claude/skills/`. `docs/skills.md`.

**Supervisor and executor.** The session model supervises: diagnoses, decides, briefs, verifies,
reports. The local model lane executes through the `delegate` ticket queue: one kind per ticket,
mechanical checks before a human looks, a grade and a lesson per ticket, lessons promoted back into
the kind prompt. `docs/delegation.md`.

**Gates: rules as data.** One hook script registered on PreToolUse, Stop and UserPromptSubmit reads
YAML rule rows and emits deny, ask or nudge. A rule carries its strike history. New rules start in
shadow and graduate on the operator's word after a replay over the log. Rule 11 says the third
violation of any rule becomes a row that same session. `docs/gates.md`.

**One open-work tracker per project.** `NEXT_SESSION.md` and nothing else. Completed sections move
to `docs/archive/`; the queue is re-ranked.

**End-session protocol.** "end session" runs the same routine everywhere: rewrite every touched KB
file, archive finished index lines, write the launch pad and to-dos, re-run the skill placement
test, write shared facts to the registry, lint, commit by explicit pathspec. `docs/end-session.md`.

**Surviving compaction.** `tools/precompact_guard.py` injects preservation instructions before the
transcript is summarised and logs each compaction so a later session can re-read the original.

## Why these rules exist

None of these were designed in the abstract. Each one is the scar tissue of a real failure: a
confident "it is done" that had never been verified; a fact stated from memory that had gone stale
months earlier; a cleanup pass that walked through a symlink and deleted live data; a second tracker
that quietly disagreed with the first; a size cap that nothing checked until the file was four times
over; a session that spent its tokens hand-editing files a local model would have written for free.
The rules read as blunt and over-specified because the softened versions did not hold. Keep them
literal.

## How to adopt this

1. **Pick your paths.** Head project, menu skills dir, shelf dir, bootstrap file, changelog. Write
   them into `ADAPT.md` next to each placeholder.
2. **Install the standard.** Fill every placeholder in `CLAUDE.md`, then copy it to your Claude
   config dir as `CLAUDE.md` (`~/.claude/CLAUDE.md`). It now loads in every project.
3. **Create the head project.** Copy `tools/` and `references/` from this repo into it (the tools need
   `python -m pip install --user pyyaml`). Rename the
   `*.example.yaml` registries, seed `projects.yaml` with the projects you already have, run
   `python tools/ontology_lint.py` until it exits 0.
4. **Create both skills dirs.** Menu at your Claude config dir + `/skills` (drop this repo's `skills/`
   there), shelf wherever you chose (start empty; every new playbook goes there).
5. **Install the knowledge-base index.** Copy `kb-tools/` to `~/kb-tools`, follow the Install
   section of `skills/kb-search/SKILL.md` (venv, `pip install -e '.[embed,code]'`, `kb.toml`, first
   `kb index`, the hooks, the nightly timer). Keep the default embedding model unless the CPU check
   at the top of this page says int8 is fast on your machine.
6. **Wire the hooks.** The `settings.json` block in `ADAPT.md`: recall, agent recall, gate
   dispatcher, PreCompact guard. Restart Claude Code; hooks reach new sessions only. Run
   `python tools/hook_gate_dispatcher.py --selfcheck` and read `selfcheck: OK`.
7. **Stand up a delegate queue** if you run a local model lane. The queue itself is not in this
   repo; `docs/delegation.md` and `skills-shelf/delegate-tickets` describe its contract (kinds,
   briefs, checks, grades) closely enough to build one. List it under rule 8 once it runs.
8. **Place the bootstrap.** Fill the placeholders in `NEW_PROJECT_BOOTSTRAP.md` and put it at
   `<BOOTSTRAP_FILE>`. Rule 9 points every new project at this exact file.
9. **Bootstrap your first project.** Copy the bootstrap into a new folder, open Claude Code there,
   say "Set up this project per NEW_PROJECT_BOOTSTRAP.md." Add the project record; lint.
10. **Log rule changes.** Create `<OS_CHANGELOG>` and append a dated entry every time you change a
    rule, with the failure that motivated it.

If you are starting from one oversized project instead of from nothing, read
`docs/splitting-a-monolith.md` before step 3.

## Working notes

- The standard is deliberately absolutist about verification and deletes. Do not add "unless it is
  obviously fine" escape hatches; those are the exact clauses that failed before.
- Rules 1 through 3 are the load-bearing ones. Everything else is structure that keeps them cheap to
  follow.
- Rule 13 is model-independent here: whatever model drives the session supervises, and the local
  lane executes. Name the models in your copy if you want to pin the split to one session model.

## License

MIT, see `LICENSE`. `skills/humanizer` is third-party work under its own MIT license
(`skills/humanizer/LICENSE`).
