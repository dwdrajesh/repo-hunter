from typing import Optional, Union, List
"""Scout Agent — find dockerizable + testable candidates from GitHub issues.

Processes issues in batches of 5, presents candidates as found,
stops when 3 bugs + 2 features are collected.
"""

import json
import os
import time
from pathlib import Path

from repo_hunter.core.llm import LLMConfig
from repo_hunter.core.rubric import COMPLEXITY_RUBRIC


SCOUT_PROMPT_BASE = """You are the Scout. You evaluate GitHub issues to determine if they can be:
1. Reproduced in a Docker container (no hardware, no paid APIs, no OS-specific deps)
2. Verified with a deterministic test (observable behavior, not flaky)

""" + COMPLEXITY_RUBRIC + """

You receive a batch of issues and the repo profile. For EACH issue, respond with a JSON array.

Each element:
{
  "number": issue number,
  "dockerizable": true/false,
  "testable": true/false,
  "confidence": 0.0-1.0,
  "complexity": "easy" | "standard" | "hard",
  "difficulty_factors": "1 sentence — which factors drive the rating",
  "ai_solvability": 0.0-1.0,
  "type": "bug" | "feature",
  "files": ["likely/relevant/file.py"],
  "one_liner": "what this issue is about in <12 words",
  "relevance_score": 0.0-1.0
}

Rules:
- confidence ≥ 0.8 = strong candidate
- confidence 0.6-0.8 = maybe, flag with warning
- confidence < 0.6 = reject
- Be specific about files — use actual paths from the repo structure
- "type" is bug or feature based on issue content, NOT labels
- Reject anything that needs: hardware, paid APIs, specific OS, network services not in the repo
- relevance_score: how related is this issue to the USER FOCUS (if any)? 1.0 = direct match, 0.0 = unrelated. If no USER FOCUS appears below, return 1.0."""


def _scout_prompt(user_task: Optional[str]) -> str:
    """Build the system prompt, injecting USER FOCUS when --task was supplied."""
    if not user_task:
        return SCOUT_PROMPT_BASE
    return (
        SCOUT_PROMPT_BASE
        + '\n\nUSER FOCUS: The user is specifically looking for issues related to: "'
        + user_task.strip()
        + '". Score relevance_score accordingly — 1.0 for direct matches, lower for tangentially related, 0.0 for unrelated.'
    )


# Backward-compat alias for any test/import that referenced SCOUT_PROMPT directly.
SCOUT_PROMPT = SCOUT_PROMPT_BASE


CACHE_FILE = "scout_cache.json"
CACHE_EXPIRY_HOURS = 72


class ScoutResult:
    def __init__(self):
        self.bugs: List[dict] = []
        self.features: List[dict] = []
        self.rejected: List[dict] = []
        self.total_evaluated = 0
        self.total_tokens = 0

    @property
    def bugs_found(self) -> int:
        return len(self.bugs)

    @property
    def features_found(self) -> int:
        return len(self.features)

    @property
    def complete(self) -> bool:
        return self.bugs_found >= 3 and self.features_found >= 2

    def add(self, candidate: dict):
        if candidate.get("type") == "bug":
            self.bugs.append(candidate)
        else:
            self.features.append(candidate)

    @property
    def all_candidates(self) -> List[dict]:
        return self.bugs + self.features


