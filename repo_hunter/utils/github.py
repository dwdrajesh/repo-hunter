from typing import Optional, Union, Tuple, List
"""GitHub API client — fetch issues with token discovery and rate limit handling."""

import json
import os
import urllib.request
import urllib.error
from datetime import datetime


def discover_token(console=None) -> Optional[str]:
    """Find GitHub token or prompt user."""
    token = os.environ.get("GITHUB_TOKEN", "")
    if token:
        return token

    # Check gh CLI config
    gh_hosts = os.path.expanduser("~/.config/gh/hosts.yml")
    if os.path.exists(gh_hosts):
        try:
            content = open(gh_hosts).read()
            for line in content.splitlines():
                if "oauth_token:" in line:
                    token = line.split("oauth_token:")[-1].strip()
                    if token:
                        return token
        except OSError:
            pass

    # Prompt user
    if console:
        console.print()
        console.print("  [yellow]⚠ No GitHub token found[/yellow]")
        console.print("  [dim]Without a token, GitHub API is limited to 60 requests/hour.[/dim]")
        console.print("  [dim]Create a classic PAT at: github.com → Settings → Developer settings → Tokens[/dim]")
        console.print()

    token = input("  GitHub token (or press Enter to continue without): ").strip()
    if token:
        os.environ["GITHUB_TOKEN"] = token
        return token

    if console:
        console.print("  [dim]Continuing with 60/hr rate limit. Large repos may fail.[/dim]")

    return None


def fetch_issues(repo_url: str, token: Optional[str] = None, console=None) -> List[dict]:
    """Fetch open issues from a GitHub repo via REST API (reliable).

    Uses the REST Issues endpoint as primary (always works), not the Search API
    (which is intermittently broken and returns 0 results).

    Returns list of dicts with: number, title, body, labels, reactions, comments, created_at, updated_at
    """
    owner, repo = _parse_repo_url(repo_url)
    if not owner or not repo:
        return []

    issues: List[dict] = []
    per_page = 100
    max_pages = 5

    for page in range(1, max_pages + 1):
        url = (
            f"https://api.github.com/repos/{owner}/{repo}/issues"
            f"?state=open&per_page={per_page}&page={page}"
            f"&sort=updated&direction=desc"
        )

        try:
            data = _api_get(url, token)
        except RateLimitError as e:
            if console:
                console.print(f"  [red]✗ GitHub rate limit hit: {e}[/red]")
            data = e.data if e.data and isinstance(e.data, list) else None
            if not data:
                break
        except GitHubAPIError as e:
            if console:
                console.print(f"  [red]✗ GitHub API error: {e}[/red]")
            break

        if not data or not isinstance(data, list):
            break

        for item in data:
            if "pull_request" in item:
                continue
            issues.append({
                "number": item["number"],
                "title": item["title"],
                "body": (item.get("body") or "")[:3000],
                "labels": [l["name"] for l in item.get("labels", [])],
                "reactions_total": item.get("reactions", {}).get("total_count", 0),
                "comments": item.get("comments", 0),
                "created_at": item.get("created_at", ""),
                "updated_at": item.get("updated_at", ""),
                "url": item.get("html_url", ""),
            })

        if len(data) < per_page:
            break

    return issues


def fetch_issue_detail(repo_url: str, issue_number: int, token: Optional[str] = None) -> Optional[dict]:
    """Fetch full issue detail including comments."""
    owner, repo = _parse_repo_url(repo_url)
    if not owner or not repo:
        return None

    url = f"https://api.github.com/repos/{owner}/{repo}/issues/{issue_number}"
    try:
        issue = _api_get(url, token)
    except (RateLimitError, GitHubAPIError):
        return None

    # Fetch comments
    comments = []
    comments_url = f"https://api.github.com/repos/{owner}/{repo}/issues/{issue_number}/comments"
    try:
        comments_data = _api_get(comments_url, token)
        if comments_data:
            comments = [
                {"author": c.get("user", {}).get("login", ""), "body": c.get("body", "")[:1000]}
                for c in comments_data[:20]  # cap at 20 comments
            ]
    except (RateLimitError, GitHubAPIError):
        pass

    if issue:
        issue["comments_detail"] = comments

    return issue


class GitHubAPIError(Exception):
    pass


class RateLimitError(GitHubAPIError):
    def __init__(self, message, data=None):
        super().__init__(message)
        self.data = data


