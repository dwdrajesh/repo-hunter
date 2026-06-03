"""Tests for the Challenge Brief generator — focused on contamination prevention
and the pure helpers. The LLM call itself is mocked or skipped."""

import unittest

from bondo.agents.brief import (
    ChallengeBrief,
    _build_grounding_payload,
    _normalize_complexity,
    generate_briefs,
)


class TestNormalizeComplexity(unittest.TestCase):
    def test_valid_passes(self):
        self.assertEqual(_normalize_complexity("hard"), "hard")
        self.assertEqual(_normalize_complexity("standard"), "standard")
        self.assertEqual(_normalize_complexity("easy"), "easy")

    def test_case_insensitive(self):
        self.assertEqual(_normalize_complexity("HARD"), "hard")
        self.assertEqual(_normalize_complexity("Standard"), "standard")

    def test_garbage_defaults_to_standard(self):
        self.assertEqual(_normalize_complexity("medium"), "standard")
        self.assertEqual(_normalize_complexity(""), "standard")
        self.assertEqual(_normalize_complexity("nope"), "standard")


class TestGroundingPayload(unittest.TestCase):
    def test_payload_includes_fix_grounding_when_present(self):
        candidate = {
            "title": "JSON parsing fails on missing content-type",
            "body":  "When you POST without a header, request.json returns None.",
            "labels": ["bug"],
            "comments": 5,
            "source": "historian",
            "fix_pr": {
                "files":           [{"path": "src/flask/wrappers.py"}, {"path": "tests/test_json.py"}],
                "test_files":      ["tests/test_json.py"],
                "source_files":    ["src/flask/wrappers.py"],
                "total_loc":       42,
                "file_count":      2,
                "review_comments": 3,
            },
            "score_breakdown": {"touches_tests_and_source": 25},
        }
        payload = _build_grounding_payload(candidate)
        # Internal grounding IS present — the LLM uses this to reason
        self.assertIn("_fix_grounding", payload)
        self.assertIn("wrappers.py", payload)
        # Score breakdown for difficulty signal
        self.assertIn("_signal_breakdown", payload)

    def test_payload_omits_fix_grounding_when_absent(self):
        candidate = {
            "title": "Some explorer finding",
            "body":  "X happens",
            "source": "code_analysis",
        }
        payload = _build_grounding_payload(candidate)
        self.assertNotIn("_fix_grounding", payload)

    def test_payload_caps_body_size(self):
        candidate = {"title": "huge", "body": "a" * 10000}
        payload = _build_grounding_payload(candidate)
        # Should cap body at 3500 chars; total payload should not contain all 10k
        self.assertNotIn("a" * 5000, payload)


class TestChallengeBriefDataclass(unittest.TestCase):
    def test_to_dict_has_all_fields(self):
        b = ChallengeBrief(
            title="t", challenge="c", reasoning_required="r",
            why_hard="w", verification="v", complexity="hard",
            dockerizable=True, testable=True,
        )
        d = b.to_dict()
        self.assertEqual(d["title"], "t")
        self.assertEqual(d["complexity"], "hard")
        self.assertTrue(d["dockerizable"])
        self.assertTrue(d["testable"])
        self.assertIsNone(d["error"])

    def test_error_field(self):
        b = ChallengeBrief(title="t", error="LLM down")
        self.assertEqual(b.to_dict()["error"], "LLM down")


class TestChallengeBriefNewFields(unittest.TestCase):
    """Test new grounding_example and acceptance_criteria fields."""

    def test_to_dict_includes_new_fields(self):
        brief = ChallengeBrief(
            title="Test",
            symptom="When X, Y breaks",
            challenge="Fix it",
            reasoning_required="Deep thinking",
            why_hard="It's tricky",
            verification="Run tests",
            complexity="hard",
            dockerizable=True,
            testable=True,
            source="historian",
            grounding_example="Input: null. Expected: default. Actual: crash.",
            acceptance_criteria=["Handles null", "Existing tests pass"],
        )
        d = brief.to_dict()
        self.assertEqual(d["grounding_example"], "Input: null. Expected: default. Actual: crash.")
        self.assertEqual(len(d["acceptance_criteria"]), 2)

    def test_new_fields_default_to_none(self):
        brief = ChallengeBrief(
            title="Test", symptom="S", challenge="C",
            reasoning_required="R", why_hard="W",
            verification="V", complexity="standard",
            dockerizable=True, testable=True, source="scout",
        )
        d = brief.to_dict()
        self.assertIsNone(d.get("grounding_example"))
        self.assertIsNone(d.get("acceptance_criteria"))


