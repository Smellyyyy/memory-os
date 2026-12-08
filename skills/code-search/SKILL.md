---
name: code-search
description: Use when working in a code repository and needing to find where something is done without knowing the function's name, when a Grep for the natural words has missed, or when a repo is large enough (tens of thousands of lines and up) that reading files to orient would cost several rounds.
---

# code-search: find the function from the question

`kb code` is symbol-aware code retrieval inside kb-tools: one chunk per function, method or class, searched by meaning and by identifier, answered as a short ranked list. It costs one tool call; a grep chain on a question whose words are not the identifier costs two to four rounds, each re-reading the whole context.

## Run it

    ~/kb-tools/bin/kb code "plain-English question" --root <repo>

Omit `--root` inside a git checkout. First call on a repo builds the index (about 20 s per 300k lines on a desktop CPU); later calls refresh only changed files. Output, best first:

    src/lib/notes-sync.ts:46-70  reconcileNotes  function  | /** Merge local and remote notes ...
    kb code: 8 hits, 219 files / 3361 chunks, 4m old

## Decide

| You have | Use |
|---|---|
| the exact identifier or error string | Grep |
| a description of what the code does | `kb code` |
| a `kb code` hit | open the file at the span before quoting or editing it; the hit is a pointer, not a fact |

Gitignored paths are not indexed. `--json` for scripts, `--max N` and `--bytes N` to cap output.
