"""Entry point for `python -m kb`.

Hook safety: whenever `--hook`, `--hook-json` or `--agent-hook` appears in argv the CLI
is running inside a Claude Code hook, where a non-zero exit or a traceback would
disrupt the session. In that mode every failure is swallowed -- including
argparse's own SystemExit(2) on an unknown flag -- and the process always
exits 0.
"""

import sys

HOOK_FLAGS = ("--hook", "--hook-json", "--agent-hook")


def _hook_mode(argv):
    return any(flag in argv for flag in HOOK_FLAGS)


def _run():
    if _hook_mode(sys.argv[1:]):
        try:
            from kb.cli import main
            main()
        except BaseException:
            pass
        sys.exit(0)
    from kb.cli import main
    sys.exit(main())


_run()
