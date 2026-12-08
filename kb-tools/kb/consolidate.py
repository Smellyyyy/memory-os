"""kb consolidate: within-store near-duplicate detection, report-only by default.

Adopting a proposal is a human act. Nothing here modifies, moves or deletes an
original file; --propose writes only under the store's .proposals directory,
which is in stores.exclude so proposals are never indexed.
"""

import datetime
import glob
import json
import os
import sys
import urllib.error
import urllib.request

from kb import corpus
from kb import index as kbindex


def file_vectors(conn, cfg):
    """One vector per file: the mean of its chunk vectors, re-normalized.

    Only tier 1 files -- the fact files inside a store -- are comparable.
    That is exactly spec 5.2's two exclusions in one condition: index basenames
    and head registries are tier 0, project trackers are tier 2, and neither
    carries a store to be compared within. The basename check stays as a second
    line of defence against a stale tier column.

    -> ([{id, path, store}], matrix).
    """
    import numpy as np
    dim = cfg["index"]["embed_dim"]
    if kbindex.get_meta(conn, "embed_model") != cfg["index"]["embed_model"]:
        return [], np.zeros((0, dim), dtype=np.float32)
    by_file = {}
    for fid, path, store, blob in conn.execute(
            "SELECT f.id, f.path, f.store, v.vec FROM vectors v "
            "JOIN chunks c ON c.id = v.chunk_id JOIN files f ON f.id = c.file_id "
            "WHERE f.tier = 1 ORDER BY f.path"):
        if os.path.basename(path) in cfg["schema"]["index_basenames"]:
            continue
        by_file.setdefault(fid, {"id": fid, "path": path, "store": store,
                                 "blobs": []})["blobs"].append(blob)
    rows = sorted(by_file.values(), key=lambda r: r["path"])
    if not rows:
        return [], np.zeros((0, dim), dtype=np.float32)
    mat = np.zeros((len(rows), dim), dtype=np.float32)
    for i, row in enumerate(rows):
        mat[i] = kbindex.unpack_vectors(row["blobs"], dim).mean(axis=0)
        row.pop("blobs")
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return rows, (mat / norms).astype(np.float32)


def missing_vector_files(conn, cfg, store=None):
    """-> how many comparable files carry no usable vector, under the same
    --store filter the comparison used.

    Reported rather than swallowed: '0 pairs' from an index built with
    --no-embed and '0 pairs' from a genuinely clean corpus are different
    answers, and only this count tells them apart.
    """
    where, params = "f.tier = 1", []
    if store:
        where += " AND LOWER(f.store) LIKE ?"
        params.append("%" + store.lower() + "%")
    # report_exclude holds LABELS (str), matched for exact equality against the
    # files.store column (str), so the count ignores excluded stores too.
    exclude = set(cfg["stores"]["report_exclude"])
    if exclude:
        where += " AND f.store NOT IN (%s)" % ",".join("?" for _ in exclude)
        params.extend(sorted(exclude))
    if kbindex.get_meta(conn, "embed_model") != cfg["index"]["embed_model"]:
        return conn.execute(
            "SELECT COUNT(*) FROM files f WHERE " + where, params).fetchone()[0]
    return conn.execute(
        "SELECT COUNT(*) FROM files f WHERE " + where + " AND NOT EXISTS ("
        "SELECT 1 FROM chunks c JOIN vectors v ON v.chunk_id = c.id "
        "WHERE c.file_id = f.id)", params).fetchone()[0]


def pair_scores(rows, mat, minimum):
    """Upper-triangle cosine WITHIN each store, at or above `minimum`.
    -> [(score, path_a, path_b)] sorted by score descending. Cross-store pairs
    are never compared.

    The threshold is applied inside numpy, before any Python object exists: a
    4,000 file store has ~8M upper-triangle pairs, and materialising a tuple per
    pair only to drop 99.99% of them costs seconds and gigabytes. The mask is
    built explicitly rather than by np.triu(sims), which would also select the
    zeroed lower triangle whenever `minimum` is negative.
    """
    import numpy as np
    out = []
    by_store = {}
    for i, row in enumerate(rows):
        by_store.setdefault(row["store"], []).append(i)
    for _store, idxs in sorted(by_store.items()):
        if len(idxs) < 2:
            continue
        sub = mat[idxs]
        sims = sub @ sub.T
        upper = np.triu(np.ones(sims.shape, dtype=bool), k=1)
        ia, ib = np.nonzero(upper & (sims >= minimum))
        for a, b in zip(ia, ib):
            out.append((float(sims[a, b]), rows[idxs[a]]["path"], rows[idxs[b]]["path"]))
    out.sort(key=lambda r: -r[0])
    return out


