"""Tests for Historian scoring — pure functions, no GitHub needed."""

import unittest
from datetime import datetime, timedelta, timezone

from bondo.agents.historian import (
    _has_repro_signal,
    _is_recent,
    _score_candidate,
)


class TestHasReproSignal(unittest.TestCase):
    def test_code_block_detected(self):
        self.assertTrue(_has_repro_signal("Here's how:\n```python\nfoo()\n```"))

    def test_python_traceback_detected(self):
        body = "Got this error:\n  Traceback (most recent call last):\n    File \"x.py\", line 1"
        self.assertTrue(_has_repro_signal(body))

    def test_python_file_lines_detected(self):
        body = '  File "src/foo.py", line 42, in bar\n    raise ValueError'
        self.assertTrue(_has_repro_signal(body))

    def test_js_stack_frame_detected(self):
        body = "Error happened\n    at Object.foo (/src/bar.js:42)"
        self.assertTrue(_has_repro_signal(body))

    def test_no_signal_in_plain_text(self):
        self.assertFalse(_has_repro_signal("This is broken, please fix"))

    def test_empty_body(self):
        self.assertFalse(_has_repro_signal(""))


class TestIsRecent(unittest.TestCase):
    def test_recent_within_window(self):
        d = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat().replace("+00:00", "Z")
        self.assertTrue(_is_recent(d, months=12))

    def test_old_outside_window(self):
        d = (datetime.now(timezone.utc) - timedelta(days=400)).isoformat().replace("+00:00", "Z")
        self.assertFalse(_is_recent(d, months=12))

    def test_empty_returns_false(self):
        self.assertFalse(_is_recent("", months=12))

    def test_garbage_returns_false(self):
        self.assertFalse(_is_recent("not-a-date", months=12))


class TestScoreCandidate(unittest.TestCase):
    def test_perfect_swe_bench_shape_scores_high(self):
        bug = {
            "body": "```python\nfoo(None)  # raises TypeError\n```",
            "comments": 7,
            "closed_at": (datetime.now(timezone.utc) - timedelta(days=30)).isoformat().replace("+00:00", "Z"),
        }
        pr_stats = {
            "test_files":      ["tests/test_foo.py"],
            "source_files":    ["src/foo.py", "src/utils.py"],  # multi-file source
            "total_loc":       42,                                 # sweet spot
            "file_count":      3,                                  # small
            "review_comments": 5,
        }
        score, breakdown = _score_candidate(bug, pr_stats)
        # 25 + 20 + 15 + 10 + 10 + 10 + 5 + 5 = 100
        self.assertEqual(score, 100)
        self.assertEqual(len(breakdown), 8)

    def test_no_tests_loses_25_points(self):
        bug = {"body": "", "comments": 0, "closed_at": ""}
        pr_stats = {
            "test_files":      [],
            "source_files":    ["src/foo.py"],
            "total_loc":       50,
            "file_count":      1,
            "review_comments": 0,
        }
        score, breakdown = _score_candidate(bug, pr_stats)
        self.assertNotIn("touches_tests_and_source", breakdown)
        # 20 (loc) + 15 (file count) = 35
        self.assertEqual(score, 35)

    def test_huge_pr_loses_loc_points(self):
        bug = {"body": "", "comments": 0, "closed_at": ""}
        pr_stats = {
            "test_files":      ["tests/test_foo.py"],
            "source_files":    ["src/foo.py"],
            "total_loc":       5000,  # way out of sweet spot
            "file_count":      3,
            "review_comments": 0,
        }
        score, breakdown = _score_candidate(bug, pr_stats)
        self.assertNotIn("loc_sweet_spot", breakdown)
        # 25 (tests+source) + 15 (file count) = 40
        self.assertEqual(score, 40)

    def test_single_source_file_no_multi_file_bonus(self):
        bug = {"body": "", "comments": 0, "closed_at": ""}
        pr_stats = {
            "test_files":      ["tests/test_foo.py"],
            "source_files":    ["src/foo.py"],
            "total_loc":       50,
            "file_count":      2,
            "review_comments": 0,
        }
        score, breakdown = _score_candidate(bug, pr_stats)
        self.assertNotIn("multi_file_source", breakdown)


if __name__ == "__main__":
    unittest.main()
