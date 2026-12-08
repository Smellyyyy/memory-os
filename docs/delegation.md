# Delegation: the ticket queue

The session model supervises; the local model lane executes. The queue is the only road between
them. The queue implementation is not part of this repo; this page is its structure and the
supervisor's method.

## Parts

| Part | Where | Does |
|---|---|---|
| `delegate` CLI | on PATH from the package | `kinds`, `context`, `submit`, `wait`, `status`, `show`, `grade`, `cancel`, `restart`, `stats`, `promote`, `improve`, `replay`, `top` |
| queue daemon | logon task `delegate-queue` (Windows) / user service (Linux) | reloads every ticket's `ticket.json` each 5 s tick, admits by estimated tokens, runs up to the cap at once, runs checks, retries once, parks failures |
| ticket dir | `~/delegate/tickets/<id>/` | `brief.md`, `system.md`, `run.out`, `checks.json`, `grade.json`; the directory on disk is the only state |
| kind files | `delegate/kinds/<kind>.md` in the package | the system prompt per kind: frontmatter (effort, web, allow_bash, retries, default checks) + rules + a managed `## Lessons` block |
| project overlays | `<project>/.claude/delegate/common.md`, `<kind>.md` | rules every ticket of that project needs; appended to the kind prompt |
| ledger | `~/delegate/ledger.jsonl` | one row per ticket run and per grade: prompt sha, model, checks, result, edits, lesson, class |
| lint | `delegate/lint/rules.json` | submit-time checks on the brief (shadow by default; `--no-lint`) |
| judge | `tools/hook_delegation_judge.py` | the UserPromptSubmit nudge: "this prompt reads as executor work (code)" |

## Kinds

One ticket = one kind = one deliverable.

| Kind | Use for | Notes |
|---|---|---|
| `code-patch` | changing an existing file over about 200 lines | the model writes SEARCH/REPLACE blocks only, a script applies them; untouched lines cannot drift; one file per ticket, about 15 blocks max |
| `code-edit` | changing a small existing file | whole-file regeneration; never for test files, never for files containing `<think>` literals |
| `code-new` | a script from a spec | name only `.py` outputs in `--out`; a report `.md` goes under `--expect sentinel:` |
| `code-review` | a read-only review with findings | a reviewer filters, never gates: its PASS is not evidence |
| `html-assembly` | a page from verbatim inputs plus a class system | |
| `prose-longform` | drafts, articles, reports | client prose then gets a humanizer reviewer ticket |
| `research-register` | rows of quoted, verified web sources | the only kind with web on; about 14 fit the token budget at once |
| `transform` | mechanical data reshaping | |
| `triage` | a grep-shaped question about named files | the only kind without a mandatory `--out` |
| `prompt-improve` | internal: rewrites a kind's managed lessons block | used by `delegate improve` |

Effort is per task, never per lane; every kind defaults to xhigh, `--effort` overrides when the
kind's default is wrong for this task.

## The method

1. `delegate kinds`, pick one.
2. `delegate context <kind> --cwd <project>`: prints the exact system prompt the model will get
   (kind rules + the project overlays) plus the last five graded lessons and the pass rate. **Do not
   repeat anything it already says in the brief.**
3. Write a task-only brief file: absolute input paths, absolute output paths, one example of the
   output form, a FACTS block with every number the model may use (and only those), a DONE line for
   a `sentinel:` check. For `code-patch`: the old lines quoted verbatim as SEARCH text and the full
   replacement, one block per place, a first SEARCH line that occurs exactly once. Rules that every
   task of that kind in that project needs go into the overlay, not the brief; pasting the same rule
   twice is the signal to write the overlay.
4. `delegate submit --kind K --cwd <project> --out <path> [--out ...] [--expect CHECK ...] [--batch NAME] [--priority high|normal|bulk] [--after <id>] [--skill NAME] --brief FILE`.
   `--out` is mandatory except for triage; each output gets `file_exists` automatically; the kind's
   default checks expand over every `--out`. `--expect` adds `sentinel:PATH:TEXT`, `must:PATH:REGEX`,
   `must_not`, `count:PATH:N:REGEX`, `parses_py|json|html:PATH`, `numbers_in:PATH:FACTS_FILE`,
   `scope:PATH:N` (edit kinds: at most N original lines changed; set it per file by counting the
   lines the brief itself lists), `max_bytes:PATH:N`. `must:` is a Python regex: escape `. ( ) $`.
5. Submit the whole batch, then `delegate wait --batch NAME --timeout 900` as ONE background call.
   Never poll, never sleep between submits, never wait one ticket at a time.
6. `delegate show <id>`, then open every output and read it. Checks passing is not the job being
   right. Run the tests, the gate selfcheck, the dry run yourself.
7. `delegate grade <id> --result pass|partial|fail --edits N --lesson "..." [--class brief|check|model|lane]`.
   Every ticket is graded before the session ends, including the ones that look fine. `--edits` is
   the real count of hand edits after the lane's output.
8. A ticket that ends `needs-supervisor` (a check failed twice) is never patched by hand: fix the
   brief or the check, `delegate submit --replaces <id>`, grade the old one `--result fail --edits 0`.
   Diagnose by brief, check, kind rule, input, model limit, in that order. A subagent or a bigger
   model never steps in on a lane failure.

## Lessons and the improve loop

Grades are the lessons. `delegate promote <id>` writes a graded lesson into the kind's managed
`## Lessons` block (only `promote` and `improve --apply` touch that block; never by hand).
`delegate valset build <kind>` freezes graded cases; `delegate improve <kind>` submits a
`prompt-improve` ticket that rewrites the block; `delegate replay <kind> --candidate F` runs the
cases under current and candidate; `--apply` refuses without a replay report or with a lower score.

## Project overlay example

`<project>/.claude/delegate/common.md`:

```markdown
# <project> - rules for every delegated task

- Paths: the project is C:/Users/you/projects/widget; write outputs only under it.
- Never touch files under src/vendor/ or any *.lock file.
- Python 3.13, stdlib plus requests; no new dependencies.
- Every number in output copy comes from the FACTS block of the brief, exactly as given; invent none.
- No em dashes, straight quotes only, sentence-case headings.
```

`<project>/.claude/delegate/code-edit.md` adds what that kind needs there (which subcommands to
preserve, which fixtures exist, what "tidy" is forbidden).

## Bans

- Never run `pi` or the lane directly: the job is invisible to the log, the checks and the grades.
- Never restart the queue while `delegate status` shows a ticket `running`; `delegate restart`
  refuses, a raw task kill or `systemctl restart` kills every running ticket.
- Never pace submissions by hand; the queue admits by estimated tokens and the fan-out cap.
- Never edit files under the package by hand; a locally patched check grades against rules nobody
  else has seen.
- A lane self-report or a reviewer PASS is never evidence.
