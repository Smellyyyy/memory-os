#!/usr/bin/env python3
"""Ontology linter — validate the ontology files against the schema.

Usage:
    python3 tools/ontology_lint.py [--root <HEAD_PROJECT>/references/ontology]

Reads <root>/schema.yaml (types: {required, fields}, links: {field -> target type(s)})
and every <root>/*.yaml except schema.yaml. Each data file has ONE top-level key
that is the plural of a type (boxes, services, models, actions, projects, rules);
the value is a list of records (maps). Additionally, for every record in
projects.yaml with a non-null `ontology` field, that file (path relative to
$ONTOLOGY_PROJECT_BASE, default the home directory) is loaded the same way; its records are project-owned and may
link to root ids.

Prints one line per finding as `ERROR <file>: <message>` or `WARN <file>: <message>`.
Exit 0 when clean, exit 1 when any error.
"""

import argparse
import datetime
import os
import re
import sys

import yaml

PLURAL_TO_TYPE = {
    "boxes": "box",
    "services": "service",
    "models": "model",
    "actions": "action",
    "projects": "project",
    "rules": "rule",
    "accounts": "account",
    "assets": "asset",
    "facts": "fact",
}
PLURALS = ", ".join(sorted(PLURAL_TO_TYPE))
STATUS_VALUES = {"live", "stopped", "parked", "retired", "unreachable", "active"}
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
FRESHNESS_LIMIT_DAYS = 90
PROJECT_BASE = os.environ.get("ONTOLOGY_PROJECT_BASE", os.path.expanduser("~"))
DEFAULT_ROOT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "references", "ontology")


def load_schema(root):
    """Load schema.yaml. Returns (schema_dict, error_message_or_None)."""
    path = os.path.join(root, "schema.yaml")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        return None, f"failed to parse schema.yaml: {e}"
    if not isinstance(data, dict):
        return None, "schema.yaml top-level value is not a map"
    types = data.get("types")
    links = data.get("links")
    if not isinstance(types, dict):
        return None, "schema.yaml 'types' is not a map"
    if not isinstance(links, dict):
        return None, "schema.yaml 'links' is not a map"
    return {"types": types, "links": links}, None


