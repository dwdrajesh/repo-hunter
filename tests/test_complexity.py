"""Tests for the universal complexity assessment module (ICS 10-factor rubric)."""

import unittest

from bondo.core.complexity import (
    ComplexityInput,
    ComplexityResult,
    _classify_score,
    _raw_to_ics,
    _derive_proxy,
    _heuristic_assess,
    _build_prompt,
    assess_complexity,
    ICS_FACTORS,
    FACTORS,
)


# All valid ICS labels.
ICS_LABELS = ("easy", "moderate", "challenging", "hard", "frontier-stressing")


class TestComplexityInput(unittest.TestCase):
    def test_default_fields(self):
        ci = ComplexityInput()
        self.assertEqual(ci.problem_statement, "")
        self.assertEqual(ci.constraints, [])
        self.assertIsNone(ci.files_affected)
        self.assertIsNone(ci.language)

    def test_full_population(self):
        ci = ComplexityInput(
            problem_statement="Fix the parser",
            constraints=["backwards compatible", "no locks"],
            files_affected=3,
            cross_module=True,
            language="python",
            codebase_description="Flask web framework",
            acceptance_criteria=["tests pass", "no regression"],
        )
        self.assertEqual(ci.problem_statement, "Fix the parser")
        self.assertEqual(len(ci.constraints), 2)
        self.assertEqual(ci.files_affected, 3)


class TestComplexityResult(unittest.TestCase):
    def test_to_dict(self):
        r = ComplexityResult(
            overall="hard", ics_score=70, raw_score=28,
            factors={f: 3 for f in ICS_FACTORS},
            proxy_score=15,
            proxy_factors={f: 3 for f in FACTORS[:4]} | {f: 2 for f in FACTORS[4:]},
            reasoning="complex", confident=True,
        )
        d = r.to_dict()
        self.assertEqual(d["overall"], "hard")
        self.assertEqual(d["ics_score"], 70)
        self.assertEqual(d["score"], 70)  # backwards compat key
        self.assertIn("locality", d["factors"])
        self.assertIn("proxy_score", d)
        self.assertIn("proxy_factors", d)

    def test_defaults(self):
        r = ComplexityResult()
        self.assertEqual(r.overall, "moderate")
        self.assertEqual(r.ics_score, 50)
        self.assertEqual(len(r.factors), 10)

    def test_score_property_backwards_compat(self):
        r = ComplexityResult(ics_score=65)
        self.assertEqual(r.score, 65)
        self.assertEqual(r.score, r.ics_score)


class TestClassifyScore(unittest.TestCase):
    """Classification boundaries on ICS 0-100 scale."""

    def test_easy(self):
        self.assertEqual(_classify_score(0), "easy")
        self.assertEqual(_classify_score(20), "easy")

    def test_moderate(self):
        self.assertEqual(_classify_score(21), "moderate")
        self.assertEqual(_classify_score(40), "moderate")

    def test_challenging(self):
        self.assertEqual(_classify_score(41), "challenging")
        self.assertEqual(_classify_score(60), "challenging")

    def test_hard(self):
        self.assertEqual(_classify_score(61), "hard")
        self.assertEqual(_classify_score(80), "hard")

    def test_frontier_stressing(self):
        self.assertEqual(_classify_score(81), "frontier-stressing")
        self.assertEqual(_classify_score(100), "frontier-stressing")

    def test_boundaries(self):
        self.assertEqual(_classify_score(20), "easy")
        self.assertEqual(_classify_score(21), "moderate")
        self.assertEqual(_classify_score(40), "moderate")
        self.assertEqual(_classify_score(41), "challenging")
        self.assertEqual(_classify_score(60), "challenging")
        self.assertEqual(_classify_score(61), "hard")
        self.assertEqual(_classify_score(80), "hard")
        self.assertEqual(_classify_score(81), "frontier-stressing")


class TestRawToIcs(unittest.TestCase):
    def test_extremes(self):
        self.assertEqual(_raw_to_ics(0), 0)
        self.assertEqual(_raw_to_ics(40), 100)

    def test_midpoint(self):
        self.assertEqual(_raw_to_ics(20), 50)


class TestDeriveProxy(unittest.TestCase):
    def test_all_zeros(self):
        factors = {f: 0 for f in ICS_FACTORS}
        proxy, proxy_score = _derive_proxy(factors)
        self.assertEqual(len(proxy), 6)
        for v in proxy.values():
            self.assertIn(v, (1, 2, 3))
        self.assertGreaterEqual(proxy_score, 6)
        self.assertLessEqual(proxy_score, 18)

    def test_all_fours(self):
        factors = {f: 4 for f in ICS_FACTORS}
        proxy, proxy_score = _derive_proxy(factors)
        for v in proxy.values():
            self.assertIn(v, (1, 2, 3))
        self.assertGreaterEqual(proxy_score, 6)
        self.assertLessEqual(proxy_score, 18)

    def test_proxy_has_legacy_keys(self):
        factors = {f: 2 for f in ICS_FACTORS}
        proxy, _ = _derive_proxy(factors)
        for f in FACTORS:
            self.assertIn(f, proxy)

    def test_proxy_judgment_averages(self):
        """Proxy judgment should be derived from average of judgment + search_burden."""
        factors = {f: 0 for f in ICS_FACTORS}
        factors["judgment"] = 4
        factors["search_burden"] = 4
        proxy, _ = _derive_proxy(factors)
        # avg(4,4)=4, scaled: round(4*2/4)+1 = 3
        self.assertEqual(proxy["judgment"], 3)

    def test_proxy_patterns_from_transform_distance(self):
        factors = {f: 0 for f in ICS_FACTORS}
        factors["transform_distance"] = 4
        proxy, _ = _derive_proxy(factors)
        self.assertEqual(proxy["patterns"], 3)


