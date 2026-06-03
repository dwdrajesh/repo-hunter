from typing import Optional, Set, Tuple, List
"""Historian — mine closed-bug + merged-fix-PR pairs (the SWE-Bench gold-mine signal).

A closed bug with a linked merged PR gives Repo Hunter for free what Explorer can never produce:
  - A real bug (verified by maintainers, not synthesized by LLM)
  - A real fix (the merged PR diff = the gold patch)
  - A real test (added in the same PR, locks correctness)
  - A base commit (parent of the PR's first commit)

This is the EXACT shape SWE-Bench uses to build its dataset. We mine the same signal.

Pipeline:
  1. Fetch closed bug-labeled issues (last 12-24 months, sorted recent-first)
  2. For each, find the merged PR that closed it (via timeline API)
  3. Pull PR file stats — files touched, test files touched, LOC, review comments
  4. Score each candidate by SWE-Bench-shape signals (heuristic, no LLM tokens spent)
  5. Return ranked candidates ready to feed into Step 4+

Heuristic scoring (0-100):
  +25 if PR touches BOTH test files AND source files (the SWE-Bench shape)
  +20 if PR LOC is in sweet spot (10-300)
  +15 if file_count is small (1-5)
  +10 if review_comments > 0 (real engineering judgment)
  +10 if issue body contains code blocks or stack traces (real repro)
  +10 if multiple files in source_files (multi-step reasoning required)
  +5  if recent (closed within last 12 months)
  +5  if 5+ comments on issue (substantive discussion)
"""

import re
from datetime import datetime, timezone
from pathlib import Path

from repo_hunter.utils.github import (
    fetch_closed_bugs,
    fetch_linked_fix_pr,
    fetch_pr_files,
)


# Tunable thresholds
SWEET_SPOT_LOC_MIN = 10
SWEET_SPOT_LOC_MAX = 300
SMALL_FILE_COUNT_MAX = 5
RECENT_MONTHS = 12
MIN_SCORE_TO_SHOW = 40
DEFAULT_MAX_BUGS_TO_MINE = 60   # cap GitHub calls (≈3 per bug = ~180 reqs)
DEFAULT_TOP_N = 8


class HistorianResult:
    def __init__(self):
        self.candidates: List[dict] = []
        self.bugs_examined: int = 0
        self.bugs_with_pr: int = 0
        self.bugs_dropped: int = 0


def run_historian(
    repo_url: str,
    token: Optional[str] = None,
    max_bugs: int = DEFAULT_MAX_BUGS_TO_MINE,
    top_n: int = DEFAULT_TOP_N,
    on_progress=None,
    console=None,
    user_task: Optional[str] = None,
) -> HistorianResult:
    """Mine closed-bug + fix-PR pairs from a repo.

    Args:
        repo_url: GitHub URL
        token: GitHub PAT (recommended — without it, severely rate-limited)
        max_bugs: Cap on closed bugs to examine (each costs ~3 API calls)
        top_n: Return only the top-N scored candidates
        on_progress: callback(message: str) — for live UI updates
        user_task: Optional task description. When set, each candidate gets a
            keyword-based `relevance_score` (0.0-1.0) computed against the bug
            title + body + PR title. The cli filters/ranks downstream.

    Returns HistorianResult with .candidates sorted by score (descending).
    """
    result = HistorianResult()
    task_tokens = _tokenize_task(user_task) if user_task else None

    if on_progress:
        on_progress(f"fetching up to {max_bugs} closed bug-labeled issues...")

    bugs = fetch_closed_bugs(repo_url, token=token, max_results=max_bugs, console=console)
    result.bugs_examined = len(bugs)

    if not bugs:
        if on_progress:
            on_progress("no closed bugs found")
        return result

    if on_progress:
        on_progress(f"found {len(bugs)} bugs · looking up fix PRs...")

    for i, bug in enumerate(bugs, 1):
        if on_progress:
            on_progress(f"bug {i}/{len(bugs)} · {len(result.candidates)} candidates so far")

        link = fetch_linked_fix_pr(repo_url, bug["number"], token=token)
        if not link:
            result.bugs_dropped += 1
            continue

        pr_stats = fetch_pr_files(repo_url, link["pr_number"], token=token)
        if not pr_stats or not pr_stats.get("merged"):
            result.bugs_dropped += 1
            continue

        result.bugs_with_pr += 1

        score, score_breakdown = _score_candidate(bug, pr_stats)
        if score < MIN_SCORE_TO_SHOW:
            continue

        candidate = {
            "number":          bug["number"],
            "title":           bug["title"],
            "body":            bug["body"],
            "url":             bug["url"],
            "labels":          bug["labels"],
            "comments":        bug["comments"],
            "closed_at":       bug["closed_at"],
            "source":          "historian",  # how we discovered this
            "score":           score,
            "score_breakdown": score_breakdown,
            # SWE-Bench-shape metadata (Step 5+ will use these)
            "fix_pr": {
                "number":          link["pr_number"],
                "url":             link.get("pr_url"),
                "base_sha":        pr_stats["base_sha"],
                "head_sha":        pr_stats["head_sha"],
                "files":           pr_stats["files"],
                "test_files":      pr_stats["test_files"],
                "source_files":    pr_stats["source_files"],
                "total_loc":       pr_stats["total_loc"],
                "file_count":      pr_stats["file_count"],
                "review_comments": pr_stats["review_comments"],
                "merged_at":       pr_stats["merged_at"],
            },
        }
        # Keyword-based relevance against user_task (if provided). Historian is
        # heuristic-only — no LLM call, no extra cost.
        candidate["relevance_score"] = _keyword_relevance(
            task_tokens, bug.get("title", ""), bug.get("body", ""), link.get("pr_title", "")
        ) if task_tokens else 1.0
        result.candidates.append(candidate)

    # Rank by score descending; tiebreak by recency
    result.candidates.sort(
        key=lambda c: (c["score"], c.get("closed_at", "")),
        reverse=True,
    )
    result.candidates = result.candidates[:top_n]

    if on_progress:
        on_progress(
            f"Historian complete. {result.bugs_with_pr}/{result.bugs_examined} bugs had merged fix PRs. "
            f"{len(result.candidates)} candidates above score threshold."
        )

    return result


