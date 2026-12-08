#!/usr/bin/env python3
"""ai-tell-scan.py - mechanical backstop for AI-writing tells in client-facing drafts.

Run this AFTER the humanizer skill pass, never instead of it. The humanizer is
judgment; this is a literal scan that cannot be talked out of a hit.

Usage:
    ai-tell-scan.py FILE [FILE...] [--fenced-only] [--strict] [--list]

    --fenced-only  scan only fenced blocks (```text / ```txt / bare ```), the
                   convention for paste-ready draft text inside a markdown pack
    --strict       MEDIUM hits fail too (default: MEDIUM prints, only HIGH fails)
    --list         print the pattern table and exit

Exit codes: 0 clean, 1 blocked (HIGH hit, or any hit under --strict), 2 bad usage.

Adding a pattern: append one row to PATTERNS below with the caught phrase
verbatim, a severity, and a one-line reason. Nothing else needs to change.
"""

import argparse
import re
import sys

# ---------------------------------------------------------------------------
# PATTERN TABLE - edit here. (name, severity, regex, reason)
# HIGH   = blocks (exit 1). Phrases the operator has caught, plus hard AI tells.
# MEDIUM = prints, blocks only under --strict. Constructions with real
#          false-positive rates: contrast tails, rule of three, participles.
# ---------------------------------------------------------------------------

_AI_VOCAB = (
    r"delv(?:e|es|ing)|tapestry|testament|crucial(?:ly)?|robust|seamless(?:ly)?|"
    r"leverag(?:e|es|ing)|navigat(?:e|es|ing)|journey|landscape|pivotal|"
    r"underscor(?:e|es|ing)|showcas(?:e|es|ing)|intricate|intricacies|myriad|"
    r"realm|foster(?:s|ing)?|harness(?:es|ing)?|vibrant|bustling|nestled|"
    r"groundbreaking|ever-evolving|transformative|elevat(?:e|es|ing)|"
    r"unlock(?:s|ing)?|streamlin(?:e|es|ing)|empower(?:s|ing)?|meticulous(?:ly)?|"
    r"embark(?:s|ing)?|plethora|paramount|garner(?:s|ed|ing)?|interplay|enduring|"
    r"profound|resonat(?:e|es|ing)|indelible|beacon|cornerstone|vital role"
)

_AI_VOCAB_SOFT = (
    r"comprehensive|holistic|ultimately|essentially|significantly|effectively|"
    r"numerous|myriad of|individuals seeking|in order to|a wide range of"
)

_PROMO = (
    r"world-class|state of the art|state-of-the-art|premier|top-notch|"
    r"unparalleled|must-visit|breathtaking|stunning|cutting-edge|best-in-class|"
    r"trusted name|luxury"
)

_PARTICIPLES = (
    r"making|ensuring|highlighting|underscoring|emphasizing|reflecting|"
    r"symbolizing|showcasing|contributing|fostering|cultivating|encompassing|"
    r"allowing|enabling|creating|providing|helping|offering|solidifying|"
    r"cementing|demonstrating|illustrating|paving|serving|positioning"
)

