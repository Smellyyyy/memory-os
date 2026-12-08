# Memory

Claude Code keeps auto-memory per project. This is the convention every store follows.

## Where

`<CLAUDE_CONFIG_DIR>/projects/<PROJECT_ID>/memory/` where `<PROJECT_ID>` is the project's absolute
path with `:` `\` `/` and space each replaced by `-` (`C:\Users\you\projects\acme` ->
`C--Users-you-projects-acme`). One store per project. Never a second store for the same project;
never a store written by two projects. Each store is a git repo, committed at every end of session,
so a full-file rewrite always has an undo.

## Layout

| File | Loaded | Holds |
|---|---|---|
| `MEMORY.md` | every session | the index: one line per fact file, hard rules, who the operator is. Cap 16 KB, index line cap 500 chars (the lint fails above either). |
| `RULES.md` | on demand | standing rules that are not hard bans, API/reference pointers |
| `ARCHIVE.md` | on demand | index lines of finished or superseded work; the fact file stays, only the line moves |
| one file per fact | on demand, via recall | the fact |

`MEMORY.md` holds the map, never the content. Everything below the header is read on demand when
recall surfaces it or a task needs it.

## A fact file

```markdown
---
name: reference-payer-portal-login
description: "One line that says what this file knows; recall ranks on it, so make it specific."
metadata:
  type: user | feedback | project | reference
---

last-verified: 2026-10-24

## State
- what is true now, one bullet per fact, ids of the registry records it relies on

## Bans
- ⛔ a thing this project never does, with the date and the reason in five words
```

Four types. `user`: who the operator is (role, expertise, preferences). `feedback`: guidance the
operator gave on how to work, corrections and confirmed approaches, with a **Why** and a **How to
apply**, quoted in their words. `project`: ongoing work, goals, constraints not derivable from the
code or git history, with relative dates made absolute. `reference`: pointers to external resources
and the operating facts of a system.

**Current state only.** A fact file states what is true now, with one `last-verified:` date. When a
fact changes, replace the sentence. No dated layers, no "superseded" or "HISTORICAL" blocks, no old
numbers. History goes where recall and git can find it: a dated `fact` record in
`references/ontology/facts.yaml`, a research register under the head project's `references/`, the
project's `docs/archive/`, the store's own `git log -p -- <file>`. When the operator mentions a past
event that is not in memory, look it up there instead of saying it is unknown.

**Shared facts leave.** A fact that names a vendor, API, service, box, or another project's tool is
written to `facts.yaml` as a typed record; the memory file keeps the record id and nothing else.

**Stalled deliverables are deleted**, not archived; the tracker keeps the open loop.

## The index line

```
- [[reference-payer-portal-login|Payer portal login]] — one-line hook; ids: account:payer-x, fact:payer-x-mfa-2026-10-01; ⛔ never reset the MFA device
```

Link, hook, the registry ids it depends on, the bans. Every fact file gets its index line the same
session it is created, or it is an orphan and the lint says so. A line over 500 chars is bloat: the
detail moves into the file.

## Recall

`kb-tools` indexes every store, the head project's registries (one chunk per YAML record), every
`NEXT_SESSION.md`, `rules.md` and `CLAUDE.md` into one SQLite database with BM25, embeddings
(`all-MiniLM-L6-v2`, fp32, CPU) and a link graph fused by reciprocal rank. Hooks:

- `UserPromptSubmit`: `kb recall --hook` prints up to 8 pointers / 1000 bytes on a session's first
  prompt, up to 5 / 1500 bytes after, gated by prompt length and score so quiet prompts get nothing.
- `PreToolUse` on `Agent`: `kb-agent-recall` gives every subagent the same pointers, unconditionally.
- Nightly `kb.timer` (03:15): `kb index` then `kb consolidate` (embeddings backfill, overlap report).

`kb search '<topic>'` is the manual form; run it before dispatching any probe or research agent and
before re-deriving any past decision. `kb lint` fails on ORPHAN (fact file without an index line),
DANGLING (`[[link]]` to nothing) and BLOAT; NODATE, OVERLAP and UNSHARED are warnings. Thresholds are
biased toward firing: a false-positive pointer costs 100 bytes, a missed fact costs a wrong decision.
Config `~/.config/kb/kb.toml`; index `~/.cache/kb/index.sqlite`. Install: `skills/kb-search/SKILL.md`.

## Hygiene

- Trim a capped file to about 80% of the cap, never to just under it.
- Monthly: `kb lint` across all stores, move finished index lines to `ARCHIVE.md`, delete fact
  files for work that no longer exists.
- Memory never duplicates what the repo records (code structure, past fixes, git history,
  CLAUDE.md). If asked to remember one of those, record the non-obvious part only.
