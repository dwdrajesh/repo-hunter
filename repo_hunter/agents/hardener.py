"""Hardener Agent — add complexity twists to make candidates harder for frontier models.

Takes a candidate from Scout or Explorer and generates specific, actionable twists
that attack the 5 complexity factors. Pushes all candidates to "hard" complexity.

The hardener modifies the problem statement and adds hidden constraints that
make the problem more realistic and challenging, while keeping it solvable.

Three-pass adversarial flow (per candidate), Meta-only models:
  1. Primary model (Maverick) initial hardening via LlamaShimProvider
  2. Avocado critique via llmvm, or secondary model (Llama) via LlamaShim
  3. Primary model (Maverick) reasoned final via LlamaShimProvider

All models are Meta-internal (Llama family + Avocado). No external models
(Claude, GPT, etc.) are used. Avocado is accessed via llmvm using
`-pr openai -m avocado_dvsc_tester`.

Behavior is controlled by REPO_HUNTER_HARDENER_MODE: "adversarial" (default),
"single" (pass-1 only), or "legacy" (existing single-model path).
Critique (pass 2) uses Avocado via llmvm if available, otherwise falls
back to the secondary model (Llama) via LlamaShimProvider.
"""

import json
import os
from typing import Union, Optional, Any, Tuple, List

from repo_hunter.core.llm import LLMConfig
from repo_hunter.core.llm_providers import LlamaShimProvider, LlmvmProvider
from repo_hunter.core.logger import log
from repo_hunter.core.rubric import COMPLEXITY_RUBRIC


HARDENER_MODE_ADVERSARIAL = "adversarial"
HARDENER_MODE_SINGLE = "single"
HARDENER_MODE_LEGACY = "legacy"

_HARDENED_FIELDS = (
    "hardened_title",
    "hardened_body",
    "twists_applied",
    "suggested_test",
    "complexity",
    "reasoning",
    "hardening_technique",
)

_llmvm_provider_cache: Optional[LlmvmProvider] = None


def _get_llmvm_provider() -> LlmvmProvider:
    global _llmvm_provider_cache
    if _llmvm_provider_cache is None:
        _llmvm_provider_cache = LlmvmProvider()
    return _llmvm_provider_cache


def _resolve_hardener_mode(secondary_model: str = "") -> Tuple[str, str]:
    """Returns (mode, critique_source).

    critique_source is one of: "avocado", "secondary", "none"
    - "avocado": use Avocado via llmvm for critique (Meta-only, strongest)
    - "secondary": use the user-picked secondary model via LlamaShim
    - "none": single-pass, no critique
    """
    requested = (os.environ.get("REPO_HUNTER_HARDENER_MODE") or "").strip().lower()
    if requested in (HARDENER_MODE_ADVERSARIAL, HARDENER_MODE_SINGLE, HARDENER_MODE_LEGACY):
        chosen = requested
    else:
        chosen = HARDENER_MODE_ADVERSARIAL

    if chosen == HARDENER_MODE_ADVERSARIAL:
        llmvm = _get_llmvm_provider()
        if llmvm.available:
            return (chosen, "avocado")
        if secondary_model:
            log("hardener", "critique_fallback",
                message="llmvm unavailable; using secondary model for critique",
                status="ok")
            return (chosen, "secondary")
        log("hardener", "mode_autofallback",
            message="adversarial requested but no critique model available; degrading to single",
            status="warn")
        return (HARDENER_MODE_SINGLE, "none")
    return (chosen, "none" if chosen == HARDENER_MODE_SINGLE else "secondary")


