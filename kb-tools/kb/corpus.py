"""Store and file discovery, classification, and frontmatter parsing.

The old asymmetric memory_store_roots() rule is gone: store roots are globs, so
"~/.claude/projects/*/memory" and "~/claude-home/projects/*" express the old
behaviour without a code branch. resolve_g_root(), normalize_kb_path() and the
Windows drive-letter branch are deleted (spec 1.3).
"""

import fnmatch
import glob
import os
import re
from dataclasses import dataclass

import yaml

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
BODY_LAST_VERIFIED_RE = re.compile(
    r"^\s*\*{0,2}last-verified:\s*\*{0,2}\s*(\d{4}-\d{2}-\d{2})")
H1_RE = re.compile(r"^\s{0,3}#\s+(\S.*?)\s*$")
FRONTMATTER_SCAN_LINES = 200


@dataclass
class FileRecord:
    path: str
    store: str
    tier: int
    type: str
    title: str
    last_verified: object
    modified: object
    size: int
    mtime: float


def norm_name(raw):
    """Fold a wikilink target or filename to its comparison key.

    Lifted from kb_lint.py lines 96 to 102: casefold, drop a trailing .md, map
    runs of '-' and whitespace to '_'.
    """
    s = (raw or "").strip().strip("`").strip()
    s = s.replace("\\", "/").rsplit("/", 1)[-1]
    if s.lower().endswith(".md"):
        s = s[:-3]
    return re.sub(r"[\s\-]+", "_", s).lower()


def is_excluded(path, patterns):
    """True when the absolute path matches any fnmatch exclude pattern."""
    for pat in patterns:
        if fnmatch.fnmatch(path, pat):
            return True
    return False


def parse_frontmatter(lines):
    """-> (flat dict, first body line index).

    Deliberately small YAML subset: 'key: value' at column 0, plus one level of
    two-space-indented 'key: value' under a bare 'key:' parent, flattened to
    'parent.child'. Values are strings with surrounding quotes stripped.
    Anything else is skipped silently; a block is never a hard error.
    """
    if not lines or lines[0].strip() != "---":
        return {}, 0
    end = None
    for i in range(1, min(len(lines), FRONTMATTER_SCAN_LINES)):
        if lines[i].strip() == "---":
            end = i
            break
    if end is None:
        return {}, 0
    out = {}
    parent = None
    for raw in lines[1:end]:
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw.startswith("  ") and parent:
            body = raw.strip()
            if ":" not in body:
                continue
            key, _, val = body.partition(":")
            key = key.strip()
            if key:
                out["%s.%s" % (parent, key)] = val.strip().strip("'\"").strip()
            continue
        if raw[:1].isspace():
            continue
        if ":" not in raw:
            continue
        key, _, val = raw.partition(":")
        key = key.strip()
        if not key:
            continue
        val = val.strip().strip("'\"").strip()
        if val:
            out[key] = val
            parent = None
        else:
            parent = key
    return out, end + 1


def find_last_verified(fm, lines):
    """Frontmatter last-verified/last_verified first, then the body form
    '**last-verified: 2026-08-27**' anywhere in the file. -> 'YYYY-MM-DD' or None."""
    for key in ("last-verified", "last_verified"):
        val = fm.get(key)
        if val and DATE_RE.match(val):
            return val
    for line in lines:
        m = BODY_LAST_VERIFIED_RE.match(line)
        if m:
            return m.group(1)
    return None


