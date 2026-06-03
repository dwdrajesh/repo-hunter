"""Challenge Brief generator — converts raw mined candidates into curator-grade decision panels.

CONTAMINATION INVARIANT (the whole point of this module):
  The brief generator sees the FULL candidate metadata (including fix PR, files,
  base/head SHAs, LOC, etc.) so it can reason about difficulty correctly.
  But the brief it OUTPUTS must be safe to show to a curator OR feed into a
  downstream model evaluation — meaning it MUST NOT contain:
    - File names, paths, or directories
    - PR numbers, commit SHAs, or links to fixes
    - Specific function names from the fix
    - LOC counts or file counts
    - Anything that lets the reader derive WHERE the answer lives

  The reader of a brief should be able to think about the PROBLEM, not the
  ANSWER. Problem framing in domain terms (HTTP, JSON parsing, lifecycle) is
  fine. Implementation framing (`src/flask/wrappers.py:42`) is forbidden.

A brief contains only the fields a curator needs to decide:
  "Is this an interesting challenge for a frontier model?"
"""

import json
from dataclasses import dataclass, field
from typing import Union, Optional, Any, List, Dict

from repo_hunter.core.llm import LLMConfig


# -- Schema -----------------------------------------------------------------


@dataclass
class ChallengeBrief:
    title: str = ""                       # short problem statement (no file refs)
    symptom: str = ""                     # "When X, Y should. Right now Z instead." — concrete, lead with this
    challenge: str = ""                   # 2-3 sentences: what's the puzzle?
    reasoning_required: str = ""          # 1-2 sentences: cognitive shape
    why_hard: str = ""                    # 1-2 sentences: why a frontier model might struggle
    verification: str = ""                # 1 line: how we'll know it's solved
    complexity: str = "standard"          # Union[easy, standard] | hard
    dockerizable: bool = True
    testable: bool = True
    grounding_example: Optional[str] = None
    acceptance_criteria: Optional[List[str]] = None
    error: Optional[str] = None              # set if generation failed
    # Provenance + evidence fields (NOT LLM-generated — pulled from source data
    # so the curator can sniff-test for hallucinated candidates):
    source: str = "unknown"               # Union[historian, scout] | explorer
    evidence: str = ""                    # grounded excerpt (issue body / fix-PR stats / file ref)
    # Cascade fields (multi-step hardening)
    cascade_pattern: Optional[str] = None
    step_count: Optional[int] = None
    # Refactoring fields
    refactoring_type: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "title":              self.title,
            "symptom":            self.symptom,
            "challenge":          self.challenge,
            "reasoning_required": self.reasoning_required,
            "why_hard":           self.why_hard,
            "verification":       self.verification,
            "grounding_example":  self.grounding_example,
            "acceptance_criteria": self.acceptance_criteria,
            "complexity":         self.complexity,
            "dockerizable":       self.dockerizable,
            "testable":           self.testable,
            "error":              self.error,
            "source":             self.source,
            "evidence":           self.evidence,
            "cascade_pattern":    self.cascade_pattern,
            "step_count":         self.step_count,
            "refactoring_type":   self.refactoring_type,
        }


# -- Prompt -----------------------------------------------------------------


