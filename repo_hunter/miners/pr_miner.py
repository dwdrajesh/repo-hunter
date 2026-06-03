from typing import Optional, Union, Tuple, List, Dict
"""PR Miner — mine merged PRs directly for SWE-Bench-style candidates.

Unlike Historian (which starts from bug-labeled issues and finds linked PRs),
PR Miner starts from merged PRs and works backwards. This discovers candidates
that were never labeled as bugs but still represent real fixes with tests.

Pipeline:
  1. Search merged PRs via GitHub Search API (date-ranged, paginated)
  2. Metadata quick-filter: title/body pattern matching (no API calls)
  3. Fetch PR files for survivors: classify test/source, check SWE-Bench shape
  4. Issue enrichment: if PR body has "Fixes #N", fetch the issue for context
  5. Score and rank candidates

Heuristic scoring (0-120):
  +30 if PR has SWE-Bench shape (test files + source files)
  +20 if LOC in sweet spot (10-200)
  +10 if LOC acceptable (200-500)
  +15 if small file count (1-5)
  +5  if moderate file count (5-15)
  +10 if fix signal in title
  +10 if has linked issue (Fixes #N)
  +10 if has review comments
  +10 if linked issue has repro signal (code blocks / stack traces)
  +10 if substantial test additions (>=10 lines)
  +5  if modification-only (no new source files)
  +5  if recent (within 12 months)
  +5  if has bug label
"""

import re
import urllib.parse
from datetime import datetime, timedelta, timezone