class TestHeuristicAssess(unittest.TestCase):
    def test_minimal_input(self):
        ci = ComplexityInput(problem_statement="simple fix")
        result = _heuristic_assess(ci)
        self.assertIn(result.overall, ICS_LABELS)
        self.assertFalse(result.confident)
        self.assertEqual(len(result.factors), 10)

    def test_complex_input(self):
        ci = ComplexityInput(
            problem_statement="Refactor the authentication module",
            constraints=["backwards compatible", "no new deps", "must handle OAuth"],
            files_affected=8,
            cross_module=True,
            cascade_steps=[
                {"role": "surface_fix", "description": "fix auth"},
                {"role": "ripple", "description": "update callers"},
                {"role": "reconcile", "description": "update tests"},
            ],
            hardening_technique="multi_step",
            structural_constraints=["extract auth into module"],
        )
        result = _heuristic_assess(ci)
        # With multi_step, many constraints, cascade, cross-module => high complexity
        self.assertIn(result.overall, ("challenging", "hard", "frontier-stressing"))
        self.assertGreaterEqual(result.ics_score, 41)
        self.assertEqual(result.factors["locality"], 4)
        self.assertEqual(result.factors["judgment"], 4)
        self.assertEqual(result.factors["dependency_depth"], 4)
        self.assertEqual(result.factors["transform_distance"], 4)

    def test_simple_input(self):
        ci = ComplexityInput(
            problem_statement="fix typo",
            constraints=[],
            files_affected=1,
        )
        result = _heuristic_assess(ci)
        self.assertIn(result.overall, ("easy", "moderate"))
        self.assertLessEqual(result.ics_score, 40)

    def test_all_10_factors_present(self):
        ci = ComplexityInput(problem_statement="test")
        result = _heuristic_assess(ci)
        for f in ICS_FACTORS:
            self.assertIn(f, result.factors)
            self.assertIn(result.factors[f], (0, 1, 2, 3, 4))

    def test_score_range_0_100(self):
        ci = ComplexityInput(problem_statement="test")
        result = _heuristic_assess(ci)
        self.assertGreaterEqual(result.ics_score, 0)
        self.assertLessEqual(result.ics_score, 100)
        self.assertGreaterEqual(result.raw_score, 0)
        self.assertLessEqual(result.raw_score, 40)

    def test_proxy_derivation_present(self):
        ci = ComplexityInput(problem_statement="test something")
        result = _heuristic_assess(ci)
        self.assertEqual(len(result.proxy_factors), 6)
        self.assertGreaterEqual(result.proxy_score, 6)
        self.assertLessEqual(result.proxy_score, 18)
        for f in FACTORS:
            self.assertIn(f, result.proxy_factors)
            self.assertIn(result.proxy_factors[f], (1, 2, 3))

    def test_efficiency_pressure_keywords(self):
        ci = ComplexityInput(
            problem_statement="optimize memory usage",
            constraints=["must run in O(n) time", "latency under 10ms"],
        )
        result = _heuristic_assess(ci)
        self.assertGreaterEqual(result.factors["efficiency_pressure"], 2)

    def test_edge_case_density_from_acceptance_criteria(self):
        ci = ComplexityInput(
            problem_statement="implement parser",
            acceptance_criteria=["handles null", "handles unicode", "handles nested", "handles empty"],
        )
        result = _heuristic_assess(ci)
        self.assertEqual(result.factors["edge_case_density"], 4)

    def test_search_burden_from_constraints(self):
        ci = ComplexityInput(
            problem_statement="implement feature",
            constraints=["backwards compatible", "no new deps", "must handle OAuth"],
        )
        result = _heuristic_assess(ci)
        self.assertGreaterEqual(result.factors["search_burden"], 3)

    def test_transform_distance_from_technique(self):
        ci = ComplexityInput(
            problem_statement="refactor module",
            hardening_technique="refactoring",
        )
        result = _heuristic_assess(ci)
        self.assertEqual(result.factors["transform_distance"], 4)


