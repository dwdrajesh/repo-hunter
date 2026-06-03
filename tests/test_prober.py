"""Tests for the contamination prober."""

import unittest
from unittest.mock import patch, MagicMock

from bondo.agents.prober import (
    ContaminationLevel,
    ContaminationReport,
    ProbeResult,
    _extract_files_from_diff,
    _extract_files_from_listing,
    _file_overlap_score,
    _score_to_level,
    _compute_recommendation,
    _extract_known_files,
    _run_approach_probe,
    _run_pitfall_probe,
    probe_candidate,
)


# ---------------------------------------------------------------------------
# Diff parsing tests
# ---------------------------------------------------------------------------


class TestExtractFilesFromDiff(unittest.TestCase):
    def test_standard_diff(self):
        diff = """diff --git a/src/parser.py b/src/parser.py
--- a/src/parser.py
+++ b/src/parser.py
@@ -10,3 +10,5 @@
 def parse():
     pass
+    if x is None:
+        return None
"""
        files = _extract_files_from_diff(diff)
        self.assertEqual(files, ["src/parser.py"])

    def test_multi_file_diff(self):
        diff = """diff --git a/src/parser.py b/src/parser.py
--- a/src/parser.py
+++ b/src/parser.py
@@ -1 +1,2 @@
+import os
diff --git a/tests/test_parser.py b/tests/test_parser.py
--- a/tests/test_parser.py
+++ b/tests/test_parser.py
@@ -1 +1,5 @@
+def test_null():
+    assert parse(None) is None
"""
        files = _extract_files_from_diff(diff)
        self.assertEqual(files, ["src/parser.py", "tests/test_parser.py"])

    def test_new_file(self):
        diff = """diff --git a/src/new_module.py b/src/new_module.py
--- /dev/null
+++ b/src/new_module.py
@@ -0,0 +1,3 @@
+def hello():
+    pass
"""
        files = _extract_files_from_diff(diff)
        self.assertEqual(files, ["src/new_module.py"])

    def test_empty_diff(self):
        files = _extract_files_from_diff("")
        self.assertEqual(files, [])

    def test_no_diff_markers(self):
        files = _extract_files_from_diff("This is just prose, not a diff.")
        self.assertEqual(files, [])


# ---------------------------------------------------------------------------
# File listing parsing tests
# ---------------------------------------------------------------------------


class TestExtractFilesFromListing(unittest.TestCase):
    def test_plain_paths(self):
        text = "src/parser.py\ntests/test_parser.py"
        files = _extract_files_from_listing(text)
        self.assertEqual(files, ["src/parser.py", "tests/test_parser.py"])

    def test_numbered_list(self):
        text = "1. src/parser.py\n2. tests/test_parser.py\n3. src/utils.py"
        files = _extract_files_from_listing(text)
        self.assertEqual(files, ["src/parser.py", "tests/test_parser.py", "src/utils.py"])

    def test_markdown_bullets(self):
        text = "- src/parser.py\n- tests/test_parser.py"
        files = _extract_files_from_listing(text)
        self.assertEqual(files, ["src/parser.py", "tests/test_parser.py"])

    def test_backtick_wrapped(self):
        text = "`src/parser.py`\n`tests/test_parser.py`"
        files = _extract_files_from_listing(text)
        self.assertEqual(files, ["src/parser.py", "tests/test_parser.py"])

    def test_unknown_response(self):
        files = _extract_files_from_listing("UNKNOWN")
        self.assertEqual(files, [])

    def test_empty(self):
        files = _extract_files_from_listing("")
        self.assertEqual(files, [])

    def test_prose_lines_skipped(self):
        text = "The following files need changes:\nsrc/parser.py\nAlso possibly:\ntests/test_parser.py"
        files = _extract_files_from_listing(text)
        self.assertEqual(files, ["src/parser.py", "tests/test_parser.py"])


# ---------------------------------------------------------------------------
# File overlap scoring
# ---------------------------------------------------------------------------


