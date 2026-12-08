# NEW PROJECT BOOTSTRAP

> **Purpose:** Stand up a new Claude Code project that mirrors the operating structure
> (CLAUDE.md + rules + two-tier memory + NEXT_SESSION tracker + folder index + **the KB-health
> enforcement hook**) **without duplicating skills**. Skills are two-tier (global rule 9): the
> **menu** (`<SKILLS_MENU_DIR>`) loads in EVERY project including this new one - zero setup, kept
> tiny on purpose; the **shelf** (`<SKILLS_SHELF_DIR>`) holds every universal playbook, NOT in the
> menu, and the new project's CLAUDE.md names the ones it uses; **project-specific skills** stay in
> their home project, and you link one into this project only in the rare case it genuinely applies
> here too. Every other file (context, rules, memory) is scaffolded fresh and owned by the new project.
>
> **Two things every new project is born WITH (not bolted on later):**
> 1. **Enforcement, not rules-only.** A project with a 30KB cap and nothing checking it grows past
>    100KB before a human notices. Step 4 scaffolds the portable `kb_health` SessionStart WARN hook
>    so the caps are *checked* from session one.
> 2. **Cross-OS portability (global rule 7).** Every script, hook, or automation must run on every OS
>    the operator actually uses - tolerant interpreter launch (`python3`, fall back to `python`),
>    paths through a single `repo_root()`-style resolver (env override, then per-OS fallbacks), no
>    enforcement written in a shell that exists on only one OS. Author every command below with all
>    target OSes in mind.
>
> **Placeholders:** `<ANGLE_BRACKET>` values are machine-level and filled in once by the adopter (see
> `ADAPT.md`). `{{DOUBLE_BRACE}}` values are per-project and produced by the Step 0 interview.
>
> **How to use:** Copy this file into the root of a brand-new project folder, open Claude Code
> there, and say: **"Set up this project per NEW_PROJECT_BOOTSTRAP.md."**
> Claude runs the steps below in order. No admin rights needed (links do not require elevation).

---

## 0. Discovery - interview the user, then synthesize

Do **not** treat setup as filling in a form. Run a real discovery interview. The depth of this
interview determines the quality of every file you scaffold later - a shallow pass produces a thin
operating system. Go deep.

The interview produces these variables (used throughout the rest of the bootstrap):

| Var | Meaning | Example |
|-----|---------|---------|
| `{{PROJECT_NAME}}` | Display name (default: folder name) | `Acme Wellness` |
| `{{ONE_LINER}}` | One-line description / mission | `DTC supplement brand. Sleep is the hero SKU.` |
| `{{ROLE}}` | The role Claude plays here - **derive it; do not demand it** | `CMO + Senior Strategist` |
| `{{PROJECT_DIR}}` | Absolute path of this project (the cwd) | `D:\projects\acme` |
| `{{SHARE_SKILLS}}` | The relevant project-tier skill subset - **recommended, not `all`** | `(none)` |

`{{SKILLS_SOURCE}}` (project-tier candidates only) is `<SKILLS_SOURCE>`. The menu
(`<SKILLS_MENU_DIR>`) loads everywhere and shelf skills (`<SKILLS_SHELF_DIR>`) are reached by a
pointer line in the new CLAUDE.md, so neither needs a decision here beyond which shelf skills to name.

### 0a. Establish the information situation (the fork)

List the project folder first, then ask the user:

> **"Is this folder empty, or are there documents - a spec, plan, notes, a README - for me to examine first?"**

- **Documents exist** -> read all of them *before* asking anything. They answer many of the questions
  below for free. Then run the interview only for what the documents do not already settle, and
  present your inferences for confirmation.
- **Empty folder** -> run the full interview from scratch.

### 0b. The discovery interview

Work through the question bank below. Rules of engagement:

- **One question at a time.** Conversational, not a wall of fields.
- **Go deep - ask everything.** Dozens of questions is expected; 50-100 if the project warrants it.
  The user will skip anything they do not want to answer, so never pre-emptively trim the bank.