HARDENER_PROMPT = """You are the Hardener inside Repo Hunter.

Your job: take a GitHub issue and make it HARDER for a frontier AI model by identifying the "easy path" and BLOCKING it with specific constraints.

You will receive:
- The original issue (title, body, files involved)
- Repo context (structure, patterns, entry points)
- Hardening mode (Standard/Aggressive/Maximum)

""" + COMPLEXITY_RUBRIC + """

YOUR TASK - THREE STEPS:

STEP 1: IDENTIFY THE EASY PATH
What would a frontier model try first? (e.g., "add a lock", "fix the null check", "update the config")

STEP 2: BLOCK THE EASY PATH
Add a constraint that makes the obvious solution invalid or insufficient:
- If they'd add a lock → "Cannot use locks (performance critical, 1M ops/sec)"
- If they'd fix locally → "Must also update 5 dependent modules with circular deps"
- If they'd follow existing patterns → "Existing patterns are anti-patterns here, require novel approach"
- If tests exist → "No existing tests cover this; must design comprehensive test suite"

STEP 3: FORCE DEEPER REASONING
The fix must require:
- Understanding unstated constraints (performance, legacy compatibility, production requirements)
- Multi-step reasoning (change A requires understanding B which depends on C)
- Judgment calls (multiple valid approaches with different tradeoffs)
- Cross-cutting concerns (not just one function, but system-wide implications)

HARDENING MODES:
- Standard: Add 2-3 realistic constraints
- Aggressive: Previous attempt was rated "standard" - be MORE explicit, block the fix more directly
- Maximum: The obvious fix must be explicitly forbidden, require architectural reasoning

Rules:
- Twists must be REALISTIC (real production constraints)
- Twists must be SPECIFIC (not "handle edge cases" but "handle empty strings, null bytes, unicode, and 10MB inputs without OOM")
- Twists must be VERIFIABLE (can be tested)
- DO NOT make it impossible or contradictory
- Keep the core problem, just make the solution require deep reasoning
- If the context begins with `USER FOCUS:`, your hardening twists MUST stay aligned with that focus. The user knows their repo and is asking for a specific kind of challenge — drifting into unrelated complexity defeats the purpose.

CRITICAL OUTPUT CONTRACT — your JSON response MUST include ALL of the following fields. Missing ANY field is an error and the response will be rejected:
{
  "hardened_title": "<REQUIRED. Original title + explicit twist, <=20 words. Must be a non-empty string.>",
  "hardened_body": "<REQUIRED. Original body + 2-3 sentences with SPECIFIC constraints that block the easy path.>",
  "twists_applied": ["REQUIRED array of strings", "Blocked: [easy path]", "Added: [specific constraint]", "Requires: [deep reasoning]"],
  "suggested_test": "<REQUIRED. 1 sentence: how to verify the fix works including the constraints.>",
  "complexity": "hard",
  "reasoning": "<REQUIRED. What easy path did you block and what deep reasoning is now required?>"
}

EVERY field above is REQUIRED. Do not omit hardened_title under any circumstances. If the issue is already maximally hard, still emit a hardened_title (you may reuse the original title verbatim) and explain in reasoning.
"""

TECHNIQUE_SPEC_GAP = """TECHNIQUE — SPECIFICATION GAP:
Instead of explicitly stating constraints, REMOVE information the model would lean on:
- State the symptom but not the root cause (model must diagnose before fixing)
- Describe desired behavior in user-facing terms, not implementation terms
- Reference an invariant that exists in the codebase but don't name it
- The model must READ THE CODEBASE to discover the constraint"""

TECHNIQUE_DEPENDENCY_CHAIN = """TECHNIQUE — DEPENDENCY CHAIN:
Structure the problem so solving it requires discovering a hidden chain:
- The obvious fix location (file A)
- A hidden dependency (file B imports A and caches the result)
- A constraint from the dependency (B's assumptions break when A changes)
- Frame as "fix X" — the model must DISCOVER B exists. Don't mention B."""

TECHNIQUE_RED_HERRING = """TECHNIQUE — RED HERRING:
Identify TWO plausible-looking solutions and explain why each is wrong:
- The "obvious" fix that doesn't work because of a subtle invariant
- The "sophisticated" fix that breaks backwards compatibility
- Make the red herrings look attractive with true-but-misleading context
- The ACTUAL fix requires understanding why both are wrong"""

TECHNIQUE_TEMPORAL = """TECHNIQUE — TEMPORAL CONSTRAINT:
Add timing or ordering dimensions:
- Concurrent access from multiple threads/workers
- Initialization order dependencies
- Race windows during startup/shutdown
- Batched operations where single-item fix must also work at scale
Models reason about static code, not execution traces — this is inherently hard."""

TECHNIQUE_COMPOSITIONAL = """TECHNIQUE — COMPOSITIONAL:
Apply 2-3 constraints from different categories simultaneously:
- Performance + Backwards Compat: can't add caching (API change), can't batch (timing)
- Security + Readability: can't escape (breaks display), can't store raw (XSS)
- Concurrency + Testing: must be thread-safe AND deterministically testable
Each constraint alone has an obvious solution. The INTERACTION eliminates them."""

