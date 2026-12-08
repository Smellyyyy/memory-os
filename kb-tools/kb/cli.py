"""argparse dispatch and exit codes for the kb CLI."""

import argparse
import sys

from kb import config


def add_index_parser(sub):
    p = sub.add_parser("index", help="build or refresh the index")
    p.add_argument("--full", action="store_true", help="drop and rebuild every table")
    p.add_argument("--budget", type=float, metavar="SECONDS",
                   help="stop starting new files once the deadline passes")
    p.add_argument("--no-embed", action="store_true", help="text pass only")
    p.add_argument("--status", action="store_true",
                   help="print index state and counts; indexes nothing")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--verbose", action="store_true")

    def _run(args, cfg):
        from kb import index
        return index.cmd_index(args, cfg)

    p.set_defaults(func=_run)


def add_recall_parser(sub):
    p = sub.add_parser("recall", help="print the recall block for a prompt")
    p.add_argument("prompt", nargs="?", default="")
    p.add_argument("--max", type=int, metavar="N",
                   help="override recall.max_pointers for this call")
    p.add_argument("--bytes", type=int, metavar="N",
                   help="override recall.max_bytes for this call")
    p.add_argument("--explain", action="store_true",
                   help="add a per-item line of list ranks and RRF score")
    p.add_argument("--json", action="store_true",
                   help="print the ranked items as JSON instead of the block")
    p.add_argument("--min-semantic", dest="min_semantic", type=float,
                   metavar="FLOAT",
                   help="emit only files the cosine list scored at or above "
                        "this; the followup hook path uses "
                        "recall.followup_min_semantic")
    p.add_argument("--hook", action="store_true", help="read hook JSON on stdin")
    p.add_argument("--hook-json", action="store_true",
                   help="hook mode, JSON envelope output")
    p.add_argument("--agent-hook", dest="agent_hook", action="store_true",
                   help="PreToolUse hook for the Agent tool: read the hook JSON "
                        "on stdin, recall on tool_input.prompt, emit a "
                        "PreToolUse additionalContext envelope. Never blocks.")

    def _run(args, cfg):
        from kb import recall
        if args.hook or args.hook_json or args.agent_hook:
            # Belt to __main__'s braces: the hook contract is exit 0 and no
            # traceback, whatever recall does.
            try:
                recall.cmd_recall(args, cfg)
            except Exception:
                pass
            return 0
        return recall.cmd_recall(args, cfg)

    p.set_defaults(func=_run)


def add_search_parser(sub):
    p = sub.add_parser("search", help="keyword, regex or graph search over the index")
    p.add_argument("query", help="substring by default, a regex with --regex, or a "
                                 "file name stem with --graph")
    p.add_argument("--regex", action="store_true")
    p.add_argument("-s", "--case-sensitive", action="store_true")
    p.add_argument("--store", metavar="S", help="only this store; substring match on the store label, case-insensitive. Labels start with '-' on a path-derived store, so use the --store=VALUE form: --store=-home-user-Demo. Exits 1 when nothing matches.")
    p.add_argument("--project", metavar="P")
    p.add_argument("--max", type=int, default=40, metavar="N")
    p.add_argument("--graph", action="store_true", help="traverse links from a file")
    p.add_argument("--depth", type=int, default=2, metavar="N")
    p.add_argument("--list", dest="list_only", action="store_true")
    p.add_argument("--max-kb", dest="max_kb", type=int, default=64, metavar="N")

    def _run(args, cfg):
        from kb import search
        return search.cmd_search(args, cfg)

    p.set_defaults(func=_run)


def add_answers_parser(sub):
    p = sub.add_parser("answers", help="inspect maintained ANSWERS.md entries")
    act = p.add_subparsers(dest="action", required=True)
    for name in ("list", "check"):
        q = act.add_parser(name)
        q.add_argument("--store", metavar="S",
                       help="only this store; substring match on the store "
                            "label. Labels start with '-' on a path-derived "
                            "store, so use the --store=VALUE form.")
        q.add_argument("--json", action="store_true")
        if name == "check":
            q.add_argument("--stale", action="store_true",
                           help="report only the stale entries")
            q.add_argument("--strict", action="store_true",
                           help="exit 1 when any entry is stale")
        else:
            # `list` never filters or fails, but cmd_answers reads both.
            q.set_defaults(stale=False, strict=False)

        def _run(args, cfg):
            from kb import answers
            return answers.cmd_answers(args, cfg)

        q.set_defaults(func=_run, action=name)
    return p


