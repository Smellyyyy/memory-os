# How it all fits together

One machine, one operator, many projects. The pieces and when each one acts.

## The pieces

| Piece | Lives at | Loaded when |
|---|---|---|
| Global standard | `<CLAUDE_CONFIG_DIR>/CLAUDE.md` | every session, every project |
| Project context | `<project>/CLAUDE.md` + `rules.md` | every session in that project |
| Project memory index | `<CLAUDE_CONFIG_DIR>/projects/<PROJECT_ID>/memory/MEMORY.md` | every session in that project |
| Memory fact files | same store, one file per fact | on demand, surfaced by recall |
| Head-project registries | `<HEAD_PROJECT>/references/ontology/*.yaml` | on demand, surfaced by recall or read by a tool |
| Gate rules | `<HEAD_PROJECT>/references/gates/*.yaml` + `<project>/.claude/gates/*.yaml` | by the dispatcher on every tool call |
| Menu skills | `<SKILLS_MENU_DIR>` | every session (descriptions only; body on fire) |
| Shelf skills | `<SKILLS_SHELF_DIR>` | when a CLAUDE.md or ticket names one |
| Project skills | `<project>/.claude/skills` | sessions in that project |
| Delegate overlays | `<project>/.claude/delegate/{common,<kind>}.md` | inside every ticket of that project |
| Tracker | `<project>/NEXT_SESSION.md` | session start |
| Launch pad + to-dos | `<project>/.launchpad/next-sessions.md`, `todos.json` | end session writes, next session reads |

## One session

**Start.** Claude Code loads the global `CLAUDE.md`, the project `CLAUDE.md`, and the project's
`MEMORY.md`. The project's SessionStart hook warns on size caps and orphan fact files. The session
reads `NEXT_SESSION.md`, confirms the one focus in a line, and begins.

**Every prompt.** Three `UserPromptSubmit` hooks run. `kb recall` prints pointers to the memory
files, registry records and tracker sections that match the prompt (eight on the first prompt, five
after, gated so quiet prompts get nothing). The delegation judge asks the local lane whether the
prompt reads as executor work and, if so, prints one line pointing at `delegate submit`. The gate
dispatcher runs any UserPromptSubmit rules. All three are fail-open: a broken hook is silent.

**Every tool call.** The gate dispatcher reads the rule rows and the per-session counters. A rule
that matches emits deny, ask or nudge; a shadow rule logs the intended verdict and nudges at most.
Before every `Agent` dispatch, `kb-agent-recall` hands the subagent the same pointers the session
got.

**Work.** The session model keeps supervision: read, diagnose, decide, brief, verify, report. The
executor work goes through tickets: `delegate context <kind>` to see what the lane will be told,
a task-only brief, `delegate submit` with outputs and checks, one background `delegate wait`, open
every output, `delegate grade`. Reusable rules for a project's tickets sit in its delegate overlays
so briefs stay short. Byte-exact small edits stay with the session; the `many-small-edits` and
`repeat-edit` gate rows point the third one at a ticket.

**Facts learned.** A new fact goes where it belongs the moment it is learned: a project-only fact
to a memory fact file with an index line the same session; a shared fact (names a vendor, API,
service, box, or another project's tool) to `facts.yaml` as a typed record; a machine fact to the
owning registry; point-in-time results to the project's `references/`. Skills get the four-bucket
placement test. Nothing is written twice.

**Compaction.** When the context fills, `precompact_guard.py` tells the summariser to keep open
loops with their next action, verification evidence, and unwritten facts, and logs the compaction so
the next session can re-read the original transcript.

**End.** "end session" runs the protocol (`docs/end-session.md`): grade every ticket, full-file
rewrites of every touched KB file, archive finished index lines, launch pad and to-dos, placement
test, registry update and lint, gate selfcheck, commit by explicit pathspec.

**Overnight.** The `kb.timer` reindexes every store and registry, backfills embeddings, and lints
(orphan fact files, dangling links, bloated index lines). The delegate queue keeps running tickets
that were submitted with `--after` dependencies or left in `waiting-lane`.

## Who owns what

- The **head project** owns the map: registries, gate rules, shared tools, the generated tools
  index. It never holds a sub-project's live state.
- A **work project** owns its CLAUDE.md, rules, tracker, memory store, project skills, delegate
  overlays, project gate rows, and its own `references/ontology.yaml` for nouns only it uses.
- The **shelf** owns every reusable method. A method that names a vendor or a box is wrong: the
  method points at a registry record instead.
- The **queue** owns pacing, the fan-out cap, retries, the lane wait, and the ledger of grades. The
  session never paces, never runs the lane directly, never restarts the queue while a ticket runs.
- The **operator** owns deletes, sends, spends, publishes, rule graduations, and the final verdict on
  every ticket.
