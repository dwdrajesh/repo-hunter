"""AI Difficulty Rubric — shared framework for evaluating how hard a task is for an AI coding agent.

Based on the ICS (Item Complexity Scale): 10 factors, each scored 0-4.
Raw score 0-40 scaled to ICS 0-100.

Used by Scout (GitHub issues) and Explorer (code analysis) to rate complexity consistently.
"""

COMPLEXITY_RUBRIC = """
COMPLEXITY ASSESSMENT — Rate how hard this would be for an AI coding agent to implement.

Use these 10 ICS factors (each 0-4):

1. LOCALITY: Can the AI solve this from code-local evidence, or does it need unstated domain knowledge?
2. SCOPE: Does correctness depend on a single function, or on interactions across files/layers?
3. JUDGMENT: Would most time be spent typing code, or deciding what the right approach is?
4. VERIFIABILITY: Is there a fast verifier (types, tests, linter, deterministic repro)?
5. PATTERNS: Are there strong patterns already in the repo the AI can imitate?
6. DEPENDENCY_DEPTH: Does the solution require a single atomic change, or a chain of dependent changes?
7. TRANSFORM_DISTANCE: How far is this from a canonical/stock solution? Do standard approaches break?
8. SEARCH_BURDEN: How many plausible-but-wrong solution paths exist?
9. EDGE_CASE_DENSITY: How many subtle boundary conditions must be handled for full correctness?
10. EFFICIENCY_PRESSURE: Do runtime/memory/latency bounds materially shape the solution?

Scale per factor:
- 0: Trivial — no meaningful contribution to difficulty
- 1: Low — minor consideration
- 2: Moderate — standard professional challenge
- 3: High — requires significant expertise or care
- 4: Frontier-stressing — at the limit of current AI capabilities

ICS score = round(raw_sum * 100 / 40), classified as:
- 0-20: easy — Mostly local, verifiable, patterned, isolated, typing-heavy.
- 21-40: moderate — Cross-file consistency needed, some judgment, but architecture constrains the solution space.
- 41-60: challenging — Multiple interacting concerns, significant judgment, partial feedback.
- 61-80: hard — Missing information, delayed feedback, multiple valid approaches, correctness broader than the code.
- 81-100: frontier-stressing — Combines multiple hard dimensions; at the edge of reliable AI performance.

Respond with:
- Factor scores for all 10 items (0-4 each)
- "reasoning": 1-2 sentences explaining which factors drive the rating
"""
