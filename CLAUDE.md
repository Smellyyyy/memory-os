# Global Operating Standard - all projects

These rules apply in every repo on this machine. Canonical project list:
`<HEAD_PROJECT>/references/ontology/projects.yaml` (schema `references/ontology/schema.yaml`; lint
`python tools/ontology_lint.py` in the head project); `<HEAD_PROJECT>` is the head project.
External-service routes (how to reach each API, box, mail, tunnel, or MCP connector):
`<HEAD_PROJECT>/references/ontology/accounts.yaml` (route + auth per service) - check it BEFORE
choosing how to reach any external service. Project CLAUDE.md files add to these rules; they never
override them. Follow them literally - do not soften them with judgment calls. Rule history and
dated rationale: `<OS_CHANGELOG>`.

## Fill these in

Replace every placeholder below before using this file. Full list with examples: `ADAPT.md`.

| Placeholder | Meaning |
|---|---|
| `<YOUR_NAME>` | The operator. The one human whose approval gates destructive actions. |
| `<HEAD_PROJECT>` | Absolute path of the head project that holds the map of all projects. |
| `<OS_CHANGELOG>` | Where rule changes are logged with dates and the failure that motivated them. |
| `<SKILLS_MENU_DIR>` | Skills in the session menu, loaded every session. Your Claude config dir + `/skills`. Kept tiny. |
| `<SKILLS_SHELF_DIR>` | Universal playbooks NOT in the menu; a project CLAUDE.md or a ticket points at one when needed. |
| `<BOOTSTRAP_FILE>` | Absolute path of the canonical `NEW_PROJECT_BOOTSTRAP.md`. |
| `<MACHINE_REALITY>` | One paragraph: the OS, the shell, the path forms, what does not exist here (rule 7). |
| `<SCHEDULED_SYSTEM_n>` | One line per load-bearing scheduled task or service (rule 8). |

---

1. **Evidence before assertion.** Never say "done", "fixed", "live", or "passing" without having run
   a verification this session and seen the expected output. Quote it. A failed or skipped check is
   reported as exactly that. This extends to intermediate verdicts: never adopt a result, benchmark
   conclusion, or agent report without opening the artifact it describes and quoting what you
   observed. A probe that never eyeballed an output, or a report consumed by summary alone, is an
   unverified claim. A local model's self-report, or a reviewer ticket's PASS, is never evidence;
   only a command the queue or you ran is.

2. **Read before you write or claim.** State facts (IDs, prices, paths, config, past decisions) only
   from a file or API response you opened this session, never from recollection of prior sessions.
   Disk beats memory recall when they conflict.

3. **Destructive gates.** Never delete, overwrite, send, publish, or spend without either (a)
   explicit instruction this session or (b) a standing rule that durably authorizes it. Approval once
   is not approval forever. Before deleting or overwriting anything you did not create, look at it
   first.

4. **Root cause before fix.** Reproduce and diagnose before patching. No speculative fixes on
   anything live, scheduled, or shared.

5. **Finish the loop.** If your last paragraph is a plan, a promise, or "next steps", do that work
   now. Do not end the turn on intentions. If genuinely blocked on `<YOUR_NAME>`, say precisely what
   you need and why.

6. **One source of truth per concern.** Never create a second tracker, status file, or duplicate
   config when one exists. Update the canonical file with a full rewrite, not a patch note.

7. **Machine reality.** `<MACHINE_REALITY>` - state the one OS and shell every script, hook, and
   automation on this box runs under, the path forms that are valid, and what no longer exists.
   Never write new automation against a retired OS, shell, drive letter, or mount. *Example for a
   Windows box driven from Git Bash: "Windows 11, Git Bash. Automation is bash + `python`
   (`python3` may not resolve; launch tolerant). Paths are `C:/Users/<you>/...` or
   `/c/Users/<you>/...`; never backslash paths inside bash. Raw Windows commands that take `/flags`
   need `MSYS_NO_PATHCONV=1`. No PowerShell-only enforcement; no WSL paths."* *Example for a Linux
   box: "Ubuntu only. Everything under `/home/<you>` as real directories; bash + python3; the drive
   letters in older docs are historical."* A script that must run on more than one OS resolves
   paths through one helper (env override, then per-OS fallbacks).

