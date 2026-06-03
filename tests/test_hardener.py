"""Tests for the hardener agent."""

import unittest
from unittest.mock import patch, MagicMock

from bondo.agents.hardener import harden_candidate, _build_hardening_context


class TestBuildHardeningContext(unittest.TestCase):
    def test_includes_issue_details(self):
        candidate = {
            "title": "Bug in URL parser",
            "body": "URLs with unicode fail",
            "files": ["src/parser.py", "tests/test_parser.py"],
            "complexity": "standard",
        }
        profile = {
            "purpose": "URL parsing library",
            "structure": {"src/": "Core code", "tests/": "Tests"},
            "entry_points": ["parse_url"],
        }
        context = _build_hardening_context(candidate, profile)
        self.assertIn("Bug in URL parser", context)
        self.assertIn("src/parser.py", context)
        self.assertIn("URL parsing library", context)

    def test_handles_missing_fields(self):
        candidate = {"title": "Test"}
        profile = {}
        context = _build_hardening_context(candidate, profile)
        self.assertIn("Test", context)
        # Should not crash on missing fields


class TestHardenCandidate(unittest.TestCase):
    @patch("bondo.core.complexity.LLMConfig")
    @patch("bondo.agents.hardener.LLMConfig")
    def test_bumps_complexity_to_hard(self, mock_llm_class, mock_complexity_llm_class):
        # Primary model for hardening
        mock_primary = MagicMock()
        mock_primary.available = True
        mock_primary.call.return_value = {
            "hardened_title": "Bug in URL parser under concurrent load",
            "hardened_body": "URLs with unicode fail. Must handle concurrent access.",
            "twists_applied": ["Added concurrency requirement"],
            "suggested_test": "Test concurrent URL parsing",
            "complexity": "hard",
            "reasoning": "Added concurrency and edge cases",
        }

        # Secondary model for validation (hardener LLMConfig)
        mock_secondary = MagicMock()
        mock_secondary.available = True
        mock_secondary.call.return_value = {"complexity": "hard", "reasoning": "Complex"}

        def mock_from_env(model=None):
            if "primary" in str(model).lower() or model == "primary-model":
                return mock_primary
            return mock_secondary

        mock_llm_class.from_env.side_effect = mock_from_env

        # Complexity module LLMConfig mock — returns factor-level scoring
        mock_complexity_cfg = MagicMock()
        mock_complexity_cfg.available = True
        # 10 ICS factors 0-4. Sum=28, ICS=round(28*100/40)=70 => "hard"
        mock_complexity_cfg.call.return_value = {
            "factors": {"locality": 3, "scope": 3, "judgment": 3,
                        "verifiability": 3, "patterns": 3, "dependency_depth": 3,
                        "transform_distance": 3, "search_burden": 3,
                        "edge_case_density": 2, "efficiency_pressure": 2},
            "reasoning": "Complex multi-step problem",
        }
        mock_complexity_llm_class.from_env.return_value = mock_complexity_cfg

        candidate = {
            "title": "Bug in URL parser",
            "body": "URLs with unicode fail",
            "complexity": "standard",
            "source": "scout",
        }
        profile = {"purpose": "Parser"}

        result = harden_candidate(candidate, profile, "primary-model", "secondary-model")

        self.assertIsNotNone(result)
        self.assertEqual(result["complexity"], "hard")
        self.assertTrue(result.get("was_hardened"))
        self.assertIn("concurrent", result["title"].lower())

    @patch("bondo.agents.hardener.LLMConfig")
    def test_no_llm_returns_none(self, mock_llm_class):
        mock_llm = MagicMock()
        mock_llm.available = False
        mock_llm_class.from_env.return_value = mock_llm

        candidate = {"title": "Test", "complexity": "easy"}
        profile = {}

        result = harden_candidate(candidate, profile, "primary", "secondary")

        self.assertIsNone(result)

    @patch("bondo.agents.hardener.LLMConfig")
    def test_handles_llm_error(self, mock_llm_class):
        mock_llm = MagicMock()
        mock_llm.available = True
        mock_llm.call.side_effect = Exception("API error")
        mock_llm_class.from_env.return_value = mock_llm

        candidate = {"title": "Test", "complexity": "standard"}
        profile = {}

        result = harden_candidate(candidate, profile, "primary", "secondary")

        self.assertIsNone(result)