BRIEF_PROMPT = """You are the Curator's Brief Generator inside Repo Hunter.

Your job: convert a raw mined task candidate into a Challenge Brief — a synthesis a human curator reads to decide "would this be an interesting challenge for a frontier model to attempt?"

You will be given the full candidate metadata, including (when available) the human's fix PR — files changed, LOC, commit SHAs. You see the answer so you can reason about difficulty correctly.

CRITICAL CONTAMINATION RULES — your OUTPUT must obey:
- NEVER reference file names, paths, or directories
- NEVER reference PR numbers, commit SHAs, or links to the fix
- NEVER mention specific function or class names from the fix
- NEVER cite LOC or file counts
- DO frame the problem in DOMAIN terms (HTTP, JSON parsing, lifecycle, validation, error propagation)
- DO frame code areas ABSTRACTLY ("the request handler", "the parser", "the deserialization layer")
- A reader of your output must NOT be able to derive WHERE in the codebase the fix lives

Respond with JSON containing exactly these fields:

{
  "title":              "<problem statement, ≤14 words, no file refs, no quotes around code identifiers>",
  "symptom": Use the appropriate template based on finding type:
  - BUG: "Trigger: [concrete action that causes the bug]. Expected: [specific outcome]. Actual: [observed behavior]."
  - FEATURE: "Need: [who needs what and why]. Gap: [what doesn't exist today]. Desired: [concrete new behavior]."
  - IMPROVEMENT: "Current: [how it works now]. Limitation: [specific, measurable weakness]. Better: [measurable improvement target].",
  "challenge":          "<2-3 sentences. What's the puzzle, in problem terms? Assume the reader has already read the symptom — go deeper into the design tension or invariant at stake.>",
  "reasoning_required": "<1-2 sentences. The cognitive shape — what kind of thinking does it demand? E.g., tracing call sites across modules, reconciling API contracts, choosing between valid algorithms, understanding domain semantics.>",
  "why_hard":           "<1-2 sentences. Why a frontier model might struggle — the SPECIFIC trap. Subtle invariant? Ambiguous spec? Multi-step dependency? Backward-compat tension?>",
  "verification":       "<1 line. How we'll know it's solved. e.g., 'Deterministic test exists in the project's test suite' or 'Behavior change observable via existing fixtures'>",
  "grounding_example": "A concrete example: Input: [specific input]. Expected: [specific output]. Actual: [specific wrong output]. If you cannot provide concrete values, set to null — but try hard to find them in the issue body or code.",
  "acceptance_criteria": ["3-5 testable boolean conditions that define 'solved'. Each must be independently verifiable. Example: 'Parser handles null bytes without crashing', 'Existing tests continue to pass', 'Response time stays under 100ms'"],
  "complexity":         "Union[easy, standard] | hard",
  "dockerizable":       true/false,
  "testable":           true/false
}

DOCKERIZABILITY — reason about the SPECIFIC finding, not the language:
- Unit tests for business logic, parsers, utils, models: dockerizable=true (just needs language runtime)
- Android unit tests (./gradlew test): dockerizable=true (JDK image, no emulator)
- Android instrumented tests (connectedAndroidTest): dockerizable=false (needs emulator)
- Tests needing a database: dockerizable=true (docker-compose / testcontainers)
- Tests needing GPU, emulator, macOS, Xcode, display server: dockerizable=false
- iOS with SPM on Linux: dockerizable=true. iOS with Xcode: dockerizable=false
- The question is: can the FIX for THIS finding be verified with a test that runs in a Linux container?

The `symptom` field is the most important — a curator should be able to read it alone and decide whether to look closer. Examples of the right shape:

  Bug:     "When you call parse_url('http://x/a/'), it should return path='a/' preserving the trailing slash. Right now it returns path='a' instead, dropping the slash."
  Feature: "When you load FP1 session data for an event before its race weekend, the DataFrame should include TeamId/DriverId fields the same way race sessions do. Right now those fields are missing instead, breaking downstream analysis pipelines that join on them."

Complexity guidance:
- "easy":     mostly local, single concern, typing-heavy, low judgment. Examples: clear off-by-one, missing null check with obvious right answer.
- "standard": cross-file consistency or some judgment, but architecture constrains options.
- "hard":     missing info, multiple valid approaches, correctness broader than the code being edited, or domain-knowledge-heavy.

Quality bar:
- Skip empty filler ("this is a bug that should be fixed")
- Be specific to THIS problem, not generic
- If you cannot describe a real challenge from the metadata, set "challenge" to "" and "error" to a 1-sentence diagnosis

When the candidate has been hardened (_hardening_context present):
- In `why_hard`: reference the SPECIFIC blocked easy path from the hardening, not generic difficulty
- In `acceptance_criteria`: include criteria that verify the hardening constraints, not just the base fix
- In `verification`: reflect the hardening constraints

When the candidate has cascade structure (_cascade present):
- In `challenge`: describe the cascade WITHOUT revealing specific files — use domain terms
- In `why_hard`: explain that the fix has consequences beyond the immediate code,
  requiring the solver to trace dependencies and reconcile competing constraints
- In `verification`: mention that partial fixes (only step 1) will be caught by hidden assertions

When the candidate requires refactoring (_refactoring present):
- In `challenge`: describe the structural transformation needed, not just the bug fix
- In `why_hard`: mention that the model must restructure code, not just patch it — this defeats pattern-matching and memorization
- In `acceptance_criteria`: include structural checks ("new module exists", "original function unchanged", "all callers updated")"""


