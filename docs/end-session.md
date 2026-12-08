# End of session

"end session" runs this routine in every project. A project CLAUDE.md may add steps; it never
removes one.

0. **Grade every delegate ticket** the session submitted (`delegate grade`). A ticket left
   ungraded teaches the kind nothing.
1. **Full-file rewrites** of every KB, tracker and memory file touched this session: the project
   `NEXT_SESSION.md` (re-rank the queue, move DONE sections to `docs/archive/`), `rules.md`, memory
   `MEMORY.md` / `RULES.md` / fact files, any plan file. Do the work now; never hand back a prompt
   to run later.
2. **Archive** finished work's index lines from `MEMORY.md` to `ARCHIVE.md`. The fact file stays.
3. **Launch pad and to-dos.** Rewrite `<project>/.launchpad/next-sessions.md`: the line
   `# Next sessions`, then one `## <title under 60 chars>` per remaining session-sized focus with
   the prompt body under it (one focus, pointing at the tracker and plan files; no facts that have a
   canonical home; scope plus any gates the operator explicitly pre-cleared this session). Append
   every remaining SMALL open item to `<project>/.launchpad/todos.json` (`[{id, text, done}]`; `id` =
   highest existing + 1; never an item that is also a launch-pad entry; never a `text` already
   there; existing items untouched). Needs a focused session or has a plan section -> launch pad;
   one action, no plan -> to-do; never both. In chat print only the entry titles, one line. Any
   reader works: a desktop hub, or the operator pasting the body into a new session.
4. **Skill placement test** if the session created or updated a skill (`docs/skills.md`).
5. **Shared facts** to `<HEAD_PROJECT>/references/ontology/facts.yaml` as `fact` records; project
   create/rename/retire to `projects.yaml`; `python tools/ontology_lint.py` exits 0.
6. **Gate selfcheck**: `python <HEAD_PROJECT>/tools/hook_gate_dispatcher.py --selfcheck` prints
   `selfcheck: OK`. Mandatory after any edit to a `gates/*.yaml` file.
7. **Tools index**: `python <HEAD_PROJECT>/tools/build_tools_index.py` if any `tools/` script was
   added, renamed or removed.
8. **Commit** with an explicit pathspec of this session's files in the project repo, and a second
   commit in the head project if its `references/` changed; the memory store commits too. Never
   `git add -A` or `commit -a`: other sessions' uncommitted work shares the repo.
9. If the project has no CLAUDE.md or memory store, say it is missing the OS and offer the
   bootstrap (rule 9).