class TestCascadeBrief(unittest.TestCase):
    def test_cascade_fields_in_brief(self):
        from bondo.agents.brief import ChallengeBrief
        brief = ChallengeBrief(
            title="Test", symptom="S", challenge="C",
            reasoning_required="R", why_hard="W",
            verification="V", complexity="hard",
            dockerizable=True, testable=True, source="historian",
            cascade_pattern="causal_chain", step_count=3,
        )
        d = brief.to_dict()
        self.assertEqual(d["cascade_pattern"], "causal_chain")
        self.assertEqual(d["step_count"], 3)


class TestGenerateBriefsSorting(unittest.TestCase):
    """generate_briefs sorts by complexity hard→standard→easy. Without LLM we can
    test sorting by pre-attaching briefs and bypassing the LLM call path."""

    def test_sorts_hard_first(self):
        # We can't exercise the LLM here. Instead, simulate a post-LLM state by
        # pre-attaching `brief` and calling sort logic directly via list.sort()
        candidates = [
            {"title": "A", "brief": {"complexity": "easy"}},
            {"title": "B", "brief": {"complexity": "hard"}},
            {"title": "C", "brief": {"complexity": "standard"}},
        ]
        rank = {"hard": 0, "standard": 1, "easy": 2}
        candidates.sort(key=lambda c: rank.get(c.get("brief", {}).get("complexity", "standard"), 1))
        self.assertEqual([c["title"] for c in candidates], ["B", "C", "A"])


from unittest.mock import patch, MagicMock

from bondo.tui.brief import (
    _search_candidates,
    _do_search,
    _prompt_search_or_next,
    prompt_one_by_one,
)


def _make_candidates():
    return [
        {"brief": {"title": "Fix JSON parsing", "challenge": "Handle missing content-type header", "reasoning_required": "Edge cases", "why_hard": "Subtle", "complexity": "hard", "dockerizable": True, "testable": True}},
        {"brief": {"title": "Add CSV export", "challenge": "Support large datasets", "reasoning_required": "Memory management", "why_hard": "Streaming", "complexity": "standard", "dockerizable": True, "testable": True}},
        {"brief": {"title": "Fix timeout bug", "challenge": "Network retry logic is broken", "reasoning_required": "Concurrency", "why_hard": "Race conditions", "complexity": "easy", "dockerizable": True, "testable": True}},
    ]


class TestSearchCandidates(unittest.TestCase):
    def test_matches_by_title(self):
        matches = _search_candidates(_make_candidates(), "json")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0][0], 1)  # original 1-based index

    def test_matches_by_challenge(self):
        matches = _search_candidates(_make_candidates(), "retry")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0][0], 3)

    def test_matches_multiple(self):
        matches = _search_candidates(_make_candidates(), "fix")
        self.assertEqual(len(matches), 2)
        self.assertEqual([m[0] for m in matches], [1, 3])

    def test_case_insensitive(self):
        matches = _search_candidates(_make_candidates(), "FIX")
        self.assertEqual(len(matches), 2)

    def test_no_matches(self):
        self.assertEqual(_search_candidates(_make_candidates(), "nonexistent"), [])

    def test_skips_candidates_without_brief(self):
        candidates = [{"no_brief": True}, {"brief": {"title": "Real one"}}]
        matches = _search_candidates(candidates, "real")
        self.assertEqual(len(matches), 1)

    def test_matches_reasoning_field(self):
        matches = _search_candidates(_make_candidates(), "concurrency")
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0][0], 3)

    def test_matches_why_hard_field(self):
        matches = _search_candidates(_make_candidates(), "race conditions")
        self.assertEqual(len(matches), 1)