# -- Generator --------------------------------------------------------------


def generate_brief(candidate: dict, model: Optional[str] = None) -> ChallengeBrief:
    """Convert a raw candidate (historian/scout/explorer) into a ChallengeBrief.

    The candidate dict's internal fields (fix_pr, score, etc.) are used to
    ground the LLM but never appear in the output brief — except for the
    `evidence` field, which is built from source data without any LLM call so
    curators can sniff-test for hallucinated candidates.
    """
    source = candidate.get("source", "unknown")
    evidence = _build_evidence(candidate)

    llm = LLMConfig.from_env(model)
    if not llm.available:
        return ChallengeBrief(
            title=candidate.get("title", ""),
            error="LLM unavailable — falling back to raw issue title",
            source=source,
            evidence=evidence,
        )

    payload = _build_grounding_payload(candidate)
    result = llm.call(BRIEF_PROMPT, payload,
                      caller="brief",
                      purpose=f"generate_brief_{source}_{candidate.get('number', '')}",
                      json_mode=True)
    if not result or not isinstance(result, dict) or "error" in result:
        return ChallengeBrief(
            title=candidate.get("title", ""),
            error=(result or {}).get("error", "brief generation failed"),
            source=source,
            evidence=evidence,
        )

    # Use suggested test from hardener if available
    verification = candidate.get("suggested_test") or result.get("verification", "")

    return ChallengeBrief(
        title=             _stripped(result.get("title", candidate.get("title", ""))),
        symptom=           _stripped(result.get("symptom", "")),
        challenge=         _stripped(result.get("challenge", "")),
        reasoning_required=_stripped(result.get("reasoning_required", "")),
        why_hard=          _stripped(result.get("why_hard", "")),
        verification=      _stripped(verification),
        grounding_example= result.get("grounding_example"),
        acceptance_criteria=result.get("acceptance_criteria"),
        complexity=        _normalize_complexity(result.get("complexity", "standard")),
        dockerizable=      bool(result.get("dockerizable", True)),
        testable=          bool(result.get("testable", True)),
        source=            source,
        evidence=          evidence,
        cascade_pattern=   result.get("cascade_pattern") or candidate.get("cascade_pattern"),
        step_count=        len(candidate.get("cascade_steps", [])) or None,
        refactoring_type=result.get("refactoring_type") or candidate.get("refactoring_type"),
    )


def _build_evidence(candidate: dict) -> str:
    """Build the grounded-evidence string for a candidate. NEVER calls the LLM —
    every line comes from data the candidate already carries.

    The point: a curator should be able to read this and tell whether the brief's
    claims are anchored in real data or whether the discovery LLM hallucinated.
    """
    source = candidate.get("source", "unknown")
    parts: List[str] = []

    if source == "historian":
        # Real merged fix PR exists — show issue excerpt + PR stats.
        body = (candidate.get("body") or "").strip()
        if body:
            parts.append(f"Issue body (first 250 chars):\n{_excerpt(body, 250)}")
        fix = candidate.get("fix_pr") or {}
        files = fix.get("files", [])
        test_files = fix.get("test_files", [])
        source_files = fix.get("source_files", [])
        loc = fix.get("total_loc", 0)
        pr_url = fix.get("url") or f"#{fix.get('number', '?')}"
        if files:
            parts.append(
                f"Fix PR {pr_url}: {len(files)} file(s) "
                f"({len(test_files)} test, {len(source_files)} source), {loc} LOC"
            )
            # Show up to 5 file paths so curator can sanity-check the surface area
            shown = [f.get("path", "?") for f in files[:5]]
            extra = f" + {len(files) - 5} more" if len(files) > 5 else ""
            parts.append(f"  files: {', '.join(shown)}{extra}")

    elif source == "scout":
        # Open issue from GitHub — show the literal body. If it's short or generic,
        # that's a smell. If it doesn't match the brief's claims, hallucination.
        body = (candidate.get("body") or "").strip()
        url = candidate.get("url", "")
        if url:
            parts.append(f"Issue: {url}")
        if body:
            parts.append(f"Issue body (first 250 chars):\n{_excerpt(body, 250)}")
        else:
            parts.append("(no issue body — high hallucination risk)")

    elif source == "explorer":
        # Explorer found this by reading code. Evidence_in_file + concrete_failure
        # were extracted by the LLM but anchor to actual file content.
        filepath = candidate.get("file") or "(unknown file)"
        parts.append(f"File: {filepath}")
        evidence_in_file = (candidate.get("evidence_in_file") or "").strip()
        concrete = (candidate.get("concrete_failure") or "").strip()
        if evidence_in_file:
            parts.append(f"Evidence in file: {_excerpt(evidence_in_file, 250)}")
        if concrete:
            parts.append(f"Concrete failure: {_excerpt(concrete, 200)}")
        snippet = (candidate.get("code_snippet") or "").strip()
        if snippet:
            parts.append(f"Code snippet:\n{_excerpt(snippet, 300)}")

    else:
        parts.append(f"(unknown source: {source} — cannot build evidence block)")

    return "\n".join(parts)


