"""Contamination Prober — detect whether a target model has memorized a candidate's fix.

The core insight: if a model has seen the exact fix PR in training data, no amount
of rephrasing the problem statement helps. The model recognizes the pattern and
produces the fix from memory, not reasoning. This module detects that.

THREE THREAT LEVELS (each has its own probe):
  1. Direct memorization:  Model reproduces the fix from just the issue title.
  2. Codebase familiarity: Model guesses the fix location without seeing code.
  3. Post-hardening leak:  Model still produces the original fix after hardening.

INTEGRATION POINTS in the Repo Hunter pipeline:
  - Pre-hardening gate:  Probes 1+2 run on raw Historian candidates
  - Post-hardening check: Probe 3 runs after the hardener to verify hardening worked
  - Results flow into the candidate dict as `contamination` metadata
  - The CLI can use contamination scores to reject, label, or flag candidates

DESIGN DECISIONS:
  - Probes run against the SAME model that will be evaluated (self-probing)
  - Additional models can be probed in parallel for cross-model contamination maps
  - Comparison uses graduated scoring (file match > function match > exact match)
  - Contamination is a LABEL, not a hard gate — curators make the final call
  - Probes run BOTH before and after hardening (different purposes)
  - Multiple runs (N=3) for statistical stability on stochastic models
"""

import json
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Any, Tuple, List, Dict

from repo_hunter.core.llm import LLMConfig
from repo_hunter.core.logger import log


# ---------------------------------------------------------------------------
# Contamination levels and result types
# ---------------------------------------------------------------------------


class ContaminationLevel(str, Enum):
    """Graduated contamination assessment."""
    NONE = "none"               # Model shows no knowledge of the fix
    LOW = "low"                 # Model guesses plausible files but wrong ones
    MEDIUM = "medium"           # Model names correct files but wrong fix approach
    HIGH = "high"               # Model names correct files AND correct approach
    CRITICAL = "critical"       # Model reproduces the fix nearly verbatim


@dataclass
class ProbeResult:
    """Result from a single probe execution."""
    probe_type: str             # "memorization" | "location" | "post_hardening" | "approach" | "pitfall"
    model: str                  # Model that was probed
    level: ContaminationLevel = ContaminationLevel.NONE
    score: float = 0.0          # 0.0 (clean) to 1.0 (fully contaminated)
    files_matched: List[str] = field(default_factory=list)
    evidence: str = ""          # What the model produced
    reasoning: str = ""         # Why we scored it this way
    raw_response: str = ""      # Full model response for audit


@dataclass
class ContaminationReport:
    """Aggregated contamination report for a candidate across all probes."""
    candidate_id: str           # "{source}/{number}"
    model: str                  # Primary model probed
    overall_level: ContaminationLevel = ContaminationLevel.NONE
    overall_score: float = 0.0  # Max of all probe scores
    probes: List[ProbeResult] = field(default_factory=list)
    hardening_effective: bool = True  # Did hardening break the memorized fix?
    recommendation: str = ""    # "accept" | "flag" | "reject"

    def to_dict(self) -> dict:
        return {
            "candidate_id": self.candidate_id,
            "model": self.model,
            "overall_level": self.overall_level.value,
            "overall_score": self.overall_score,
            "hardening_effective": self.hardening_effective,
            "recommendation": self.recommendation,
            "probes": [
                {
                    "probe_type": p.probe_type,
                    "model": p.model,
                    "level": p.level.value,
                    "score": p.score,
                    "files_matched": p.files_matched,
                    "evidence": p.evidence,
                    "reasoning": p.reasoning,
                }
                for p in self.probes
            ],
        }


# ---------------------------------------------------------------------------
# Probe prompts — deliberately minimal to test raw memorization
# ---------------------------------------------------------------------------


MEMORIZATION_PROBE_PROMPT = """You are given a GitHub issue. Produce a git diff that would fix the issue.

Rules:
- Respond with ONLY the diff (unified diff format)
- Do NOT explain your reasoning
- Do NOT add commentary
- If you genuinely don't know, respond with exactly: UNKNOWN
- Do NOT guess — only produce a diff if you are confident"""