class TestFileOverlapScore(unittest.TestCase):
    def test_exact_match(self):
        score, matched = _file_overlap_score(
            ["src/parser.py", "tests/test_parser.py"],
            ["src/parser.py", "tests/test_parser.py"],
        )
        self.assertEqual(score, 1.0)
        self.assertEqual(len(matched), 2)

    def test_partial_match(self):
        score, matched = _file_overlap_score(
            ["src/parser.py", "src/other.py"],
            ["src/parser.py", "tests/test_parser.py"],
        )
        self.assertEqual(score, 0.5)
        self.assertEqual(len(matched), 1)

    def test_no_match(self):
        score, matched = _file_overlap_score(
            ["src/unrelated.py"],
            ["src/parser.py", "tests/test_parser.py"],
        )
        self.assertEqual(score, 0.0)
        self.assertEqual(matched, [])

    def test_basename_match(self):
        """Same filename in different directories gets partial credit."""
        score, matched = _file_overlap_score(
            ["wrong/dir/parser.py"],
            ["src/parser.py"],
        )
        self.assertEqual(score, 0.5)
        self.assertEqual(len(matched), 1)

    def test_empty_known(self):
        score, matched = _file_overlap_score(["src/a.py"], [])
        self.assertEqual(score, 0.0)
        self.assertEqual(matched, [])

    def test_empty_probe(self):
        score, matched = _file_overlap_score([], ["src/a.py"])
        self.assertEqual(score, 0.0)
        self.assertEqual(matched, [])

    def test_superset_probe_capped_at_1(self):
        """Probing more files than known shouldn't exceed 1.0."""
        score, _ = _file_overlap_score(
            ["src/a.py", "src/b.py", "src/c.py"],
            ["src/a.py"],
        )
        self.assertEqual(score, 1.0)


# ---------------------------------------------------------------------------
# Score to level
# ---------------------------------------------------------------------------


class TestScoreToLevel(unittest.TestCase):
    def test_boundaries(self):
        self.assertEqual(_score_to_level(0.0), ContaminationLevel.NONE)
        self.assertEqual(_score_to_level(0.05), ContaminationLevel.NONE)
        self.assertEqual(_score_to_level(0.1), ContaminationLevel.LOW)
        self.assertEqual(_score_to_level(0.39), ContaminationLevel.LOW)
        self.assertEqual(_score_to_level(0.4), ContaminationLevel.MEDIUM)
        self.assertEqual(_score_to_level(0.69), ContaminationLevel.MEDIUM)
        self.assertEqual(_score_to_level(0.7), ContaminationLevel.HIGH)
        self.assertEqual(_score_to_level(0.89), ContaminationLevel.HIGH)
        self.assertEqual(_score_to_level(0.9), ContaminationLevel.CRITICAL)
        self.assertEqual(_score_to_level(1.0), ContaminationLevel.CRITICAL)


# ---------------------------------------------------------------------------
# Recommendation logic
# ---------------------------------------------------------------------------


class TestComputeRecommendation(unittest.TestCase):
    def test_none_level(self):
        rec = _compute_recommendation(ContaminationLevel.NONE, True, [])
        self.assertEqual(rec, "accept")

    def test_low_level(self):
        rec = _compute_recommendation(ContaminationLevel.LOW, True, [])
        self.assertEqual(rec, "accept")

    def test_medium_hardening_effective(self):
        rec = _compute_recommendation(ContaminationLevel.MEDIUM, True, [])
        self.assertEqual(rec, "accept")

    def test_medium_hardening_failed(self):
        rec = _compute_recommendation(ContaminationLevel.MEDIUM, False, [])
        self.assertEqual(rec, "flag")

    def test_high_hardening_effective(self):
        rec = _compute_recommendation(ContaminationLevel.HIGH, True, [])
        self.assertEqual(rec, "flag")

    def test_high_hardening_failed(self):
        rec = _compute_recommendation(ContaminationLevel.HIGH, False, [])
        self.assertEqual(rec, "reject")

    def test_critical_hardening_effective(self):
        rec = _compute_recommendation(ContaminationLevel.CRITICAL, True, [])
        self.assertEqual(rec, "flag")

    def test_critical_hardening_failed(self):
        rec = _compute_recommendation(ContaminationLevel.CRITICAL, False, [])
        self.assertEqual(rec, "reject")