PATTERNS = [
    # --- phrases the operator has actually caught in drafts (verbatim) -------------
    ("caught-here-is-the", "HIGH", r"\bhere(?:'|’)?s the\b|\bhere is the\b",
     "chatbot handoff phrasing; caught in a GBP post as 'Here is the honest version'"),
    ("caught-the-X-version", "HIGH", r"\bthe (?:honest|real|short|simple|straight|blunt) version\b",
     "caught 2026-08-24: 'the honest version' framing"),
    ("caught-shape-of-it", "HIGH", r"\bthe shape of it\b",
     "caught: pseudo-plainspoken summary tag"),
    ("caught-where-people-get-hurt", "HIGH", r"\bwhere people get hurt\b",
     "caught: manufactured stakes line"),
    ("caught-not-a-favor", "HIGH", r"\bnot a favou?r\b",
     "caught: negative-framing reassurance tic"),
    ("caught-take-our-word", "HIGH", r"\brather than take our word\b",
     "caught: fake-humility construction"),
    ("caught-second-thing-people-ask", "HIGH", r"\busually the second thing people ask\b",
     "caught: invented audience statistic as an opener"),
    ("caught-right-after-cost", "HIGH", r"\bright after what it costs?\b",
     "caught: paired with the 'second thing people ask' opener"),
    ("caught-within-a-minute", "HIGH", r"\bwithin a minute of\b",
     "caught: invented precision"),
    ("caught-stops-people-calling", "HIGH", r"\bstops people from calling at all\b",
     "caught: manufactured consequence"),
    ("caught-we-would-rather-say-so", "HIGH", r"\bwe(?:'|’)?(?:d| would) rather say so\b",
     "caught: performative candour"),

    # --- typography the operator bans outright ------------------------------------
    ("em-dash", "HIGH", r"—",
     "em dash; banned in all client-facing copy, rewrite with comma or period"),
    ("en-dash", "HIGH", r"–",
     "en dash; same ban, ASCII hyphen or a rewritten range instead"),
    ("curly-quote", "HIGH", r"[‘’“”]",
     "smart quotes are a paste tell; use straight ' and \""),
    ("decorative-arrow", "HIGH", r"[→←↔⇒⇨➡➔➜▶►➤]",
     "decorative arrow glyph; the operator had hundreds removed sitewide (functional carets are fine)"),
    ("emoji", "HIGH", r"[\U0001F300-\U0001FAFF✅✨⚠⭐\U0001F900-\U0001F9FF]",
     "emoji in client-facing copy reads as chatbot output"),

    # --- vocabulary and stock phrasing --------------------------------------
    ("ai-vocab", "HIGH", r"\b(?:" + _AI_VOCAB + r")\b",
     "post-2023 AI-frequency vocabulary; pick the plain word"),
    ("promo-superlative", "HIGH", r"\b(?:" + _PROMO + r")\b",
     "promotional adjective; the operator's standing rule is fact over adjective"),
    ("filler-phrase", "HIGH",
     r"\bin today(?:'|’)?s\b|\bit(?:'|’)?s worth noting\b|\bit is worth noting\b|"
     r"\bat the end of the day\b|\bwhen it comes to\b|\bneedless to say\b|"
     r"\bin the realm of\b|\bfirst and foremost\b",
     "stock filler opener; delete it and start with the fact"),
    ("signposting", "HIGH",
     r"\blet(?:'|’)?s (?:dive|explore|break|take a look|unpack)\b|"
     r"\bhere(?:'|’)?s what you need to know\b|\bwithout further ado\b|"
     r"\bin this (?:article|post|guide)\b",
     "announces the writing instead of doing it"),
    ("chatbot-artifact", "HIGH",
     r"\bI hope this helps\b|\blet me know if\b|\bwould you like me to\b|"
     r"\bgreat question\b|\byou(?:'|’)?re absolutely right\b|\bas an AI\b|"
     r"\bcertainly!|\bof course!",
     "chat correspondence pasted into content"),
    ("knowledge-cutoff", "HIGH",
     r"\bas of my (?:last|latest)\b|\bbased on available information\b|"
     r"\bwhile specific details (?:are|remain)\b",
     "model disclaimer left in the text"),
    ("whether-youre", "HIGH", r"\bwhether you(?:'|’)?re\b[^.!?]{0,60}\bor\b",
     "'Whether you're X or Y' catch-all opener"),
    ("colon-led-setup", "HIGH",
     r"(?:^|(?<=[.!?]\s))(?:The|Our|Their) (?:result|reality|truth|bottom line|catch|"
     r"problem|point|upshot|takeaway|short answer|honest answer|difference):",
     "colon-led drumroll setup, e.g. 'The result:'"),

    # --- constructions: real tells, real false-positive rates ---------------
    ("rather-than", "MEDIUM", r"\brather than\b",
     "'X rather than Y' contrast tail; sometimes legitimate, check the sentence"),
    ("not-just-but", "MEDIUM", r"\bnot (?:just|only|merely|simply)\b",
     "negative parallelism 'not just X, but Y'"),
    ("its-not-about", "MEDIUM", r"\bit(?:'|’)?s not about\b|\bthis is(?:n(?:'|’)?t| not) about\b",
     "'It's not about X' framing"),
    ("tailing-negation", "MEDIUM", r",\s*not\s+(?:a |an |the )?[a-z][^.,;:]{2,40}[.,]",
     "clipped tailing negation, e.g. 'documentary, not adjectival.'"),
    ("participle-tail", "MEDIUM", r",\s+(?:" + _PARTICIPLES + r")\b",
     "sentence-final -ing analysis tail; fake depth bolted onto a fact"),
    ("rule-of-three", "MEDIUM",
     r"\b([A-Za-z]{4,}), ([A-Za-z]{4,}),? and ([A-Za-z]{4,})\b",
     "rule-of-three list of single-word adjectives/nouns"),
    ("false-range", "MEDIUM",
     r"(?:^|(?<=[.!?]\s))From\s+[A-Za-z][^,.\d]{1,35}\s+to\s+[A-Za-z][^,.\d]{1,35},",
     "'From X to Y,' where X and Y are not on a real scale"),
    ("copula-avoidance", "MEDIUM",
     r"\b(?:serves as|stands as|functions as|boasts|represents a|marks a)\b",
     "elaborate substitute for is/are/has"),
    ("vague-attribution", "MEDIUM",
     r"\bexperts? (?:say|argue|believe|note)\b|\bindustry reports?\b|"
     r"\bobservers have\b|\bstudies show\b|\bresearch shows\b|\bsome critics\b",
     "opinion attributed to nobody in particular"),
    ("persuasive-authority", "MEDIUM",
     r"\bthe real question is\b|\bat its core\b|\bwhat really matters\b|"
     r"\bthe heart of the matter\b|\bthe deeper issue\b",
     "pretends to cut through to a deeper truth"),
    ("hedging", "MEDIUM",
     r"\bcould potentially\b|\bmight possibly\b|\bit could be argued\b|"
     r"\bit is important to note\b",
     "over-qualified statement"),
    ("ai-transition", "MEDIUM", r"\b(?:additionally|moreover|furthermore)\b",
     "essay-transition adverb; humans usually just start the sentence"),
    ("ai-vocab-soft", "MEDIUM", r"\b(?:" + _AI_VOCAB_SOFT + r")\b",
     "softer AI vocabulary; fine in clinical context, suspect in marketing copy"),
    ("inline-header-bullet", "MEDIUM", r"^\s*[-*]\s+\*\*[^*]+:\*\*",
     "bolded-header bullet list, a chatbot layout habit"),
]