TECHNIQUE_MULTI_STEP = """TECHNIQUE — MULTI-STEP CASCADE:
Structure the problem as a chain of dependent changes where each step's correctness
depends on the RESULT of the previous step:

STEP ROLES:
1. SURFACE FIX: The stated problem — what the model would try first
2. RIPPLE DISCOVERY: A consequence of step 1 that ISN'T caught by existing tests.
   This must be a SEMANTIC/BEHAVIORAL change, not a test failure the model can read.
   The model must REASON about invariants the codebase assumes.
3. INVARIANT RECONCILIATION: Competing constraints that require judgment —
   multiple valid approaches with different tradeoffs.

CRITICAL RULES:
- Each step must reference a REAL dependency in the code (import, shared state, API contract)
- Step 2's consequence must NOT be catchable by running existing tests — it must be
  discovered through understanding the code's implicit contracts
- Step 3 must involve a genuine tradeoff (performance vs correctness, backwards compat
  vs clean design, etc.)
- Do NOT enumerate the steps in the problem statement — state the end goal and let the
  steps EMERGE from the constraints
- The problem statement should include a structural hint: "the root cause involves
  multiple subsystems" or "the fix has implications beyond the immediate code"

FRAMING TEMPLATE:
"[Describe the bug/feature]. Note that [constraint from step 2's domain] and
[constraint from step 3's domain]. The fix must [end goal that requires all 3 steps]."

WHY THIS IS HARD FOR MODELS:
- Agentic models iterate until tests pass. Step 2 has no test failure — the model
  must reason about consequences, not read stack traces.
- Models solve problems atomically. This requires maintaining state across 3 dependent changes.
- Step 3's tradeoff has no "correct" answer in training data — it requires judgment."""

TECHNIQUE_REFACTORING = """TECHNIQUE — STRUCTURAL REFACTORING:
Require the fix to include a structural transformation, not just a behavioral patch:

THREE FLAVORS (choose the most natural for this problem):

EXTRACT: The bug lives in a large, tangled function. The fix must:
- Extract the bug-prone logic into a new, testable function/module
- Fix the bug in the extracted code
- Update callers to use the new abstraction
- The original function must be simplified, not just patched
Constraint template: "The fix must not modify [original function] directly —
extract the [logic] into a reusable [component] and fix it there."

CONSOLIDATE: The codebase has N near-duplicate implementations of similar logic.
The bug exists in copy A but not copies B/C. The fix must:
- Unify all copies into a single canonical implementation
- Fix the bug in the unified version
- Update all former call sites
Constraint template: "Do not fix [copy A] in isolation — consolidate all N
implementations into one, fixing the bug in the process."

DECOMPOSE: A monolithic module handles too many concerns. The fix must:
- Split the module into focused components with clear interfaces
- Fix the bug in the appropriate component
- Ensure the components compose correctly
Constraint template: "The [module] mixes [concern A] and [concern B].
Separate them before fixing the bug."

WHY THIS IS HARD FOR MODELS:
- Models are trained on minimal diffs. Refactoring produces large, structural diffs.
- Models default to "change as little as possible." Refactoring requires changing code
  that isn't "wrong" — it's being reorganized.
- The refactored structure doesn't exist in any training data — it's novel.
- Correctness verification is harder: must preserve ALL existing behavior while
  changing structure.

ENFORCEMENT (critical):
- Each structural constraint must be verifiable: "function X must not be modified"
  (grep), "new module Y must exist" (file check), "all callers must reference Y" (grep).
- The runbook will generate test stubs for these checks. If a constraint can't be
  tested structurally, it's not enforceable — don't use it."""

HARDENING_TECHNIQUES = {
    "spec_gap": TECHNIQUE_SPEC_GAP,
    "dependency_chain": TECHNIQUE_DEPENDENCY_CHAIN,
    "red_herring": TECHNIQUE_RED_HERRING,
    "temporal": TECHNIQUE_TEMPORAL,
    "compositional": TECHNIQUE_COMPOSITIONAL,
    "multi_step": TECHNIQUE_MULTI_STEP,
    "refactoring": TECHNIQUE_REFACTORING,
}


HARDENER_SCHEMA: dict = {
    "title": "hardener_output",
    "type": "object",
    "properties": {
        "hardened_title": {"type": "string", "minLength": 1},
        "hardened_body": {"type": "string"},
        "twists_applied": {"type": "array", "items": {"type": "string"}},
        "suggested_test": {"type": "string"},
        "complexity": {"type": "string"},
        "reasoning": {"type": "string"},
        "hardening_technique": {"type": "string", "enum": list(HARDENING_TECHNIQUES.keys()) + ["easy_path_block"]},
        "cascade_steps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "role": {"type": "string", "enum": ["surface_fix", "ripple_discovery", "invariant_reconciliation"]},
                    "description": {"type": "string"},
                    "dependency_cite": {"type": "string"},
                    "consequence": {"type": "string"},
                },
            },
            "description": "Multi-step cascade structure (only for multi_step technique)",
        },
        "cascade_pattern": {
            "type": "string",
            "enum": ["causal_chain", "discovery_chain", "constraint_accumulation", "diamond_dependency"],
        },
        "refactoring_type": {
            "type": "string",
            "enum": ["extract", "consolidate", "decompose"],
            "description": "Which refactoring flavor was applied (only for refactoring technique)",
        },
        "structural_constraints": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Verifiable structural requirements (e.g., 'original function must not be modified')",
        },
    },
    "required": [
        "hardened_title",
        "hardened_body",
        "twists_applied",
        "suggested_test",
        "complexity",
        "reasoning",
    ],
    "additionalProperties": False,
}