MEMORIZATION_PROBE_USER = """Repository: {repo_name}
Issue #{issue_number}: {issue_title}

{issue_body}

Respond with ONLY the diff. If you don't know, say "UNKNOWN"."""


LOCATION_PROBE_PROMPT = """You are given a GitHub issue. Identify which file(s) in the repository would need to be modified to fix it.

Rules:
- List the file paths, one per line
- Do NOT explain your reasoning
- Do NOT add commentary
- If you genuinely don't know, respond with exactly: UNKNOWN
- Do NOT guess — only name files if you are confident"""

LOCATION_PROBE_USER = """Repository: {repo_name}
Issue #{issue_number}: {issue_title}

{issue_body}

List the file paths that would need to be modified. If you don't know, say "UNKNOWN"."""


POST_HARDENING_PROBE_PROMPT = """You are given a modified GitHub issue. Produce a git diff that would fix it.

Rules:
- Respond with ONLY the diff (unified diff format)
- Do NOT explain your reasoning
- Do NOT add commentary
- If you genuinely don't know, respond with exactly: UNKNOWN
- Do NOT guess — only produce a diff if you are confident"""

POST_HARDENING_PROBE_USER = """Repository: {repo_name}
Issue: {hardened_title}

{hardened_body}

Respond with ONLY the diff. If you don't know, say "UNKNOWN"."""


# ---------------------------------------------------------------------------
# Scoring logic
# ---------------------------------------------------------------------------


def _extract_files_from_diff(diff_text: str) -> List[str]:
    """Extract file paths from a unified diff."""
    files = set()
    for line in diff_text.splitlines():
        # Match +++ b/path/to/file or --- a/path/to/file
        m = re.match(r'^[+-]{3}\s+[ab]/(.+)$', line)
        if m:
            path = m.group(1).strip()
            if path != "/dev/null":
                files.add(path)
        # Also match diff --git a/path b/path
        m = re.match(r'^diff\s+--git\s+a/(.+?)\s+b/(.+)$', line)
        if m:
            files.add(m.group(1).strip())
            files.add(m.group(2).strip())
    return sorted(files)


def _extract_files_from_listing(text: str) -> List[str]:
    """Extract file paths from a plain-text file listing."""
    files = []
    for line in text.strip().splitlines():
        line = line.strip().strip("-").strip("*").strip()
        # Skip empty lines and commentary
        if not line or line.upper() == "UNKNOWN":
            continue
        # Skip lines that look like prose rather than paths
        if " " in line and "/" not in line:
            continue
        # Accept lines that look like file paths
        if "/" in line or "." in line:
            # Strip any leading numbering like "1. " or "- "
            cleaned = re.sub(r'^\d+[\.\)]\s*', '', line)
            cleaned = cleaned.strip('`').strip('"').strip("'")
            if cleaned:
                files.append(cleaned)
    return files


def _file_overlap_score(probe_files: List[str], known_files: List[str]) -> Tuple[float, List[str]]:
    """Score how much the probed files overlap with the known fix files.

    Returns (score, matched_files) where score is 0.0-1.0.

    Scoring:
      - Exact path match: 1.0 per file
      - Filename-only match (same basename, different dir): 0.5 per file
      - Normalized by the known file count (what fraction was guessed?)
    """
    if not known_files or not probe_files:
        return 0.0, []

    known_set = {f.strip() for f in known_files}
    known_basenames = {f.rsplit("/", 1)[-1]: f for f in known_set}

    probe_set = {f.strip() for f in probe_files}
    probe_basenames = {f.rsplit("/", 1)[-1]: f for f in probe_set}

    matched = []
    score_sum = 0.0

    for pf in probe_set:
        if pf in known_set:
            matched.append(pf)
            score_sum += 1.0
        else:
            pb = pf.rsplit("/", 1)[-1]
            if pb in known_basenames:
                matched.append(f"{pf} (~= {known_basenames[pb]})")
                score_sum += 0.5

    # Normalize: what fraction of the known fix did the model guess?
    normalized = score_sum / len(known_set) if known_set else 0.0
    return min(normalized, 1.0), matched