# ---------------------------------------------------------------------------
# Scoring (pure functions — easy to test)
# ---------------------------------------------------------------------------


def _score_candidate(bug: dict, pr_stats: dict) -> Tuple[int, dict]:
    """Score a closed-bug + fix-PR pair on SWE-Bench-shape signals."""
    breakdown = {}
    score = 0

    has_tests = len(pr_stats.get("test_files", [])) > 0
    has_source = len(pr_stats.get("source_files", [])) > 0
    if has_tests and has_source:
        score += 25
        breakdown["touches_tests_and_source"] = 25

    loc = pr_stats.get("total_loc", 0)
    if SWEET_SPOT_LOC_MIN <= loc <= SWEET_SPOT_LOC_MAX:
        score += 20
        breakdown["loc_sweet_spot"] = 20

    fc = pr_stats.get("file_count", 0)
    if 1 <= fc <= SMALL_FILE_COUNT_MAX:
        score += 15
        breakdown["small_file_count"] = 15

    if pr_stats.get("review_comments", 0) > 0:
        score += 10
        breakdown["had_review_comments"] = 10

    body = bug.get("body", "")
    if _has_repro_signal(body):
        score += 10
        breakdown["has_repro_in_issue"] = 10

    if len(pr_stats.get("source_files", [])) > 1:
        score += 10
        breakdown["multi_file_source"] = 10

    if _is_recent(bug.get("closed_at", ""), months=RECENT_MONTHS):
        score += 5
        breakdown["recent"] = 5

    if bug.get("comments", 0) >= 5:
        score += 5
        breakdown["substantive_discussion"] = 5

    return score, breakdown


_TASK_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "if", "then", "with", "without", "for",
    "of", "to", "in", "on", "at", "by", "from", "as", "is", "are", "was", "were",
    "be", "been", "being", "this", "that", "these", "those", "it", "its", "i", "me",
    "my", "we", "our", "you", "your", "fix", "issue", "bug", "problem", "make",
    "can", "should", "would", "could",
})


def _tokenize_task(task: str) -> Set[str]:
    """Lowercase + strip punctuation + split + drop short/stopword tokens.

    Returns the set of meaningful keywords from the user's --task description.
    """
    if not task:
        return set()
    raw = re.findall(r"[a-z0-9_]+", task.lower())
    return {t for t in raw if len(t) >= 3 and t not in _TASK_STOPWORDS}


def _keyword_relevance(task_tokens: Set[str], *texts: str) -> float:
    """Fraction of task tokens that appear in any of the provided texts (0.0-1.0)."""
    if not task_tokens:
        return 1.0
    haystack = " ".join((t or "").lower() for t in texts)
    if not haystack:
        return 0.0
    matched = sum(1 for tok in task_tokens if tok in haystack)
    return round(matched / len(task_tokens), 3)


def _has_repro_signal(body: str) -> bool:
    """Detect if the issue body contains a code block or stack trace."""
    if not body:
        return False
    if "```" in body:
        return True
    # Stack-trace-y patterns
    if re.search(r"Traceback \(most recent call last\)", body):
        return True
    if re.search(r"\bat\s+\S+.*?:\d+", body):  # JS-style stack frames (e.g., "at Object.foo (/src/bar.js:42)")
        return True
    if re.search(r"^\s*File\s+[\"']", body, re.MULTILINE):  # python File "..." lines
        return True
    return False


def _is_recent(iso_date: str, months: int) -> bool:
    if not iso_date:
        return False
    try:
        dt = datetime.fromisoformat(iso_date.replace("Z", "+00:00"))
        age_days = (datetime.now(timezone.utc) - dt).days
        return age_days <= months * 30
    except (ValueError, TypeError):
        return False
