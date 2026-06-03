"""Universal complexity assessment module.

Provides a shared, structured way to assess the complexity of a coding task
for frontier AI models. Used by the hardener and potentially other agents.

Two assessment paths:
  1. Heuristic (fast, no LLM needed) -- scores based on input signals
  2. LLM-backed (accurate, requires model) -- prompts an LLM for factor-level scoring

Both paths produce the same ComplexityResult dataclass.

ICS (Item Complexity Scale): 10 factors, each 0-4.
  Raw score: 0-40.  Scaled ICS score: 0-100.
  Legacy 6-factor proxy (1-3 per factor, range 6-18) derived for backwards compat.
"""

import json
from dataclasses import dataclass, field
from typing import Optional, Any, Tuple, List, Dict

from repo_hunter.core.llm import LLMConfig
from repo_hunter.core.rubric import COMPLEXITY_RUBRIC


# ---------------------------------------------------------------------------
# Factor definitions
# ---------------------------------------------------------------------------

# The 10 ICS factors (each 0-4).
ICS_FACTORS = (
    "locality",
    "scope",
    "judgment",
    "verifiability",
    "patterns",
    "dependency_depth",
    "transform_distance",
    "search_burden",
    "edge_case_density",
    "efficiency_pressure",
)

# Legacy 6-factor subset (for backwards compat).
FACTORS = (
    "locality",
    "scope",
    "judgment",
    "verifiability",
    "patterns",
    "dependency_depth",
)


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class ComplexityInput:
    """Structured input for complexity assessment."""

    problem_statement: str = ""
    constraints: List[str] = field(default_factory=list)
    files_affected: Optional[int] = None
    cross_module: bool = False
    language: Optional[str] = None
    codebase_description: Optional[str] = None
    acceptance_criteria: Optional[List[str]] = None
    verification_method: Optional[str] = None
    hardening_technique: Optional[str] = None
    cascade_steps: Optional[List[dict]] = None
    structural_constraints: Optional[List[str]] = None


@dataclass
class ComplexityResult:
    """Structured output from complexity assessment.

    Primary scoring is ICS (10 factors x 0-4, scaled 0-100).
    Legacy proxy (6 factors x 1-3, range 6-18) is derived automatically.
    """

    overall: str = "moderate"
    ics_score: int = 50
    raw_score: int = 20
    factors: Dict[str, int] = field(
        default_factory=lambda: {f: 2 for f in ICS_FACTORS}
    )
    proxy_score: int = 12
    proxy_factors: Dict[str, int] = field(
        default_factory=lambda: {f: 2 for f in FACTORS}
    )
    reasoning: str = ""
    confident: bool = False

    @property
    def score(self) -> int:
        """Backwards-compatible score accessor — returns ics_score."""
        return self.ics_score

    def to_dict(self) -> Dict[str, Any]:
        return {
            "overall": self.overall,
            "ics_score": self.ics_score,
            "raw_score": self.raw_score,
            "score": self.ics_score,  # backwards compat key
            "factors": dict(self.factors),
            "proxy_score": self.proxy_score,
            "proxy_factors": dict(self.proxy_factors),
            "reasoning": self.reasoning,
            "confident": self.confident,
        }


# ---------------------------------------------------------------------------
# Score classification  (ICS 0-100)
# ---------------------------------------------------------------------------

def _classify_score(ics_score: int) -> str:
    """Map an ICS score (0-100) to a label."""
    if ics_score <= 20:
        return "easy"
    if ics_score <= 40:
        return "moderate"
    if ics_score <= 60:
        return "challenging"
    if ics_score <= 80:
        return "hard"
    return "frontier-stressing"


def _raw_to_ics(raw: int) -> int:
    """Scale raw 0-40 to ICS 0-100.  round(raw * 100 / 40)."""
    return round(raw * 100 / 40)


# ---------------------------------------------------------------------------
# Legacy proxy derivation
# ---------------------------------------------------------------------------

def _derive_proxy(factors: Dict[str, int]) -> Tuple[Dict[str, int], int]:
    """Derive 6-factor legacy proxy (1-3 each) from 10 ICS factors (0-4 each).

    Mapping (ICS convergence plan):
      locality       <- locality
      scope          <- scope
      judgment       <- average(judgment, search_burden)
      verifiability  <- verifiability
      patterns       <- transform_distance
      dependency_depth <- dependency_depth

    Scale conversion: 0-4 -> 1-3 via round(val * 2/4) + 1, clamped to [1,3].
    """
    def _scale(val: int) -> int:
        return max(1, min(3, round(val * 2 / 4) + 1))

    proxy: Dict[str, int] = {}
    proxy["locality"] = _scale(factors.get("locality", 2))
    proxy["scope"] = _scale(factors.get("scope", 2))
    proxy["judgment"] = _scale(
        round((factors.get("judgment", 2) + factors.get("search_burden", 2)) / 2)
    )
    proxy["verifiability"] = _scale(factors.get("verifiability", 2))
    proxy["patterns"] = _scale(factors.get("transform_distance", 2))
    proxy["dependency_depth"] = _scale(factors.get("dependency_depth", 2))

    proxy_score = sum(proxy.values())
    return proxy, proxy_score