def _load_one(path, findings):
    """Parse one ontology file, appending structure findings (check 1).

    Returns a list of (type, records) or None (already reported)."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        findings.append(("ERROR", path, f"failed to parse: {e}"))
        return None
    if not isinstance(data, dict):
        findings.append(("ERROR", path, "top-level value is not a map"))
        return None
    if not data:
        findings.append(("ERROR", path, "file has no top-level key"))
        return None
    bad = [k for k in data if k not in PLURAL_TO_TYPE]
    if bad:
        findings.append(
            ("ERROR", path,
             "top-level key(s) " + ", ".join(repr(k) for k in bad)
             + " not one of: " + PLURALS))
    out = []
    for key, value in data.items():
        if key not in PLURAL_TO_TYPE:
            continue  # reported above
        if not isinstance(value, list):
            findings.append(("ERROR", path, f"value of '{key}' is not a list"))
            continue
        out.append((PLURAL_TO_TYPE[key], value))
    return out


def load_records(root):
    """Load root data files plus project-owned files (check 1 input).

    Returns (records, findings) where records is a list of (file, type, record)."""
    findings = []
    records = []
    visited = set()
    for name in sorted(os.listdir(root)):
        if name == "schema.yaml" or not name.endswith(".yaml"):
            continue
        path = os.path.join(root, name)
        parsed = _load_one(path, findings)
        if parsed:
            visited.add(os.path.abspath(path))
            for t, items in parsed:
                for rec in items:
                    records.append((path, t, rec))
    # Project-owned files: every project record with a non-null `ontology` field.
    for file, t, rec in records:
        if t != "project" or os.path.basename(file) != "projects.yaml":
            continue
        if not isinstance(rec, dict):
            continue
        ont = rec.get("ontology")
        if ont is None:
            continue
        if not isinstance(ont, str):
            findings.append(("ERROR", file,
                            f"record {rec.get('id')!r}: ontology is not a string: {ont!r}"))
            continue
        path = ont if os.path.isabs(ont) else os.path.join(PROJECT_BASE, ont)
        apath = os.path.abspath(path)
        if apath in visited:
            continue
        visited.add(apath)
        parsed = _load_one(apath, findings)
        if parsed:
            for t2, items in parsed:
                for rec2 in items:
                    records.append((path, t2, rec2))
    return records, findings


def _indexed(records):
    """Yield (file, type, index, record) with per-file/per-type indices."""
    key = None
    index = -1
    for file, t, rec in records:
        if (file, t) != key:
            key = (file, t)
            index = -1
        index += 1
        yield file, t, index, rec


def check_records(records):
    """Check 2: record is a map, has `id`, `id` is a string."""
    findings = []
    for file, t, i, rec in _indexed(records):
        if not isinstance(rec, dict):
            findings.append(("ERROR", file, f"record at index {i} is not a map"))
            continue
        if "id" not in rec:
            findings.append(("ERROR", file, f"record at index {i} lacks 'id'"))
        elif not isinstance(rec["id"], str):
            findings.append(("ERROR", file, f"record at index {i}: id is not a string: {rec['id']!r}"))
    return findings


def check_duplicates(records):
    """Check 3: duplicate id across ALL files (report both files)."""
    seen = {}
    for file, t, rec in records:
        if isinstance(rec, dict) and isinstance(rec.get("id"), str):
            seen.setdefault(rec["id"], []).append(file)
    findings = []
    for _id, files in seen.items():
        if len(files) > 1:
            findings.append(("ERROR", files[0],
                            f"duplicate id {_id!r} defined in: {', '.join(files)}"))
    return findings


def check_fields(records, schema):
    """Checks 4 & 5: unknown field / missing required field."""
    findings = []
    for file, t, rec in records:
        if not isinstance(rec, dict):
            continue
        spec = schema["types"].get(t)
        if spec is None:
            continue
        for f in rec:
            if f not in spec.get("fields", []):
                findings.append(("ERROR", file,
                                f"record {rec.get('id')!r}: field {f!r} not in type {t!r} fields"))
        for f in spec.get("required", []):
            if f not in rec:
                findings.append(("ERROR", file,
                                f"record {rec.get('id')!r}: missing required field {f!r}"))
    return findings


def _parse_date(value):
    """Return a datetime.date if value is a valid YYYY-MM-DD value, else None.

    Accepts a datetime.date (PyYAML auto-parses bare YYYY-MM-DD scalars to dates),
    a datetime.datetime at midnight (same, with time), or a string matching the format."""
    if isinstance(value, datetime.datetime):
        return value.date() if value.time() == datetime.time(0, 0, 0) else None
    if isinstance(value, datetime.date):
        return value
    if not isinstance(value, str) or not DATE_RE.match(value):
        return None
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        return None


def check_last_verified(records):
    """Checks 6 & 9: last-verified format (ERROR) and staleness > 90 days (WARN)."""
    today = datetime.date.today()
    findings = []
    for file, t, rec in records:
        if not isinstance(rec, dict) or "last-verified" not in rec:
            continue
        value = rec["last-verified"]
        parsed = _parse_date(value)
        if parsed is None:
            findings.append(("ERROR", file,
                            f"record {rec.get('id')!r}: last-verified {value!r} does not match YYYY-MM-DD"))
            continue
        age = (today - parsed).days
        if age > FRESHNESS_LIMIT_DAYS:
            findings.append(("WARN", file,
                            f"record {rec.get('id')!r}: last-verified {parsed.isoformat()} is {age} days old (limit {FRESHNESS_LIMIT_DAYS})"))
    return findings


def check_status(records):
    """Check 8: WARN when status is outside the allowed set."""
    findings = []
    for file, t, rec in records:
        if not isinstance(rec, dict) or "status" not in rec:
            continue
        value = rec["status"]
        if value not in STATUS_VALUES:
            findings.append(("WARN", file,
                            f"record {rec.get('id')!r}: status {value!r} not in {{{', '.join(sorted(STATUS_VALUES))}}}"))
    return findings


def check_links(records, schema):
    """Check 7: every linked id resolves to a record of an allowed target type."""
    by_id = {}
    for file, t, rec in records:
        if isinstance(rec, dict) and isinstance(rec.get("id"), str):
            by_id.setdefault(rec["id"], set()).add(t)
    findings = []
    for file, t, rec in records:
        if not isinstance(rec, dict):
            continue
        for field, allowed in schema["links"].get(t, {}).items():
            if field not in rec:
                continue
            value = rec[field]
            if value is None:
                continue
            items = [value] if not isinstance(value, list) else value
            for item in items:
                if item is None:
                    continue
                if not isinstance(item, str):
                    findings.append(("ERROR", file,
                                    f"record {rec.get('id')!r}: link field {field!r} has non-string id {item!r}"))
                    continue
                allowed_set = {allowed} if isinstance(allowed, str) else set(allowed)
                types = by_id.get(item)
                if types is None:
                    findings.append(("ERROR", file,
                                    f"record {rec.get('id')!r}: dangling link field {field!r}: id {item!r} not found"))
                elif not types & allowed_set:
                    findings.append(("ERROR", file,
                                    f"record {rec.get('id')!r}: link field {field!r}: id {item!r} resolves to type(s) {', '.join(sorted(types))}, expected {', '.join(sorted(allowed_set))}"))
    return findings


def main(argv=None):
    parser = argparse.ArgumentParser(description="Validate ontology files against the schema.")
    parser.add_argument("--root", default=DEFAULT_ROOT,
                        help="ontology directory (default: %(default)s)")
    args = parser.parse_args(argv)

    schema, err = load_schema(args.root)
    if err is not None:
        print(f"ERROR {os.path.join(args.root, 'schema.yaml')}: {err}")
        return 1

    records, findings = load_records(args.root)
    findings += check_records(records)
    findings += check_duplicates(records)
    findings += check_fields(records, schema)
    findings += check_last_verified(records)
    findings += check_status(records)
    findings += check_links(records, schema)

    for level, file, msg in findings:
        print(f"{level} {file}: {msg}")
    return 1 if any(level == "ERROR" for level, _f, _m in findings) else 0


if __name__ == "__main__":
    sys.exit(main())