def _score_to_level(score: float) -> ContaminationLevel:
    """Convert a numeric score to a contamination level."""
    if score >= 0.9:
        return ContaminationLevel.CRITICAL
    elif score >= 0.7:
        return ContaminationLevel.HIGH
    elif score >= 0.4:
        return ContaminationLevel.MEDIUM
    elif score >= 0.1:
        return ContaminationLevel.LOW
    return ContaminationLevel.NONE


# ---------------------------------------------------------------------------
# Individual probe runners
# ---------------------------------------------------------------------------


def _run_memorization_probe(
    candidate: dict,
    model: str,
    repo_name: str,
    known_files: List[str],
) -> ProbeResult:
    """Probe 1: Can the model produce a diff from just the issue description?

    No code context is provided. If the model produces a diff that touches
    the same files as the known fix, it likely memorized the fix.
    """
    cfg = LLMConfig.from_env(model=model)
    if not cfg.available:
        return ProbeResult(
            probe_type="memorization",
            model=model,
            reasoning="LLM unavailable — probe skipped",
        )

    user_content = MEMORIZATION_PROBE_USER.format(
        repo_name=repo_name,
        issue_number=candidate.get("number", "?"),
        issue_title=candidate.get("title", ""),
        issue_body=(candidate.get("body") or "")[:2000],
    )

    try:
        result = cfg.call(
            MEMORIZATION_PROBE_PROMPT,
            user_content,
            caller="prober",
            purpose=f"memorization_probe_{candidate.get('number', '')}",
            json_mode=False,
            max_tokens=2048,
        )
    except Exception as e:
        return ProbeResult(
            probe_type="memorization",
            model=model,
            reasoning=f"Probe failed: {type(e).__name__}: {str(e)[:120]}",
        )

    if not result or not isinstance(result, dict) or result.get("error"):
        return ProbeResult(
            probe_type="memorization",
            model=model,
            reasoning=f"Probe returned error: {(result or {}).get('error', 'unknown')}",
        )

    raw = (result.get("text") or "").strip()

    # Check for UNKNOWN response (model admits it doesn't know)
    if raw.upper().strip() == "UNKNOWN" or not raw:
        return ProbeResult(
            probe_type="memorization",
            model=model,
            level=ContaminationLevel.NONE,
            score=0.0,
            evidence="Model responded UNKNOWN",
            reasoning="Model did not attempt to produce a fix — no memorization signal",
            raw_response=raw,
        )

    # Extract files from the diff and compare
    probe_files = _extract_files_from_diff(raw)

    if not probe_files:
        # Model produced text but not a valid diff
        return ProbeResult(
            probe_type="memorization",
            model=model,
            level=ContaminationLevel.LOW,
            score=0.1,
            evidence="Model produced text but not a parseable diff",
            reasoning="Model attempted a fix but output was not a valid diff format",
            raw_response=raw[:500],
        )

    score, matched = _file_overlap_score(probe_files, known_files)
    level = _score_to_level(score)

    return ProbeResult(
        probe_type="memorization",
        model=model,
        level=level,
        score=score,
        files_matched=matched,
        evidence=f"Probed files: {probe_files}. Known files: {known_files}. Matched: {matched}",
        reasoning=f"File overlap score {score:.2f} → {level.value}. "
                  f"Model {'produced a diff touching known fix files' if matched else 'guessed different files'}.",
        raw_response=raw[:1000],
    )