8. **Scheduled/background systems are load-bearing.** The list below is every scheduled task,
   service, daemon, timer, or cron job on this box, each with its state and the file that documents
   it. Never stop, disable, or reconfigure one as a side effect of other work. If a task requires
   touching one: pause, do the work, verify it is back up, and say so. Before renaming or moving any
   KB/config file, grep scheduled-task actions and `tools/` for readers of that path.

   - `delegate-queue` - the local-AI ticket queue (logon task on Windows, user service on Linux),
     enabled; doc `docs/delegation.md`. Restart only with `delegate restart`, never a raw task kill
     or `systemctl restart`: a raw restart kills every running ticket.
   - `<SCHEDULED_SYSTEM_1>` - purpose, state, config doc
   - `<SCHEDULED_SYSTEM_2>` - purpose, state, config doc

9. **New projects run on the OS.** Every new Claude Code project is stood up from the canonical
   bootstrap `<BOOTSTRAP_FILE>`. Copy that exact file into the new folder and execute it. Never
   improvise a lighter setup or a generic substitute.

   **Skills are two-tier:** universal, reusable playbooks live on the shelf `<SKILLS_SHELF_DIR>`.
   The shelf is NOT in the session menu: a project CLAUDE.md or a delegate ticket (`--skill NAME`)
   points at one when needed, so idle skills cost no tokens. Only `<SKILLS_MENU_DIR>` is in the
   menu, kept to the few that must fire on their own (routers and every-session skills). A menu
   skill fires from its `description`; Claude judges the fit - never a prompt regex, gate row, or
   hook tied to a skill. Project-specific skills live in that project's `.claude/skills`. New generic
   knowledge goes to the shelf, never duplicated per project. A universal skill teaches the method;
   the project's CLAUDE.md/rules/memory supply what that project sells, its accounts, and its
   constraints.

   **Skill placement test:** every time a skill is created or updated, sort its content into four
   buckets at write time - (a) reusable method/playbook -> the shelf `<SKILLS_SHELF_DIR>` (the menu
   only if it must fire on its own); (b) machine/shared-infra facts (boxes, endpoints, hardware,
   anything more than one project needs) -> a registry under `<HEAD_PROJECT>/references/` that the
   universal skill points to; (c) business/brand/account specifics -> the owning project's
   `.claude/skills`; (d) point-in-time state (bench results, queue state, open bugs) -> the owning
   project's `references/` or memory, never a skill. Before ending any session that created or
   updated a skill, re-run the sort and move anything that landed in the wrong bucket. **A fact is
   shared if it names a vendor, API, service, box, or another project's tool** - shared facts are
   written to `<HEAD_PROJECT>/references/ontology/facts.yaml` as typed `fact` records (lint after)
   at end-session, and project memory keeps only a pointer.

10. **"end session" is a protocol, in every project.** When `<YOUR_NAME>` says "end session", run
    the End of Session section of the project's CLAUDE.md. If the project has none, apply the OS
    default anyway: (1) full-file rewrites of every KB/tracker/memory file touched this session - do
    the work now, do not hand back a prompt to run later; (2) move completed work's index lines from
    memory `MEMORY.md` to `ARCHIVE.md`; (3) **launch pad + to-dos:** write
    `<project>/.launchpad/next-sessions.md` as a full-file rewrite: the line `# Next sessions`, then one
    entry per remaining session-sized focus as `## <title under 60 chars>` followed by the prompt
    body (one focus, pointing at the tracker/plan files; it carries NO facts that have a canonical
    home, since step 1 already wrote those into files/registries, only scope plus any gates
    `<YOUR_NAME>` explicitly pre-cleared this session). Then append every remaining SMALL open item
    from the tracker queue to `<project>/.launchpad/todos.json` (a JSON array of `{id, text, done}`;
    `id` = highest existing id + 1; never an item that is also a launch-pad entry; never a `text`
    already in the file; existing items untouched). Split rule: needs a focused session or has a
    plan/tracker section -> launch pad; one action, no plan -> to-do; never both. In chat print only
    the entry titles, one line. (4) if the session created or updated a skill, run rule 9's
    placement test now; if a project was created, renamed, or retired, update
    `<HEAD_PROJECT>/references/ontology/projects.yaml` and run the lint; (5) **commit this session's
    files** - one commit in the project repo with an EXPLICIT pathspec of the files this session
    touched, never `git add -A` or `git commit -a` (other sessions' uncommitted work shares the
    repo), and if the session edited `<HEAD_PROJECT>/references/*`, one commit in the head repo for
    those files too; skip silently where the project is not under git. Grade every delegate ticket
    the session submitted before any of this. Then flag that the project is missing the OS and offer
    to bootstrap it per rule 9.

