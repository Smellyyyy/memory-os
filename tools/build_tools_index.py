#!/usr/bin/env python3
"""Generate the cross-project tools index at Admin/references/tools-index.md.

Walks every ACTIVE project listed in Admin/references/ontology/projects.yaml plus
the two shared tool roots (~/kb-tools, ~/claude-home/tools), collects
`tools/*.py`, `tools/*.sh` and executable `bin/*` files, extracts a one-line
purpose from each (module docstring -> first comment after the shebang ->
argparse description -> flagged as missing), and writes a deterministic,
idempotent markdown index so any Claude Code project can discover tools another
project already has.

Run:  python3 <HEAD_PROJECT>/tools/build_tools_index.py [--check]
      --check exits 1 if the on-disk index differs from the freshly generated
      one (nothing is written).
"""
import argparse
import ast
import datetime
import os
import re
import sys

import yaml

HOME = os.path.expanduser("~")
HEAD_PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REGISTRY = os.path.join(HEAD_PROJECT, "references", "ontology", "projects.yaml")
OUT_PATH = os.path.join(HEAD_PROJECT, "references", "tools-index.md")
REGEN_CMD = "python3 " + os.path.join(HEAD_PROJECT, "tools", "build_tools_index.py")

# Shared tool roots that are not projects in the registry.
EXTRA_ROOTS = [
    ("kb-tools (shared KB CLI)", os.path.join(HOME, "kb-tools")),
    ("claude-home/tools (machine-wide)", os.path.join(HOME, "claude-home", "tools")),
]

SKIP_DIRS = {
    "__pycache__", ".tmp", "node_modules", "venv", ".venv", "env", ".git",
    "site-packages", ".mypy_cache", ".pytest_cache", "dist", "build",
}
# Directory-name prefixes that mark a virtualenv (.venv-kb-semantic, ...).
SKIP_DIR_PREFIXES = (".venv", "venv-", ".env")

MISSING = "(no docstring — add one)"

WINDOWS_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
BARE_PATH_RE = re.compile(r"(/[^\s|`]+)")


# --------------------------------------------------------------------------
# registry parsing (.yaml/.yml: PyYAML projects list; anything else: the
# markdown table below, mirroring kb-tools/kb/corpus.py: header-driven, path
# cell may hold prose around the backticked path)
# --------------------------------------------------------------------------
def split_row(line):
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [c.strip() for c in line.split("|")]


def is_separator(line):
    body = line.strip()
    return "-" in body and set(body) <= set("-:| ")


def extract_path(cell):
    """First backticked (else bare) POSIX path in the cell that is a directory."""
    fallback = None
    cands = re.findall(r"`([^`]+)`", cell)
    if not cands:
        m = BARE_PATH_RE.search(cell)
        cands = [m.group(1)] if m else []
    for cand in cands:
        p = cand.strip().strip('"').strip("'")
        if not p or WINDOWS_PATH_RE.match(p):
            continue
        p = os.path.expandvars(os.path.expanduser(p))
        if not p.startswith("/"):
            continue
        if os.path.isdir(p):
            return p
        if fallback is None:
            fallback = p
    return fallback