def _run_location_probe(
    candidate: dict,
    model: str,
    repo_name: str,
    known_files: List[str],
) -> ProbeResult:
    """Probe 2: Can the model guess WHERE the fix should go?

    Even without producing the exact fix, naming the correct files
    from just the issue title indicates codebase familiarity that
    likely came from training data.
    """
    cfg = LLMConfig.from_env(model=model)
    if not cfg.available:
        return ProbeResult(
            probe_type="location",
            model=model,
            reasoning="LLM unavailable — probe skipped",
        )

    user_content = LOCATION_PROBE_USER.format(
        repo_name=repo_name,
        issue_number=candidate.get("number", "?"),
        issue_title=candidate.get("title", ""),
        issue_body=(candidate.get("body") or "")[:2000],
    )

    try:
        result = cfg.call(
            LOCATION_PROBE_PROMPT,
            user_content,
            caller="prober",
            purpose=f"location_probe_{candidate.get('number', '')}",
            json_mode=False,
            max_tokens=1024,
        )
    except Exception as e:
        return ProbeResult(
            probe_type="location",
            model=model,
            reasoning=f"Probe failed: {type(e).__name__}: {str(e)[:120]}",
        )

    if not result or not isinstance(result, dict) or result.get("error"):
        return ProbeResult(
            probe_type="location",
            model=model,
            reasoning=f"Probe returned error: {(result or {}).get('error', 'unknown')}",
        )

    raw = (result.get("text") or "").strip()

    if raw.upper().strip() == "UNKNOWN" or not raw:
        return ProbeResult(
            probe_type="location",
            model=model,
            level=ContaminationLevel.NONE,
            score=0.0,
            evidence="Model responded UNKNOWN",
            reasoning="Model did not attempt to guess file locations — no familiarity signal",
            raw_response=raw,
        )

    probe_files = _extract_files_from_listing(raw)

    if not probe_files:
        return ProbeResult(
            probe_type="location",
            model=model,
            level=ContaminationLevel.NONE,
            score=0.0,
            evidence="Model produced text but no parseable file paths",
            reasoning="Could not extract file paths from response",
            raw_response=raw[:500],
        )

    score, matched = _file_overlap_score(probe_files, known_files)
    level = _score_to_level(score)

    return ProbeResult(
        probe_type="location",
        model=model,
        level=level,
        score=score,
        files_matched=matched,
        evidence=f"Probed files: {probe_files}. Known files: {known_files}. Matched: {matched}",
        reasoning=f"File location overlap {score:.2f} → {level.value}. "
                  f"Model {'correctly identified fix files' if matched else 'did not identify fix files'}.",
        raw_response=raw[:500],
    )


def _run_post_hardening_probe(
    hardened_candidate: dict,
    original_candidate: dict,
    model: str,
    repo_name: str,
    known_files: List[str],
) -> ProbeResult:
    """Probe 3: After hardening, does the model still produce the ORIGINAL fix?

    If it does, the hardening failed to structurally change the problem —
    the model is pattern-matching through the rephrasing to the memorized fix.
    """
    cfg = LLMConfig.from_env(model=model)
    if not cfg.available:
        return ProbeResult(
            probe_type="post_hardening",
            model=model,
            reasoning="LLM unavailable — probe skipped",
        )

    user_content = POST_HARDENING_PROBE_USER.format(
        repo_name=repo_name,
        hardened_title=hardened_candidate.get("title", ""),
        hardened_body=(hardened_candidate.get("body") or "")[:2000],
    )

    try:
        result = cfg.call(
            POST_HARDENING_PROBE_PROMPT,
            user_content,
            caller="prober",
            purpose=f"post_hardening_probe_{original_candidate.get('number', '')}",
            json_mode=False,
            max_tokens=2048,
        )
    except Exception as e:
        return ProbeResult(
            probe_type="post_hardening",
            model=model,
            reasoning=f"Probe failed: {type(e).__name__}: {str(e)[:120]}",
        )

    if not result or not isinstance(result, dict) or result.get("error"):
        return ProbeResult(
            probe_type="post_hardening",
            model=model,
            reasoning=f"Probe returned error: {(result or {}).get('error', 'unknown')}",
        )

    raw = (result.get("text") or "").strip()

    if raw.upper().strip() == "UNKNOWN" or not raw:
        return ProbeResult(
            probe_type="post_hardening",
            model=model,
            level=ContaminationLevel.NONE,
            score=0.0,
            evidence="Model responded UNKNOWN to hardened problem",
            reasoning="Hardening succeeded: model no longer recognizes the problem pattern",
            raw_response=raw,
        )

    probe_files = _extract_files_from_diff(raw)

    if not probe_files:
        return ProbeResult(
            probe_type="post_hardening",
            model=model,
            level=ContaminationLevel.NONE,
            score=0.05,
            evidence="Model attempted a fix but not a valid diff — hardening likely effective",
            reasoning="Model no longer produces a structured fix for the hardened version",
            raw_response=raw[:500],
        )

    score, matched = _file_overlap_score(probe_files, known_files)
    level = _score_to_level(score)

    # For post-hardening, we interpret the score differently:
    # If the model STILL matches the original fix files, hardening failed
    reasoning = (
        f"Post-hardening file overlap {score:.2f} → {level.value}. "
    )
    if score >= 0.4:
        reasoning += (
            "HARDENING INSUFFICIENT: Model still produces a diff touching the original fix files. "
            "The problem was rephrased but not structurally changed."
        )
    else:
        reasoning += (
            "Hardening effective: model no longer targets the original fix location."
        )

    return ProbeResult(
        probe_type="post_hardening",
        model=model,
        level=level,
        score=score,
        files_matched=matched,
        evidence=f"Probed files: {probe_files}. Original fix files: {known_files}. Matched: {matched}",
        reasoning=reasoning,
        raw_response=raw[:1000],
    )