def run_scout(
    issues: List[dict],
    repo_profile: dict,
    model: str,
    repo_path: Optional[Path] = None,
    on_batch_complete=None,
    user_task: Optional[str] = None,
) -> ScoutResult:
    """Evaluate issues in batches, calling on_batch_complete after each batch.

    on_batch_complete(result: ScoutResult, batch_num: int, total_batches: int)

    When `user_task` is set: the system prompt injects a USER FOCUS clause and the
    LLM scores `relevance_score` per issue. Cache is bypassed (task-specific evals
    can't share with general ones).
    """
    llm = LLMConfig.from_env(model)
    if not llm.available:
        return ScoutResult()

    result = ScoutResult()

    # Skip cache when user_task is set — those evals are task-specific.
    cache = _load_cache(repo_path) if (repo_path and not user_task) else {}

    # Build compact repo context for the prompt
    repo_context = _build_repo_context(repo_profile)
    scout_prompt = _scout_prompt(user_task)

    # Process in batches of 5
    batch_size = 5
    batches = [issues[i:i + batch_size] for i in range(0, len(issues), batch_size)]
    total_batches = len(batches)

    for batch_num, batch in enumerate(batches, 1):
        if result.complete:
            break

        # Check cache for each issue
        uncached = []
        for issue in batch:
            cached = cache.get(str(issue["number"]))
            if cached and not _cache_expired(cached):
                _process_evaluation(cached["evaluation"], issue, result)
                result.total_evaluated += 1
            else:
                uncached.append(issue)

        # Evaluate uncached issues with LLM
        if uncached:
            evaluations = _evaluate_batch(llm, uncached, repo_context, batch_num=batch_num,
                                          system_prompt=scout_prompt)
            result.total_tokens = llm.tokens_used

            for eval_item in evaluations:
                issue_num = eval_item.get("number")
                issue = next((i for i in uncached if i["number"] == issue_num), None)
                if issue:
                    _process_evaluation(eval_item, issue, result)
                    result.total_evaluated += 1
                    # Cache the evaluation
                    cache[str(issue_num)] = {
                        "evaluation": eval_item,
                        "cached_at": time.time(),
                    }

        # Save cache after each batch
        if repo_path:
            _save_cache(cache, repo_path)

        # Notify caller
        if on_batch_complete:
            on_batch_complete(result, batch_num, total_batches)

    return result


def suggest_features_from_profile(repo_profile: dict, model: str) -> List[dict]:
    """For repos with 0 issues — suggest features from code analysis."""
    llm = LLMConfig.from_env(model)
    if not llm.available:
        return []

    prompt = """Based on this repo profile, suggest 3-5 features that could be:
1. Implemented in a Docker container
2. Verified with a deterministic test

Respond with a JSON array:
[{"title": "...", "files": ["..."], "complexity": "Union[low, medium]|high", "one_liner": "..."}]

Be specific. Reference actual files and modules."""

    repo_context = _build_repo_context(repo_profile)
    result = llm.call(prompt, repo_context,
                      caller="scout", purpose="suggest_features_zero_issues",
                      json_mode=True)

    if result and isinstance(result, dict) and result.get("error"):
        return []

    raw: list = []
    if isinstance(result, list):
        raw = result
    elif isinstance(result, dict) and "features" in result:
        value = result["features"]
        if isinstance(value, list):
            raw = value

    return [x for x in raw if isinstance(x, dict)]


def _process_evaluation(eval_item, issue: dict, result: ScoutResult):
    """Process a single evaluation result. Defensive against non-dict LLM output."""
    if not isinstance(eval_item, dict):
        # LLM returned a malformed entry (string, number, etc.). Skip silently —
        # logged at the boundary in _evaluate_batch.
        return

    dockerizable = eval_item.get("dockerizable", False)
    testable = eval_item.get("testable", False)
    confidence = eval_item.get("confidence", 0)

    if dockerizable and testable and confidence >= 0.6:
        candidate = {
            "number": issue["number"],
            "title": issue["title"],
            "url": issue.get("url", ""),
            "type": eval_item.get("type", "bug"),
            "complexity": eval_item.get("complexity", "standard"),
            "difficulty_factors": eval_item.get("difficulty_factors", ""),
            "ai_solvability": eval_item.get("ai_solvability", 0),
            "confidence": confidence,
            "files": eval_item.get("files", []),
            "one_liner": eval_item.get("one_liner", issue["title"][:50]),
            "warning": confidence < 0.8,
            "reactions": issue.get("reactions_total", 0),
            "comments": issue.get("comments", 0),
            # 1.0 default = "no user_task supplied, treat as fully relevant"
            "relevance_score": float(eval_item.get("relevance_score", 1.0)),
        }
        result.add(candidate)
    else:
        result.rejected.append({
            "number": issue["number"],
            "title": issue["title"],
            "reason": f"docker={dockerizable} test={testable} conf={confidence:.1f}",
        })


