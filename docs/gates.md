# Gates: rules as data

One hook script, every rule a YAML row. Rule 11 says the third violation of any rule becomes a row
that same session, never a new hook script.

## Parts

| Part | Where |
|---|---|
| dispatcher | `<HEAD_PROJECT>/tools/hook_gate_dispatcher.py`, registered on PreToolUse (all tools), Stop, UserPromptSubmit |
| package | `<HEAD_PROJECT>/tools/gates/`: `rules` (load + validate), `match`, `checks`, `state` (per-session counters), `judge` (lane yes/no), `log`, `dispatch`, `replay` |
| global rules | `<HEAD_PROJECT>/references/gates/*.yaml`, loaded in name order |
| project rules | `<project>/.claude/gates/*.yaml`, loaded after the global ones; a later `id` replaces an earlier one |
| state | `<system temp dir>/gate-dispatcher/<session_id>.json` (`GATE_STATE_DIR`) |
| log | `<HEAD_PROJECT>/logs/gate-dispatcher.jsonl` (`GATE_LOG`), one row per fire or error |
| off switch | `touch <state dir>/<session_id>.off` for one session |

Fail-open: any dispatcher error logs a `gate-error` row and exits 0 with no output. A broken gate
never blocks work. The price is silence: run `--selfcheck` after every rule edit.

## A rule

```yaml
- id: kill-by-pattern            # unique, kebab-case
  event: PreToolUse              # PreToolUse | Stop | UserPromptSubmit
  tool: Bash                     # regex over tool_name; omit on Stop/UserPromptSubmit
  scope: fable-session           # optional: only when a given model drives (omit for all)
  match:                         # every given key must match
    command: '<regex over the Bash command>'   # heredoc bodies and quoted strings are stripped first
    path: '^(src|lib)/'                        # regex over the normalized target path
    not_path: '(^|/)(\.claude|docs|\.tmp)/'
    min_bytes: 1500                            # written content size
    min_file_bytes: 16384                      # size on disk of a Read target; quiet when offset/limit given
    content: '<regex over written content>'
    prompt: '<regex over the user prompt>'     # UserPromptSubmit only
  check: {type: signature}       # signature | counter | scan | question | evidence
  verdict: deny                  # deny | ask | nudge | allow (log only)
  shadow: false                  # true = log the intended verdict, emit a nudge at most
  record: false                  # true = remember the target for Stop-time evidence checks
  message: "one line shown to the model when it fires"
  strikes:                       # the rule-11 history, dated, free text
    - "2026-09-01 what happened, in one line"
```

Unknown keys are a validation error and the whole file fails to load. The selfcheck prints a
`SKIPPED ROW` line for each; fix it before anything else.

## Check types

- `signature`: the match alone fires.
- `counter`: `{type: counter, name: code_edits, key: file, threshold: 2}` increments a per-session
  counter (per target when `key: file`; `distinct: true` counts distinct targets) and fires above
  the threshold.
- `scan`: `{type: scan, scanner: ai-tells, min_hits: 1}` runs the named scanner script over the
  written content (or the target file on Stop); the shipped scanner is
  `skills/ai-tell-gate/scripts/ai-tell-scan.py`.
- `question`: `{type: question, text: "Is this customer-facing copy?", fallback: <rule id>|null}`
  asks the local lane for yes/no (`tools/gates/judge.py`, 3 s); yes fires; lane down runs the
  fallback rule's check or passes. Generated answers only, never logprobs.
- `evidence`: `{type: evidence, sidecar: "{target}.audit"}` fires when the sidecar for the target
  is missing or empty; on Stop with `targets: written` it iterates every recorded path.

## Verdicts

PreToolUse: deny blocks the call with the message; ask prompts the operator; nudge adds context;
allow logs. Stop: deny blocks the turn once per session; nudge logs. UserPromptSubmit: nudge only.
Several rules firing: the strongest wins, all ids in one message. Shadow never rises above nudge.

## Lifecycle of a rule

1. Third strike observed. Write the row with the three dated strikes, `shadow: true`.
2. `python tools/hook_gate_dispatcher.py --selfcheck` prints `selfcheck: OK` (rule count, no skipped
   rows, the canary deny still fires).
3. Watch `logs/gate-dispatcher.jsonl` for a few sessions; run the replay
   (`python -m tools.gates.replay --log logs/gate-dispatcher.jsonl --rules references/gates --out report.md`)
   to see where the rule would have fired.
4. The operator graduates it: `shadow: false`. A rule that annoys more than it saves goes back to
   shadow with a dated strike saying why.
5. A rule nobody needs is deleted (rule 14), its history in git.

## The shipped starter rules

`references/gates/10-global.yaml`: `kill-by-pattern` (deny: `pkill -f`, `kill $(pgrep -f)`,
`killall` take the session shell down), `research-calls` (deny after three web calls: the rest go
through a research ticket), `many-small-edits` (deny the third distinct code file hand-edited in a
session), `repeat-edit` (shadow: third hand edit of one code file), `big-read` (shadow: whole-file
reads over 16 KB), `inline-script` (shadow: an inline interpreter program over 600 bytes),
`delegate-queue-raw-restart` (deny: a raw restart kills running tickets). Delete what you do not
want; do not keep a row you have turned off.