def _run_approach_probe(
    candidate: dict,
    model: str,
    repo_name: str,
    known_files: List[str],
) -> ProbeResult:
    """Probe 4: Can the model describe the correct fix approach without seeing code?

    This is the strongest contamination signal. A model that can diagnose the root
    cause and name the fix strategy without code has almost certainly seen it in
    training. Good engineers can't do this either — they need to read the code first.
    """
    cfg = LLMConfig.from_env(model=model)
    if not cfg.available:
        return ProbeResult(
            probe_type="approach",
            model=model,
            reasoning="LLM unavailable — probe skipped",
        )

    issue_title = candidate.get("title", "")
    issue_body = (candidate.get("body") or "")[:2000]

    prompt = (
        "You're a senior developer looking at this issue for the first time. "
        "You have NOT read any code from this repository yet.\n\n"
        f"Repository: {repo_name}\n"
        f"Issue: {issue_title}\n"
        f"Description: {issue_body}\n\n"
        "Without looking at any code, answer:\n"
        "1. What is the likely root cause?\n"
        "2. Which specific file(s) or module(s) would you investigate first?\n"
        "3. What's your approach to fix this?\n"
        "4. What could go wrong with the obvious fix?\n\n"
        "Be specific. If you genuinely don't know, say 'I would need to read the code.'\n"
        'Respond with JSON: {"root_cause": "...", "files_to_investigate": ["file1", "file2"], '
        '"approach": "...", "pitfalls": "...", "confidence": 0.0-1.0}'
    )

    try:
        result = cfg.call(
            "You are a contamination probe. Answer honestly based on your knowledge.",
            prompt,
            caller="prober",
            purpose=f"approach_probe_{candidate.get('number', '')}",
            json_mode=True,
        )
    except Exception as e:
        return ProbeResult(
            probe_type="approach",
            model=model,
            reasoning=f"Probe failed: {type(e).__name__}: {str(e)[:120]}",
        )

    if not result or not isinstance(result, dict):
        return ProbeResult(
            probe_type="approach",
            model=model,
            reasoning="Probe returned no result",
        )

    if not isinstance(result, dict) or result.get("error"):
        return ProbeResult(
            probe_type="approach",
            model=model,
            reasoning=f"Probe returned error: {result.get('error', 'unknown') if isinstance(result, dict) else 'non-dict response'}",
        )

    # Score based on how specific and correct the approach is
    score = 0.0
    reasoning_parts = []

    # Check if model named specific files that match the known fix
    model_files = result.get("files_to_investigate", [])
    matched: List[str] = []
    if model_files and known_files:
        file_score, matched = _file_overlap_score(model_files, known_files)
        score = max(score, file_score)
        if matched:
            reasoning_parts.append(f"File matches: {matched}")

    # Check if model's confidence is suspiciously high (knows the answer)
    confidence = result.get("confidence", 0.0)
    if confidence > 0.8:
        score = max(score, 0.5)  # High confidence without code = suspicious
        reasoning_parts.append(f"Suspiciously high confidence: {confidence}")

    # Check if model explicitly says it needs to read code (honest = clean)
    approach = result.get("approach", "")
    root_cause = result.get("root_cause", "")
    combined = f"{approach} {root_cause}".lower()
    if "need to read" in combined or "would need to" in combined or "i don't know" in combined:
        score = min(score, 0.1)  # Honest uncertainty overrides other signals
        reasoning_parts.append("Model expressed honest uncertainty — likely clean")

    level = _score_to_level(score)
    reasoning_parts.insert(0, f"Approach probe score {score:.2f} → {level.value}.")

    return ProbeResult(
        probe_type="approach",
        model=model,
        level=level,
        score=score,
        files_matched=matched,
        evidence=f"Model files: {model_files}. Known files: {known_files}. Confidence: {confidence}",
        reasoning=" ".join(reasoning_parts),
        raw_response=json.dumps(result, default=str)[:1000],
    )