def _api_get(url: str, token: Optional[str] = None, extra_headers: Optional[dict] = None) -> Optional[Union[list, dict]]:
    headers = {"Accept": "application/vnd.github.v3+json", "User-Agent": "Bondo/0.1"}
    if extra_headers:
        headers.update(extra_headers)
    if token:
        headers["Authorization"] = f"token {token}"

    req = urllib.request.Request(url, headers=headers)

    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read())

            # Check rate limit headers AFTER parsing body
            remaining = resp.headers.get("X-RateLimit-Remaining", "")
            if remaining and int(remaining) < 5:
                reset = resp.headers.get("X-RateLimit-Reset", "")
                raise RateLimitError(
                    f"Only {remaining} requests left. Resets at {reset}",
                    data=data,
                )

            return data

    except urllib.error.HTTPError as e:
        if e.code == 403:
            raise RateLimitError(f"Rate limited (403). Use a GitHub token for higher limits.")
        if e.code == 404:
            raise GitHubAPIError(f"Repository not found: {url}")
        raise GitHubAPIError(f"HTTP {e.code}: {e.reason}")
    except urllib.error.URLError as e:
        raise GitHubAPIError(f"Network error: {e.reason}")


def fetch_closed_bugs(
    repo_url: str,
    token: Optional[str] = None,
    max_results: int = 100,
    labels: Tuple[str, ...] = ("bug", "type:bug", "kind/bug", "type: bug", "kind: bug", "c-bug"),
    console=None,
) -> List[dict]:
    """Fetch CLOSED issues labeled as bugs — the SWE-Bench gold-mine signal.

    Returns list of dicts with closed-bug metadata. Filters out issues closed without
    a resolution (where state_reason is 'not_planned' or 'duplicate').
    """
    owner, repo = _parse_repo_url(repo_url)
    if not owner or not repo:
        return []

    bugs = []
    seen = set()
    for label in labels:
        page = 1
        per_page = 100
        while len(bugs) < max_results:
            url = (
                f"https://api.github.com/repos/{owner}/{repo}/issues"
                f"?state=closed&labels={urllib.parse.quote(label)}&per_page={per_page}&page={page}&sort=updated&direction=desc"
            )
            rate_limited = False
            try:
                data = _api_get(url, token)
            except RateLimitError as e:
                if console:
                    console.print(f"  [red]✗ GitHub fetch_closed_bugs rate limit: {e}[/red]")
                data = e.data  # process the last successful response before stopping
                rate_limited = True
                if not data:
                    break
            except GitHubAPIError as e:
                if console:
                    console.print(f"  [red]✗ GitHub fetch_closed_bugs error: {e}[/red]")
                break
            if not data:
                break

            for item in data:
                if "pull_request" in item:
                    continue
                num = item["number"]
                if num in seen:
                    continue
                seen.add(num)
                # Skip non-resolved closures
                if item.get("state_reason") in ("not_planned", "duplicate"):
                    continue
                bugs.append({
                    "number": num,
                    "title": item["title"],
                    "body": (item.get("body") or "")[:3000],
                    "labels": [l["name"] for l in item.get("labels", [])],
                    "comments": item.get("comments", 0),
                    "reactions_total": item.get("reactions", {}).get("total_count", 0),
                    "created_at": item.get("created_at", ""),
                    "closed_at": item.get("closed_at", ""),
                    "url": item.get("html_url", ""),
                })

            if rate_limited or len(data) < per_page:
                break
            page += 1
        if len(bugs) >= max_results:
            break

    return bugs[:max_results]


def fetch_linked_fix_pr(
    repo_url: str, issue_number: int, token: Optional[str] = None
) -> Optional[dict]:
    """Find the PR that closed an issue via the timeline API.

    Returns a dict with PR metadata, or None if no linking PR was found.
    """
    owner, repo = _parse_repo_url(repo_url)
    if not owner or not repo:
        return None

    url = f"https://api.github.com/repos/{owner}/{repo}/issues/{issue_number}/timeline?per_page=100"
    headers_extra = {"Accept": "application/vnd.github.mockingbird-preview+json"}
    try:
        events = _api_get(url, token, extra_headers=headers_extra)
    except (RateLimitError, GitHubAPIError):
        return None
    if not events:
        return None

    # Look for `closed` event with a PR commit reference, or `cross-referenced` with a PR source
    pr_number = None
    pr_url = None
    for evt in events:
        # Direct PR link via closing commit
        if evt.get("event") == "closed" and evt.get("commit_id"):
            commit_id = evt["commit_id"]
            # Try to find a PR that contains this commit
            pr_for_commit = _find_pr_for_commit(repo_url, commit_id, token)
            if pr_for_commit:
                return pr_for_commit
        # cross-referenced from a PR
        if evt.get("event") == "cross-referenced":
            src = evt.get("source", {})
            if src.get("type") == "issue" and "pull_request" in src.get("issue", {}):
                pr_number = src["issue"]["number"]
                pr_url = src["issue"].get("html_url", "")
                break

    if not pr_number:
        return None

    return {"pr_number": pr_number, "pr_url": pr_url}