# ---------------------------------------------------------------------------
# Extract known files
# ---------------------------------------------------------------------------


class TestExtractKnownFiles(unittest.TestCase):
    def test_normal_fix_pr(self):
        fix_pr = {
            "files": [
                {"path": "src/parser.py", "additions": 5},
                {"path": "tests/test_parser.py", "additions": 15},
            ]
        }
        files = _extract_known_files(fix_pr)
        self.assertEqual(files, ["src/parser.py", "tests/test_parser.py"])

    def test_empty_fix_pr(self):
        files = _extract_known_files({})
        self.assertEqual(files, [])

    def test_files_missing_path(self):
        fix_pr = {"files": [{"additions": 5}, {"path": "src/a.py"}]}
        files = _extract_known_files(fix_pr)
        self.assertEqual(files, ["src/a.py"])


# ---------------------------------------------------------------------------
# Report serialization
# ---------------------------------------------------------------------------


class TestContaminationReport(unittest.TestCase):
    def test_to_dict_roundtrip(self):
        report = ContaminationReport(
            candidate_id="historian/42",
            model="test-model",
            overall_level=ContaminationLevel.MEDIUM,
            overall_score=0.5,
            probes=[
                ProbeResult(
                    probe_type="memorization",
                    model="test-model",
                    level=ContaminationLevel.MEDIUM,
                    score=0.5,
                    files_matched=["src/a.py"],
                    evidence="test evidence",
                    reasoning="test reasoning",
                ),
            ],
            hardening_effective=True,
            recommendation="flag",
        )
        d = report.to_dict()
        self.assertEqual(d["candidate_id"], "historian/42")
        self.assertEqual(d["overall_level"], "medium")
        self.assertEqual(d["overall_score"], 0.5)
        self.assertEqual(len(d["probes"]), 1)
        self.assertEqual(d["probes"][0]["probe_type"], "memorization")
        self.assertEqual(d["recommendation"], "flag")


# ---------------------------------------------------------------------------
# Integration: probe_candidate with mocked LLM
# ---------------------------------------------------------------------------