# ---------------------------------------------------------------------------
# Heuristic assessment (no LLM)
# ---------------------------------------------------------------------------

def _heuristic_assess(ci: ComplexityInput) -> ComplexityResult:
    """Fast, deterministic complexity assessment from input signals alone.

    Each ICS factor is scored 0 (trivial) to 4 (frontier-stressing).
    """
    factors: Dict[str, int] = {}

    # LOCALITY: cross-module or many files = harder
    if ci.cross_module or (ci.files_affected is not None and ci.files_affected >= 5):
        factors["locality"] = 4
    elif ci.files_affected is not None and ci.files_affected >= 3:
        factors["locality"] = 2
    else:
        factors["locality"] = 1

    # SCOPE: constraints + structural constraints drive scope
    constraint_count = len(ci.constraints or []) + len(ci.structural_constraints or [])
    if constraint_count >= 4:
        factors["scope"] = 4
    elif constraint_count >= 3:
        factors["scope"] = 3
    elif constraint_count >= 1:
        factors["scope"] = 2
    else:
        factors["scope"] = 0

    # JUDGMENT: hardening technique signals judgment complexity
    high_judgment_techniques = {"multi_step", "compositional", "red_herring", "refactoring"}
    if ci.hardening_technique in high_judgment_techniques:
        factors["judgment"] = 4
    elif ci.hardening_technique:
        factors["judgment"] = 2
    else:
        factors["judgment"] = 1

    # VERIFIABILITY: acceptance criteria or verification method make it more verifiable (lower)
    if ci.acceptance_criteria and len(ci.acceptance_criteria) >= 2:
        factors["verifiability"] = 1
    elif ci.acceptance_criteria or ci.verification_method:
        factors["verifiability"] = 2
    else:
        factors["verifiability"] = 2  # default mid

    # PATTERNS: short problem statement with no constraints = likely patterned (easier)
    stmt_len = len(ci.problem_statement or "")
    if stmt_len < 30 and constraint_count == 0:
        factors["patterns"] = 0
    elif stmt_len > 200 or constraint_count >= 2:
        factors["patterns"] = 3
    else:
        factors["patterns"] = 2

    # DEPENDENCY_DEPTH: cascade steps are the primary signal
    cascade_count = len(ci.cascade_steps or [])
    if cascade_count >= 3:
        factors["dependency_depth"] = 4
    elif cascade_count >= 1:
        factors["dependency_depth"] = 2
    else:
        factors["dependency_depth"] = 1

    # TRANSFORM_DISTANCE: high if hardening technique involves major restructuring
    high_transform_techniques = {"multi_step", "refactoring", "compositional"}
    if ci.hardening_technique in high_transform_techniques:
        factors["transform_distance"] = 4
    elif ci.hardening_technique:
        factors["transform_distance"] = 2
    else:
        factors["transform_distance"] = 1

    # SEARCH_BURDEN: high if multiple constraints interact
    if constraint_count >= 3:
        factors["search_burden"] = 3
    elif constraint_count >= 2:
        factors["search_burden"] = 2
    else:
        factors["search_burden"] = 1

    # EDGE_CASE_DENSITY: high if acceptance_criteria has 4+ items
    ac_count = len(ci.acceptance_criteria or [])
    if ac_count >= 4:
        factors["edge_case_density"] = 4
    elif ac_count >= 2:
        factors["edge_case_density"] = 2
    else:
        factors["edge_case_density"] = 1

    # EFFICIENCY_PRESSURE: high if constraints mention performance/memory/latency
    perf_keywords = {"performance", "memory", "latency", "throughput", "runtime", "speed",
                     "O(n)", "O(1)", "O(log", "optimize", "efficient", "fast"}
    all_text = " ".join(ci.constraints or []).lower() + " " + (ci.problem_statement or "").lower()
    perf_hits = sum(1 for kw in perf_keywords if kw.lower() in all_text)
    if perf_hits >= 2:
        factors["efficiency_pressure"] = 4
    elif perf_hits >= 1:
        factors["efficiency_pressure"] = 2
    else:
        factors["efficiency_pressure"] = 0

    raw_score = sum(factors.values())
    ics_score = _raw_to_ics(raw_score)
    overall = _classify_score(ics_score)
    proxy_factors, proxy_score = _derive_proxy(factors)

    return ComplexityResult(
        overall=overall,
        ics_score=ics_score,
        raw_score=raw_score,
        factors=factors,
        proxy_score=proxy_score,
        proxy_factors=proxy_factors,
        reasoning="heuristic assessment based on input signals",
        confident=False,
    )


