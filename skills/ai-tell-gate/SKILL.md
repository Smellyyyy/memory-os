---
name: ai-tell-gate
description: Run before showing <YOUR_NAME> any client-facing draft: mechanical scan for AI-writing tells; exit 1 blocks. Use after the humanizer pass, never instead of it.
---

# AI-tell gate

<YOUR_NAME> has twice caught drafts that "passed" the humanizer skill. The skill is judgment and can be
talked out of a hit. This scan cannot. It is a backstop, not a replacement.

## When to run

Before client-facing text reaches <YOUR_NAME> or a client: GBP posts and Q&A, review replies, emails,
proposals, blog and site copy. Run it after the humanizer pass, on the file you are about to show him.

## Command

    python3 <UNIVERSAL_SKILLS_DIR>/ai-tell-gate/scripts/ai-tell-scan.py FILE [FILE...] [--fenced-only] [--strict]

`--fenced-only` scans only ```text fenced blocks, the convention for paste-ready drafts inside a
markdown pack. `--strict` makes MEDIUM hits fail too. `--list` prints the pattern table.

## Reading the output

One line per hit: `file:line: [pattern-name] matched text`, then a count and a RESULT line.

- **exit 1, HIGH hits** - blocked. Caught phrases, em/en dashes, curly quotes, arrows, emoji, AI
  vocabulary, promo superlatives. Rewrite the sentence; do not reword around the regex.
- **exit 1, "Nothing was scanned"** - `--fenced-only` found no fences, so nothing is cleared. Re-run
  without the flag.
- **exit 0 with MEDIUM printed** - contrast tails, rule of three, participle tails, `rather than`.
  Real false-positive rate. Read each; keep it only if a human would have written it.
- **exit 2** - a file could not be read. URLs, code spans and fact slots are masked, never hit.

## The rule

A drafting agent's claim that it ran the humanizer, or that the copy "reads human", is not evidence.
Only a scan run this session, output in front of you, clears a draft. Quote the RESULT line.

## Adding a pattern

When <YOUR_NAME> catches a new tell, add it that session. Append one row to `PATTERNS` at the top of
`ai-tell-scan.py`: `("caught-<name>", "HIGH", r"<phrase verbatim, lowercased>", "caught <date>:
<reason>")`. Use the phrase he objected to, not a generalisation. Change nothing else. Re-run
`--list` to confirm the count rose, then re-scan the draft that failed.
