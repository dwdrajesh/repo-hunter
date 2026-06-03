from typing import Optional, Union, Tuple, List
"""Aggressive heuristic pre-filter — kill obvious junk before LLM evaluation.

Target: ~60% kill rate. Only pass issues that have a real chance of being
dockerizable + testable. LLM handles nuance on survivors.
"""

import re
from datetime import datetime, timezone


# Labels that indicate the issue is dead or not code work
REJECT_LABELS = {
    "wontfix", "won't fix", "duplicate", "invalid", "stale",
    "question", "discussion", "support",
    "documentation", "docs", "meta", "announcement",
    "good first issue",  # usually too trivial for eval
}

# Title patterns that indicate non-code work
REJECT_TITLE_PATTERNS = [
    r"\bdocs?\b",
    r"\btypo\b",
    r"\breadme\b",
    r"\bchangelog\b",
    r"\bspelling\b",
    r"\btranslat",
    r"\bi18n\b",
    r"\bl10n\b",
]

# Body patterns that indicate non-dockerizable work
REJECT_BODY_PATTERNS = [
    r"\bgpu\b",
    r"\bcuda\b",
    r"\bnvidia\b",
    r"\bhardware\b",
    r"\bwindows[- ]only\b",
    r"\bmacos[- ]only\b",
    r"\bplatform[- ]specific\b",
    r"\bapi[- ]key[- ]required\b",
    r"\bpaid\s+(Union[service, api]|account)\b",
    r"\baws\b.{0,20}\brequired\b",
    r"\bgcp\b.{0,20}\brequired\b",
    r"\bazure\b.{0,20}\brequired\b",
]

# Stale threshold (issues with no activity for this long are likely abandoned)
STALE_DAYS = 730  # 2 years


def prefilter_issues(issues: List[dict]) -> Tuple[List[dict], List[dict]]:
    """Filter issues into survivors and rejected.

    Returns (survivors, rejected) where each rejected item has a 'reject_reason' field.
    """
    survivors = []
    rejected = []

    for issue in issues:
        reason = _should_reject(issue)
        if reason:
            issue["reject_reason"] = reason
            rejected.append(issue)
        else:
            survivors.append(issue)

    return survivors, rejected


def _should_reject(issue: dict) -> Optional[str]:
    title = issue.get("title", "").lower()
    body = issue.get("body", "").lower()
    labels = {l.lower() for l in issue.get("labels", [])}

    # No description — can't evaluate what we can't read
    if not issue.get("body", "").strip():
        return "no description"

    # Rejected labels
    matching_labels = labels & REJECT_LABELS
    if matching_labels:
        return f"label: {', '.join(matching_labels)}"

    # Title patterns
    for pattern in REJECT_TITLE_PATTERNS:
        if re.search(pattern, title, re.IGNORECASE):
            return f"title matches: {pattern}"

    # Body patterns (non-dockerizable)
    for pattern in REJECT_BODY_PATTERNS:
        if re.search(pattern, body, re.IGNORECASE):
            return f"body matches: {pattern}"

    # Stale check
    updated = issue.get("updated_at", "")
    if updated:
        try:
            updated_dt = datetime.fromisoformat(updated.replace("Z", "+00:00"))
            age_days = (datetime.now(timezone.utc) - updated_dt).days
            if age_days > STALE_DAYS:
                return f"stale ({age_days} days since last update)"
        except (ValueError, TypeError):
            pass

    return None