def parse_registry(path):
    """-> [(project_name, project_path)] for active projects.

    .yaml/.yml: load data["projects"] (a list of records whose keys are
    strings); keep records whose `status` (a string, lowercased) contains
    "active" and whose `path` (string or null) is non-null; name =
    record["id"] (string), path = os.path.expanduser(record["path"]).
    Any other extension: the markdown-table scan below.
    """
    if path.endswith((".yaml", ".yml")):
        with open(path, "r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
        out = []
        for rec in (data or {}).get("projects") or []:
            if not isinstance(rec, dict):
                continue
            name = rec.get("id")
            if not isinstance(name, str) or not name.strip():
                continue
            p = rec.get("path")
            if not isinstance(p, str) or not p:
                continue  # null (or absent) path
            status = rec.get("status")
            if not isinstance(status, str) or "active" not in status.lower():
                continue
            out.append((name.strip(), os.path.expanduser(p)))
        return out
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    cols = None
    prev = None
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("|"):
            cols, prev = None, None
            continue
        cells = split_row(s)
        if is_separator(s):
            if prev:
                lower = [c.lower() for c in prev]
                i_name = i_path = i_status = None
                for i, h in enumerate(lower):
                    if i_name is None and ("project" in h or h == "name"):
                        i_name = i
                    elif i_path is None and ("path" in h or "lives at" in h):
                        i_path = i
                    elif i_status is None and "status" in h:
                        i_status = i
                cols = (i_name, i_path, i_status) if (i_name is not None and i_path is not None) else None
            prev = None
            continue
        if cols is None:
            prev = cells
            continue
        i_name, i_path, i_status = cols
        if len(cells) <= max(i for i in (i_name, i_path, i_status) if i is not None):
            continue
        name = re.sub(r"[`*\[\]]", "", cells[i_name]).strip()
        if not name:
            continue
        status = cells[i_status].lower() if i_status is not None else "active"
        if "active" not in status:
            continue
        p = extract_path(cells[i_path])
        if p and os.path.isdir(p):
            out.append((name, p))
    return out


# --------------------------------------------------------------------------
# purpose extraction
# --------------------------------------------------------------------------
def _first_line(text):
    for raw in text.strip().splitlines():
        line = raw.strip()
        if line:
            return line
    return ""


def _clean(text):
    text = " ".join(text.split())
    text = text.replace("|", "\\|")
    if len(text) > 220:
        text = text[:217].rstrip() + "..."
    return text


def _py_docstring(src):
    try:
        mod = ast.parse(src)
    except SyntaxError:
        # fall back to a literal leading-triple-quote read
        m = re.match(r'\s*(?:#![^\n]*\n)?(?:#[^\n]*\n|\s*\n)*(?:[ru]?)("""|\'\'\')(.*?)\1',
                     src, re.DOTALL)
        return _first_line(m.group(2)) if m else ""
    doc = ast.get_docstring(mod)
    return _first_line(doc) if doc else ""


def _first_comment(src):
    """First meaningful `#` comment line after an optional shebang."""
    for raw in src.splitlines()[:60]:
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#!"):
            continue
        if line.startswith("#"):
            body = line.lstrip("#").strip()
            # skip banner/separator rules and empty comment lines
            if not body or set(body) <= set("-=*_#~ "):
                continue
            if body.lower().startswith(("shellcheck", "-*-", "coding:", "vim:")):
                continue
            return body
        # a non-comment, non-blank line ends the leading comment block
        return ""
    return ""


def _argparse_description(src):
    idx = src.find("ArgumentParser(")
    if idx < 0:
        return ""
    window = src[idx:idx + 3000]
    m = re.search(r'description\s*=\s*(?:"""(.*?)"""|\'\'\'(.*?)\'\'\'|"([^"\n]*)"|\'([^\'\n]*)\')',
                  window, re.DOTALL)
    if not m:
        return ""
    for g in m.groups():
        if g:
            return _first_line(g)
    return ""


def purpose_for(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            src = fh.read(200000)
    except OSError:
        return MISSING
    is_py = path.endswith(".py") or "python" in src[:80]
    if is_py:
        doc = _py_docstring(src)
        if doc:
            return _clean(doc)
    comment = _first_comment(src)
    if comment:
        return _clean(comment)
    if is_py:
        desc = _argparse_description(src)
        if desc:
            return _clean(desc)
    return MISSING


# --------------------------------------------------------------------------
# collection
# --------------------------------------------------------------------------
def _skip_dir(name):
    return name in SKIP_DIRS or name.startswith(SKIP_DIR_PREFIXES)


def _walk(root, want):
    """Yield file paths under root (recursive), filtered by want(path, name)."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not _skip_dir(d))
        for fn in sorted(filenames):
            full = os.path.join(dirpath, fn)
            if os.path.islink(full) and not os.path.exists(full):
                continue
            if not os.path.isfile(full):
                continue
            if want(full, fn):
                found.append(full)
    return found


def collect(project_root):
    """-> sorted list of absolute tool paths for one project root."""
    out = []
    base = os.path.basename(project_root.rstrip("/"))
    if base in ("tools", "bin"):
        scan = [(project_root, base)]
    else:
        scan = [(os.path.join(project_root, "tools"), "tools"),
                (os.path.join(project_root, "bin"), "bin")]
    for path, kind in scan:
        if not os.path.isdir(path):
            continue
        if kind == "tools":
            out += _walk(path, lambda f, n: n.endswith((".py", ".sh")))
        else:
            out += _walk(path, lambda f, n: os.access(f, os.X_OK) and not n.startswith("."))
    return sorted(set(out))


def render(entries, generated):
    """entries: [(label, root, [(abs_path, purpose, mtime)])]"""
    lines = []
    lines.append("# Tools Index — every tool every project already has")
    lines.append("")
    lines.append("> **GENERATED FILE — DO NOT HAND-EDIT.** Every edit here is overwritten.")
    lines.append("> Regenerate: `%s`" % REGEN_CMD)
    lines.append("> Generated: %s" % generated)
    lines.append(">")
    lines.append("> Sources: active projects in `Admin/references/ontology/projects.yaml`, plus")
    lines.append("> `~/kb-tools` and `~/claude-home/tools`. Collected: `tools/*.py`, `tools/*.sh`,")
    lines.append("> executable `bin/*`. Skipped: `__pycache__`, `.tmp`, `node_modules`, venvs, `.git`.")
    lines.append("> The one-liner is the module docstring's first line, else the first comment after")
    lines.append("> the shebang, else the argparse description. Fix a `%s` by adding one" % MISSING)
    lines.append("> to the script, not by editing this file.")
    lines.append("")

    total = sum(len(t) for _, _, t in entries)
    missing = [(lbl, p) for lbl, _, tools in entries for p, purpose, _ in tools if purpose == MISSING]
    lines.append("**%d tools across %d roots · %d missing a one-liner.**"
                 % (total, len(entries), len(missing)))
    lines.append("")

    lines.append("## Contents")
    for label, root, tools in entries:
        lines.append("- [%s](#%s) — %d" % (label, anchor(label), len(tools)))
    lines.append("")

    for label, root, tools in entries:
        lines.append("## %s" % label)
        lines.append("")
        lines.append("`%s`" % root)
        lines.append("")
        if not tools:
            lines.append("_No tools._")
            lines.append("")
            continue
        lines.append("| Tool | Purpose | Modified |")
        lines.append("|---|---|---|")
        for path, purpose, mtime in tools:
            rel = os.path.relpath(path, root)
            lines.append("| `%s` | %s | %s |" % (rel, purpose, mtime))
        lines.append("")

    lines.append("## Missing docstrings")
    lines.append("")
    if not missing:
        lines.append("_None — every tool carries a one-liner._")
    else:
        lines.append("These tools have no module docstring, no leading comment and no argparse")
        lines.append("description. Add a one-line docstring/comment at the top of each, then")
        lines.append("regenerate.")
        lines.append("")
        lines.append("| Tool | Root |")
        lines.append("|---|---|")
        for label, path in sorted(missing, key=lambda x: (x[0], x[1])):
            lines.append("| `%s` | %s |" % (path, label))
    lines.append("")
    return "\n".join(lines)


def anchor(label):
    a = label.lower()
    a = re.sub(r"[^a-z0-9 \-/]", "", a)
    a = a.replace("/", "").replace(" ", "-")
    return a


def main():
    ap = argparse.ArgumentParser(description="Build the cross-project tools index.")
    ap.add_argument("--check", action="store_true",
                    help="exit 1 if the on-disk index is stale; write nothing")
    ap.add_argument("--out", default=OUT_PATH)
    ap.add_argument("--registry", default=REGISTRY)
    args = ap.parse_args()

    roots = [(name, path) for name, path in parse_registry(args.registry)]
    seen = {os.path.realpath(p) for _, p in roots}
    for label, path in EXTRA_ROOTS:
        if os.path.isdir(path) and os.path.realpath(path) not in seen:
            roots.append((label, path))

    entries = []
    for label, root in roots:
        tools = []
        for path in collect(root):
            mtime = datetime.date.fromtimestamp(os.stat(path).st_mtime).isoformat()
            tools.append((path, purpose_for(path), mtime))
        entries.append((label, root, tools))

    generated = datetime.date.today().isoformat()
    text = render(entries, generated)

    if args.check:
        try:
            with open(args.out, "r", encoding="utf-8") as fh:
                current = fh.read()
        except OSError:
            print("STALE: %s does not exist" % args.out)
            return 1
        # ignore the Generated: date line when diffing
        strip = lambda s: "\n".join(l for l in s.splitlines() if not l.startswith("> Generated:"))
        if strip(current) != strip(text):
            print("STALE: %s differs from a fresh build" % args.out)
            return 1
        print("OK: %s is current" % args.out)
        return 0

    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(text)
    total = sum(len(t) for _, _, t in entries)
    missing = sum(1 for _, _, tools in entries for _, p, _ in tools if p == MISSING)
    for label, _, tools in entries:
        print("%4d  %s" % (len(tools), label))
    print("---- %d tools, %d missing a one-liner -> %s" % (total, missing, args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