def add_lint_parser(sub):
    p = sub.add_parser("lint", help="lint the knowledge base graph and answers")
    p.add_argument("--store", metavar="S", help="only this store; substring match on the store label, case-insensitive. Labels start with '-' on a path-derived store, so use the --store=VALUE form: --store=-home-user-Demo. Exits 1 when nothing matches.")
    p.add_argument("--no-bloat", dest="bloat", action="store_false", default=True)
    p.add_argument("--strict", action="store_true",
                   help="promote every warning class to a failure")
    p.add_argument("--json", action="store_true")
    p.add_argument("--decay", action="store_true",
                   help="accepted as a no-op for one release; UNRECALLED is on "
                        "by default")

    def _run(args, cfg):
        from kb import lint
        return lint.cmd_lint(args, cfg)

    p.set_defaults(func=_run)


def add_consolidate_parser(sub):
    p = sub.add_parser("consolidate",
                       help="near-duplicate report, report-only by default")
    p.add_argument("--min", type=float, metavar="FLOAT")
    p.add_argument("--store", metavar="S", help="only this store; substring match on the store label, case-insensitive. Labels start with '-' on a path-derived store, so use the --store=VALUE form: --store=-home-user-Demo. Exits 1 when nothing matches.")
    p.add_argument("--propose", action="store_true",
                   help="ask the configured LLM for a merge proposal per top pair")
    p.add_argument("--max-pairs", dest="max_pairs", type=int, metavar="N")
    p.add_argument("--dry-run", dest="dry_run", action="store_true",
                   help="compute and print without writing overlap.tsv")
    p.add_argument("--json", action="store_true")

    def _run(args, cfg):
        from kb import consolidate
        return consolidate.cmd_consolidate(args, cfg)

    p.set_defaults(func=_run)


def add_code_parser(sub):
    p = sub.add_parser("code", help="symbol-aware code search over one repo")
    p.add_argument("query", nargs="?", default=None)
    p.add_argument("--index", action="store_true",
                   help="refresh the repo's index and print the stats")
    p.add_argument("--full", action="store_true",
                   help="drop and rebuild the repo's index")
    p.add_argument("--root", metavar="PATH",
                   help="repo root (default: nearest parent of cwd with a .git)")
    p.add_argument("--max", type=int, metavar="N",
                   help="cap hits (default [code] max_hits)")
    p.add_argument("--bytes", type=int, metavar="N",
                   help="cap rendered output bytes (default [code] max_bytes)")
    p.add_argument("--json", action="store_true", help="hits as JSON")
    p.add_argument("--verbose", action="store_true")

    def _run(args, cfg):
        from kb import code
        return code.cmd_code(args, cfg)

    p.set_defaults(func=_run)


def build_parser():
    ap = argparse.ArgumentParser(
        prog="kb",
        description="One SQLite-backed CLI over a markdown knowledge base.")
    ap.add_argument("--version", action="store_true", help="print the version and exit")
    ap.set_defaults(func=None)
    ap.sub = ap.add_subparsers(dest="cmd")
    add_index_parser(ap.sub)
    add_recall_parser(ap.sub)
    add_search_parser(ap.sub)
    add_answers_parser(ap.sub)
    add_lint_parser(ap.sub)
    add_consolidate_parser(ap.sub)
    add_code_parser(ap.sub)
    return ap


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(errors="replace")
    except Exception:
        pass
    if args.version:
        from kb import __version__
        print(__version__)
        return 0
    if args.func is None:
        ap.print_help()
        return 0
    # Hook mode is special-cased BEFORE load_config: an unreadable or
    # unparseable kb.toml is a hard error (exit 1) for every human-facing
    # command, but inside a UserPromptSubmit hook it must still be exit 0 with
    # nothing on stdout -- the hook cannot be allowed to fail the prompt. The
    # unknown-key warnings are skipped here for the same reason: the hook runs
    # on every prompt, and its stderr lands in the user's session.
    if (getattr(args, "hook", False) or getattr(args, "hook_json", False)
            or getattr(args, "agent_hook", False)):
        try:
            return args.func(args, config.load_config()) or 0
        except Exception:
            return 0
    try:
        cfg = config.load_config()
    except config.ConfigError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    # Once per invocation, before the command runs. An ignored key is only safe
    # if the operator can see that it was ignored.
    for warning in cfg.get("_warnings", ()):
        print("kb: %s" % warning, file=sys.stderr)
    return args.func(args, cfg)
