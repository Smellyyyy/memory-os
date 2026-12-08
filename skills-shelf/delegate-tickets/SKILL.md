---
name: "delegate-tickets"
description: "Hand work to the local model lane through the delegate ticket queue: pick a kind, read the context, write a task-only brief, submit with outputs and checks, wait, verify, grade, promote the lesson; run multi-round write/gate/review/patch loops. Use for any delegated code, edit, html, prose, research, transform or triage work in any project."
---

# delegate-tickets: the method

## 1. Pick the kind
`delegate kinds` lists kinds with default effort. One ticket = one kind = one deliverable.
- `code-edit`: change existing files, whole-file regeneration.
- `code-patch`: SEARCH/REPLACE blocks applied by a script, so untouched lines cannot drift; the default for large files.
- `code-new`: a script from a spec.
- `html-assembly`: a page from verbatim inputs plus a class system.
- `prose-longform`: long writing.
- `research-register`: web on; quoted, verified source rows.
- `transform`: mechanical data reshaping.
- `triage`: a grep-shaped question about named files.
- `code-review`: one area of a diff, out a report.
Effort is per task, never per lane: `--effort` only when the kind default is wrong.

## 2. Read before briefing
`delegate context <kind> --cwd C:/Users/you/projects/<name>` prints the model's system prompt (kind rules plus the project's `.claude/delegate/` overlays) and recent lessons. Never repeat it in a brief.

## 3. Write a task-only brief
The task and its inputs, nothing else:
- absolute input and output paths (C:/Users/you/projects/<name>/...) and the exact output form;
- a FACTS block when numbers matter: every number the model may use, and only those;
- a DONE sentinel line when you want a `sentinel:` check; dates are injected already;
- a length floor as well as a ceiling for any hook: "8 to 12 words", not just a ceiling;
- matching over a long lookup list risks a reasoning loop: shrink to types that can match.
Project-wide rules go in the project overlay, not the brief.

## 4. Submit with outputs and checks
`delegate submit --kind K --cwd C:/Users/you/projects/<name> --out <path> [--expect CHECK ...] --brief FILE`
- One lane, no `--lane` flag. The lane is a shared server: a down lane parks tickets `waiting-lane` and they resume by themselves; never start, stop or probe it from the client. The queue's config carries the cap.
- `--out` is mandatory except triage (each gets `file_exists`). Default checks expand over every `--out`: on code kinds list only `.py` files; a report `.md` goes under `sentinel:` (`parses_py` fails on `.md`).
- `--expect`: `sentinel:PATH:TEXT`, `must:PATH:REGEX`, `must_not`, `numbers_in:PATH:FACTS_FILE` (the brief works; a dotted version is not a number), `max_bytes`, `parses_json|html|py`, `no_placeholder`, `count:PATH:N:REGEX`. A brief listing N ids carries `count:OUT:N:<id regex>`. `must:` has no MULTILINE, so anchor on literal text.
- `scope` diffs each output against a pre-model copy and fails when too many original lines changed; default on code kinds, loose. Pass `scope:PATH:N` when the brief lists exact replacements (pure insertions = 0).
- A ticket with a `scope` check (or kind `code-patch`) is restored before each retry, which gets the failed checks after the brief. Before a `--replaces` resubmit of an append patch, `git checkout` the targets.
- Verbatim material drifts: diff every verbatim file against its source yourself.
- Fan out with one `--batch NAME`, then ONE `delegate wait --batch NAME --timeout N` in a `run_in_background` Bash call and keep working; a lane error parks the ticket in `lane-backoff`.
- Windows is native; only `DELEGATE_*` env values differ. `--after <id>` keeps a ticket queued until every blocker is done; a blocker ending `needs-supervisor` leaves it stuck.