- **Branch by domain.** Once you learn whether this is software, a brand, research, etc., the
  follow-ups change. Pursue threads that open up.
- **Derive, do not interrogate, where you can.** Role especially: infer it from the answers and
  propose it; ask directly only if it stays genuinely ambiguous.

| Theme | Questions to draw from | Feeds |
|-------|------------------------|-------|
| **A - Identity & purpose** | What are you building (one breath)? The mission / problem it solves? Why now? What stage (idea / building / scaling / maintenance)? The tangible deliverable? Has it been attempted before - prior version, what worked, what did not? What does success look like at 3 mo / 12 mo? How is success measured? What would failure look like? | `{{ONE_LINER}}`, README |
| **B - Domain & market** | What field / category? Who is it for (segments)? Value proposition / differentiation? Competitors & alternatives? Market timing? Domain jargon I should learn? | `{{ROLE}}`, skills relevance |
| **C - You (identity)** | Who are you? Role / title? Background & expertise (domain + technical)? Solo / team / agency / employee? If team - who else, their roles, how do I interact with them? Stakeholders you must satisfy (boss, investors, clients)? Timezone & working hours? How technical are you (so I calibrate explanations)? | memory -> User/Identity |
| **D - My role & autonomy** | What role should I play *(propose from A-C; ask only if unclear)*? Strategist / executor / advisor / reviewer / pair? Propose-then-wait, or act-then-report? Which decisions are mine vs. yours? What tone do you want from me (blunt / encouraging / formal)? What do you NOT want me to do that AI assistants usually get wrong? | `{{ROLE}}`, rules |
| **E - Constraints, rules & risk** | Anything I must **NEVER** do? Compliance / legal / regulatory limits? Privacy & data-handling rules? Irreversible or destructive actions that always need confirmation first? Spend limits? Anti-goals - what is explicitly out of scope? | rules -> Hard Rules, memory -> Hard Rules |
| **F - Voice & content** *(if relevant)* | Brand / tone of voice? Audience reading level? Words or phrases to use / avoid? Reference examples you admire? | rules -> Copy/Content |
| **G - Workflow & cadence** | How should a session run? What does "done" mean here? How do you want progress reported? How often will we work together? Any rituals (weekly report, standup)? Preferred artifact formats? | rules, CLAUDE.md |
| **H - Priorities & roadmap** | The #1 thing to get done first? Next 2-3 (the priority queue)? Deadlines / time pressure? What is blocked, and on what? What is parked for someday? | NEXT_SESSION.md |
| **I - Tools, integrations & assets** | Platforms / SaaS in play? APIs / accounts / keys, and where they live? Existing repos / docs / assets I should know about? Where does finished work get published / delivered? Tech stack (if software)? | CLAUDE.md -> Tool Notes, skills |
| **J - Resources & budget** | Project budget? Tool / ad spend limits? Time budget (hours/week)? Team or contractor resources? | rules, NEXT_SESSION.md |
| **K - Relationship & expectations** | One-off project or ongoing engagement? How long do you expect this to run? Should I teach / explain as I go, or just execute? What does an excellent result look like - any gold-standard examples? Authoritative sources I should consult for this domain? | CLAUDE.md, memory |
| **L - Skills relevance** | *(Menu skills load everywhere and shelf skills are named in CLAUDE.md - decide only which shelf skills this project names. For PROJECT-TIER sharing only: read the skill list at `{{SKILLS_SOURCE}}`, map each against the domain from A-B, and recommend only skills that genuinely apply to this project despite being project-owned. Show the proposed list; let the user approve, add, or remove. Default to **none** - most project-tier skills are entangled with their home project's business, and their generic layers already live in the universal tier.)* | `{{SHARE_SKILLS}}`, Step 3 |

### 0c. Synthesize & confirm

Before writing any files, play back in one summary for the user to confirm or correct:

- `{{PROJECT_NAME}}`, `{{ONE_LINER}}`, `{{ROLE}}`, `{{PROJECT_DIR}}`
- The recommended skill subset (`{{SHARE_SKILLS}}`)
- The seed content you will pre-populate downstream: Hard Rules, the priority queue, User/Identity,
  Tool Notes

Only after confirmation, proceed to Step 1.

---

## 1. Derive the memory path

Claude Code stores per-project auto-memory at:

```
<CLAUDE_CONFIG_DIR>/projects/<PROJECT_ID>/memory/
```

`<PROJECT_ID>` is the absolute project path with every `:` `\` `/` **and space** replaced by `-`.
Examples: `D:\acme` -> `D--acme`; `D:\projects\acme` -> `D--projects-acme`;
`D:\Acme Consulting` -> `D--Acme-Consulting` (spaces hyphenate too).

PowerShell to compute it:

```powershell
$proj = (Get-Location).Path
$id   = $proj -replace '[:\\/ ]', '-'
$mem  = Join-Path $env:USERPROFILE ".claude\projects\$id\memory"
New-Item -ItemType Directory -Force -Path $mem | Out-Null
Write-Output "Memory dir: $mem"
```

Bash equivalent:

```bash
proj="$(pwd)"
id="$(printf '%s' "$proj" | tr ':\\/ ' '-')"
mem="$HOME/.claude/projects/$id/memory"
mkdir -p "$mem"
echo "Memory dir: $mem"
```

> **Verify:** if this project already has a memory dir, the session's system-reminder shows a line
> like `Contents of .../memory/MEMORY.md (user's auto-memory ...)`. That path is authoritative -
> use it over the derived one if they ever differ.

`{{MEMORY_PATH}}` = the value printed above.

---

## 2. Create the folder skeleton

Mirror the parts of the layout that are structural (not business-specific):

```powershell
$dirs = @(
  ".claude\skills",          # skill links land here (Step 3)
  ".claude\hooks",           # enforcement hooks (Step 4)
  ".claude\delegate",        # ticket overlays: common.md + <kind>.md (global rule 13)
  ".claude\gates",           # project gate rows (global rule 11)
  ".launchpad",                   # launch pad + todos written at end session (global rule 10)
  "staged",                  # approval-gated built artifacts - NEVER auto-deleted (Step 4d)
  "docs\archive",            # retired/completed work
  "tools",                   # reusable scripts (+ README line each)
  ".tmp",                    # disposable one-off scratch only
  "references",              # point-in-time snapshots, not standing rules
  "assets",                  # images / media / exports
  "operations"               # invoices, finance, ops artifacts (optional)
)
$dirs | ForEach-Object { New-Item -ItemType Directory -Force -Path $_ | Out-Null }
```

Bash: `mkdir -p .claude/skills .claude/hooks .claude/delegate .claude/gates .launchpad staged docs/archive tools .tmp references assets operations`

Adjust the optional dirs (`assets`, `operations`) to the project's domain. Do not create empty
business folders the project will not use.

---

## 3. Share project-tier skills (optional; per-skill links - no copying)

**Usually skipped.** Menu skills (`<SKILLS_MENU_DIR>`) already load in this project, and shelf
skills (`<SKILLS_SHELF_DIR>`) are reached by the pointer lines in `CLAUDE.md` - neither needs
linking. Run this step only for the project-tier skills approved in row L: link any foreign
project skill that genuinely applies here too. Links are live pointers - edit the skill in its home project
and the change is instantly visible everywhere.
and the change is instantly visible everywhere.

**PowerShell (Windows junctions):**

```powershell
$src = "<SKILLS_SOURCE>"
$dst = Join-Path (Get-Location).Path ".claude\skills"
New-Item -ItemType Directory -Force -Path $dst | Out-Null

# To share a subset instead of all, replace the Get-ChildItem line with an explicit list:
# $names = @('skill-a','skill-b'); $skills = $names | ForEach-Object { Get-Item (Join-Path $src $_) }
$skills = Get-ChildItem -Path $src -Directory

foreach ($s in $skills) {
  $link = Join-Path $dst $s.Name
  if (Test-Path $link) { Write-Output "skip (exists): $($s.Name)"; continue }
  New-Item -ItemType Junction -Path $link -Target $s.FullName | Out-Null
  Write-Output "linked: $($s.Name)"
}
```

**Bash (symlinks):**

```bash
src="<SKILLS_SOURCE>"
dst="$(pwd)/.claude/skills"
mkdir -p "$dst"
for s in "$src"/*/; do
  name=$(basename "$s")
  [ -e "$dst/$name" ] && { echo "skip: $name"; continue; }
  ln -s "${s%/}" "$dst/$name" && echo "linked: $name"
done
```

> **Local skills coexist:** because each link is a *child* of `.claude/skills`, this project can drop
> its own real skill folder beside the links anytime - it will not be overwritten on re-run.
> **Never edit a linked skill from inside the new project expecting it to be project-local** - you
> are editing the original. To diverge, delete the link and create a real local folder.

---

## 4. Scaffold enforcement (born with the KB-health gate, not rules-only)

A project bootstrapped with rules but no enforcement reproduces the exact "rules exist, nothing
checks them" gap the OS was built to close. Give the new project the one portable, universal
enforcement point from day one: the **`kb_health` SessionStart WARN hook**. Domain-specific gates
(publish gates, spend gates, copy pre-flights) are **not** back-ported - add them later if the domain
needs them.

### 4a. Copy the hook

```powershell
New-Item -ItemType Directory -Force -Path ".claude\hooks" | Out-Null
Copy-Item "<KB_HEALTH_HOOK>" ".claude\hooks\kb_health.py"
```

Bash: `mkdir -p .claude/hooks && cp "<KB_HEALTH_HOOK>" .claude/hooks/`

If you do not have a hook yet, write one. It must be fail-open (any error -> exit 0, never blocks a
session), resolve the repo root from `$CLAUDE_PROJECT_DIR`, and WARN on:

- `NEXT_SESSION.md` over 30KB
- `MEMORY.md` over 15KB
- any `SKILL.md` over 35KB
- any memory fact file with no index line in `MEMORY.md` or `ARCHIVE.md` (orphan)
- anything in `staged/` older than 14 days with no `NEXT_SESSION.md` pointer

### 4b. Adapt the memory-store slug (required if the source copy hardcodes a project)

Make the hook derive THIS project's slug from the project path (same PROJECT_ID rule as Step 1),
staying cross-OS portable:

```python
def memory_store():
    proj_id = re.sub(r"[:\\/ ]", "-", os.path.abspath(repo_root()))
    cand = os.path.join(os.path.expanduser("~"), ".claude", "projects", proj_id, "memory")
    return cand if os.path.isdir(cand) else None
```

Everything else in the hook (size caps, orphan scan, staged freshness check) is project-agnostic -
leave it.

### 4c. Wire it in `settings.local.json`

Create `.claude/settings.local.json` (or add the `hooks` key to an existing one). The portable
launcher tries `python3` and falls back to `python`, so the hook fires on every OS:

```json
{
  "hooks": {
    "SessionStart": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/kb_health.py\" || python \"$CLAUDE_PROJECT_DIR/.claude/hooks/kb_health.py\"",
            "shell": "bash",
            "statusMessage": "KB health check"
          }
        ]
      }
    ]
  }
}
```

### 4d. Write the `staged/` contract

`staged/` holds approval-gated, built-and-waiting artifacts that no cleanup pass may delete (the
`kb_health` hook also warns on `staged/` items older than 14 days with no `NEXT_SESSION.md` pointer).
Write `staged/README.md`:

```markdown
# staged/ - approval-gated artifacts (NEVER auto-deleted)

Built work that needs no more work and is blocked only on the user's explicit push/send OK.
`.tmp/` is disposable - any hygiene pass may delete it without asking; `staged/` is NOT. One dir per
open loop (`staged/<loop>-YYYY-MM-DD/`); `NEXT_SESSION.md` points at `staged/...`, never `.tmp/...`.
An item leaves only two ways: it ships (-> `docs/archive/`) or the user rejects it (-> deletable).
Everything inside uses relative repo paths - no drive letters - so it resolves identically on every
OS; scripts find siblings via `os.path.dirname(os.path.abspath(__file__))`.
```

---

## 5. Scaffold the context files (project-owned)

Write each file below into `{{PROJECT_DIR}}`, substituting the Step-0 vars. These are the operating
system, generalized - keep the *system*, drop any other project's business specifics.

**Pre-populate; do not leave hollow.** The templates show placeholder lines like `(none yet)`.
Replace them with the real content from the Step-0 interview: seed `rules.md` with the constraints,
workflow, and "do not do what AI gets wrong" rules the user gave; seed `NEXT_SESSION.md`'s priority
queue with the actual priorities; seed CLAUDE.md -> Tool Notes with the named integrations. Leave a
section as a placeholder *only* where the user skipped that topic.

### `CLAUDE.md`

```markdown
# {{PROJECT_NAME}} - Master Context

{{ROLE}} for {{PROJECT_NAME}}. {{ONE_LINER}}

## Session Start
1. Load `NEXT_SESSION.md` - active open loops + priority queue.
2. Confirm scope in one line, then execute. One focus per session.

## Skills (two-tier - global rule 9)
**Menu** skills load from the user level (`<SKILLS_MENU_DIR>`) in every project - routers plus the
few skills that must fire on their own, kept tiny on purpose; a menu skill fires from its
description, never from a regex or hook. The **shelf** (`<SKILLS_SHELF_DIR>`) holds every universal
playbook and is NOT in the menu: this file names the shelf skills this project uses (one line each,
with the path), and tickets inline one with `--skill`. **Project-local** skills live in this
project's `.claude/skills/` as real folders; any linked skill there points at another project's
original - editing it edits the original everywhere. Invoke via the Skill tool.
Placement test on every skill write: reusable method -> the shelf (the menu only if it must fire on
its own); machine/shared-infra facts -> a registry record under `<HEAD_PROJECT>/references/ontology/`;
business/account specifics -> this project's local skill; point-in-time state -> this project's
`references/` or memory.
Shelf skills this project uses:
- `<SKILLS_SHELF_DIR>/delegate-tickets` - how every delegated task is briefed, checked and graded.

## Delegation (global rule 13)
Executor work goes through the ticket queue: `delegate context <kind> --cwd {{PROJECT_DIR}}`, a
task-only brief, `delegate submit`, one background `delegate wait --batch`, read every output,
`delegate grade`. Rules every ticket of this project needs live in `.claude/delegate/common.md`;
per-kind rules in `.claude/delegate/<kind>.md`. Never run the lane directly; never restart the
queue while a ticket runs.

## Tool Notes
- Document this project's integrations/APIs here as they are added (keys, auth pattern, IDs).
- `.tmp/` is disposable one-off scratch; reusable scripts -> `tools/` + a README line; approval-gated
  built-and-waiting artifacts -> `staged/` (see `staged/README.md`).
- **Cross-platform requirement (global rule 7):** every script/hook/automation must run on every OS
  the operator uses - tolerant interpreter launch, paths via a `repo_root()`-style resolver (env
  override, then per-OS fallbacks), no single-OS-only enforcement.

## Context Window
When the conversation appears to approach ~60-70% of the window, warn the user:
"**Context notice:** This session is running long (~X% estimated). Consider wrapping up soon."

## System Hygiene - prevent KB rot
Size caps are checked at SessionStart by the `kb_health` hook (WARN, never blocks):
`NEXT_SESSION.md` <=30KB, `MEMORY.md` <=15KB, any `SKILL.md` <=35KB, zero orphan fact files,
nothing in `staged/` older than 14d without a `NEXT_SESSION.md` pointer. A WARN is work for THIS
session's end, not a note for later.

**Every end-of-session:**
- `NEXT_SESSION.md` is the ONLY open-work tracker - never a second tracker/status file. Move any
  DONE/COMPLETE section to `docs/archive/` and re-rank the queue.
- Approval-gated, built-and-waiting artifacts live in `staged/` (never auto-deleted); `.tmp/` is
  disposable scratch a hygiene pass may delete without asking.
- Skills hold standing rules only; point-in-time snapshots go to `references/`.
- New reusable script -> `tools/` + a README line (second use of a `.tmp` script = promote it).
- Every new memory fact file gets an index line the same session - no orphans. World-facts get a
  `last-verified: YYYY-MM-DD` date (global rule 12).

**First session each month (~10 min):** delete reviewed `_trash-*` folders (the size/orphan checks
are the SessionStart hook now, not a monthly chore).

## End of Session
0. Grade every delegate ticket this session submitted (`delegate grade`).
1. Update the KB directly - full-file rewrites of every file touched this session
   (`NEXT_SESSION.md`, `rules.md`, memory `MEMORY.md`/`RULES.md`/`ARCHIVE.md`, plan/skill files).
   Do the work now; do not hand back a prompt to run later. **Commit the memory store**
   (`git add -A && git commit` in the memory dir - the store is this project's alone).
2. Archive completed work: move its index line from `MEMORY.md` Active/Pending -> `ARCHIVE.md`.
   The fact file stays put; only the always-loaded index line moves. Keep `MEMORY.md` <=15KB.
3. If the `kb_health` hook warned at session start, fix those items now - they are part of step 1.
4. Launch pad + to-dos: rewrite `.launchpad/next-sessions.md` (`# Next sessions`, then one
   `## <title under 60 chars>` per remaining session-sized focus with its prompt body: one focus,
   pointing at `NEXT_SESSION.md`/plan files, NO facts that have a canonical home, only scope plus
   pre-cleared gates) and append every remaining small open item to `.launchpad/todos.json`
   (`[{id, text, done}]`, id = highest + 1, never a launch-pad entry, never a duplicate text).
   In chat print only the entry titles, one line.
5. If the session created or updated a skill -> run the global rule 9 placement test now (four
   buckets, see Skills above). If a project was created, renamed, or retired -> update
   `<HEAD_PROJECT>/references/ontology/projects.yaml` and run the lint.
6. **Write this session's shared facts to the cross-project registry.** A fact is shared if it
   names a vendor, API, service, box, or another project's tool. Shared facts go to
   `<HEAD_PROJECT>/references/ontology/facts.yaml` as `fact` records (`about:` links,
   `last-verified`); this project's memory keeps only the id, never the copy. Lint after.
7. Gate selfcheck if any `gates/*.yaml` changed: `python <HEAD_PROJECT>/tools/hook_gate_dispatcher.py --selfcheck`
   prints `selfcheck: OK`.
8. Commit this session's files in this repo with an explicit pathspec (never `git add -A` or
   `commit -a` here: other sessions' uncommitted work shares the repo), and the head project's
   `references/` in its own commit if touched.
```

### `.claude/delegate/common.md`

```markdown
# {{PROJECT_NAME}} - rules for every delegated task

- Project root: {{PROJECT_DIR}}; write outputs only under it.
- Never touch: (list the files and folders tickets must not change)
- Language/runtime and allowed dependencies: (state them)
- Every number in output copy comes from the FACTS block of the brief, exactly as given; invent none.
- House style: (no em dashes, straight quotes, sentence-case headings, whatever applies)
```

### `rules.md`

```markdown
# {{PROJECT_NAME}} - Working Rules

Standing behavioral rules discovered during work. One rule per entry. Newest at top of each
section. Hard/irreversible bans also get mirrored into memory `MEMORY.md` -> Hard Rules.

## Hard Rules - Never Violate
- (none yet)

## Copy / Content
- (none yet)

## Tooling / Platform
- (none yet)

## Design
- (none yet)
```

### `NEXT_SESSION.md`

```markdown
# NEXT SESSION - {{PROJECT_NAME}}

> The single source of truth for open work. Re-ranked every end-of-session.
> Completed items move to `docs/archive/`. Gated built artifacts live in `staged/` (point here).
> Kept <=30KB (kb_health-checked).

## Priority Queue (ranked)
1. _Define the first priority._

## Active Loops
- _Nothing yet - first session will populate this._

## Parked / Someday
- _..._

## Last Session Recap
- _Filled in at end of each session._
```

### `INDEX.md`

```markdown
# {{PROJECT_NAME}} - Folder Index

Where things live (so files are found via the index, not guesswork).

| Path | Holds |
|------|-------|
| `CLAUDE.md` | Master context + session workflow |
| `rules.md` | Standing working rules |
| `NEXT_SESSION.md` | The only open-work tracker |
| `.claude/skills/` | Linked skills (+ any local skills) |
| `.claude/hooks/` | Enforcement hooks (`kb_health.py`) |
| `.claude/settings.local.json` | Permissions + hook wiring |
| `staged/` | Approval-gated built artifacts - never auto-deleted |
| `docs/archive/` | Retired / completed work |
| `tools/` | Reusable scripts (each has a README line) |
| `references/` | Point-in-time snapshots, not standing rules |
| `.tmp/` | Disposable one-off scratch only |
| Memory (`{{MEMORY_PATH}}`) | `MEMORY.md` index + `RULES.md` + `ARCHIVE.md` + fact files (git-versioned) |
```

### `README.md`

```markdown
# {{PROJECT_NAME}}

{{ONE_LINER}}

This project runs on the global operating standard. Start by reading `CLAUDE.md`, then
`NEXT_SESSION.md`. Menu skills load from `<SKILLS_MENU_DIR>`, the shelf skills this project uses
are named in `CLAUDE.md`, and project-tier skills (if any) live in `.claude/skills/`.
Bootstrapped from `NEW_PROJECT_BOOTSTRAP.md`.
live in `.claude/skills/`. Bootstrapped from `NEW_PROJECT_BOOTSTRAP.md`.
```

---

## 6. Scaffold the two-tier memory (+ git baseline)

Write these three files into `{{MEMORY_PATH}}` (from Step 1). `MEMORY.md` is always-loaded and holds
only the index + hard rules; everything else lives in `RULES.md` (on-demand) and per-fact files.
Completed projects go to `ARCHIVE.md`.

**Pre-populate from the interview**, same as Step 5: fill `MEMORY.md` -> User/Identity with who the
user is, -> Hard Rules with any never-violate bans, and -> Quick Reference / Active with seed state.
Empty a section only where the user skipped that topic.

### `MEMORY.md`

```markdown
# Project Memory - {{PROJECT_DIR}}

> Always-loaded index: dynamic state + never-violate rules only. Stable rules live in
> [RULES.md](RULES.md) (on-demand). Completed projects in [ARCHIVE.md](ARCHIVE.md).
> Keep every line <=90 chars - push detail into the fact file. Keep this file <=15KB.

## Quick Reference - load before acting
- _(add as discovered)_
## Skills
Menu skills load from `<SKILLS_MENU_DIR>` (nothing to configure). Shelf skills this project uses
are named in `CLAUDE.md` with their path under `<SKILLS_SHELF_DIR>`. Project-tier links or local
skills, if any, live in `.claude/skills/`. Invoke via Skill tool.
if any, live in `.claude/skills/`. Invoke via Skill tool.

## Hard Rules - Never Violate
- _(irreversible / compliance bans only - these stay always-loaded regardless of token cost)_

## Active / Pending
> Completed/superseded -> [ARCHIVE.md](ARCHIVE.md). Every line one line, <=90 chars.
- _(nothing yet)_

## User / Identity
- _(who the user is, role, preferences)_
```

### `RULES.md`

```markdown
# {{PROJECT_NAME}} - Stable Rules & References (on-demand)

> Not auto-loaded. Read before rule-heavy work; fact files still auto-surface via recall.
> All non-hard-ban standing rules + API/reference pointers live here.

## Copy / Content
## Design
## Tooling / Platform
## API / Reference Pointers
```

### `ARCHIVE.md`

```markdown
# {{PROJECT_NAME}} - Archive

Index lines for completed / superseded projects. Moved here from `MEMORY.md` Active/Pending at
end-of-session. The underlying fact file stays in the memory folder; only this index line moves.

- _(empty)_
```

### 6a. Baseline the store in git (undo safety)

Every end-of-session does full-file rewrites of these files; git gives them an undo. Run once, in
the memory dir from Step 1 (`$mem`):

```powershell
git -C $mem init -q
git -C $mem add -A
git -C $mem commit -q -m "baseline: bootstrap memory store"
```

The same three commands run under bash. From then on, the End-of-Session step 1 commits the store
after each rewrite.

---

## 7. Index everything (no orphans)

After writing all files, close the loop so nothing is unindexed:

1. Every file in Step 5/6 is referenced from `INDEX.md` (folder map) and/or `MEMORY.md` (state).
2. Any new fact file created later gets a one-line pointer in `MEMORY.md` (or `ARCHIVE.md` if done)
   **the same session** - the `kb_health` hook will warn on any orphan.
3. Any new reusable script gets a README line in `tools/`.
4. Confirm `CLAUDE.md` references `NEXT_SESSION.md`; `MEMORY.md` links `RULES.md` + `ARCHIVE.md`.
5. Register the project in `<HEAD_PROJECT>/references/ontology/projects.yaml` (global rule 10): a
   `project` record with path, purpose, memory-store, tracker, status; then
   `python <HEAD_PROJECT>/tools/ontology_lint.py` exits 0.

---

## 8. Verify

```powershell
# Skill links resolve to their source?
Get-ChildItem .\.claude\skills | Where-Object { $_.LinkType -eq 'Junction' } |
  Select-Object Name, @{n='Target';e={$_.Target}} | Format-Table -Auto

# Context files present?
'CLAUDE.md','rules.md','NEXT_SESSION.md','INDEX.md','README.md' |
  ForEach-Object { "{0}: {1}" -f $_, (Test-Path $_) }

# Enforcement scaffold present?
'.claude\hooks\kb_health.py','.claude\settings.local.json','staged\README.md' |
  ForEach-Object { "{0}: {1}" -f $_, (Test-Path $_) }

# Memory triplet present + versioned?
$mem = Join-Path $env:USERPROFILE (".claude\projects\" + ((Get-Location).Path -replace '[:\\/ ]','-') + "\memory")
'MEMORY.md','RULES.md','ARCHIVE.md' | ForEach-Object { "{0}: {1}" -f $_, (Test-Path (Join-Path $mem $_)) }
git -C $mem rev-parse --is-inside-work-tree 2>$null   # -> True if the store is git-baselined
```

All links point at `<SKILLS_SOURCE>`, all five root files exist, the hook + settings + staged README
exist, all three memory files exist and the store is a git repo -> bootstrap complete. As a live
check, start a fresh session and confirm the `kb_health` status line fires. Then report the summary,
add the row to `<HEAD_PROJECT>/references/ontology/projects.yaml`, and ask the user for the first story.

---

## Maintenance notes

- **Add universal knowledge later:** create/extend a skill on the shelf `<SKILLS_SHELF_DIR>` and
  point at it from the CLAUDE.md of each project that needs it (or pass it to tickets with
  `--skill`). A skill goes to the menu `<SKILLS_MENU_DIR>` only if it must fire on its own.
- **Add a project-tier shared skill later:** add it in its home project, then re-run Step 3 here
  (existing links are skipped, new ones added).
- **Make a linked skill project-local:** delete its link in `.claude/skills/`, create a real folder
  with the same name. It now diverges from the original.
- **Skills updated centrally:** menu skills, shelf skills, and links are all live - editing the
  original updates every project automatically; nothing to sync.
- **Move a menu skill to the shelf:** move the folder and add the pointer line to the projects that
  used it the same session. Single copy only - never leave one in both tiers.
- **Update the enforcement hook:** if `<KB_HEALTH_HOOK>` gains a check, re-copy it here and re-apply
  the Step-4b slug edit (it is the only project-specific line).
- **Moving the project folder** changes `<PROJECT_ID>`, so the memory dir path changes. If you move
  it, copy the memory folder to the new derived path (Step 1) or memory will not load. Update the
  row in `<HEAD_PROJECT>/references/ontology/projects.yaml` too.
- **Re-running this bootstrap** is safe and idempotent: existing links and files are left in place
  (the scripts skip what exists). Delete a file first if you want it regenerated.