# ---------------------------------------------------------------------------
# Masking: text the scan must ignore
# ---------------------------------------------------------------------------

MASKS = [
    re.compile(r"https?://\S+"),                  # URLs
    re.compile(r"\bwww\.\S+"),                    # bare domains
    re.compile(r"\[CLIENT FACT NEEDED[^\]]*\]?", re.I),  # unfilled fact slots
    re.compile(r"`[^`]*`"),                       # inline code / paths / IDs
]

FENCE_RE = re.compile(r"^\s*(?:```|~~~)\s*([A-Za-z0-9_+-]*)\s*$")
FENCE_LANGS = {"", "text", "txt", "plain", "markdown", "md"}


def mask(line):
    """Blank out spans the scan should not see, preserving line length."""
    for rx in MASKS:
        line = rx.sub(lambda m: " " * len(m.group(0)), line)
    return line


def compile_patterns():
    out = []
    for name, sev, rx, reason in PATTERNS:
        out.append((name, sev, re.compile(rx, re.IGNORECASE), reason))
    return out


def iter_lines(path, fenced_only):
    """Yield (lineno, text). With fenced_only, only lines inside a text fence."""
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        raw = fh.read().splitlines()
    if not fenced_only:
        for i, line in enumerate(raw, 1):
            yield i, line
        return
    inside = False
    for i, line in enumerate(raw, 1):
        m = FENCE_RE.match(line)
        if m:
            if inside:
                inside = False
            elif m.group(1).lower() in FENCE_LANGS:
                inside = True
            continue
        if inside:
            yield i, line