def write_overlap(cfg, pairs, compared=None, missing=0):
    """Rewrite consolidate.overlap_out: '{score:.4f}\\t{a}\\t{b}', no header.

    ONE exception to 'no header': a run that compared ZERO files because
    nothing carries a usable vector writes a single marker line,
    '# 0 files compared, N without vectors'. Without it the file is empty, and
    an empty overlap.tsv is byte-identical to the report of a genuinely clean
    corpus -- so `kb lint` would read a check that never ran as fresh and clean.
    kb/lint.py:check_overlap turns that line into a skip note instead.
    """
    path = cfg["consolidate"]["overlap_out"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        if compared == 0 and missing > 0:
            fh.write("# 0 files compared, %d without vectors\n" % missing)
        for score, a, b in pairs:
            fh.write("%.4f\t%s\t%s\n" % (score, a, b))
    os.replace(tmp, path)
    return path


MERGE_INSTRUCTIONS = (
    "You are merging two markdown fact files from one knowledge base into a "
    "single proposal.\n"
    "Rules:\n"
    "1. Keep every distinct fact from both files. Drop nothing.\n"
    "2. Keep the OLDER of the two last-verified dates.\n"
    "3. List both source paths at the top of the merged file.\n"
    "4. Where the two files CONTRADICT each other, do not pick one. Write the "
    "contradiction out as a dated sequence, so the older belief and the change "
    "to it are both readable.\n"
    "5. Output only the merged markdown. No commentary.\n")


def merge_prompt(path_a, text_a, path_b, text_b):
    return ("%s\n=== FILE A: %s ===\n%s\n\n=== FILE B: %s ===\n%s\n"
            % (MERGE_INSTRUCTIONS, path_a, text_a, path_b, text_b))


MAX_RESPONSE_BYTES = 4 * 1024 * 1024


def call_llm(cfg, prompt):
    """One OpenAI-compatible POST. Raises ValueError on any malformed or
    oversized response, so one bad endpoint reply fails one pair instead of
    aborting the run with a traceback."""
    url = cfg["consolidate"]["llm_url"].rstrip("/") + "/chat/completions"
    body = json.dumps({
        "model": cfg["consolidate"]["llm_model"],
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "stream": False,
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(
            req, timeout=cfg["consolidate"]["request_timeout_seconds"]) as resp:
        raw = resp.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("response over %d bytes" % MAX_RESPONSE_BYTES)
    data = json.loads(raw.decode("utf-8"))
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("no choices[0].message.content in the response (%r)" % exc)
    if not isinstance(content, str):
        raise ValueError("choices[0].message.content is %s, not a string"
                         % type(content).__name__)
    return content


def store_roots(cfg):
    """-> [(label, realpath)] for every configured store root, longest first.

    Same globbing and same 'memory' label rule as corpus.discover, so the label
    here is the one written into files.store.
    """
    out = []
    for pattern in cfg["stores"]["roots"]:
        for match in sorted(glob.glob(os.path.expanduser(pattern))):
            if not os.path.isdir(match):
                continue
            if corpus.is_excluded(match, cfg["stores"]["exclude"]):
                continue
            root = os.path.realpath(match)
            label = os.path.basename(root)
            if label == "memory":
                label = os.path.basename(os.path.dirname(root))
            out.append((label, root))
    out.sort(key=lambda r: -len(r[1]))
    return out


def store_root_of(roots, path):
    """-> the store root `path` lies under, longest first, or None.

    Derived from the config rather than from the neighbouring rows in `files`,
    so a store whose files all sit in subdirectories still resolves to the root
    and not to a subdirectory of it.
    """
    for _label, root in roots:
        if path == root or path.startswith(root + os.sep):
            return root
    return None


def proposal_path(store_root, cfg, path_a, path_b, today):
    """-> the .proposals target, with -2, -3 suffixes on collision.

    Two guards, both hard errors: the proposals directory itself must resolve
    inside the store root (proposals_dirname is config, and '..' in it would
    aim the write at live files), and the computed target must resolve inside
    that directory.
    """
    root = os.path.realpath(store_root)
    base = os.path.realpath(os.path.join(root, cfg["consolidate"]["proposals_dirname"]))
    if base == root or os.path.commonpath([root, base]) != root:
        raise ValueError("proposals directory %s escapes store root %s" % (base, root))
    stem_a = os.path.splitext(os.path.basename(path_a))[0]
    stem_b = os.path.splitext(os.path.basename(path_b))[0]
    name = "%s-%s__%s.md" % (today, stem_a, stem_b)
    cand = os.path.realpath(os.path.join(base, name))
    n = 1
    while True:
        if os.path.commonpath([base, cand]) != base:
            raise ValueError("proposal target %s escapes %s" % (cand, base))
        if not os.path.exists(cand):
            return cand
        n += 1
        cand = os.path.realpath(os.path.join(
            base, "%s-%s__%s-%d.md" % (today, stem_a, stem_b, n)))


def _propose(args, cfg, pairs):
    """--propose: one POST and one proposal file per pair. -> exit code."""
    today = datetime.date.today().isoformat()
    # `is None`, not `or`: --max-pairs 0 asks for no proposals and used to get
    # the config default's ten.
    limit = (cfg["consolidate"]["max_pairs"]
             if args.max_pairs is None else args.max_pairs)
    roots = store_roots(cfg)
    written, failed = 0, 0
    for score, a, b in pairs[:limit]:
        try:
            with open(a, encoding="utf-8", errors="replace") as fh:
                text_a = fh.read()
            with open(b, encoding="utf-8", errors="replace") as fh:
                text_b = fh.read()
        except OSError as exc:
            print("failed %s / %s: %s" % (a, b, exc), file=sys.stderr)
            failed += 1
            continue
        cap = cfg["consolidate"]["max_source_chars"]
        if len(text_a) > cap or len(text_b) > cap:
            print("skip %s / %s: over max_source_chars (%d)" % (a, b, cap),
                  file=sys.stderr)
            continue
        root = store_root_of(roots, a)
        if not root:
            print("failed %s / %s: no store root" % (a, b), file=sys.stderr)
            failed += 1
            continue
        # Resolved BEFORE the request: an escaping target is a hard error, and
        # there is no reason to spend a generation to find that out.
        try:
            target = proposal_path(root, cfg, a, b, today)
        except ValueError as exc:
            print("kb consolidate: %s" % exc, file=sys.stderr)
            return 1
        try:
            content = call_llm(cfg, merge_prompt(a, text_a, b, text_b))
        except (urllib.error.URLError, OSError, KeyError, IndexError, TypeError,
                ValueError, TimeoutError) as exc:
            print("failed %s / %s: %s" % (a, b, exc), file=sys.stderr)
            failed += 1
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        header = ("<!-- kb consolidate proposal\n"
                  "source A: %s\nsource B: %s\ncosine: %.4f\nmodel: %s\n"
                  "generated: %s\nAdopting this is a human act: read it, rewrite the "
                  "canonical file, delete the losing file, update index lines.\n-->\n\n"
                  % (a, b, score, cfg["consolidate"]["llm_model"],
                     datetime.datetime.now().isoformat(timespec="seconds")))
        try:
            # 'x', not 'w': proposal_path checked existence a moment ago, and
            # a concurrent run that won the race must not have its file
            # overwritten here.
            with open(target, "x", encoding="utf-8") as fh:
                fh.write(header + content.rstrip("\n") + "\n")
        except OSError as exc:
            print("failed %s / %s: %s" % (a, b, exc), file=sys.stderr)
            failed += 1
            continue
        print("proposal %s" % target)
        written += 1
    print("kb consolidate: %d proposal(s) written, %d failed" % (written, failed))
    if written:
        return 0
    return 1 if failed else 0


def cmd_consolidate(args, cfg):
    try:
        conn = kbindex.connect(cfg, create=False)
    except Exception as exc:
        print("kb consolidate: no usable index (%s); run 'kb index' first" % exc,
              file=sys.stderr)
        return 1
    if args.propose and not (cfg["consolidate"]["llm_url"]
                             and cfg["consolidate"]["llm_model"]):
        print("kb consolidate: --propose needs llm_url and llm_model; "
              "unset means report-only", file=sys.stderr)
        return 2

    store = args.store
    if store:
        known = corpus.known_stores(conn)
        matched, store = corpus.store_matches(store, known)
        if not matched:
            print(corpus.store_mismatch_line("kb consolidate", args.store, known),
                  file=sys.stderr)
            return 1

    rows, mat = file_vectors(conn, cfg)
    # report_exclude holds LABELS (str) matched for exact equality against the
    # files.store column (str); a row's store is that label. Drop every excluded
    # store's rows and matrix rows. Exclusion wins: an explicit --store naming
    # one of them still yields no rows.
    exclude = set(cfg["stores"]["report_exclude"])
    keep = [i for i, r in enumerate(rows)
            if r["store"] not in exclude
            and (not store or store.lower() in r["store"].lower())]
    rows = [rows[i] for i in keep]
    mat = mat[keep] if keep else mat[:0]
    minimum = args.min if args.min is not None else cfg["consolidate"]["overlap_min"]
    pairs = pair_scores(rows, mat, minimum)

    if args.propose:
        return _propose(args, cfg, pairs)

    missing = missing_vector_files(conn, cfg, store=store)
    if not args.dry_run:
        write_overlap(cfg, pairs, compared=len(rows), missing=missing)
    if args.json:
        print(json.dumps([{"score": s, "a": a, "b": b} for s, a, b in pairs],
                         indent=2))
        return 0
    print("kb consolidate: %d file(s) compared, %d pair(s) at or above %.2f, "
          "%d file(s) without vectors"
          % (len(rows), len(pairs), minimum, missing))
    for score, a, b in pairs[:20]:
        print("%.4f  %s  %s" % (score, a, b))
    return 0