def _find_pr_for_commit(repo_url: str, commit_sha: str, token: Optional[str] = None) -> Optional[dict]:
    """Find the PR that introduced a commit (if any)."""
    owner, repo = _parse_repo_url(repo_url)
    if not owner or not repo:
        return None
    url = f"https://api.github.com/repos/{owner}/{repo}/commits/{commit_sha}/pulls"
    try:
        prs = _api_get(url, token, extra_headers={"Accept": "application/vnd.github.groot-preview+json"})
    except (RateLimitError, GitHubAPIError):
        return None
    if prs and isinstance(prs, list):
        for pr in prs:
            if pr.get("merged_at"):
                return {"pr_number": pr["number"], "pr_url": pr.get("html_url", ""), "pr_title": pr.get("title", "")}
    return None


def fetch_pr_files(
    repo_url: str, pr_number: int, token: Optional[str] = None,
    allow_unmerged: bool = False,
) -> Optional[dict]:
    """Fetch files changed by a PR. Returns aggregated stats + per-file details.

    When allow_unmerged=True, returns file stats even for closed-but-not-merged PRs
    (handles repos like facebook/rocksdb where PRs are closed via commit-landing,
    not GitHub's merge button).

    Returns dict with: files (list), total_loc (int), test_files (list), source_files (list),
    file_count (int), base_sha (str), head_sha (str), merged (bool).
    """
    owner, repo = _parse_repo_url(repo_url)
    if not owner or not repo:
        return None

    # PR metadata first (for base/head SHAs)
    pr_url = f"https://api.github.com/repos/{owner}/{repo}/pulls/{pr_number}"
    try:
        pr_data = _api_get(pr_url, token)
    except (RateLimitError, GitHubAPIError):
        return None
    if not pr_data:
        return None

    if not pr_data.get("merged") and not allow_unmerged:
        return None  # only count merged PRs

    # Files changed
    files_url = f"https://api.github.com/repos/{owner}/{repo}/pulls/{pr_number}/files?per_page=100"
    try:
        files_data = _api_get(files_url, token)
    except (RateLimitError, GitHubAPIError):
        return None

    files = []
    test_files = []
    source_files = []
    total_loc = 0
    for f in files_data or []:
        path = f.get("filename", "")
        loc = (f.get("additions", 0) or 0) + (f.get("deletions", 0) or 0)
        files.append({
            "path":      path,
            "additions": f.get("additions", 0),
            "deletions": f.get("deletions", 0),
            "patch":     f.get("patch", ""),  # the actual diff hunk — needed for fail_to_pass extraction
        })
        total_loc += loc
        if _is_test_file(path):
            test_files.append(path)
        else:
            source_files.append(path)

    return {
        "files":         files,
        "total_loc":     total_loc,
        "test_files":    test_files,
        "source_files":  source_files,
        "file_count":    len(files),
        "base_sha":      pr_data.get("base", {}).get("sha", ""),
        "head_sha":      pr_data.get("head", {}).get("sha", ""),
        "merged":        True,
        "merged_at":     pr_data.get("merged_at", ""),
        "review_comments": pr_data.get("review_comments", 0),
    }


def _is_test_file(path: str) -> bool:
    p = path.lower()
    # Directory-based detection (with trailing slash to avoid substring false positives)
    if "/tests/" in p or "/__tests__/" in p or "/test/" in p or "/spec/" in p or p.startswith("tests/") or p.startswith("test/") or p.startswith("spec/"):
        return True
    # Maven/Gradle convention
    if "/src/test/" in p:
        return True
    # Language-specific suffix patterns
    test_suffixes = (
        "_test.py", "_test.go", "_test.rs", "_test.rb",
        "_test.js", "_test.ts", "_test.tsx", "_test.jsx",
        "_test.cpp", "_test.cc", "_test.cxx",
        "_test.dart", "_test.cs",
        ".test.js", ".test.ts", ".test.tsx", ".test.jsx",
        ".spec.js", ".spec.ts", ".spec.tsx", ".spec.jsx",
        ".spec.rb",
        "test.java", "tests.java",
        "test.kt", "tests.kt",
        "test.scala", "spec.scala",
        "test.php",
        "test.cs", "tests.cs",
    )
    if any(p.endswith(s) for s in test_suffixes):
        return True
    return False


def _parse_repo_url(url: str) -> Tuple[str, str]:
    """Extract owner/repo from GitHub URL."""
    url = url.rstrip("/").replace(".git", "")

    if "github.com" in url:
        parts = url.split("github.com/")[-1].split("/")
        if len(parts) >= 2:
            return parts[0], parts[1]

    return "", ""