def scan(path, patterns, fenced_only):
    hits = []
    scanned = 0
    for lineno, line in iter_lines(path, fenced_only):
        scanned += 1
        masked = mask(line)
        if not masked.strip():
            continue
        seen = set()
        for name, sev, rx, _reason in patterns:
            for m in rx.finditer(masked):
                text = m.group(0).strip()
                if not text:
                    continue
                key = (name, m.start())
                if key in seen:
                    continue
                seen.add(key)
                snippet = line[max(0, m.start() - 20):m.end() + 20].strip()
                if len(snippet) > 78:
                    snippet = snippet[:75] + "..."
                hits.append((lineno, name, sev, text, snippet))
    return hits, scanned


def main(argv):
    ap = argparse.ArgumentParser(
        prog="ai-tell-scan.py",
        description="Scan client-facing draft text for AI-writing tells.")
    ap.add_argument("files", nargs="*", help="files to scan")
    ap.add_argument("--fenced-only", action="store_true",
                    help="scan only ```text fenced blocks (paste-ready drafts)")
    ap.add_argument("--strict", action="store_true",
                    help="MEDIUM hits also fail the run")
    ap.add_argument("--list", action="store_true",
                    help="print the pattern table and exit")
    args = ap.parse_args(argv)

    if args.list:
        for name, sev, _rx, reason in PATTERNS:
            print("%-28s %-6s %s" % (name, sev, reason))
        print("\n%d patterns (%d HIGH, %d MEDIUM)" % (
            len(PATTERNS),
            sum(1 for p in PATTERNS if p[1] == "HIGH"),
            sum(1 for p in PATTERNS if p[1] == "MEDIUM")))
        return 0

    if not args.files:
        ap.print_usage(sys.stderr)
        print("ai-tell-scan.py: no files given", file=sys.stderr)
        return 2

    patterns = compile_patterns()
    high = medium = 0
    per_pattern = {}
    missing = 0
    unscanned = []

    for path in args.files:
        try:
            hits, scanned = scan(path, patterns, args.fenced_only)
        except (IOError, OSError) as exc:
            print("ai-tell-scan.py: %s" % exc, file=sys.stderr)
            missing += 1
            continue
        if scanned == 0:
            unscanned.append(path)
        for lineno, name, sev, text, snippet in sorted(hits):
            print("%s:%d: [%s] %s" % (path, lineno, name, snippet))
            per_pattern[name] = per_pattern.get(name, 0) + 1
            if sev == "HIGH":
                high += 1
            else:
                medium += 1

    total = high + medium
    print("")
    if total:
        top = sorted(per_pattern.items(), key=lambda kv: (-kv[1], kv[0]))[:8]
        print("top patterns: " + ", ".join("%s x%d" % (n, c) for n, c in top))
    print("ai-tell-scan: %d hit(s) across %d file(s) - %d HIGH, %d MEDIUM"
          % (total, len(args.files), high, medium))

    for path in unscanned:
        print("WARNING: no scannable text in %s%s"
              % (path, " (no ```text fenced blocks)" if args.fenced_only else ""))

    if missing:
        return 2
    if unscanned:
        print("RESULT: BLOCKED. Nothing was scanned, so nothing is cleared. "
              "Re-run without --fenced-only, or fence the draft text.")
        return 1
    if high or (args.strict and medium):
        print("RESULT: BLOCKED. Fix the hits, re-run the humanizer pass, scan again.")
        return 1
    print("RESULT: clean%s." % (" (MEDIUM hits printed, not blocking)" if medium else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