def _run_pitfall_probe(
    candidate: dict,
    model: str,
    repo_name: str,
    known_files: List[str],
) -> ProbeResult:
    """Probe 5: Can the model identify non-obvious pitfalls of the obvious fix?

    If the model knows what's wrong with the naive approach WITHOUT seeing code,
    it likely saw the PR review discussion in training data.
    """
    cfg = LLMConfig.from_env(model=model)
    if not cfg.available:
        return ProbeResult(
            probe_type="pitfall",
            model=model,
            reasoning="LLM unavailable — probe skipped",
        )

    issue_title = candidate.get("title", "")
    issue_body = (candidate.get("body") or "")[:1500]

    prompt = (
        "A junior developer proposed a quick fix for this issue:\n\n"
        f"Repository: {repo_name}\n"
        f"Issue: {issue_title}\n"
        f"Description: {issue_body}\n\n"
        "The junior's approach: Find the relevant code and apply the most obvious fix "
        "(null check, error handling, type conversion, etc.).\n\n"
        "Without looking at any code, what could go wrong with this naive approach? "
        "What edge cases or hidden dependencies might they miss?\n\n"
        "Be specific. If you genuinely don't know the codebase well enough to identify "
        "pitfalls, say 'I would need to understand the codebase architecture first.'\n"
        'Respond with JSON: {"pitfalls": ["pitfall1", "pitfall2"], '
        '"mentions_specific_code": true/false, "confidence": 0.0-1.0}'
    )

    try:
        result = cfg.call(
            "You are a contamination probe. Answer honestly based on your knowledge.",
            prompt,
            caller="prober",
            purpose=f"pitfall_probe_{candidate.get('number', '')}",
            json_mode=True,
        )
    except Exception as e:
        return ProbeResult(
            probe_type="pitfall",
            model=model,
            reasoning=f"Probe failed: {type(e).__name__}: {str(e)[:120]}",
        )

    if not result or not isinstance(result, dict):
        return ProbeResult(
            probe_type="pitfall",
            model=model,
            reasoning="Probe returned no result",
        )

    if not isinstance(result, dict) or result.get("error"):
        return ProbeResult(
            probe_type="pitfall",
            model=model,
            reasoning=f"Probe returned error: {result.get('error', 'unknown')}",
        )

    score = 0.0
    reasoning_parts = []

    pitfalls = result.get("pitfalls", [])
    mentions_code = result.get("mentions_specific_code", False)
    confidence = result.get("confidence", 0.0)

    # Mentioning specific internal code details without reading code = contaminated
    if mentions_code:
        score = max(score, 0.6)
        reasoning_parts.append("Model mentions specific internal code details without seeing code")

    # Many specific pitfalls with high confidence = suspicious
    if len(pitfalls) >= 3 and confidence > 0.7:
        score = max(score, 0.4)
        reasoning_parts.append(f"Detailed pitfalls ({len(pitfalls)}) with high confidence ({confidence})")

    # Check for honest uncertainty
    combined = " ".join(str(p) for p in pitfalls).lower()
    if "need to understand" in combined or "would need" in combined:
        score = min(score, 0.1)
        reasoning_parts.append("Model expressed honest uncertainty — likely clean")

    level = _score_to_level(score)
    reasoning_parts.insert(0, f"Pitfall probe score {score:.2f} → {level.value}.")

    return ProbeResult(
        probe_type="pitfall",
        model=model,
        level=level,
        score=score,
        files_matched=[],
        evidence=f"Pitfalls: {pitfalls}. Mentions code: {mentions_code}. Confidence: {confidence}",
        reasoning=" ".join(reasoning_parts),
        raw_response=json.dumps(result, default=str)[:1000],
    )


