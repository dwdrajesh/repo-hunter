"""Seed quality scoring — rank discovery candidates as great/good/weak.

Based on hardening architecture seed ranking criteria:
- Great: multi-file, non-obvious invariants, multiple fix paths, real tradeoffs
- Good: single-file with semantic depth, clear behavioral contracts
- Weak: typo fixes, null checks, version bumps, one-line fixes

Weak seeds waste hardening LLM tokens, so they're filtered before hardening.
"""

import re

# ---------------------------------------------------------------------------
# Weak-seed title patterns — trivial changes that make poor benchmarks
# ---------------------------------------------------------------------------

WEAK_SEED_PATTERNS = [
    r"\btypo\b", r"\btypos\b", r"\bspelling\b",
    r"\bbump\b.*\bversion\b", r"\bversion\s+bump\b",
    r"\bupdate\s+depend", r"\bpin\s+depend",
    r"\bnull\s+check\b", r"\badd\s+null\b",
    r"\bfix\s+whitespace\b", r"\bformatting\b",
    r"\bremove\s+unused\b", r"\bcleanup\b",
    r"\bupdate\s+readme\b", r"\bdocs?\s+fix\b",
]

_WEAK_RE = [re.compile(p, re.IGNORECASE) for p in WEAK_SEED_PATTERNS]


def score_seed_quality(candidate: dict) -> str:
    """Rate a candidate as 'great', 'good', or 'weak' for benchmark suitability.

    Scoring signals (from the candidate dict):
    - fix_pr.file_count: 1 file = weaker, 3+ files = stronger
    - fix_pr.total_loc: 1-5 LOC = likely trivial, 20-200 = sweet spot, 500+ = too big
    - fix_pr.test_files count: has test changes = stronger
    - fix_pr.source_files count: multiple source files = stronger
    - Title patterns: "typo", "bump version", "null check", etc. -> weak
    - Body length: very short body with clear fix = likely trivial

    Returns 'great', 'good', or 'weak'.
    """
    title = candidate.get("title", "")
    fix_pr = candidate.get("fix_pr")

    # No fix_pr data at all (e.g. scout/explorer candidates) -> default to good
    if not fix_pr:
        return "good"

    # --- Weak-seed gate: title pattern match + small change = weak ---
    title_is_weak = any(p.search(title) for p in _WEAK_RE)
    file_count = fix_pr.get("file_count", 0)
    total_loc = fix_pr.get("total_loc", 0)
    test_files = fix_pr.get("test_files") or []
    source_files = fix_pr.get("source_files") or []

    # Title matches a trivial pattern AND the change is small -> weak
    if title_is_weak and total_loc <= 20:
        return "weak"

    # Even without title match, extremely small changes are weak
    if total_loc <= 5 and file_count <= 1 and len(source_files) <= 1 and not test_files:
        return "weak"

    # --- Great-seed signals ---
    points = 0

    # Multi-file source changes
    if len(source_files) >= 3:
        points += 3
    elif len(source_files) >= 2:
        points += 2

    # Has test file changes (verification exists)
    if len(test_files) >= 1:
        points += 2

    # LOC in sweet spot (20-200) — enough complexity for non-trivial reasoning
    if 20 <= total_loc <= 200:
        points += 2
    elif 10 <= total_loc < 20:
        points += 1

    # Multi-file overall
    if file_count >= 3:
        points += 1

    # Great: 5+ points (multi-file, has tests, decent LOC)
    if points >= 5:
        return "great"

    return "good"
