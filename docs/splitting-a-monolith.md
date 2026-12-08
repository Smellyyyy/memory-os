# Splitting a monolith

The starting point this page is for: one Claude Code project that has grown to hold every kind of
work (website, apps, back office, clients), a memory store of a thousand-plus files most of which
are finished-work logs, a top-level folder with thousands of loose files, and every session loading
the same index whether it is fixing a web page or running payroll. Searches come back noisy and each
session pays for context it never uses.

The OS answer is the head-project pattern. Nothing here is new; it is the structure above applied
to an existing tree.

## The shape

```
<HEAD_PROJECT>/                      the company core: the map, never the content
  CLAUDE.md                          head-project context (small)
  references/ontology/*.yaml         projects, accounts, services, assets, rules, facts
  references/gates/*.yaml            global gate rows
  tools/                             dispatcher, lint, index builder, hooks
  NEXT_SESSION.md                    the head project's own open loops only
<work project 1>/  (web and marketing)
<work project 2>/  (apps)
<work project 3>/  (back office)
<work project n>/  ...
```

Each work project is a full OS project: its own `CLAUDE.md`, `rules.md`, `NEXT_SESSION.md`,
memory store, `.claude/skills`, `.claude/delegate` overlays, `.claude/gates`. Its CLAUDE.md names the
shared truths it depends on by pointing at head-project files; it never copies them.

Shared truths (entity names, brand rules, pricing pointers, the compliance red lines, who the
clients are) live in exactly one place:

- a fact every project must obey: a `rule` record in `rules.yaml`, referenced by id from the
  project records and quoted in the project CLAUDE.md's hard-rules section where it bites;
- a vendor, account or login route: an `account` record;
- a client, a store, a repo, a dataset: an `asset` record;
- a one-off verified fact: a `fact` record.

`@import` in a CLAUDE.md works for a small shared block that every session genuinely needs on every
prompt (the PHI rule, the entity names). Keep that block under a page. Everything else is reached
through recall and the registry, not loaded.

## Where the work actually happens

Split by where a session does its work, not by org chart. Five is a normal count. The test for a
boundary: a session in project A almost never needs a file that lives in project B. When it does,
that file is a shared truth and moves to the head project.

## Moving the memory

1. Freeze: commit the old store as it is (it is git history from here).
2. Classify every file in the old store: a current fact (keep, assign to one project), a
   finished-work log (its index line goes to that project's `ARCHIVE.md`, the file is deleted or
   moved to `docs/archive/` in the project repo), a shared fact (a registry record, then delete the
   file), stale (delete).
3. Create each new store (bootstrap Step 6) and move the kept fact files in; rewrite each to current
   state only (`docs/memory.md`); give each its index line; `kb lint` clean.
4. The old store's `MEMORY.md` becomes empty of index lines; the old project record in
   `projects.yaml` is retired or becomes one of the work projects.

Expect the file count to fall by an order of magnitude. A memory store with a few dozen current
fact files and a 10 KB index is normal.

## Moving the files

The top-level folder of the old project is a work project now; the other work projects get their
own folders. Move files with `git mv`, by area, one commit per area with an explicit pathspec.
Loose files at the top level that belong to no area go to `docs/archive/` or are deleted. The tools
each area uses go to that project's `tools/`; a tool two areas use goes to the head project's
`tools/` and gets a row in the generated tools index.

## Order of work

1. Head project first: `tools/`, `references/`, `projects.yaml` with every planned project
   (status `parked` until it exists), lint clean, hooks wired, selfcheck OK.
2. One work project at a time: bootstrap it, move its files, move its memory, point its CLAUDE.md
   at the shared truths, run a real session in it, end session.
3. The old project last: what is left is either the final work project or archive.
4. Rule 14 throughout: nothing stays with a "moved, do not use" note. Git is the archive.

Each step is a session with its own launch-pad entry. Do not plan the whole split in one tracker
section; write the next entry when the previous one ends.
