---
name: "kb-search"
description: "Search the whole cross-project knowledge base (all memory stores, registries, trackers, CLAUDE.mds) in one command. Use for 'where did we decide X', 'which project covers Y', or before re-deriving any past decision or machine fact."
---

# KB Search — one command over the whole pyramid

The knowledge base is spread across four layers: per-project **memory stores**
(`MEMORY.md`, `RULES.md`, `ARCHIVE.md`, fact files, under
`~/.claude/projects/<store>/memory/`),
**machine registries** (`<HEAD_PROJECT>/references/`), **project trackers**
(`NEXT_SESSION.md`, `rules.md`) and each project's **CLAUDE.md**. `kb search` searches
all of it in one pass, so you never have to guess which project a fact lives in.

## Run it

One invocation, from any working directory:

    ~/kb-tools/bin/kb search "query"

All the KB tools are **one package at `~/kb-tools`** behind one entry point,
`~/kb-tools/bin/kb` (subcommands `search`, `recall`, `index`, `lint`, `consolidate`, `answers`, and `code` for symbol-aware search over a source repository, taught by the universal skill `code-search`).
It is strictly read-only.

Queries are served from a **SQLite index** (`~/.cache/kb/index.sqlite`, FTS5 BM25), not a
filesystem walk per query, so a file edited since the last index run matches at its indexed
content. Refresh with `~/kb-tools/bin/kb index` (incremental); the nightly `kb.timer` does it at
03:15.

**Corpus discovery is config-driven** from `~/.config/kb/kb.toml`: `[stores].roots` covers the
store roots (`~/.claude/projects/*/memory`, where Claude Code writes), deduped by realpath;
`[head]` points at the head project and pulls in its `references/` plus the project registry; and
`[projects]` harvests each registered project's tracker/CLAUDE.md/rules/docs. ⚠ The `[head]` block
is **load-bearing** — the shipped code defaults it to empty, and with it empty the registries and
every project tracker silently drop out of the index.

## Flags

| Flag | Effect |
|---|---|
| (none) | case-insensitive plain substring search (the default; no regex escaping needed) |
| `--regex` | treat the query as a regular expression (bad pattern → message + exit 2) |
| `-s` | case-sensitive — use for acronyms/IDs like `LTX`, `CK`, `NAS` |
| `--project NAME` | restrict to sources whose label contains NAME (`registry:…`, `project:acme`) |
| `--store=VALUE` | one store only. ⚠ It is a **substring of the store label**, and labels start with `-` here, so it needs the `--store=VALUE` form: `--store=-home-you-acme`. Exits 1 when nothing matches. |
| `--max N` | cap printed matches (default 40); overflow prints "…N more suppressed" |
| `--graph` | traverse `[[wikilinks]]` from a file instead of searching (see below) |

There is no `-i` flag any more — case-insensitive is the default and `-s` is the only override.
**No match exits 0**, as before.

**Graph traversal**: `kb search NAME --graph [--depth N]
[--list] [--max-kb N]` inlines a fact file plus its `[[links]]` N hops out, or with `--list`
prints just the reachable names.

Output is `path:lineno: line` with ±1 line of context (context lines carry a `-` instead of the
second `:`), under `=== <tier>:<label>` group headers and ranked by tier: `index/registry`
(MEMORY.md + machine registries) first, then `fact file`, then `tracker/doc`. The last line is
always `kb search: N file(s) matched, N match(es)`.

## Worked examples

**1. A machine/hardware fact** — "what GPU is in the render box, and what driver is it on?"

    ~/kb-tools/bin/kb search "RTX 4090" --max 15

Top hits land in `<HEAD_PROJECT>/references/ontology/boxes.yaml` (the canonical box registry) —
which is exactly where a hardware fact should be answered from, not from memory.

**2. A past decision** — "what did we settle on for unattended remote access?"

    ~/kb-tools/bin/kb search "WireGuard"

Hits the head project's `memory/MEMORY.md` (the index line) plus
`memory/project-remote-access.md` (the fact file with the verified detail).
Read the fact file before quoting any of it.

**3. Project scope / ownership** — "which project owns this, and is it still open?"

    ~/kb-tools/bin/kb search "dashboard" --project acme
    ~/kb-tools/bin/kb search "colour|color" --regex

`--project` narrows to one store/tree when a common word would otherwise flood the output;
`--regex` covers spelling variants of the same concept in one shot.

## How to query well

- **1–2 distinctive keywords beat a sentence.** Search `WireGuard`, `ECONNRESET`,
  `invoice-2031` — not "what did we decide about remote access".
- **Start broad, then narrow with `--project`** rather than guessing the project first.
- Use `-s` when the term is an acronym that also appears as a common word fragment.
- Nothing found? Try a synonym, a partial token (`Wire`), or `--regex` with alternation.

## Reading the results

- A hit is a **snapshot of a file, not an answer**. After the search points you at a file,
  **Read that file before quoting or acting** — evidence before assertion (global rule 1/2).
- A hit in **`ARCHIVE.md`** means **completed** work — the index line was archived; don't
  treat it as an open loop. A hit in `MEMORY.md` is live/active index.
- A hit in `NEXT_SESSION.md` is **open work** for that project.
- Registry files under `<HEAD_PROJECT>/references/` are the canonical machine facts; if a project
  file disagrees with a registry, the registry wins and the project file is likely stale.