def _evaluate_batch(llm: LLMConfig, issues: List[dict], repo_context: str, batch_num: int = 0,
                    system_prompt: Optional[str] = None) -> List[dict]:
    """Send a batch of issues to LLM for evaluation.

    Defensive against malformed LLM output: filters return value to dicts only.
    Anything else (strings, nested strings, mixed types) is logged and dropped.
    """
    from repo_hunter.core.logger import log

    prompt = system_prompt or SCOUT_PROMPT_BASE

    issues_text = ""
    for issue in issues:
        issues_text += f"\n---\nIssue #{issue['number']}: {issue['title']}\n"
        labels = ", ".join(issue.get("labels", []))
        if labels:
            issues_text += f"Labels: {labels}\n"
        issues_text += f"Reactions: {issue.get('reactions_total', 0)} | Comments: {issue.get('comments', 0)}\n"
        body = issue.get("body", "")[:1000]
        if body:
            issues_text += f"Body:\n{body}\n"

    user_content = f"REPO PROFILE:\n{repo_context}\n\nISSUES TO EVALUATE:\n{issues_text}"

    result = llm.call(prompt, user_content,
                      caller="scout", purpose=f"eval_batch_{batch_num}",
                      json_mode=True)

    if not result:
        return []

    # Handle error responses
    if isinstance(result, dict) and result.get("error"):
        return []

    # Extract candidate list from various LLM response shapes
    raw: list = []
    if isinstance(result, list):
        raw = result
    elif isinstance(result, dict):
        for key in ["issues", "evaluations", "results", "candidates"]:
            if key in result:
                value = result[key]
                if isinstance(value, list):
                    raw = value
                # else: LLM nested a string under the key — skip, dropped below
                break

    # Filter to dicts only — defense against LLM returning mixed types
    cleaned = [x for x in raw if isinstance(x, dict)]
    dropped = len(raw) - len(cleaned)
    if dropped > 0:
        log("scout", "malformed_eval",
            message=f"dropped {dropped}/{len(raw)} non-dict entries from LLM response",
            status="warn")

    return cleaned


def _build_repo_context(profile: dict) -> str:
    """Compact repo summary for Scout prompt."""
    repo = profile.get("repo", {})
    deps = profile.get("dependencies", {})
    testing = profile.get("testing", {})
    structure = profile.get("structure", {})

    lines = [
        f"Repo: {repo.get('name', 'unknown')}",
        f"Language: {repo.get('language', 'unknown')}",
        f"Files: {repo.get('file_count', 0)} | LOC: {repo.get('loc', 0)}",
        f"Test: {testing.get('framework', 'unknown')} → {testing.get('command', 'unknown')}",
        f"Install: {deps.get('install_method', 'unknown')}",
        f"Source dir: {structure.get('source_dir', 'unknown')}",
        f"Test dir: {structure.get('test_dir', 'unknown')}",
    ]

    key_deps = deps.get("key_deps", [])
    if key_deps:
        lines.append(f"Deps: {', '.join(key_deps[:10])}")

    return "\n".join(lines)


def _load_cache(repo_path: Path) -> dict:
    cache_path = repo_path / ".repo-hunter" / CACHE_FILE
    if cache_path.exists():
        try:
            return json.loads(cache_path.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def _save_cache(cache: dict, repo_path: Path):
    cache_dir = repo_path / ".repo-hunter"
    cache_dir.mkdir(exist_ok=True)
    cache_path = cache_dir / CACHE_FILE
    try:
        cache_path.write_text(json.dumps(cache, indent=2))
    except OSError:
        pass


def _cache_expired(entry: dict) -> bool:
    cached_at = entry.get("cached_at", 0)
    age_hours = (time.time() - cached_at) / 3600
    return age_hours > CACHE_EXPIRY_HOURS