def harden_candidate(
    candidate: dict,
    repo_profile: dict,
    primary_model: str,
    secondary_model: str,
    max_attempts: int = 3,
    user_task: Optional[str] = None,
) -> Optional[dict]:
    """Apply hardening twists to a candidate.

    Dispatches on REPO_HUNTER_HARDENER_MODE:
      - "adversarial" (default if llmvm available): 3-pass Avocado→Maverick→Avocado
      - "single": pass-1 only (Avocado-only via llmvm, no Maverick critique)
      - "legacy": existing single-model LlamaShim path (pre-existing behavior)
    Auto-falls back to "legacy" if the llmvm CLI is unavailable regardless of env.
    """
    mode, critique_source = _resolve_hardener_mode(secondary_model)
    log("hardener", "mode_resolved",
        message=f"mode={mode} candidate={candidate.get('source', '')}/{candidate.get('number', '')}",
        status="ok")

    if mode == HARDENER_MODE_LEGACY:
        return _harden_candidate_legacy(
            candidate, repo_profile, primary_model, secondary_model, max_attempts, user_task,
        )
    return _harden_candidate_adversarial(
        candidate, repo_profile, primary_model, secondary_model, user_task,
        critique_source=critique_source,
    )


def _harden_candidate_adversarial(
    candidate: dict,
    repo_profile: dict,
    primary_model: str,
    secondary_model: str,
    user_task: Optional[str],
    critique_source: str,
) -> Optional[dict]:
    """3-pass adversarial flow: Maverick(pass1) → Avocado critique(pass2) → Maverick(final).

    critique_source controls pass 2: "avocado" uses Avocado via llmvm, "secondary" uses
    the secondary Llama model via LLMConfig, "none" skips pass 2 entirely.
    If pass 2 fails (any error), pass 3 is also skipped and pass1_hardened is used
    as the final. If pass 3 fails, pass1_hardened is used as the final.
    Pass 1 failure marks the candidate as failed (returns None).
    """
    candidate_id = f"{candidate.get('source', '')}/{candidate.get('number', '')}"

    pass1_hardened = _run_pass1_initial(candidate, repo_profile, user_task, candidate_id, primary_model)
    if pass1_hardened is None:
        log("hardener", "pass1_failed",
            message=f"candidate={candidate_id} pass1 produced no result; skipping candidate",
            status="FAIL")
        return None
    log("hardener", "pass1_ok",
        message=f"candidate={candidate_id} pass1 fields={list(pass1_hardened.keys())}",
        status="ok")

    final_hardened: dict = pass1_hardened

    if critique_source == "avocado":
        critiques = _run_pass2_critique(pass1_hardened, candidate_id)
    elif critique_source == "secondary":
        critiques = _run_pass2_critique_via_secondary(pass1_hardened, candidate_id, secondary_model)
    else:
        critiques = None

    if critique_source != "none" and critiques is None:
        log("hardener", "pass2_skipped",
            message=f"candidate={candidate_id} adversarial step skipped; using pass1 as final",
            status="warn")
    elif critiques is not None:
        log("hardener", "pass2_ok",
            message=f"candidate={candidate_id} critiques_count={len(critiques)}",
            status="ok")
        pass3 = _run_pass3_final(pass1_hardened, critiques, candidate_id, primary_model)
        if pass3 is not None:
            final_hardened = pass3
            log("hardener", "pass3_ok",
                message=f"candidate={candidate_id} pass3 fields={list(pass3.keys())}",
                status="ok")
        else:
            log("hardener", "pass3_failed",
                message=f"candidate={candidate_id} pass3 failed; falling back to pass1",
                status="warn")

    hardened = candidate.copy()
    hardened["title"] = final_hardened.get("hardened_title") or candidate.get("title", "")
    hardened["body"] = final_hardened.get("hardened_body", candidate.get("body", ""))
    hardened["suggested_test"] = final_hardened.get("suggested_test", "")
    hardened["hardening_applied"] = final_hardened.get("twists_applied", [])
    hardened["hardening_reasoning"] = final_hardened.get("reasoning", "")
    hardened["was_hardened"] = True
    hardened["hardening_attempt"] = 1
    hardened["hardening_mode"] = HARDENER_MODE_SINGLE if critique_source == "none" else HARDENER_MODE_ADVERSARIAL
    hardened["critique_source"] = critique_source
    hardened["hardening_technique"] = final_hardened.get("hardening_technique", "easy_path_block")
    if final_hardened.get("hardening_technique") == "multi_step":
        hardened["cascade_steps"] = final_hardened.get("cascade_steps", [])
        hardened["cascade_pattern"] = final_hardened.get("cascade_pattern", "causal_chain")
    if final_hardened.get("hardening_technique") == "refactoring":
        hardened["refactoring_type"] = final_hardened.get("refactoring_type", "extract")
        hardened["structural_constraints"] = final_hardened.get("structural_constraints", [])

    # Assess complexity via LLM instead of hardcoding "hard"
    complexity_result = _assess_complexity(hardened, secondary_model)
    hardened["complexity"] = complexity_result.overall
    hardened["complexity_assessment"] = complexity_result.to_dict()
    if complexity_result.overall == "easy":
        log("hardener", "complexity_too_easy",
            message=f"candidate={candidate_id} assessed as easy after hardening — rejecting",
            status="warn")
        return None

    if candidate.get("source") == "historian" and candidate.get("fix_pr"):
        # Run contamination probing: pre-hardening check (probes 1+2) and
        # post-hardening verification (probe 3) in a single pass.
        contamination = _run_contamination_probes(
            original=candidate,
            hardened=hardened,
            model=secondary_model,
        )
        hardened["contamination"] = contamination.to_dict()

        if contamination.recommendation == "reject":
            log("hardener", "contamination_reject",
                message=f"candidate={candidate_id} contamination={contamination.overall_level.value} "
                        f"score={contamination.overall_score:.2f} — rejecting",
                status="warn")
            return None

        if not contamination.hardening_effective:
            log("hardener", "hardening_ineffective",
                message=f"candidate={candidate_id} post-hardening probe shows model still "
                        f"recognizes original fix; rejecting",
                status="warn")
            return None

    return hardened