- Facts carrying `last-verified:` may be stale — re-verify before acting (global rule 12).
- The search covers `*.md` only, skips files over 2 MB, and does not follow symlinks.

## Semantic recall — when you don't know the keyword

`kb search` finds files containing your **words**. `kb recall` finds files that are **about your
topic**, so a plain-English question lands on the right fact file even when it shares no
vocabulary with it:

    ~/kb-tools/bin/kb recall "remote desktop frozen after crash"

It is not a pure embedding search: `kb recall` runs three ranked lists over the same index —
FTS5 **BM25** keywords, **cosine** similarity over the stored vectors, and the `[[wikilink]]`
**graph** out from the best seeds — and fuses them by reciprocal rank (RRF). Output is the same
byte-capped pointer block the session hook injects: up to 8 `path` pointers with a short snippet
each, ≤1000 bytes.

Fully local and free — no embedding API and no API key. The embedder (fastembed + onnxruntime,
no torch, `sentence-transformers/all-MiniLM-L6-v2`, 384-dim fp32 ONNX) lives in `~/kb-tools/.venv`,
and the vectors sit in the same SQLite index as the text, not a separate `vectors.npy`.

**The default model is already the right one — the CPU check only tells you whether the
alternative exists.** `grep -o -m1 -E 'avx512_vnni|avx_vnni' /proc/cpuinfo`. The default
`sentence-transformers/all-MiniLM-L6-v2` is fp32, and fp32 matmul has a fast path on every x86 CPU.
A match means this CPU has VNNI, so the smaller int8-quantized `BAAI/bge-small-en-v1.5` is *an
option* (also 384-dim, so `embed_dim` stays put). No match (exit 1) means int8 has no fast path
here and would embed at roughly 3 chunks/s — keep the fp32 default. On a 16-core desktop CPU with
**no VNNI** the measured spread was 154 chunks/s for fp32 MiniLM against 3.2 for int8
bge-small-en-v1.5 and 30 for fp32 bge-small-en, with MiniLM also scoring better hit@1 on a real
KB. `kb index --status` reports it as `cpu_vnni` and `embed_model_quantised`, and `kb index` warns
on stderr when an int8 model is running without VNNI. ⚠ Swapping the model invalidates every stored
vector: the next `kb index` rebuilds the whole set, minutes per thousand chunks, so decide before
the first build rather than after. ⚠ The `[consolidate] overlap_min = 0.80` threshold is
**calibrated for MiniLM** — bge models score far more pairs above 0.80, so a switch needs the
threshold raised or the near-duplicate report floods.

| Command | Effect |
|---|---|
| `kb recall "query" [--max N] [--bytes N]` | the fused pointer block, best-first (one hit per file) |
| `kb recall "query" --json` | the ranked items as JSON, for scripts. There is **no** `--tsv` and no `score\tpath\tline\tsnippet` form any more. |
| `kb recall "query" --explain` | adds a per-item line of list ranks and RRF score |
| `kb index [--full]` | refresh the index; incremental by per-file sha256 by default |
| `kb index --status` | index age, file/chunk/vector counts, model |
| `kb consolidate [--min 0.80]` | near-duplicate / conflict report over the stored vectors |
| `kb lint` | graph health: ORPHAN + DANGLING + BLOAT + NODATE (see below) |
| `kb answers list \| check` | maintained `ANSWERS.md` entries |

Freshness is automatic: the systemd **user** timer `kb.timer` runs `kb.service` daily at 03:15,
which does `kb index` **and** `kb consolidate` (⚠ load-bearing under global rule 8 — never stop or
reconfigure it as a side effect). If a
search looks stale, run `kb index --status` and re-index rather than guessing. Storage is
`~/.cache/kb/` (`index.sqlite`, `recall-log.tsv`, `sessions/`, `overlap.tsv`, `models/`) —
rebuildable and outside every repo. Current sizes, timings and
build counts are **not** kept here: they belong in the head project's `tools/README.md`.

**Which to reach for:** exact identifiers, IDs, paths, error strings → `kb search` (a substring
match is unbeatable for `ECONNRESET` or `0d:00.0`). Vague recall — "where did we decide the
thing about the phone client", "which project owns the backup list" → `kb recall`. Scores are
relative, not absolute: ~0.7+ is a strong topical match, below ~0.55 is usually noise. A hit is
still only a pointer — **Read the file before quoting it** (global rule 1/2).

All three signals already run automatically on the first substantive prompt of every session: the
`UserPromptSubmit` hook in `~/.claude/settings.json` is `~/kb-tools/bin/kb recall
--hook` (fail-open, ≤1000 bytes of pointers, one shot per session, markers in
`~/.cache/kb/sessions/`). That is a nudge, not a substitute — search explicitly when you need the
answer.

**Graph health:** `kb lint` flags orphan fact files, dangling index lines, oversized MEMORY.md
index lines (BLOAT) and world-facts with no `last-verified:` date (NODATE). Only ORPHAN, DANGLING and BLOAT set the exit code; NODATE and OVERLAP are
warnings. On a KB that predates the lint, record the first run's counts as the known backlog; only a
rise above them is new breakage. `--store` is a **substring of the store label** and labels start
with `-`, so scope it as `--store=-home-you-acme`. `kb lint --json` emits an **envelope**
`{"findings": [...], "notes": [...]}`, not a bare array.