class TestResolveHardenerMode(unittest.TestCase):
    """Test mode resolution with secondary model fallback."""

    def test_adversarial_with_secondary_when_no_llmvm(self):
        """When llmvm unavailable but secondary model provided, should stay adversarial."""
        from bondo.agents.hardener import _resolve_hardener_mode
        import bondo.agents.hardener as h
        original = h._llmvm_provider_cache
        try:
            mock_provider = type('MockProvider', (), {'available': False, 'probe_error': 'not installed'})()
            h._llmvm_provider_cache = mock_provider
            mode, critique_source = _resolve_hardener_mode("some-secondary-model")
            self.assertEqual(mode, "adversarial")
            self.assertEqual(critique_source, "secondary")
        finally:
            h._llmvm_provider_cache = original

    def test_single_when_no_llmvm_no_secondary(self):
        """When neither llmvm nor secondary available, should degrade to single."""
        from bondo.agents.hardener import _resolve_hardener_mode
        import bondo.agents.hardener as h
        original = h._llmvm_provider_cache
        try:
            mock_provider = type('MockProvider', (), {'available': False, 'probe_error': 'not installed'})()
            h._llmvm_provider_cache = mock_provider
            mode, critique_source = _resolve_hardener_mode("")
            self.assertEqual(mode, "single")
            self.assertEqual(critique_source, "none")
        finally:
            h._llmvm_provider_cache = original

    def test_adversarial_with_llmvm(self):
        """When llmvm is available, should use avocado for critique."""
        from bondo.agents.hardener import _resolve_hardener_mode
        import bondo.agents.hardener as h
        original = h._llmvm_provider_cache
        try:
            mock_provider = type('MockProvider', (), {'available': True})()
            h._llmvm_provider_cache = mock_provider
            mode, critique_source = _resolve_hardener_mode("some-model")
            self.assertEqual(mode, "adversarial")
            self.assertEqual(critique_source, "avocado")
        finally:
            h._llmvm_provider_cache = original


class TestHardeningTechniques(unittest.TestCase):
    """Test that hardening techniques are properly defined."""

    def test_all_techniques_defined(self):
        from bondo.agents.hardener import HARDENING_TECHNIQUES
        expected = {"spec_gap", "dependency_chain", "red_herring", "temporal", "compositional", "multi_step", "refactoring"}
        self.assertEqual(set(HARDENING_TECHNIQUES.keys()), expected)

    def test_techniques_are_non_empty_strings(self):
        from bondo.agents.hardener import HARDENING_TECHNIQUES
        for name, desc in HARDENING_TECHNIQUES.items():
            self.assertIsInstance(desc, str, f"{name} should be a string")
            self.assertTrue(len(desc) > 20, f"{name} description too short")

    def test_schema_includes_technique_field(self):
        from bondo.agents.hardener import HARDENER_SCHEMA
        props = HARDENER_SCHEMA.get("properties", {})
        self.assertIn("hardening_technique", props)


class TestMultiStepTechnique(unittest.TestCase):
    def test_multi_step_in_techniques(self):
        from bondo.agents.hardener import HARDENING_TECHNIQUES
        self.assertIn("multi_step", HARDENING_TECHNIQUES)

    def test_multi_step_technique_is_detailed(self):
        from bondo.agents.hardener import HARDENING_TECHNIQUES
        desc = HARDENING_TECHNIQUES["multi_step"]
        self.assertIn("SURFACE FIX", desc)
        self.assertIn("RIPPLE DISCOVERY", desc)
        self.assertIn("INVARIANT RECONCILIATION", desc)

    def test_schema_includes_cascade_fields(self):
        from bondo.agents.hardener import HARDENER_SCHEMA
        props = HARDENER_SCHEMA["properties"]
        self.assertIn("cascade_steps", props)
        self.assertIn("cascade_pattern", props)


class TestRefactoringTechnique(unittest.TestCase):
    def test_refactoring_in_techniques(self):
        from bondo.agents.hardener import HARDENING_TECHNIQUES
        self.assertIn("refactoring", HARDENING_TECHNIQUES)

    def test_refactoring_technique_has_three_flavors(self):
        from bondo.agents.hardener import HARDENING_TECHNIQUES
        desc = HARDENING_TECHNIQUES["refactoring"]
        self.assertIn("EXTRACT", desc)
        self.assertIn("CONSOLIDATE", desc)
        self.assertIn("DECOMPOSE", desc)

    def test_schema_includes_refactoring_fields(self):
        from bondo.agents.hardener import HARDENER_SCHEMA
        props = HARDENER_SCHEMA["properties"]
        self.assertIn("refactoring_type", props)
        self.assertIn("structural_constraints", props)

    def test_refactoring_type_enum(self):
        from bondo.agents.hardener import HARDENER_SCHEMA
        enum = HARDENER_SCHEMA["properties"]["refactoring_type"]["enum"]
        self.assertEqual(sorted(enum), ["consolidate", "decompose", "extract"])

    def test_refactoring_fields_not_required(self):
        from bondo.agents.hardener import HARDENER_SCHEMA
        self.assertNotIn("refactoring_type", HARDENER_SCHEMA["required"])
        self.assertNotIn("structural_constraints", HARDENER_SCHEMA["required"])

    def test_total_technique_count(self):
        from bondo.agents.hardener import HARDENING_TECHNIQUES
        self.assertEqual(len(HARDENING_TECHNIQUES), 7)


if __name__ == "__main__":
    unittest.main()