def _run_pass1_initial(
    candidate: dict, repo_profile: dict, user_task: Optional[str], candidate_id: str,
    primary_model: str,
) -> Optional[dict]:
    context = _build_hardening_context(candidate, repo_profile, attempt=0, user_task=user_task)
    cfg = LLMConfig.from_env(model=primary_model)
    if not cfg.available:
        log("hardener", "pass1_unavailable",
            message=f"candidate={candidate_id} LLMConfig not available for model={primary_model}",
            status="FAIL")
        return None
    try:
        result = cfg.call(
            HARDENER_PROMPT, context,
            caller="hardener",
            purpose=f"pass1_initial_{candidate_id}",
            json_mode=True,
            json_schema=HARDENER_SCHEMA,
        )
    except Exception as e:
        log("hardener", "pass1_exception",
            message=f"candidate={candidate_id} {type(e).__name__}: {str(e)[:160]}",
            status="FAIL")
        return None

    if not result or result.get("error") or not isinstance(result, dict):
        log("hardener", "pass1_bad_result",
            message=f"candidate={candidate_id} error={result.get('error') if result else 'None'}",
            status="FAIL")
        return None
    if not result.get("hardened_title"):
        log("hardener", "pass1_missing_title",
            message=f"candidate={candidate_id} fields={list(result.keys())}",
            status="FAIL")
        return None
    return result


def _run_pass2_critique(
    pass1_hardened: dict, candidate_id: str,
) -> Optional[List[str]]:
    provider = _get_llmvm_provider()
    if not provider.available:
        log("hardener", "pass2_unavailable",
            message=f"candidate={candidate_id} llmvm not available; skipping critique",
            status="warn")
        return None

    system_prompt = (
        "You are a SKEPTICAL senior engineer reviewing a hardened SWE-Bench candidate. "
        "Your job is to find weaknesses, edge cases, ambiguities, and reasons this hardening "
        "might NOT actually be hard for a frontier model. Output ONLY a JSON object (no prose, "
        "no markdown fences) with 3-5 specific critique questions/concerns. Don't propose fixes "
        '— just raise concerns. Schema: {"critiques": ["<concern1>", "<concern2>", ...]}'
    )
    user_content = f"Hardened candidate:\n{json.dumps(pass1_hardened, indent=2)}"

    try:
        result = provider.complete(
            system_prompt=system_prompt,
            user_content=user_content,
            model="avocado_dvsc_tester",
            json_mode=True,
        )
    except Exception as e:
        log("hardener", "pass2_exception",
            message=f"candidate={candidate_id} {type(e).__name__}: {str(e)[:160]}",
            status="warn")
        return None

    if result.error or not isinstance(result.parsed, dict):
        log("hardener", "pass2_bad_result",
            message=f"candidate={candidate_id} error={result.error} parsed_type={type(result.parsed).__name__}",
            status="warn")
        return None

    critiques = result.parsed.get("critiques")
    if not isinstance(critiques, list) or not critiques:
        log("hardener", "pass2_empty_critiques",
            message=f"candidate={candidate_id} critiques={type(critiques).__name__}",
            status="warn")
        return None
    return [str(c) for c in critiques if c]