from repo_hunter.utils.github import (
    GitHubAPIError,
    RateLimitError,
    _api_get,
    _is_test_file,
    _parse_repo_url,
    fetch_pr_files,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Patterns that strongly signal bug fixes in PR titles
BUG_FIX_PATTERNS = [
    r"\bfix(?:e[sd])?\b",
    r"\bresolve[sd]?\b",
    r"\bpatch(?:e[sd])?\b",
    r"\brepair(?:Union[s, ed])?\b",
    r"\bbug\b",
    r"\bregression\b",
    r"\bcrash(?:e[sd])?\b",
    r"\bsegfault\b",
    r"\bdeadlock\b",
    r"\brace\s*condition\b",
    r"\bnull\s*pointer\b",
    r"\bNPE\b",
    r"\bOOM\b",
    r"\bbroken\b",
    r"\bincorrect\b",
    r"\bwrong(?:ly)?\b",
    r"\bfailing\b",
    r"\bhandle.*(?:Union[properly, correctly])\b",
    r"\bprevent.*(?:Union[crash, error]|leak)\b",
    r"\bcorrect(?:Union[s, ed]|ly)?\b",
    r"\binvalid\b",
    r"\berror\b",
    r"\bexception\b",
    r"\btimeout\b",
    r"\boverflow\b",
    r"\bleak(?:Union[s, ed]|ing)?\b",
    r"\bcorrupt(?:Union[s, ed]|ion)?\b",
]

# Patterns that signal NON-bug work (features, maintenance, docs)
NOT_BUG_PATTERNS = [
    r"\badd(?:Union[s, ed])?\s+(?:Union[support, feature]|Union[option, flag]|Union[command, endpoint]|api)\b",
    r"\bimplement(?:Union[s, ed])?\b",
    r"\bintroduce\b",
    r"\bnew\s+(?:Union[feature, option]|Union[api, endpoint])\b",
    r"\brefactor\b",
    r"\bclean\s*up\b",
    r"\bdeprecate\b",
    r"\bupgrade\b.*\bdependenc",
    r"\bbump\s+(?:Union[version, to])\b",
    r"\bdoc(?:Union[s, umentation])?\b",
    r"\breadme\b",
    r"\bchangelog\b",
    r"\btypo\b",
    r"\bci\b.*\b(?:Union[pipeline, workflow]|action)\b",
    r"\bchore\b",
    r"\bstyle\b",
    r"\bformat(?:ting)?\b",
    r"\blint(?:ing)?\b",
]

# Closing keywords that link PRs to issues (same as SWE-Bench)
CLOSING_KEYWORDS = {
    "close", "closes", "closed",
    "fix", "fixes", "fixed",
    "resolve", "resolves", "resolved",
}

# Scoring thresholds
MIN_SCORE = 35
DEFAULT_MAX_PRS = 500
DEFAULT_TOP_N = 15
LOC_SWEET_MIN = 10
LOC_SWEET_MAX = 500
FILE_COUNT_MAX = 15


# ---------------------------------------------------------------------------
# Result class
# ---------------------------------------------------------------------------


class PRMinerResult:
    def __init__(self):
        self.candidates: List[dict] = []
        self.prs_searched: int = 0
        self.prs_metadata_passed: int = 0
        self.prs_shape_passed: int = 0


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def run_pr_miner(
    repo_url: str,
    token: Optional[str] = None,
    max_prs: int = DEFAULT_MAX_PRS,
    top_n: int = DEFAULT_TOP_N,
    months_back: int = 18,
    on_progress=None,
    user_task: Optional[str] = None,
) -> PRMinerResult:
    """Mine merged PRs from a repo for SWE-Bench-style candidates.

    Args:
        repo_url: GitHub URL (e.g. https://github.com/owner/repo)
        token: GitHub PAT (recommended -- unauthenticated is 60 req/hr)
        max_prs: Max merged PRs to fetch from search API
        top_n: Return only the top-N scored candidates
        months_back: How far back to search (in months)
        on_progress: callback(message: str) for live UI updates
        user_task: Optional task description for keyword relevance scoring

    Returns PRMinerResult with .candidates sorted by score (descending).
    """
    result = PRMinerResult()

    # Phase 1: Search merged PRs
    if on_progress:
        on_progress("searching merged PRs...")
    prs = _search_merged_prs(repo_url, token, months_back, max_prs, on_progress)
    result.prs_searched = len(prs)
    if on_progress:
        on_progress(f"found {len(prs)} merged PRs")

    if not prs:
        return result

    # Phase 2: Metadata quick-filter (no API calls)
    if on_progress:
        on_progress(f"filtering {len(prs)} PRs by metadata...")
    survivors = _metadata_filter(prs)
    result.prs_metadata_passed = len(survivors)
    if on_progress:
        on_progress(f"{len(survivors)} PRs passed metadata filter")

    # Phase 3: Fetch PR files and check SWE-Bench shape
    if on_progress:
        on_progress(f"fetching files for {len(survivors)} PRs...")
    shaped: List[Tuple[dict, dict]] = []
    for i, pr in enumerate(survivors):
        if on_progress and i % 10 == 0:
            on_progress(f"checking PR files {i + 1}/{len(survivors)}...")

        allow_unmerged = not pr.get("_truly_merged", True)
        pr_files = _fetch_pr_files_for_miner(repo_url, pr["number"], token,
                                              allow_unmerged=allow_unmerged)
        if not pr_files:
            continue
        if not _has_swebench_shape(pr_files):
            continue
        if pr_files.get("total_loc", 0) > LOC_SWEET_MAX:
            continue
        if pr_files.get("file_count", 0) > FILE_COUNT_MAX:
            continue

        shaped.append((pr, pr_files))

    result.prs_shape_passed = len(shaped)
    if on_progress:
        on_progress(f"{len(shaped)} PRs have SWE-Bench shape")

    # Phase 4 + 5: Issue enrichment, scoring, ranking
    if on_progress:
        on_progress(f"scoring {len(shaped)} candidates...")
    for pr, pr_files in shaped:
        # Enrich with linked issue if available
        issue = None
        closing_refs = pr.get("_closing_refs", [])
        if closing_refs:
            issue = _fetch_issue_detail(repo_url, closing_refs[0], token)

        score, breakdown = _score_pr_candidate(pr, pr_files, issue)
        if score < MIN_SCORE:
            continue

        candidate = {
            "number": issue["number"] if issue else pr["number"],
            "title": pr["title"],
            "body": issue["body"] if issue else pr.get("body", ""),
            "url": pr["url"],
            "labels": pr.get("labels", []),
            "comments": issue.get("comments", 0) if issue else 0,
            "closed_at": pr_files.get("merged_at", ""),
            "source": "historian",
            "score": score,
            "score_breakdown": breakdown,
            "fix_pr": {
                "number": pr["number"],
                "url": pr["url"],
                "base_sha": pr_files["base_sha"],
                "head_sha": pr_files["head_sha"],
                "files": pr_files["files"],
                "test_files": pr_files["test_files"],
                "source_files": pr_files["source_files"],
                "total_loc": pr_files["total_loc"],
                "file_count": pr_files["file_count"],
                "review_comments": pr_files.get("review_comments", 0),
                "merged_at": pr_files.get("merged_at", ""),
            },
        }

        # Task relevance scoring
        if user_task:
            from repo_hunter.agents.historian import _keyword_relevance, _tokenize_task

            task_tokens = _tokenize_task(user_task)
            candidate["relevance_score"] = _keyword_relevance(
                task_tokens,
                pr.get("title", ""),
                pr.get("body", ""),
                issue.get("title", "") if issue else "",
            )
        else:
            candidate["relevance_score"] = 1.0

        result.candidates.append(candidate)

    # Sort by score descending; tiebreak by recency
    result.candidates.sort(
        key=lambda c: (c["score"], c.get("closed_at") or ""),
        reverse=True,
    )
    result.candidates = result.candidates[:top_n]

    if on_progress:
        on_progress(
            f"PR miner complete. {result.prs_searched} searched "
            f"-> {result.prs_metadata_passed} filtered "
            f"-> {result.prs_shape_passed} shaped "
            f"-> {len(result.candidates)} candidates"
        )

    return result


# ---------------------------------------------------------------------------
# Helper functions
# ---------------------------------------------------------------------------


def _search_merged_prs(
    repo_url: str,
    token: Optional[str],
    months_back: int,
    max_prs: int,
    on_progress,
) -> List[dict]:
    """Fetch merged PRs via REST Pulls API (reliable) with Search API fallback.

    The REST API is used as primary because GitHub's Search API is unreliable
    (returns 0 results intermittently, especially without authentication).
    """
    owner, repo = _parse_repo_url(repo_url)
    if not owner or not repo:
        return []

    cutoff = datetime.now(timezone.utc) - timedelta(days=months_back * 30)
    prs: List[dict] = []
    page = 1
    per_page = 100
    max_pages = max(max_prs // per_page, 5)

    while len(prs) < max_prs and page <= max_pages:
        url = (
            f"https://api.github.com/repos/{owner}/{repo}/pulls"
            f"?state=closed&sort=updated&direction=desc"
            f"&per_page={per_page}&page={page}"
        )

        try:
            data = _api_get(url, token)
        except RateLimitError as e:
            if e.data and isinstance(e.data, list):
                data = e.data
            else:
                break
        except GitHubAPIError:
            break

        if not data or not isinstance(data, list):
            break

        page_had_recent = False
        for pr in data:
            merged_at = pr.get("merged_at")
            closed_at = pr.get("closed_at")

            # Accept PRs that were merged via GitHub, OR closed PRs whose
            # number appears in a commit message (Meta/Google mirror pattern
            # where commits land via internal tools, not GitHub's merge button)
            effective_date = merged_at or closed_at
            if not effective_date:
                continue

            try:
                effective_dt = datetime.fromisoformat(effective_date.replace("Z", "+00:00"))
            except (ValueError, TypeError):
                continue
            if effective_dt < cutoff:
                continue
            page_had_recent = True

            prs.append({
                "number": pr["number"],
                "title": pr.get("title", ""),
                "body": (pr.get("body") or "")[:3000],
                "labels": [label["name"] for label in pr.get("labels", [])],
                "url": pr.get("html_url", ""),
                "merged_at": merged_at or closed_at,
                "_truly_merged": bool(merged_at),
            })

        if not page_had_recent:
            break
        if len(data) < per_page:
            break
        page += 1

        if on_progress and page % 2 == 0:
            on_progress(f"scanning PRs... {len(prs)} merged PRs found (page {page})")

    return prs[:max_prs]


def _metadata_filter(prs: List[dict]) -> List[dict]:
    """Quick-filter on title/body patterns. No API calls."""
    bug_labels = {"bug", "type:bug", "kind/bug", "defect", "regression", "crash"}
    survivors: List[dict] = []

    for pr in prs:
        title_lower = pr["title"].lower()

        # Reject empty titles
        if not title_lower.strip():
            continue

        # Check for closing keywords in body
        closing_refs = _extract_closing_refs(pr.get("body", ""))

        # Check for fix patterns in title
        has_fix_signal = any(re.search(p, title_lower) for p in BUG_FIX_PATTERNS)

        # Check for anti-patterns
        has_not_bug = any(re.search(p, title_lower) for p in NOT_BUG_PATTERNS)

        # Check for bug-related labels
        has_bug_label = bool(
            {label.lower() for label in pr.get("labels", [])} & bug_labels
        )

        # Keep if: has fix signal, OR has closing refs, OR has bug-related labels
        if has_fix_signal or closing_refs or has_bug_label:
            pr["_closing_refs"] = closing_refs
            pr["_has_fix_signal"] = has_fix_signal
            pr["_has_bug_label"] = has_bug_label
            survivors.append(pr)
        elif not has_not_bug:
            # Ambiguous -- no strong signal either way.
            # Still include but flag as lower confidence.
            pr["_closing_refs"] = closing_refs
            pr["_has_fix_signal"] = False
            pr["_has_bug_label"] = False
            pr["_ambiguous"] = True
            survivors.append(pr)

    return survivors


def _extract_closing_refs(text: str) -> List[int]:
    """Extract issue numbers from closing-keyword patterns in PR body/title.

    Handles: 'Fixes #123', 'Fixes: #123', 'fixes https://github.com/.../issues/123'
    """
    if not text:
        return []
    refs: List[int] = []
    # Pattern 1: keyword [optional colon] #NUMBER
    for match in re.finditer(r"(\w+):?\s+#(\d+)", text):
        keyword = match.group(1).lower()
        if keyword in CLOSING_KEYWORDS:
            refs.append(int(match.group(2)))
    # Pattern 2: keyword full GitHub issue URL
    for match in re.finditer(r"(\w+):?\s+https?://github\.com/[^/]+/[^/]+/issues/(\d+)", text):
        keyword = match.group(1).lower()
        if keyword in CLOSING_KEYWORDS:
            issue_num = int(match.group(2))
            if issue_num not in refs:
                refs.append(issue_num)
    return refs


def _fetch_pr_files_for_miner(
    repo_url: str, pr_number: int, token: Optional[str],
    allow_unmerged: bool = False,
) -> Optional[dict]:
    """Fetch PR files and classify into test/source."""
    return fetch_pr_files(repo_url, pr_number, token=token,
                          allow_unmerged=allow_unmerged)


def _has_swebench_shape(pr_files: dict) -> bool:
    """Check if PR has the SWE-Bench shape: test additions + source modifications."""
    return bool(pr_files.get("test_files")) and bool(pr_files.get("source_files"))


def _score_pr_candidate(
    pr: dict, pr_files: dict, issue: Optional[dict] = None
) -> Tuple[int, dict]:
    """Score a PR candidate on SWE-Bench-quality signals."""
    breakdown: Dict[str, int] = {}
    score = 0

    # SWE-Bench shape (strongest signal)
    if _has_swebench_shape(pr_files):
        score += 30
        breakdown["swebench_shape"] = 30

    # LOC sweet spot
    loc = pr_files.get("total_loc", 0)
    if LOC_SWEET_MIN <= loc <= 200:
        score += 20
        breakdown["loc_sweet_spot"] = 20
    elif 200 < loc <= LOC_SWEET_MAX:
        score += 10
        breakdown["loc_acceptable"] = 10

    # Small file count
    fc = pr_files.get("file_count", 0)
    if 1 <= fc <= 5:
        score += 15
        breakdown["small_file_count"] = 15
    elif 5 < fc <= FILE_COUNT_MAX:
        score += 5
        breakdown["moderate_file_count"] = 5

    # Fix signal in title
    if pr.get("_has_fix_signal"):
        score += 10
        breakdown["fix_in_title"] = 10

    # Has linked issue
    if pr.get("_closing_refs"):
        score += 10
        breakdown["has_linked_issue"] = 10

    # Review comments
    if pr_files.get("review_comments", 0) > 0:
        score += 10
        breakdown["has_review_comments"] = 10

    # Issue has repro signal
    if issue:
        from repo_hunter.agents.historian import _has_repro_signal

        if _has_repro_signal(issue.get("body", "")):
            score += 10
            breakdown["issue_has_repro"] = 10

    # Substantial test additions
    test_additions = sum(
        f.get("additions", 0)
        for f in pr_files.get("files", [])
        if _is_test_file(f.get("path", ""))
    )
    if test_additions >= 10:
        score += 10
        breakdown["substantial_tests"] = 10

    # Modification-only (no new source files -- more likely a fix)
    new_source = [
        f
        for f in pr_files.get("files", [])
        if f.get("status") == "added" and not _is_test_file(f.get("path", ""))
    ]
    if not new_source:
        score += 5
        breakdown["modification_only"] = 5

    # Recency
    from repo_hunter.agents.historian import _is_recent

    if _is_recent(pr_files.get("merged_at", ""), months=12):
        score += 5
        breakdown["recent"] = 5

    # Bug label bonus
    if pr.get("_has_bug_label"):
        score += 5
        breakdown["bug_label"] = 5

    # Ambiguous penalty — no fix signal and no closing refs
    if pr.get("_ambiguous"):
        score -= 10
        breakdown["ambiguous_penalty"] = -10

    return score, breakdown


def _fetch_issue_detail(
    repo_url: str, issue_number: int, token: Optional[str]
) -> Optional[dict]:
    """Fetch issue body for enrichment."""
    owner, repo = _parse_repo_url(repo_url)
    if not owner or not repo:
        return None

    url = f"https://api.github.com/repos/{owner}/{repo}/issues/{issue_number}"
    try:
        data = _api_get(url, token)
    except (RateLimitError, GitHubAPIError):
        return None

    if data and isinstance(data, dict):
        return {
            "number": data.get("number"),
            "title": data.get("title", ""),
            "body": (data.get("body") or "")[:3000],
            "labels": [label["name"] for label in data.get("labels", [])],
            "comments": data.get("comments", 0),
            "url": data.get("html_url", ""),
        }
    return None