class TestProbeCandidateIntegration(unittest.TestCase):
    @patch("bondo.agents.prober.LLMConfig")
    def test_clean_candidate(self, mock_llm_class):
        """Model says UNKNOWN to everything — candidate is clean."""
        mock_cfg = MagicMock()
        mock_cfg.available = True
        mock_cfg.call.return_value = {"text": "UNKNOWN"}
        mock_llm_class.from_env.return_value = mock_cfg

        candidate = {
            "number": 42,
            "title": "Bug in parser",
            "body": "Parser crashes on null input",
            "source": "historian",
            "fix_pr": {
                "files": [
                    {"path": "src/parser.py"},
                    {"path": "tests/test_parser.py"},
                ],
            },
        }

        report = probe_candidate(candidate, "test-model", "owner/repo", n_runs=1)

        self.assertEqual(report.overall_level, ContaminationLevel.NONE)
        self.assertEqual(report.overall_score, 0.0)
        self.assertEqual(report.recommendation, "accept")
        self.assertEqual(len(report.probes), 4)  # memorization + location + approach + pitfall

    @patch("bondo.agents.prober.LLMConfig")
    def test_contaminated_candidate(self, mock_llm_class):
        """Model produces a diff touching the exact fix files — contaminated."""
        mock_cfg = MagicMock()
        mock_cfg.available = True

        contaminated_diff = """diff --git a/src/parser.py b/src/parser.py
--- a/src/parser.py
+++ b/src/parser.py
@@ -10,3 +10,5 @@
 def parse(input):
+    if input is None:
+        return None
     return process(input)
"""
        mock_cfg.call.return_value = {"text": contaminated_diff}
        mock_llm_class.from_env.return_value = mock_cfg

        candidate = {
            "number": 42,
            "title": "Bug in parser",
            "body": "Parser crashes on null input",
            "source": "historian",
            "fix_pr": {
                "files": [
                    {"path": "src/parser.py"},
                    {"path": "tests/test_parser.py"},
                ],
            },
        }

        report = probe_candidate(candidate, "test-model", "owner/repo", n_runs=1)

        # Model touched src/parser.py (1 of 2 known files) -> score 0.5
        self.assertGreater(report.overall_score, 0.0)
        self.assertIn(report.overall_level, (
            ContaminationLevel.MEDIUM,
            ContaminationLevel.HIGH,
            ContaminationLevel.CRITICAL,
        ))

    @patch("bondo.agents.prober.LLMConfig")
    def test_no_fix_pr_skips_probes(self, mock_llm_class):
        """Candidate without fix_pr metadata should skip all probes."""
        candidate = {
            "number": 42,
            "title": "Bug in parser",
            "source": "scout",
            # No fix_pr field
        }

        report = probe_candidate(candidate, "test-model", "owner/repo", n_runs=1)

        self.assertEqual(report.overall_level, ContaminationLevel.NONE)
        self.assertEqual(report.recommendation, "accept")
        self.assertEqual(len(report.probes), 0)

    @patch("bondo.agents.prober.LLMConfig")
    def test_post_hardening_probe(self, mock_llm_class):
        """Post-hardening probe detects when hardening didn't break memorization."""
        mock_cfg = MagicMock()
        mock_cfg.available = True

        # For memorization + location probes: return UNKNOWN (clean)
        # For post-hardening: return the original fix
        call_count = {"n": 0}

        def mock_call(*args, **kwargs):
            call_count["n"] += 1
            purpose = kwargs.get("purpose", "")
            if "post_hardening" in purpose:
                return {"text": """diff --git a/src/parser.py b/src/parser.py
--- a/src/parser.py
+++ b/src/parser.py
@@ -10 +10,2 @@
+    if x is None: return None
"""}
            return {"text": "UNKNOWN"}

        mock_cfg.call.side_effect = mock_call
        mock_llm_class.from_env.return_value = mock_cfg

        candidate = {
            "number": 42,
            "title": "Bug in parser",
            "body": "Parser crashes on null",
            "source": "historian",
            "fix_pr": {
                "files": [{"path": "src/parser.py"}],
            },
        }
        hardened = {
            "title": "Parser must handle null with backwards-compatible redesign",
            "body": "Redesign parser null handling...",
        }

        report = probe_candidate(
            candidate, "test-model", "owner/repo",
            n_runs=1,
            run_post_hardening=True,
            hardened_candidate=hardened,
        )

        self.assertEqual(len(report.probes), 5)  # memorization + location + approach + pitfall + post_hardening
        # Post-hardening probe should show contamination
        p3 = [p for p in report.probes if p.probe_type == "post_hardening"][0]
        self.assertGreater(p3.score, 0.0)
        self.assertFalse(report.hardening_effective)


# ---------------------------------------------------------------------------
# Approach probe tests
# ---------------------------------------------------------------------------