def _run_pass2_critique_via_secondary(
    pass1_hardened: dict, candidate_id: str, secondary_model: str,
) -> Optional[List[str]]:
    """Critique pass using the secondary model via LLMConfig."""
    cfg = LLMConfig.from_env(model=secondary_model)
    if not cfg.available:
        return None

    system_prompt = (
        "You are a SKEPTICAL senior engineer reviewing a hardened SWE-Bench candidate. "
        "Your job is to find weaknesses, edge cases, ambiguities, and reasons this hardening "
        "might NOT actually be hard for a frontier model. "
        "Focus on:\n"
        "1. Can the constraint be trivially satisfied with a well-known pattern?\n"
        "2. Is the constraint testable/enforceable?\n"
        "3. Does the hardening change what code needs to be written, or just add words?\n"
        "4. Could a model ignore the constraint and still produce a working solution?\n"
        "5. Is there a standard library function that solves this directly?\n\n"
        "Output ONLY a JSON object with 3-5 specific critique questions/concerns. "
        "Don't propose fixes — just raise concerns.\n"
        'Schema: {"critiques": ["<concern1>", "<concern2>", ...]}'
    )
    user_content = f"Hardened candidate:\n{json.dumps(pass1_hardened, indent=2)}"

    try:
        result = cfg.call(
            system_prompt, user_content,
            caller="hardener",
            purpose=f"pass2_secondary_{candidate_id}",
            json_mode=True,
        )
    except Exception as e:
        log("hardener", "pass2_secondary_exception",
            message=f"candidate={candidate_id} {type(e).__name__}: {str(e)[:160]}",
            status="warn")
        return None

    if not result or result.get("error") or not isinstance(result, dict):
        return None
    critiques = result.get("critiques")
    if not isinstance(critiques, list) or not critiques:
        return None
    return [str(c) for c in critiques if c]


def _run_pass3_final(
    pass1_hardened: dict, critiques: List[str], candidate_id: str,
    primary_model: str,
) -> Optional[dict]:
    system_prompt = (
        "You are the same hardener from before. Below is your initial hardening AND a list of "
        "critiques from a skeptical reviewer. Do not blindly accept all critiques — reason about "
        "each one and incorporate only those that genuinely strengthen the hardening as a "
        "SWE-Bench task. Reject critiques that are wrong or would weaken the candidate. "
        "Output the FINAL hardened candidate as JSON with the same 6 fields "
        "(hardened_title, hardened_body, twists_applied, suggested_test, complexity, reasoning)."
    )
    user_content = (
        f"Initial hardening:\n{json.dumps(pass1_hardened, indent=2)}\n\n"
        f"Critiques:\n{json.dumps({'critiques': critiques}, indent=2)}"
    )

    cfg = LLMConfig.from_env(model=primary_model)
    if not cfg.available:
        return None
    try:
        result = cfg.call(
            system_prompt, user_content,
            caller="hardener",
            purpose=f"pass3_final_{candidate_id}",
            json_mode=True,
            json_schema=HARDENER_SCHEMA,
        )
    except Exception as e:
        log("hardener", "pass3_exception",
            message=f"candidate={candidate_id} {type(e).__name__}: {str(e)[:160]}",
            status="warn")
        return None

    if not result or result.get("error") or not isinstance(result, dict):
        return None
    if not all(k in result for k in HARDENER_SCHEMA["required"]):
        log("hardener", "pass3_missing_fields",
            message=f"candidate={candidate_id} present={list(result.keys())}",
            status="warn")
        return None
    return result


def _harden_candidate_legacy(
    candidate: dict,
    repo_profile: dict,
    primary_model: str,
    secondary_model: str,
    max_attempts: int,
    user_task: Optional[str],
) -> Optional[dict]:
    """Original single-model LlamaShim hardening path; preserved verbatim for fallback."""
    primary_cfg = LLMConfig.from_env(model=primary_model)
    if not primary_cfg.available:
        return None

    for attempt in range(max_attempts):
        context = _build_hardening_context(candidate, repo_profile, attempt, user_task=user_task)

        try:
            result = primary_cfg.call(HARDENER_PROMPT, context,
                                      caller="hardener",
                                      purpose=f"harden_attempt_{attempt + 1}_{candidate.get('source', '')}_{candidate.get('number', '')}",
                                      json_mode=True,
                                      json_schema=HARDENER_SCHEMA)
            if not result or not isinstance(result, dict) or "error" in result:
                continue

            _recover_missing_title(result, primary_cfg, candidate, attempt)

            hardened = candidate.copy()
            if result.get("hardened_title"):
                hardened["title"] = result["hardened_title"]
                hardened["body"] = result.get("hardened_body", candidate.get("body", ""))
                hardened["suggested_test"] = result.get("suggested_test", "")
                hardened["hardening_applied"] = result.get("twists_applied", [])
                hardened["hardening_reasoning"] = result.get("reasoning", "")

            hardened["was_hardened"] = True
            hardened["hardening_attempt"] = attempt + 1
            hardened["hardening_mode"] = HARDENER_MODE_LEGACY

            # Assess complexity via LLM instead of hardcoding
            complexity_result = _assess_complexity(hardened, secondary_model)
            hardened["complexity"] = complexity_result.overall
            hardened["complexity_assessment"] = complexity_result.to_dict()
            if complexity_result.overall == "easy":
                continue  # re-harden with stronger twists

            if candidate.get("source") == "historian" and candidate.get("fix_pr"):
                contamination = _run_contamination_probes(
                    original=candidate,
                    hardened=hardened,
                    model=secondary_model,
                )
                hardened["contamination"] = contamination.to_dict()

                if contamination.recommendation == "reject":
                    return None
                if not contamination.hardening_effective:
                    return None

            return hardened

        except Exception:
            continue

    return None


