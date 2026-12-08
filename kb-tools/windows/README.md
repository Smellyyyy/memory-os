# kb code on your machine

`kb code` is a code search for your Claude. It indexes every function, method and class in a repository once, then answers a plain-English question ("where do we decide refund eligibility") with the file, lines and function name, best first. One call instead of a grep chain. Everything runs on your machine; no code leaves it.

## Install (once), in Git Bash

1. Python 3.11 to 3.14 must be present. If `py -0` does not list one of them, in PowerShell:

```
winget install --id Python.Python.3.13 -e --scope user
```

Then open a NEW Git Bash window.

2. Copy this `kb-tools` folder to `~/kb-tools`. Put nothing else in that folder.

3. Run the installer:

```
cd ~/kb-tools && bash windows/install.sh
```

It creates a private Python environment inside the folder, runs the kb code tests, builds an index of the package itself and runs one query against it. The first run downloads a 90 MB model into `~/.cache/kb/models`.

4. Check two things: the `passed` line from the tests and the smoke query output (step 6). Exit code 2 means something is missing on your side and the message names it; 3 means the pip install failed; 4 means tests or the smoke query failed. The lines above the exit say why.

## Use

Index your repo once (about 20 seconds per 300k lines; later runs refresh only changed files):

```
cd /c/code/your-repo && kb code --index
```

Then your Claude asks questions:

```
kb code "where is the refund eligibility decided"
```

Only files git tracks are indexed; build output and anything in .gitignore is skipped. A query older than 30 minutes refreshes the index first.

## Your Claude

Paste the contents of `windows/CLAUDE-CODE-SEARCH-SECTION.md` into your global `~/.claude/CLAUDE.md`, and copy the repo's `skills/code-search` into `~/.claude/skills/`. The section tells it when to reach for `kb code` instead of grep; the skill carries the detail.

Upgrading: `rm -rf ~/kb-tools`, copy the new folder in, run the installer again. Your indexes live in `~/.cache/kb/code` and survive the upgrade.