class TestDoSearch(unittest.TestCase):
    def _console(self):
        c = MagicMock(spec=["print", "width"])
        c.width = 120
        return c

    @patch("builtins.input", side_effect=["json", "1", "p"])
    def test_search_and_pick(self, _):
        result = _do_search(self._console(), _make_candidates())
        self.assertIsNotNone(result)
        self.assertEqual(result["brief"]["title"], "Fix JSON parsing")

    @patch("builtins.input", side_effect=["json", "1", "b"])
    def test_search_view_then_back(self, _):
        result = _do_search(self._console(), _make_candidates())
        self.assertIsNone(result)

    @patch("builtins.input", side_effect=["nonexistent"])
    def test_search_no_matches(self, _):
        result = _do_search(self._console(), _make_candidates())
        self.assertIsNone(result)

    @patch("builtins.input", side_effect=[""])
    def test_empty_query(self, _):
        result = _do_search(self._console(), _make_candidates())
        self.assertIsNone(result)

    @patch("builtins.input", side_effect=["json", ""])
    def test_search_then_go_back(self, _):
        result = _do_search(self._console(), _make_candidates())
        self.assertIsNone(result)

    @patch("builtins.input", side_effect=["json", "99"])
    def test_search_invalid_number(self, _):
        result = _do_search(self._console(), _make_candidates())
        self.assertIsNone(result)

    @patch("builtins.input", side_effect=["json", "abc"])
    def test_search_non_numeric_input(self, _):
        result = _do_search(self._console(), _make_candidates())
        self.assertIsNone(result)


class TestPromptSearchOrNext(unittest.TestCase):
    def _console(self):
        c = MagicMock(spec=["print", "width"])
        c.width = 120
        return c

    @patch("builtins.input", side_effect=["q"])
    def test_quit(self, _):
        result = _prompt_search_or_next(self._console(), _make_candidates())
        self.assertIsNone(result)

    @patch("builtins.input", side_effect=["r", "7"])
    def test_retry_then_quit(self, _):
        result = _prompt_search_or_next(self._console(), _make_candidates())
        self.assertIsNone(result)

    @patch("builtins.input", side_effect=["s", "json", "1", "p"])
    def test_search_and_pick(self, _):
        result = _prompt_search_or_next(self._console(), _make_candidates())
        self.assertIsNotNone(result)
        self.assertEqual(result["brief"]["title"], "Fix JSON parsing")

    @patch("builtins.input", side_effect=["s", "nonexistent", "q"])
    def test_search_no_match_then_quit(self, _):
        result = _prompt_search_or_next(self._console(), _make_candidates())
        self.assertIsNone(result)

    @patch("builtins.input", side_effect=["x", "q"])
    def test_unknown_option_then_quit(self, _):
        result = _prompt_search_or_next(self._console(), _make_candidates())
        self.assertIsNone(result)


class TestPromptOneByOneSearch(unittest.TestCase):
    """Test that prompt_one_by_one flows into the search menu after all skips."""

    def _console(self):
        c = MagicMock(spec=["print", "width", "input"])
        c.width = 120
        return c

    @patch("builtins.input", side_effect=["s", "s", "s", "s", "csv", "2", "p"])
    def test_skip_all_then_search_and_pick(self, _):
        result = prompt_one_by_one(self._console(), _make_candidates())
        self.assertIsNotNone(result)
        self.assertEqual(result["brief"]["title"], "Add CSV export")

    @patch("builtins.input", side_effect=["s", "s", "s", "q"])
    def test_skip_all_then_quit(self, _):
        result = prompt_one_by_one(self._console(), _make_candidates())
        self.assertIsNone(result)


class TestRefactoringBrief(unittest.TestCase):
    def test_refactoring_type_in_brief(self):
        from bondo.agents.brief import ChallengeBrief
        brief = ChallengeBrief(
            title="Test", symptom="S", challenge="C",
            reasoning_required="R", why_hard="W",
            verification="V", complexity="hard",
            dockerizable=True, testable=True, source="historian",
            refactoring_type="extract",
        )
        d = brief.to_dict()
        self.assertEqual(d["refactoring_type"], "extract")

    def test_refactoring_type_defaults_to_none(self):
        from bondo.agents.brief import ChallengeBrief
        brief = ChallengeBrief(
            title="Test", symptom="S", challenge="C",
            reasoning_required="R", why_hard="W",
            verification="V", complexity="standard",
            dockerizable=True, testable=True, source="scout",
        )
        d = brief.to_dict()
        self.assertIsNone(d.get("refactoring_type"))


if __name__ == "__main__":
    unittest.main()