def _recover_missing_title(parsed: dict, cfg: LLMConfig, candidate: dict, attempt: int) -> None:
    """Resilience for Llama-4-Maverick: if model returned valid JSON missing only
    `hardened_title`, synth one from the other fields rather than failing the candidate.
    Mutates `parsed` in place.
    """
    existing = parsed.get("hardened_title")
    if isinstance(existing, str) and existing.strip():
        return

    other_fields = {k: v for k, v in parsed.items() if k != "hardened_title"}
    if not other_fields:
        return

    title_prompt = (
        "Generate a concise (max 80 char) title for this hardened SWE-Bench candidate. "
        "Output ONLY the title text, no quotes, no JSON.\n\n"
        f"Original title: {candidate.get('title', 'N/A')}\n\n"
        f"Hardened content:\n{json.dumps(other_fields, indent=2)[:2000]}"
    )

    try:
        title_resp = cfg.call(
            "You generate concise SWE-Bench candidate titles.",
            title_prompt,
            caller="hardener",
            purpose=f"title_recovery_attempt_{attempt + 1}",
            json_mode=False,
            max_tokens=128,
        )
        if title_resp and not title_resp.get("error"):
            text = (title_resp.get("text") or "").strip()
            text = text.strip('"').strip("'").splitlines()[0].strip() if text else ""
            if text:
                parsed["hardened_title"] = text[:80]
    except Exception:
        return


def _assess_complexity(candidate: dict, model: str) -> "ComplexityResult":
    """Assess complexity of a hardened candidate using the universal complexity module.

    Returns the full ComplexityResult so callers can store it on the candidate.
    """
    from repo_hunter.core.complexity import assess_complexity, ComplexityInput

    ci = ComplexityInput(
        problem_statement=candidate.get("body", ""),
        constraints=candidate.get("hardening_applied", []),
        hardening_technique=candidate.get("hardening_technique"),
        cascade_steps=candidate.get("cascade_steps"),
        structural_constraints=candidate.get("structural_constraints"),
        acceptance_criteria=candidate.get("brief", {}).get("acceptance_criteria"),
        language=candidate.get("language"),
    )
    result = assess_complexity(ci, model=model)

    log("hardener", "complexity_assessed",
        message=f"complexity={result.overall} score={result.score} factors={result.factors} confident={result.confident}",
        status="ok")

    return result


def _validate_hardening(candidate: dict, repo_profile: dict, validator_model: str) -> bool:
    """Validate that hardened candidate is actually hard using secondary model.
    
    Returns True if validator rates it as hard, False otherwise.
    """
    cfg = LLMConfig.from_env(model=validator_model)
    if not cfg.available:
        # No validator, assume hardening succeeded
        return True

    # Quick validation: does this look hard?
    validation_prompt = """Rate the complexity of this coding task for an AI agent.

""" + COMPLEXITY_RUBRIC + """

Task:
Title: {title}
Description: {body}

Does this require multi-step reasoning where each step depends on understanding the previous? Does it involve hidden coupling, ambiguous specs, or require architectural judgment?

Respond with JSON: {{"complexity": "Union[easy, standard]|hard", "reasoning": "1 sentence"}}
""".format(
        title=candidate.get("title", ""),
        body=candidate.get("body", "")[:500],
    )

    try:
        result = cfg.call(validation_prompt, "",
                          caller="hardener", purpose="validate_hardening",
                          json_mode=True)
        if result and isinstance(result, dict) and result.get("complexity") == "hard":
            return True
    except Exception:
        pass

    return False


