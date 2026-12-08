# Skills

Two tiers plus project skills. Residency costs tokens in every session forever, so the default
home for a new skill is the shelf.

| Tier | Where | In the session menu | Reached by |
|---|---|---|---|
| Menu | `<SKILLS_MENU_DIR>` (`~/.claude/skills`) | yes | its `description`; Claude judges the fit |
| Shelf | `<SKILLS_SHELF_DIR>` | no | a project CLAUDE.md line, or `delegate submit --skill NAME` |
| Project | `<project>/.claude/skills` | in that project | its description |

**Menu**: routers and the few skills that must fire on their own in any project (a knowledge-base
search skill, a humanizer pass for client prose, a router for a parked library). A menu skill
fires from its description; never wire a prompt regex, gate row or hook to a skill.

**Shelf**: every universal playbook. A shelf skill teaches a method and names no vendor, box, port
or account; for those it points at a registry record in the head project. A project that needs the
method says so in its CLAUDE.md ("for client PDFs follow `<SKILLS_SHELF_DIR>/client-reports`"), and
a ticket inlines one with `--skill`.

**Library** (optional, not shipped here): vendored third-party bundles, parked, single copy,
reached through a router skill in the menu. The same pattern works for any family
you use in phases: a router skill whose description carries the trigger words and whose body is a
routing table.

**Project**: what that project sells, its accounts, its brand rules, its constraints. Link one into
a second project only when it genuinely applies there (bootstrap Step 3); never copy it.

## The placement test (rule 9)

Every time a skill is created or updated, sort its content into four buckets at write time:

| Bucket | Goes to |
|---|---|
| (a) reusable method or playbook | the shelf; the menu only if it must fire on its own |
| (b) machine or shared-infra fact (box, endpoint, hardware, anything two projects need) | a registry record under `<HEAD_PROJECT>/references/ontology/`; the skill points at the id |
| (c) business, brand, account specifics | the owning project's `.claude/skills` |
| (d) point-in-time state (bench results, queue state, open bugs) | the owning project's `references/` or memory, never a skill |

Before ending a session that touched a skill, re-run the sort and move what landed wrong.

## Writing one

```
<skill-dir>/SKILL.md
---
name: "client-reports"
description: "When to use this, in the words a prompt would contain. This is what the fit is judged on."
---
# The method, numbered steps, one example of the output form, the registry ids it depends on.
```

Scripts a skill needs sit beside it (`scripts/`). A skill that depends on a machine-wide tool points
at the tool's row in the head project's `references/tools-index.md`.
