"""Tests for seed quality scoring — pure functions, no API calls needed."""

import unittest

from bondo.core.seed_quality import score_seed_quality


class TestSeedQuality(unittest.TestCase):
    def test_typo_fix_is_weak(self):
        c = {"title": "Fix typo in README", "fix_pr": {"file_count": 1, "total_loc": 2}}
        self.assertEqual(score_seed_quality(c), "weak")

    def test_multi_file_bug_is_great(self):
        c = {
            "title": "Fix race condition in connection pool",
            "fix_pr": {
                "file_count": 4,
                "total_loc": 85,
                "test_files": ["test_pool.py"],
                "source_files": ["pool.py", "conn.py", "retry.py"],
            },
        }
        self.assertEqual(score_seed_quality(c), "great")

    def test_single_file_semantic_bug_is_good(self):
        c = {
            "title": "Fix incorrect timezone handling",
            "fix_pr": {
                "file_count": 2,
                "total_loc": 35,
                "test_files": ["test_tz.py"],
                "source_files": ["tz.py"],
            },
        }
        self.assertEqual(score_seed_quality(c), "good")

    def test_version_bump_is_weak(self):
        c = {"title": "Bump version to 2.3.1", "fix_pr": {"file_count": 1, "total_loc": 1}}
        self.assertEqual(score_seed_quality(c), "weak")

    def test_null_check_is_weak(self):
        c = {"title": "Add null check for user input", "fix_pr": {"file_count": 1, "total_loc": 3}}
        self.assertEqual(score_seed_quality(c), "weak")

    def test_no_fix_pr_defaults_to_good(self):
        c = {"title": "Complex issue with no PR", "source": "scout"}
        self.assertEqual(score_seed_quality(c), "good")

    def test_cleanup_is_weak(self):
        c = {"title": "Cleanup unused imports", "fix_pr": {"file_count": 1, "total_loc": 8}}
        self.assertEqual(score_seed_quality(c), "weak")

    def test_formatting_is_weak(self):
        c = {"title": "Fix formatting in parser", "fix_pr": {"file_count": 1, "total_loc": 5}}
        self.assertEqual(score_seed_quality(c), "weak")

    def test_tiny_loc_no_tests_is_weak(self):
        """Even without a weak title, 3 LOC / 1 file / no tests = weak."""
        c = {
            "title": "Fix edge case",
            "fix_pr": {"file_count": 1, "total_loc": 3, "test_files": [], "source_files": ["x.py"]},
        }
        self.assertEqual(score_seed_quality(c), "weak")

    def test_docs_fix_is_weak(self):
        c = {"title": "Doc fix for API reference", "fix_pr": {"file_count": 1, "total_loc": 10}}
        self.assertEqual(score_seed_quality(c), "weak")

    def test_update_readme_is_weak(self):
        c = {"title": "Update README badges", "fix_pr": {"file_count": 1, "total_loc": 4}}
        self.assertEqual(score_seed_quality(c), "weak")

    def test_good_single_file_with_tests(self):
        """Single source file but has tests and decent LOC = good (not great)."""
        c = {
            "title": "Fix boundary check in parser",
            "fix_pr": {
                "file_count": 2,
                "total_loc": 25,
                "test_files": ["test_parser.py"],
                "source_files": ["parser.py"],
            },
        }
        self.assertEqual(score_seed_quality(c), "good")

    def test_great_needs_multi_source_and_tests(self):
        """Great requires multi-source + tests + decent LOC."""
        c = {
            "title": "Fix data corruption on concurrent writes",
            "fix_pr": {
                "file_count": 5,
                "total_loc": 120,
                "test_files": ["test_writer.py", "test_lock.py"],
                "source_files": ["writer.py", "lock.py", "storage.py"],
            },
        }
        self.assertEqual(score_seed_quality(c), "great")


if __name__ == "__main__":
    unittest.main()