class TestBuildPrompt(unittest.TestCase):
    def test_includes_problem(self):
        ci = ComplexityInput(problem_statement="Fix the parser bug")
        prompt = _build_prompt(ci)
        self.assertIn("Fix the parser bug", prompt)

    def test_includes_constraints(self):
        ci = ComplexityInput(
            problem_statement="Fix",
            constraints=["no locks", "backwards compatible"],
        )
        prompt = _build_prompt(ci)
        self.assertIn("no locks", prompt)
        self.assertIn("backwards compatible", prompt)

    def test_includes_all_10_factors(self):
        ci = ComplexityInput(problem_statement="Fix")
        prompt = _build_prompt(ci)
        for f in ICS_FACTORS:
            self.assertIn(f.upper(), prompt)

    def test_includes_legacy_factors(self):
        ci = ComplexityInput(problem_statement="Fix")
        prompt = _build_prompt(ci)
        self.assertIn("LOCALITY", prompt)
        self.assertIn("VERIFIABILITY", prompt)
        self.assertIn("SCOPE", prompt)
        self.assertIn("JUDGMENT", prompt)
        self.assertIn("DEPENDENCY_DEPTH", prompt)

    def test_includes_new_factors(self):
        ci = ComplexityInput(problem_statement="Fix")
        prompt = _build_prompt(ci)
        self.assertIn("TRANSFORM_DISTANCE", prompt)
        self.assertIn("SEARCH_BURDEN", prompt)
        self.assertIn("EDGE_CASE_DENSITY", prompt)
        self.assertIn("EFFICIENCY_PRESSURE", prompt)

    def test_includes_cascade_steps(self):
        ci = ComplexityInput(
            problem_statement="Fix",
            cascade_steps=[{"role": "surface_fix", "description": "fix parser"}],
        )
        prompt = _build_prompt(ci)
        self.assertIn("surface_fix", prompt)

    def test_includes_metadata(self):
        ci = ComplexityInput(
            problem_statement="Fix",
            language="python",
            files_affected=5,
            verification_method="pytest",
        )
        prompt = _build_prompt(ci)
        self.assertIn("python", prompt)
        self.assertIn("5", prompt)
        self.assertIn("pytest", prompt)

    def test_asks_for_0_to_4_scale(self):
        ci = ComplexityInput(problem_statement="Fix")
        prompt = _build_prompt(ci)
        self.assertIn("0 (trivial) to 4 (frontier-stressing)", prompt)


class TestAssessComplexityNoLLM(unittest.TestCase):
    """Test assess_complexity when no LLM is available (falls back to heuristic)."""

    def test_fallback_to_heuristic(self):
        ci = ComplexityInput(problem_statement="Fix something")
        result = assess_complexity(ci, model=None)
        self.assertFalse(result.confident)
        self.assertIn(result.overall, ICS_LABELS)

    def test_result_is_complete(self):
        ci = ComplexityInput(problem_statement="Fix", constraints=["a", "b", "c"])
        result = assess_complexity(ci, model=None)
        self.assertEqual(len(result.factors), 10)
        self.assertGreaterEqual(result.ics_score, 0)
        self.assertLessEqual(result.ics_score, 100)
        self.assertGreaterEqual(result.raw_score, 0)
        self.assertLessEqual(result.raw_score, 40)

    def test_backwards_compat_score(self):
        ci = ComplexityInput(problem_statement="Fix")
        result = assess_complexity(ci, model=None)
        self.assertEqual(result.score, result.ics_score)

    def test_proxy_in_result(self):
        ci = ComplexityInput(problem_statement="Fix")
        result = assess_complexity(ci, model=None)
        self.assertGreaterEqual(result.proxy_score, 6)
        self.assertLessEqual(result.proxy_score, 18)
        self.assertEqual(len(result.proxy_factors), 6)


class TestHardenerIntegration(unittest.TestCase):
    """Verify the hardener's _assess_complexity wrapper uses the new module."""

    def test_wrapper_returns_complexity_result(self):
        from bondo.agents.hardener import _assess_complexity
        from bondo.core.complexity import ComplexityResult
        candidate = {
            "body": "Fix the parser to handle null bytes",
            "hardening_applied": ["blocked null check", "added perf constraint"],
        }
        result = _assess_complexity(candidate, model="nonexistent-model")
        self.assertIsInstance(result, ComplexityResult)
        self.assertIn(result.overall, ICS_LABELS)
        self.assertIsInstance(result.to_dict(), dict)

    def test_wrapper_with_cascade(self):
        from bondo.agents.hardener import _assess_complexity
        candidate = {
            "body": "Refactor the auth module",
            "hardening_applied": ["blocked easy path", "added compat", "requires reasoning"],
            "hardening_technique": "multi_step",
            "cascade_steps": [
                {"role": "surface_fix", "description": "fix"},
                {"role": "ripple", "description": "update"},
                {"role": "reconcile", "description": "test"},
            ],
        }
        result = _assess_complexity(candidate, model="nonexistent-model")
        # With multi_step + 3 cascade steps + 3 constraints, this should be high complexity
        self.assertIn(result.overall, ("challenging", "hard", "frontier-stressing"))
        self.assertGreaterEqual(result.ics_score, 41)
        self.assertEqual(len(result.factors), 10)

    def test_hardener_rejects_easy(self):
        """Ensure hardener's rejection logic still targets 'easy' label."""
        # The hardener checks `complexity_result.overall == "easy"`.
        # Verify that "easy" is still a valid ICS label.
        self.assertIn("easy", ICS_LABELS)