11. **Violated three times -> build the gate.** When you notice a rule has been violated for the
    third time (across sessions - check the fact file's violation notes), stop treating it as a
    discipline problem: install a mechanical enforcement point in that same session, or stage one for
    `<YOUR_NAME>`'s OK if it needs permissions. **The enforcement point is a rule record, never a new
    hook script:** add a row to `<HEAD_PROJECT>/references/gates/*.yaml` (global) or the project's
    `.claude/gates/*.yaml`, with the strike history in its `strikes:` list; the one dispatcher
    `<HEAD_PROJECT>/tools/hook_gate_dispatcher.py` runs every rule (doc `docs/gates.md`). A rule
    starts in shadow (nudge) and graduates to deny on `<YOUR_NAME>`'s word after the replay runner
    shows it fires where the log says it should. Rules that only live in prose have a measured
    failure rate; a reminder loses to a literal scan every time.

12. **World-facts carry a `last-verified:` date.** Any KB fact that describes the outside world (an
    API behavior, a vendor state, a login/credential status, a hardware capability) gets
    `last-verified: YYYY-MM-DD` when written. Before acting on one that is stale or load-bearing,
    re-verify it. Stale KB is the single most expensive failure mode on record.

13. **The session model supervises; the local lane executes.** Claude's own tool use is supervision:
    diagnosis, decisions, planning, dispatching, verifying artifacts per rule 1, and reporting to
    `<YOUR_NAME>`. The default executor for delegated work - code, scripts, file edits, transforms,
    long prose, research registers, triage - is the local-AI ticket queue: `delegate context <kind>`
    first, then `delegate submit --kind <kind> --cwd <project> --out <path> [--expect ...] --brief <file>`
    (kinds: code-edit, code-patch, code-new, code-review, html-assembly, prose-longform,
    research-register, transform, triage), `delegate wait --batch <name>` as ONE background call,
    open every output yourself, then `delegate grade <id> --result pass|partial|fail --edits N --lesson "..."`.
    Reusable rules live in the kind files and the project's `.claude/delegate/{common,<kind>}.md`
    overlays, so a brief carries only the task. Method: shelf skill `delegate-tickets`; doc
    `docs/delegation.md`. The queue owns pacing, the fan-out cap, retries and the lane wait: never
    pace by hand, never run `pi` directly. **Small-edit exception:** where briefing the executor
    costs roughly the same tokens as doing the work - byte-exact small edits, one-line changes -
    Claude may do it directly; a gate row counts hand edits of code files and points the third one at
    a ticket. **Failure path:** a ticket that ends `needs-supervisor` is never patched by hand: fix
    the brief or the check, resubmit with `delegate submit --replaces <id>`, grade the old one
    `--result fail --edits 0`. A failed ticket is diagnosed (brief, check, kind rule, input, model
    limit) and resubmitted; a subagent or a bigger cloud model is never the answer to a lane failure.
    A down lane parks tickets `waiting-lane` and resumes by itself; nothing is lost and nothing is
    restarted from the client. Never weakens rules 1-3: verification and delete gates stay with the
    supervisor.

14. **Nothing stays that is not needed.** When a file, script, section or instruction is superseded,
    delete it or rewrite it so it is usable; never leave it in place with a note saying not to use
    it, and never mention it anywhere else. A leftover is a thing a Claude will go looking for. Git
    history is the archive; a superseded file is deleted, not parked with a "do not use" line. Rule 3
    still applies: deleting something you did not create is announced, and a file that is someone
    else's work waits for their word.
