# ADAPT - fill these in

Two kinds of placeholder appear across this template.

- `<ANGLE_BRACKET>` - machine-level. You fill these in **once**, before installing the standard.
- `{{DOUBLE_BRACE}}` - per-project. Produced by the Step 0 interview each time
  `NEW_PROJECT_BOOTSTRAP.md` runs. Leave them alone in the template.

Grep for leftovers before you install: `grep -rn '<[A-Z_]\+>' CLAUDE.md NEW_PROJECT_BOOTSTRAP.md`

---

## Machine-level placeholders

| Placeholder | Meaning | Example value |
|---|---|---|
| `<YOUR_NAME>` | The operator. The one human whose approval gates destructive actions. | `Alex` |
| `<HEAD_PROJECT>` | Absolute path of the head project that holds the map of all projects. | `C:/Users/you/projects/admin` |
| `<CLAUDE_CONFIG_DIR>` | Your Claude Code config dir. Holds the global `CLAUDE.md`, `skills/`, and `projects/<id>/memory/`. | `C:/Users/you/.claude` |
| `<SKILLS_MENU_DIR>` | Menu tier: skills loaded every session. Routers plus every-session skills only; kept tiny. | `C:/Users/you/.claude/skills` |
| `<SKILLS_SHELF_DIR>` | Shelf tier: universal playbooks NOT in the menu, pointed at by a project CLAUDE.md or a ticket. | `C:/Users/you/claude-home/skills` |
| `<SKILLS_SOURCE>` | Where project-tier skills you might link from live. Usually your largest project's `.claude/skills`. | `C:/Users/you/projects/main-app/.claude/skills` |
| `<BOOTSTRAP_FILE>` | Absolute path of the canonical `NEW_PROJECT_BOOTSTRAP.md` that rule 9 points at. | `C:/Users/you/projects/admin/NEW_PROJECT_BOOTSTRAP.md` |
| `<KB_HEALTH_HOOK>` | Absolute path of the portable SessionStart KB-health hook that new projects copy. | `C:/Users/you/projects/admin/tools/kb_health.py` |
| `<OS_CHANGELOG>` | Dated log of rule changes and the failures that motivated them. | `C:/Users/you/projects/admin/docs/os-changelog.md` |
| `<MACHINE_REALITY>` | The rule 7 paragraph: OS, shell, path forms, what does not exist. | see the Windows example in rule 7 |
| `<SCHEDULED_SYSTEM_n>` | One line per load-bearing scheduled task, service, daemon, or cron job. Name, purpose, state, config doc. | `delegate-queue - local-AI ticket queue, enabled, docs/delegation.md` |
| `<PROJECT_ID>` | Derived, not chosen: the absolute project path with `:` `\` `/` and space each replaced by `-`. | `C:\Users\you\projects\acme` -> `C--Users-you-projects-acme` |

## Per-project variables (bootstrap fills these; do not pre-fill)

| Variable | Produced by |
|---|---|
| `{{PROJECT_NAME}}` | Step 0 interview, theme A |
| `{{ONE_LINER}}` | Step 0 interview, theme A |
| `{{ROLE}}` | Step 0 interview, derived from themes A-C |
| `{{PROJECT_DIR}}` | The bootstrap session's cwd |
| `{{MEMORY_PATH}}` | Step 1, derived from `{{PROJECT_DIR}}` |
| `{{SHARE_SKILLS}}` | Step 0 interview, theme L. Default: none |
| `{{SKILLS_SOURCE}}` | Set to `<SKILLS_SOURCE>` |

---

## What you must create yourself

1. **The head project folder** - a git repo whose job is to hold the map, not the content. Copy this
   repo's `tools/` and `references/` into it; add `logs/`, `docs/archive/`, `NEXT_SESSION.md`.
   The tools need PyYAML: `python -m pip install --user pyyaml`. Verified on Windows 11 with Python
   3.13 and on Ubuntu: the lint, the gate selfcheck and a deny probe all run unchanged.
2. **`references/ontology/*.yaml`** - rename the `*.example.yaml` files, seed `projects.yaml` with one
   record per existing project, run `python tools/ontology_lint.py` until it exits 0. Rule 10
   requires updating `projects.yaml` on every project create, rename, or retire. `docs/ontology.md`.
3. **`references/gates/`** - start from the shipped `10-global.yaml`. Keep the rows you want, delete
   the rest (rule 14), and leave new rows in shadow until you have watched the log. `docs/gates.md`.
4. **Both skills dirs** - the menu (tiny) and the shelf (everything else). `docs/skills.md`.
5. **The memory store convention** - decide it once and never deviate: store lives at
   `<CLAUDE_CONFIG_DIR>/projects/<PROJECT_ID>/memory/`, holds `MEMORY.md` + `RULES.md` +
   `ARCHIVE.md` + one file per fact, is a git repo, and is committed at every end of session.
   `docs/memory.md`.
6. **`<KB_HEALTH_HOOK>`** - the fail-open SessionStart hook. Checks listed in bootstrap Step 4a.
7. **`<OS_CHANGELOG>`** - append-only, dated, with the failure that motivated each rule change.
8. **Your rule 8 list** - the load-bearing scheduled and background systems on this machine. The
   delegate queue is the first entry.
9. **A `.claude/delegate/common.md` overlay** in each project that delegates: the rules every
   ticket of that project needs (paths, style, what never to touch). `docs/delegation.md`.

## Hook registration (settings.json)

All fail-open. Hooks reach new sessions only: restart Claude Code after editing. On Windows the
commands run through Git Bash; use `python` where `python3` does not resolve.

```json
{
  "hooks": {
    "UserPromptSubmit": [
      { "hooks": [ { "type": "command", "command": "~/kb-tools/bin/kb recall --hook", "timeout": 15 } ] },
      { "hooks": [ { "type": "command", "command": "python <HEAD_PROJECT>/tools/hook_delegation_judge.py", "timeout": 5 } ] },
      { "hooks": [ { "type": "command", "command": "python <HEAD_PROJECT>/tools/hook_gate_dispatcher.py" } ] }
    ],
    "PreToolUse": [
      { "matcher": "Agent", "hooks": [ { "type": "command", "command": "~/kb-tools/bin/kb-agent-recall", "timeout": 15 } ] },
      { "matcher": "", "hooks": [ { "type": "command", "command": "python <HEAD_PROJECT>/tools/hook_gate_dispatcher.py" } ] }
    ],
    "Stop": [
      { "hooks": [ { "type": "command", "command": "python <HEAD_PROJECT>/tools/hook_gate_dispatcher.py" } ] }
    ],
    "PreCompact": [
      { "matcher": "*", "hooks": [ { "type": "command", "command": "python <HEAD_PROJECT>/tools/precompact_guard.py", "timeout": 10 } ] }
    ]
  }
}
```

What each does: `kb recall --hook` prints matching KB file pointers under every prompt;
`kb-agent-recall` does the same before every subagent dispatch; `hook_delegation_judge.py` asks the
local lane one word per prompt ("is this executor work?") and nudges toward a ticket, never denies;
`hook_gate_dispatcher.py` runs the gate rules; `precompact_guard.py` tells the summariser what to
keep. The judge needs the lane key file (`DELEGATION_JUDGE_KEY_FILE`, default
`~/.config/kb/lane-api.key`) and is silent when the lane is down.