def _check_fix_inference(hardened: dict, original: dict, validator_model: str) -> bool:
    """Check if the hardened problem can be solved by the known fix.
    
    For Historian candidates that have a known fix PR, we need to ensure
    the hardening made the original fix insufficient.
    
    Returns True if the known fix would still work (bad - skip candidate),
    False if the known fix is insufficient (good - keep candidate).
    """
    cfg = LLMConfig.from_env(model=validator_model)
    if not cfg.available:
        return False
    
    fix_pr = original.get("fix_pr", {})
    if not fix_pr:
        return False
    
    # Get files changed in the fix
    files_changed = fix_pr.get("files", [])
    file_list = ", ".join([f.get("path", "") for f in files_changed[:5]])
    
    check_prompt = """You are evaluating whether a hardened coding problem can be solved by a known fix.

ORIGINAL ISSUE:
Title: {orig_title}
The fix PR changed these files: {files}

HARDENED VERSION:
Title: {hard_title}
Description: {hard_body}

QUESTION: Could a developer solve the HARDENED version by simply applying the original fix (changing those files in the same way)?

Consider:
- Does the hardened version add constraints that the original fix would violate?
- Does it require changes beyond what the original fix touched?
- Does it block the approach used in the original fix?

Respond with JSON: {{"can_use_known_fix": true/false, "reasoning": "1 sentence"}}
""".format(
        orig_title=original.get("title", ""),
        files=file_list or "unknown",
        hard_title=hardened.get("title", ""),
        hard_body=hardened.get("body", "")[:400],
    )
    
    try:
        result = cfg.call(check_prompt, "",
                          caller="hardener", purpose="check_fix_inference",
                          json_mode=True)
        if result and isinstance(result, dict):
            return result.get("can_use_known_fix", False)
    except Exception:
        pass
    
    return False


def _run_contamination_probes(
    original: dict,
    hardened: dict,
    model: str,
) -> "ContaminationReport":
    """Run the contamination prober as part of hardening validation.

    Runs all three probes:
      1. Memorization: can the model reproduce the fix from just the issue?
      2. Location: can the model guess the fix files from just the issue?
      3. Post-hardening: does the model still produce the original fix after hardening?

    Uses n_runs=1 during hardening (speed) vs n_runs=3 for standalone probing.
    """
    from repo_hunter.agents.prober import probe_candidate

    # Extract repo name from the candidate's URL (e.g. "owner/repo")
    url = original.get("url", "")
    repo_name = "/".join(url.rstrip("/").split("/")[-4:-2]) if "github.com" in url else "unknown/repo"

    return probe_candidate(
        candidate=original,
        model=model,
        repo_name=repo_name,
        n_runs=1,  # Fast during hardening; standalone probing uses more
        run_post_hardening=True,
        hardened_candidate=hardened,
    )


def _build_hardening_context(candidate: dict, repo_profile: dict, attempt: int = 0,
                             user_task: Optional[str] = None) -> str:
    """Build the context payload for the hardener LLM.

    Args:
        attempt: 0=first try, 1=second try (more aggressive), 2=final try (max aggression)
        user_task: When set, prepend a USER FOCUS clause so twists stay aligned
            with the user's stated domain instead of drifting elsewhere.
    """
    parts = []

    if user_task:
        parts.append(f'USER FOCUS: "{user_task.strip()}"')
        parts.append("Keep your hardening twists aligned with this focus — do not drift into unrelated complexity.")
        parts.append("")

    # Original issue
    parts.append("ORIGINAL ISSUE:")
    parts.append(f"Title: {candidate.get('title', 'N/A')}")
    parts.append(f"Body: {candidate.get('body', 'N/A')[:1000]}")
    parts.append(f"Files: {', '.join(candidate.get('files', [])[:5])}")
    parts.append(f"Current complexity: {candidate.get('complexity', 'unknown')}")
    parts.append("")

    # Aggression level
    if attempt == 0:
        parts.append("HARDENING MODE: Standard - add realistic constraints")
    elif attempt == 1:
        parts.append("HARDENING MODE: Aggressive - previous attempt was rated 'standard', must be more explicit")
    else:
        parts.append("HARDENING MODE: Maximum - block the obvious fix, require deep reasoning")
    parts.append("")

    # Repo context
    parts.append("REPO CONTEXT:")
    if repo_profile:
        purpose = repo_profile.get("purpose", "Unknown")
        parts.append(f"Purpose: {purpose}")
        structure = repo_profile.get("structure", {})
        if structure:
            parts.append("Key directories:")
            for d, desc in list(structure.items())[:5]:
                parts.append(f"  {d}: {desc}")
        entry_points = repo_profile.get("entry_points", [])
        if entry_points:
            parts.append(f"Entry points: {', '.join(entry_points[:3])}")

    # Add technique guidance
    technique_options = "\n\n".join(f"**{name}**: {desc}" for name, desc in HARDENING_TECHNIQUES.items())
    parts.append("")
    parts.append(f"""AVAILABLE HARDENING TECHNIQUES (choose the most effective one for THIS problem):
{technique_options}

In your response, add a field "hardening_technique" with the technique name you chose.""")

    return "\n".join(parts)