def read_lines(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read().splitlines()
    except OSError:
        return None


def file_title(fm, lines, path):
    """Frontmatter name, else the first H1, else the basename."""
    name = fm.get("name")
    if name:
        return name
    for line in lines:
        m = H1_RE.match(line)
        if m:
            return m.group(1)
    return os.path.basename(path)


BARE_PATH_RE = re.compile(r"([A-Za-z]:[\\/][^\s`|]+|/[A-Za-z0-9._][^\s`|]*)")
WINDOWS_PATH_RE = re.compile(r"^[A-Za-z]:[\\/]")
HEADER_NAME_KEYS = ("project", "name")
HEADER_PATH_KEYS = ("path", "folder", "directory")


def split_table_row(line):
    """'| a | b |' -> ['a', 'b'] (tolerates a missing leading/trailing pipe)."""
    return [c.strip() for c in line.strip().strip("|").split("|")]


def is_table_separator(line):
    """True for a markdown header underline row ('|---|:--:|')."""
    return "-" in line and set(line) <= set("|-: ")


def header_columns(cells):
    """Locate the name + path columns by header TEXT. -> (i_name, i_path) or None."""
    i_name = i_path = None
    for i, cell in enumerate(cells):
        h = re.sub(r"[`*\[\]]", "", cell).strip().lower()
        if i_name is None and any(k in h for k in HEADER_NAME_KEYS):
            i_name = i
        elif i_path is None and any(k in h for k in HEADER_PATH_KEYS):
            i_path = i
    if i_name is None or i_path is None:
        return None
    return i_name, i_path


def extract_registry_path(cell, warnings):
    """Pull a POSIX path out of a registry Path cell. Backtick-quoted candidates
    win; an existing directory beats a merely well-formed path. A Windows drive
    path is reported as unmappable and skipped, never guessed (spec 1.3)."""
    fallback = None
    cands = re.findall(r"`([^`]+)`", cell)
    if not cands:
        m = BARE_PATH_RE.search(cell)
        cands = [m.group(1)] if m else []
    for cand in cands:
        p = cand.strip().strip('"').strip("'").strip()
        if not p:
            continue
        if WINDOWS_PATH_RE.match(p):
            warnings.append("registry path %r is a Windows drive path, unmappable" % p)
            continue
        p = os.path.expandvars(os.path.expanduser(p))
        if not p.startswith("/"):
            continue
        if os.path.isdir(p):
            return p
        if fallback is None:
            fallback = p
    return fallback


def parse_registry_projects(registry_path, warnings):
    """Parse the project registry -> [(name, path)].

    Markdown registries are header-driven tables, so column order, extra
    columns and renames survive. YAML registries are a `projects` list of
    records (id / path / status); rows whose path does not resolve are
    collected as warnings, never a crash.
    """
    out = []
    if registry_path.endswith((".yaml", ".yml")):
        try:
            with open(registry_path, "r", encoding="utf-8") as fh:
                doc = yaml.safe_load(fh)
        except (OSError, yaml.YAMLError) as exc:
            warnings.append("registry unreadable (%s): %s" % (registry_path, exc))
            return out
        records = doc.get("projects", []) if isinstance(doc, dict) else []
        for record in records:
            if not isinstance(record, dict):
                continue
            # Key types as returned by PyYAML: all dict keys are str; the
            # id and status values are str (unquoted null path -> None).
            if record.get("status") == "retired":
                continue
            name = record.get("id")
            if not name:
                continue
            path = record.get("path")
            if not path:
                warnings.append("registry row %r has no usable path" % name)
                continue
            out.append((name, os.path.expanduser(path)))
        if not out:
            warnings.append("no project paths parsed from %s" % registry_path)
        return out
    try:
        with open(registry_path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError as exc:
        warnings.append("registry unreadable (%s): %s" % (registry_path, exc))
        return out
    cols = None
    prev_cells = None
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            cols, prev_cells = None, None
            continue
        cells = split_table_row(line)
        if is_table_separator(line):
            cols = header_columns(prev_cells) if prev_cells else None
            prev_cells = None
            continue
        if cols is None:
            prev_cells = cells
            continue
        i_name, i_path = cols
        if len(cells) <= max(i_name, i_path):
            continue
        name = re.sub(r"[`*\[\]]", "", cells[i_name]).strip()
        if not name:
            continue
        local = extract_registry_path(cells[i_path], warnings)
        if local:
            out.append((name, local))
        else:
            warnings.append("registry row %r has no usable path" % name)
    if not out:
        warnings.append("no project paths parsed from %s" % registry_path)
    return out


def _walk_store(root, exclude, max_bytes, out):
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if not is_excluded(os.path.join(dirpath, d), exclude))
        for fn in sorted(filenames):
            if not fn.lower().endswith(".md"):
                continue
            p = os.path.join(dirpath, fn)
            if is_excluded(p, exclude):
                continue
            try:
                if os.path.getsize(p) > max_bytes:
                    continue
                out.append(os.path.realpath(p))
            except OSError:
                continue


def _as_globs(value):
    """head.references_glob accepts one pattern or a list; empty -> []."""
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    return [v for v in value if v]


def _classify(path, store, in_store, from_tree, cfg):
    """-> (tier, derived_type) by the precedence in spec 1.5."""
    base = os.path.basename(path)
    if base in cfg["schema"]["index_basenames"]:
        if base == cfg["schema"]["answers_basename"]:
            return 0, "answers"
        return 0, "index"
    if any(fnmatch.fnmatch(path, g)
           for g in _as_globs(cfg["head"]["references_glob"])):
        return 0, "registry"
    if in_store:
        return 1, "fact"
    if from_tree:
        return 2, "tracker"
    return 2, "tracker"


def discover(cfg, warnings):
    """Walk every configured source -> [FileRecord], one row per realpath."""
    exclude = cfg["stores"]["exclude"]
    max_bytes = cfg["stores"]["max_file_bytes"]

    store_roots = []
    for pattern in cfg["stores"]["roots"]:
        for match in sorted(glob.glob(pattern)):
            if os.path.isdir(match) and not is_excluded(match, exclude):
                store_roots.append(os.path.realpath(match))

    in_store = {}
    for root in store_roots:
        found = []
        _walk_store(root, exclude, max_bytes, found)
        label = os.path.basename(root)
        if label == "memory":
            label = os.path.basename(os.path.dirname(root))
        for p in found:
            # A nested store root wins: the longest matching root owns the file.
            prev = in_store.get(p)
            if prev is None or len(root) > len(prev[1]):
                in_store[p] = (label, root)

    # No head project configured -> no registry, no references glob, no head
    # tree files. The corpus is then exactly the store files. head.path empty
    # is the shipped default, so an adopter who never edits [head] gets a
    # working index and no "registry unreadable" warning.
    from_tree = set()
    head_path = cfg["head"]["path"]
    if head_path:
        for refs_glob in _as_globs(cfg["head"]["references_glob"]):
            for path in sorted(glob.glob(refs_glob)):
                if os.path.isfile(path) and not is_excluded(path, exclude):
                    from_tree.add(os.path.realpath(path))

        if cfg["head"]["registry"]:
            projects = parse_registry_projects(cfg["head"]["registry"], warnings)
        else:
            projects = []
        for name, ppath in projects:
            if (name == cfg["head"]["name"]
                    or os.path.realpath(ppath) == os.path.realpath(head_path)):
                continue
            for fn in cfg["projects"]["tree_files"]:
                p = os.path.join(ppath, fn)
                if os.path.isfile(p) and not is_excluded(p, exclude):
                    from_tree.add(os.path.realpath(p))
            for pat in cfg["projects"]["tree_globs"]:
                for p in sorted(glob.glob(os.path.join(ppath, pat))):
                    if os.path.isfile(p) and not is_excluded(p, exclude):
                        from_tree.add(os.path.realpath(p))
        for fn in cfg["projects"]["tree_files"]:
            p = os.path.join(head_path, fn)
            if os.path.isfile(p) and not is_excluded(p, exclude):
                from_tree.add(os.path.realpath(p))

    records = []
    for path in sorted(set(in_store) | from_tree):
        try:
            st = os.stat(path)
        except OSError:
            continue
        if st.st_size > max_bytes:
            continue
        lines = read_lines(path)
        if lines is None:
            warnings.append("unreadable: %s" % path)
            continue
        fm, _body_start = parse_frontmatter(lines)
        tier, dtype = _classify(path, in_store.get(path, ("", ""))[0],
                                path in in_store, path in from_tree, cfg)
        ftype = fm.get("metadata.type") or fm.get("metadata.node_type") or dtype
        modified = fm.get("modified")
        if modified and not DATE_RE.match(modified):
            modified = None
        records.append(FileRecord(
            path=path,
            store=in_store.get(path, ("", ""))[0],
            tier=tier,
            type=str(ftype),
            title=file_title(fm, lines, path),
            last_verified=find_last_verified(fm, lines),
            modified=modified,
            size=st.st_size,
            mtime=st.st_mtime,
        ))
    return records


# ------------------------------------------------------- --store matching ----
# One implementation for every subcommand that takes --store, so `kb lint
# --store x`, `kb search --store x` and `kb consolidate --store x` agree on
# what matches and on what happens when nothing does.

def known_stores(conn):
    """-> every store label the index holds, sorted."""
    return [r[0] for r in conn.execute(
        "SELECT DISTINCT store FROM files WHERE store != '' ORDER BY store")]


def store_matches(value, known):
    """-> (matched labels, effective value). Substring, case-insensitive.

    ONE leading '-' is dropped, and only when the raw value matched nothing:
    store labels on this box are path-derived and start with '-', so the raw
    form is the one that should win when it works, and the strip is a fallback
    for `--store=-name` typed against a label that has no leading dash.
    """
    if not value:
        return list(known), value
    hits = [s for s in known if value.lower() in s.lower()]
    if hits:
        return hits, value
    if value.startswith("-") and len(value) > 1:
        alt = value[1:]
        hits = [s for s in known if alt.lower() in s.lower()]
        if hits:
            return hits, alt
    return [], value


def store_mismatch_line(command, value, known):
    """The one stderr line a --store that matched nothing prints.

    It exits 1 rather than linting or searching everything: 'no findings' for a
    store that was never looked at reads as 'that store is clean'.
    """
    return ("%s: no store matches '%s'; known stores: %s"
            % (command, value, ", ".join(known) if known else "(none indexed)"))