# ---------------------------------------------------------------------------
# Prompt builder (for LLM path)
# ---------------------------------------------------------------------------

# Factor descriptions for the LLM prompt.
_FACTOR_DESCRIPTIONS = {
    "locality": "Can the AI solve this from code-local evidence, or does it need unstated domain knowledge?",
    "scope": "Does correctness depend on a single function, or on interactions across files/layers?",
    "judgment": "Would most time be spent typing code, or deciding what the right approach is?",
    "verifiability": "Is there a fast verifier (types, tests, linter, deterministic repro)?",
    "patterns": "Are there strong patterns already in the repo the AI can imitate?",
    "dependency_depth": "Does the solution require a single atomic change, or a chain of dependent changes?",
    "transform_distance": "How far is this from a canonical/stock solution? Do standard approaches break?",
    "search_burden": "How many plausible-but-wrong solution paths exist?",
    "edge_case_density": "How many subtle boundary conditions must be handled for full correctness?",
    "efficiency_pressure": "Do runtime/memory/latency bounds materially shape the solution?",
}


def _build_prompt(ci: ComplexityInput) -> str:
    """Build the LLM prompt for complexity assessment."""
    parts: List[str] = []

    parts.append("Assess the complexity of this coding task for a frontier AI model.")
    parts.append("")
    parts.append(COMPLEXITY_RUBRIC)
    parts.append("")

    parts.append("Score each of the following 10 factors from 0 (trivial) to 4 (frontier-stressing):")
    for f in ICS_FACTORS:
        parts.append(f"  - {f.upper()}: {_FACTOR_DESCRIPTIONS[f]}")
    parts.append("")

    parts.append("TASK:")
    parts.append(f"Problem: {ci.problem_statement}")
    parts.append("")

    if ci.constraints:
        parts.append("Constraints:")
        for c in ci.constraints:
            parts.append(f"  - {c}")
        parts.append("")

    if ci.cascade_steps:
        parts.append("Cascade steps:")
        for step in ci.cascade_steps:
            role = step.get("role", "unknown")
            desc = step.get("description", "")
            parts.append(f"  - {role}: {desc}")
        parts.append("")

    if ci.structural_constraints:
        parts.append("Structural constraints:")
        for sc in ci.structural_constraints:
            parts.append(f"  - {sc}")
        parts.append("")

    # Metadata
    metadata: List[str] = []
    if ci.language:
        metadata.append(f"Language: {ci.language}")
    if ci.files_affected is not None:
        metadata.append(f"Files affected: {ci.files_affected}")
    if ci.verification_method:
        metadata.append(f"Verification: {ci.verification_method}")
    if ci.codebase_description:
        metadata.append(f"Codebase: {ci.codebase_description}")
    if ci.acceptance_criteria:
        metadata.append(f"Acceptance criteria: {', '.join(ci.acceptance_criteria)}")

    if metadata:
        parts.append("Metadata:")
        for m in metadata:
            parts.append(f"  {m}")
        parts.append("")

    factor_json = ", ".join(f'"{f}": N' for f in ICS_FACTORS)
    parts.append(
        "Respond with JSON: "
        '{"factors": {' + factor_json + '}, '
        '"reasoning": "1-2 sentences"}'
    )

    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def assess_complexity(ci: ComplexityInput, model: Optional[str] = None) -> ComplexityResult:
    """Assess complexity, using LLM if available, falling back to heuristic.

    Args:
        ci: Structured complexity input.
        model: Model name for LLM-backed assessment. None or unavailable = heuristic only.

    Returns:
        ComplexityResult with overall rating, ICS score, factor breakdown, and confidence.
    """
    if model:
        cfg = LLMConfig.from_env(model=model)
        if cfg.available:
            try:
                prompt = _build_prompt(ci)
                result = cfg.call(
                    prompt, "",
                    caller="complexity",
                    purpose="assess_complexity",
                    json_mode=True,
                )
                if result and isinstance(result, dict) and "factors" in result:
                    factors = result["factors"]
                    # Validate factor values
                    valid = True
                    for f in ICS_FACTORS:
                        if f not in factors or factors[f] not in (0, 1, 2, 3, 4):
                            valid = False
                            break
                    if valid:
                        raw_score = sum(factors[f] for f in ICS_FACTORS)
                        ics_score = _raw_to_ics(raw_score)
                        proxy_factors, proxy_score = _derive_proxy(factors)
                        return ComplexityResult(
                            overall=_classify_score(ics_score),
                            ics_score=ics_score,
                            raw_score=raw_score,
                            factors={f: factors[f] for f in ICS_FACTORS},
                            proxy_score=proxy_score,
                            proxy_factors=proxy_factors,
                            reasoning=result.get("reasoning", ""),
                            confident=True,
                        )
            except Exception:
                pass

    # Fallback to heuristic
    return _heuristic_assess(ci)