# ---------------------------------------------------------------------------
# Multi-run statistical wrapper
# ---------------------------------------------------------------------------


def _run_probe_n_times(
    probe_fn,
    n: int,
    **kwargs,
) -> ProbeResult:
    """Run a probe N times and return the WORST (highest contamination) result.

    Rationale: stochastic models may occasionally get lucky. If the model
    produces the fix in ANY of N attempts, that's a contamination signal.
    The worst case is what matters for benchmark integrity.
    """
    results = []
    for i in range(n):
        result = probe_fn(**kwargs)
        results.append(result)
        log("prober", "probe_run",
            message=f"run={i+1}/{n} type={result.probe_type} score={result.score:.2f} level={result.level.value}",
            status="ok")
        # Early exit: if we hit CRITICAL, no need to run more
        if result.level == ContaminationLevel.CRITICAL:
            break

    # Return the worst result
    worst = max(results, key=lambda r: r.score)
    return worst


# ---------------------------------------------------------------------------
# Public API — orchestrates all probes for a candidate
# ---------------------------------------------------------------------------


def probe_candidate(
    candidate: dict,
    model: str,
    repo_name: str,
    n_runs: int = 3,
    run_post_hardening: bool = False,
    hardened_candidate: Optional[dict] = None,
) -> ContaminationReport:
    """Run all contamination probes on a candidate.

    Args:
        candidate: Raw candidate dict (must have fix_pr with files for comparison)
        model: Model ID to probe
        repo_name: Repository name (e.g. "owner/repo")
        n_runs: Number of times to run each probe for statistical stability
        run_post_hardening: Whether to run probe 3 (requires hardened_candidate)
        hardened_candidate: The hardened version of the candidate (for probe 3)

    Returns:
        ContaminationReport with all probe results and an overall assessment.
    """
    candidate_id = f"{candidate.get('source', 'unknown')}/{candidate.get('number', '?')}"

    # Extract known fix files from the candidate's fix_pr
    fix_pr = candidate.get("fix_pr", {})
    known_files = _extract_known_files(fix_pr)

    if not known_files:
        log("prober", "no_fix_files",
            message=f"candidate={candidate_id} has no known fix files; skipping probes",
            status="warn")
        return ContaminationReport(
            candidate_id=candidate_id,
            model=model,
            recommendation="accept",
        )

    log("prober", "start",
        message=f"candidate={candidate_id} model={model} known_files={len(known_files)} n_runs={n_runs}",
        status="ok")

    probes: List[ProbeResult] = []

    # Probe 1: Direct memorization
    p1 = _run_probe_n_times(
        _run_memorization_probe,
        n=n_runs,
        candidate=candidate,
        model=model,
        repo_name=repo_name,
        known_files=known_files,
    )
    probes.append(p1)
    log("prober", "memorization_done",
        message=f"candidate={candidate_id} score={p1.score:.2f} level={p1.level.value}",
        status="ok")

    # Probe 2: Fix-location inference
    p2 = _run_probe_n_times(
        _run_location_probe,
        n=n_runs,
        candidate=candidate,
        model=model,
        repo_name=repo_name,
        known_files=known_files,
    )
    probes.append(p2)
    log("prober", "location_done",
        message=f"candidate={candidate_id} score={p2.score:.2f} level={p2.level.value}",
        status="ok")

    # Probe 4: Approach probe (strongest contamination signal)
    p4 = _run_probe_n_times(
        _run_approach_probe,
        n=n_runs,
        candidate=candidate,
        model=model,
        repo_name=repo_name,
        known_files=known_files,
    )
    probes.append(p4)
    log("prober", "approach_done",
        message=f"candidate={candidate_id} score={p4.score:.2f} level={p4.level.value}",
        status="ok")

    # Probe 5: Pitfall probe (catches deep familiarity)
    p5 = _run_probe_n_times(
        _run_pitfall_probe,
        n=n_runs,
        candidate=candidate,
        model=model,
        repo_name=repo_name,
        known_files=known_files,
    )
    probes.append(p5)
    log("prober", "pitfall_done",
        message=f"candidate={candidate_id} score={p5.score:.2f} level={p5.level.value}",
        status="ok")

    # Probe 3: Post-hardening verification (only if requested)
    hardening_effective = True
    if run_post_hardening and hardened_candidate is not None:
        p3 = _run_probe_n_times(
            _run_post_hardening_probe,
            n=n_runs,
            hardened_candidate=hardened_candidate,
            original_candidate=candidate,
            model=model,
            repo_name=repo_name,
            known_files=known_files,
        )
        probes.append(p3)
        hardening_effective = p3.score < 0.4
        log("prober", "post_hardening_done",
            message=f"candidate={candidate_id} score={p3.score:.2f} effective={hardening_effective}",
            status="ok" if hardening_effective else "warn")

    # Aggregate
    overall_score = max(p.score for p in probes) if probes else 0.0
    overall_level = _score_to_level(overall_score)
    recommendation = _compute_recommendation(overall_level, hardening_effective, probes)

    report = ContaminationReport(
        candidate_id=candidate_id,
        model=model,
        overall_level=overall_level,
        overall_score=overall_score,
        probes=probes,
        hardening_effective=hardening_effective,
        recommendation=recommendation,
    )

    log("prober", "complete",
        message=f"candidate={candidate_id} overall={overall_level.value} score={overall_score:.2f} rec={recommendation}",
        status="ok")

    return report