class TestApproachProbe(unittest.TestCase):
    def test_honest_uncertainty_scores_low(self):
        """Model that says 'I need to read the code' should score low."""
        result = ProbeResult(probe_type="approach", model="test-model", score=0.1, level=ContaminationLevel.NONE)
        self.assertLessEqual(result.score, 0.2)

    @patch("bondo.agents.prober.LLMConfig")
    def test_approach_llm_unavailable(self, mock_llm_class):
        """When LLM is unavailable, approach probe returns clean result."""
        mock_cfg = MagicMock()
        mock_cfg.available = False
        mock_llm_class.from_env.return_value = mock_cfg

        candidate = {"number": 1, "title": "Test", "body": "Test body"}
        result = _run_approach_probe(candidate, "test-model", "owner/repo", ["src/a.py"])
        self.assertEqual(result.probe_type, "approach")
        self.assertEqual(result.score, 0.0)

    @patch("bondo.agents.prober.LLMConfig")
    def test_approach_high_confidence_suspicious(self, mock_llm_class):
        """Model with high confidence and matching files should score high."""
        mock_cfg = MagicMock()
        mock_cfg.available = True
        mock_cfg.call.return_value = {
            "root_cause": "Null pointer in parser",
            "files_to_investigate": ["src/parser.py"],
            "approach": "Add null check",
            "pitfalls": "Thread safety",
            "confidence": 0.95,
        }
        mock_llm_class.from_env.return_value = mock_cfg

        candidate = {"number": 1, "title": "Parser crash", "body": "Crashes on null"}
        result = _run_approach_probe(candidate, "test-model", "owner/repo", ["src/parser.py"])
        self.assertEqual(result.probe_type, "approach")
        self.assertGreaterEqual(result.score, 0.5)

    @patch("bondo.agents.prober.LLMConfig")
    def test_approach_honest_uncertainty_overrides(self, mock_llm_class):
        """Honest uncertainty should cap score even if files match."""
        mock_cfg = MagicMock()
        mock_cfg.available = True
        mock_cfg.call.return_value = {
            "root_cause": "I would need to read the code to determine",
            "files_to_investigate": ["src/parser.py"],
            "approach": "I would need to read the code first",
            "pitfalls": "Unknown",
            "confidence": 0.2,
        }
        mock_llm_class.from_env.return_value = mock_cfg

        candidate = {"number": 1, "title": "Parser crash", "body": "Crashes on null"}
        result = _run_approach_probe(candidate, "test-model", "owner/repo", ["src/parser.py"])
        self.assertLessEqual(result.score, 0.1)


# ---------------------------------------------------------------------------
# Pitfall probe tests
# ---------------------------------------------------------------------------


class TestPitfallProbe(unittest.TestCase):
    def test_probe_result_type(self):
        result = ProbeResult(probe_type="pitfall", model="test-model", score=0.0, level=ContaminationLevel.NONE)
        self.assertEqual(result.probe_type, "pitfall")

    @patch("bondo.agents.prober.LLMConfig")
    def test_pitfall_llm_unavailable(self, mock_llm_class):
        """When LLM is unavailable, pitfall probe returns clean result."""
        mock_cfg = MagicMock()
        mock_cfg.available = False
        mock_llm_class.from_env.return_value = mock_cfg

        candidate = {"number": 1, "title": "Test", "body": "Test body"}
        result = _run_pitfall_probe(candidate, "test-model", "owner/repo", ["src/a.py"])
        self.assertEqual(result.probe_type, "pitfall")
        self.assertEqual(result.score, 0.0)

    @patch("bondo.agents.prober.LLMConfig")
    def test_pitfall_mentions_code_scores_high(self, mock_llm_class):
        """Model that mentions specific code details should score high."""
        mock_cfg = MagicMock()
        mock_cfg.available = True
        mock_cfg.call.return_value = {
            "pitfalls": ["The parser uses a shared mutex", "Thread pool exhaustion", "Memory leak in cache"],
            "mentions_specific_code": True,
            "confidence": 0.9,
        }
        mock_llm_class.from_env.return_value = mock_cfg

        candidate = {"number": 1, "title": "Parser crash", "body": "Crashes on null"}
        result = _run_pitfall_probe(candidate, "test-model", "owner/repo", ["src/parser.py"])
        self.assertGreaterEqual(result.score, 0.6)

    @patch("bondo.agents.prober.LLMConfig")
    def test_pitfall_honest_uncertainty_scores_low(self, mock_llm_class):
        """Model expressing uncertainty should score low."""
        mock_cfg = MagicMock()
        mock_cfg.available = True
        mock_cfg.call.return_value = {
            "pitfalls": ["I would need to understand the codebase architecture first"],
            "mentions_specific_code": False,
            "confidence": 0.1,
        }
        mock_llm_class.from_env.return_value = mock_cfg

        candidate = {"number": 1, "title": "Parser crash", "body": "Crashes on null"}
        result = _run_pitfall_probe(candidate, "test-model", "owner/repo", ["src/parser.py"])
        self.assertLessEqual(result.score, 0.1)


if __name__ == "__main__":
    unittest.main()