def _excerpt(text: str, max_chars: int) -> str:
    """Truncate text with ellipsis if longer than max_chars."""
    text = (text or "").strip()
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip() + "…"


def generate_briefs(candidates: List[dict], model: Optional[str] = None, on_progress=None) -> List[dict]:
    """Generate briefs for a list of candidates and attach as `brief` field.

    Returns the same candidate dicts with a new `brief` field. Sorts by
    complexity (hard first), then by original order.
    """
    for i, c in enumerate(candidates, 1):
        if on_progress:
            on_progress(f"Generating challenge brief {i}/{len(candidates)}...")
        brief = generate_brief(c, model)
        c["brief"] = brief.to_dict()

    # Sort by complexity descending: hard > standard > easy
    rank = {"hard": 0, "standard": 1, "easy": 2}
    candidates.sort(key=lambda c: rank.get(c.get("brief", {}).get("complexity", "standard"), 1))
    return candidates


# -- Internals --------------------------------------------------------------


def _build_grounding_payload(candidate: dict) -> str:
    """Stringify candidate metadata for the LLM. The LLM sees this — the user does NOT."""
    # Keep payload focused — the LLM doesn't need every field.
    g: Dict[str, Any] = {
        "issue_title":  candidate.get("title", ""),
        "issue_body":   (candidate.get("body") or "")[:3500],
        "issue_labels": candidate.get("labels", []),
        "comments":     candidate.get("comments", 0),
        "discovery_source": candidate.get("source", "unknown"),
    }
    fix = candidate.get("fix_pr")
    if fix:
        # Internal grounding only — the brief generator uses this to reason
        # about difficulty, but is forbidden by the prompt from referencing it.
        g["_fix_grounding"] = {
            "files_changed":    [f.get("path") for f in fix.get("files", [])],
            "test_files":       fix.get("test_files", []),
            "source_files":     fix.get("source_files", []),
            "total_loc":        fix.get("total_loc", 0),
            "file_count":       fix.get("file_count", 0),
            "review_comments":  fix.get("review_comments", 0),
        }
    if "score_breakdown" in candidate:
        g["_signal_breakdown"] = candidate["score_breakdown"]

    if candidate.get("was_hardened"):
        g["_hardening_context"] = {
            "twists_applied": candidate.get("hardening_applied", []),
            "hardening_reasoning": candidate.get("hardening_reasoning", ""),
            "hardening_technique": candidate.get("hardening_technique", ""),
            "suggested_test": candidate.get("suggested_test", ""),
        }

    if candidate.get("cascade_steps"):
        g["_cascade"] = {
            "pattern": candidate.get("cascade_pattern", ""),
            "steps": candidate.get("cascade_steps", []),
            "step_count": len(candidate.get("cascade_steps", [])),
        }

    if candidate.get("refactoring_type"):
        g["_refactoring"] = {
            "type": candidate["refactoring_type"],
            "structural_constraints": candidate.get("structural_constraints", []),
        }

    return json.dumps(g, indent=2, default=str)


def _stripped(s: str) -> str:
    return (s or "").strip()


def _normalize_complexity(s: str) -> str:
    s = (s or "").strip().lower()
    return s if s in ("easy", "standard", "hard") else "standard"