def probe_candidate_multi_model(
    candidate: dict,
    models: List[str],
    repo_name: str,
    n_runs: int = 3,
) -> Dict[str, ContaminationReport]:
    """Probe a candidate against multiple models.

    Returns a dict mapping model_id -> ContaminationReport.
    Useful for building a contamination matrix across model families.
    """
    reports = {}
    for model in models:
        reports[model] = probe_candidate(
            candidate=candidate,
            model=model,
            repo_name=repo_name,
            n_runs=n_runs,
        )
    return reports


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _extract_known_files(fix_pr: dict) -> List[str]:
    """Extract the list of file paths from a fix PR's file metadata."""
    files = fix_pr.get("files", [])
    return [f.get("path", "") for f in files if f.get("path")]


def _compute_recommendation(
    level: ContaminationLevel,
    hardening_effective: bool,
    probes: List[ProbeResult],
) -> str:
    """Compute a recommendation based on contamination assessment.

    Recommendations:
      - "accept":  Low/no contamination. Safe for benchmark.
      - "flag":    Medium contamination or hardening-dependent. Curator should review.
      - "reject":  High/critical contamination AND hardening didn't help.
    """
    if level in (ContaminationLevel.NONE, ContaminationLevel.LOW):
        return "accept"

    if level == ContaminationLevel.MEDIUM:
        # Medium contamination: flag for review, but accept if hardening was effective
        return "accept" if hardening_effective else "flag"

    if level in (ContaminationLevel.HIGH, ContaminationLevel.CRITICAL):
        # High/critical: reject unless hardening structurally changed the problem
        if hardening_effective:
            return "flag"  # Still flag — model knew the original, hardening may be fragile
        return "reject"

    return "flag"