## 4b. Attach skills, then review with them
- Kind or overlay `skills: [name]` and `--skill name` inline that SKILL.md into the system prompt; attach the governing skill instead of pasting rules.
- Kind `code-review`: one ticket per area over a `git diff -U10` file, out a report checked with `sentinel:` and `must:<report>:VERDICT`.
- `code-new` over about 300 lines is reviewed by the local model before you read it: writer, gate (`git diff -U10` plus the suite), review of the diff, verdict `PASS|FAIL`, one patch round on FAIL.
- Prose gets a reviewer ticket first: kind `triage`, `--skill humanizer`, out JSON `[{find, replace, why}]`; apply it, then read.

## 5. Wait, then verify by hand
`delegate wait <ids> --timeout N` returns 0 only when every ticket is `done`. Open every output: a passing check is a filter, not verification. For research, re-fetch only UNVERIFIED rows.
- On `needs-supervisor` read `delegate show <id>` (checks.json, status_reason) and never patch the output by hand: fix the brief or the check, resubmit with `--replaces <id>`, grade the old ticket `--result fail --edits 0`.

## 6. Grade every ticket before end-session
`delegate grade <id> --result pass|partial|fail --edits N --lesson "..." [--class brief|check|model|lane]`: edits = things you fixed by hand; the lesson is one actionable sentence.

### 6b. The improvement loop
A kind file's `## Lessons` holds a managed block (`<!-- BEGIN delegate-managed -->` ... `END`) that only `delegate promote` and `delegate improve --apply` rewrite.
1. `delegate valset build <kind> --n 10` freezes recent graded tickets.
2. `delegate improve <kind>` submits a `prompt-improve` ticket over new lessons; `--diff` writes a candidate.
3. `delegate replay <kind> --candidate <file>` runs every case twice and prints `candidate X/N vs current Y/N`.
4. `delegate improve <kind> --apply <file>` refuses without that report or a better score, then writes the block and prints the commit command.

## 7. Promote a lesson deliberately
`delegate promote <id>` appends that ticket's lesson to the universal kind file, `--project` to the overlay. Only promote lessons that hold for every future task of that kind.

## 8. Running a loop around the model (write, gate, review, patch)
- The model can only fix what it can see: diff what your preprocessing hides against what the checks judge; show hidden material as fixed context.
- Same check failing three rounds: stop and open the input. Rejection lines must name the offending text and where it is.
- Patch, do not rewrite: round 2+ sends the model its draft plus the rejection lines and returns only changed items; rerun every check after each patch.
- Rewrites drift facts (hedges dropped, promises added, titles cut): run a fact-check ticket (kind `triage`) before your read.
- Gate PASS plus reviewer PASS is not a read: read important outputs in full and a sample of the rest, then turn each defect found into a check.
- Shared lane: check load before a fan-out, never cancel for slowness under load. One runner per state file; kill the Python PID, not the wrapper.
- `stop=length` with no output means thinking: read the session JSONL named in `run.out`. Say "never count; a script counts after you".
- A reviewer finding new tells each round means the fixer is not checking its own work: run the first write and the patches at high effort.

## 9. Briefing the lane model
The lane serves one local model on one shared server; re-verify these numbers on your install by probing.
- Effort: use the kind default, override per task. The client maps minimal and low to `low`, medium to `medium`, high, xhigh and max to `xhigh`; `off` sends `enable_thinking=false`. Sampling comes from config, so a brief never names it.
- Context: stay inside the client's working window, shorter than the model's trained length.
- Capability: code-patch is the workhorse, one large file or a bounded number of blocks per ticket; code-new is safe for modules up to a few hundred lines, and a much longer whole-file rewrite drops something.
- Web: `--web` loads only the web access skill. Structured output: describe the JSON schema in the brief and never cap `max_tokens`. Images: downscaled, user turns only.

## Don'ts
- Never call the delegate shell script directly for routine work.
- Never restart the queue service while a ticket shows `running`; use `delegate restart`.
- Never edit the delegate scripts in place during a run, and never put machine facts in this skill.

END OF SKILL
