"""Tests for baseline calibration data model and storage."""

import tempfile
import unittest

from bondo.core.calibration import (
    CalibrationResult,
    CalibrationSummary,
    load_calibration,
    save_calibration,
)


class TestCalibrationResult(unittest.TestCase):
    def test_to_dict(self):
        r = CalibrationResult(
            task_id="test", model="Maverick", passed=True, time_sec=100.5
        )
        d = r.to_dict()
        self.assertTrue(d["passed"])
        self.assertEqual(d["time_sec"], 100.5)

    def test_defaults(self):
        r = CalibrationResult()
        self.assertEqual(r.task_id, "")
        self.assertEqual(r.model, "")
        self.assertFalse(r.passed)
        self.assertEqual(r.attempt, 1)
        self.assertEqual(r.tokens_used, 0)
        self.assertEqual(r.failure_mode, "")

    def test_timestamp_populated(self):
        r = CalibrationResult()
        self.assertIsInstance(r.timestamp, str)
        self.assertGreater(len(r.timestamp), 0)


class TestCalibrationSummary(unittest.TestCase):
    def test_pass_at_1(self):
        s = CalibrationSummary(
            task_id="test",
            results=[
                CalibrationResult(model="A", attempt=1, passed=True),
                CalibrationResult(model="B", attempt=1, passed=False),
            ],
        )
        self.assertEqual(s.pass_at_1, 0.5)

    def test_pass_at_5(self):
        s = CalibrationSummary(
            task_id="test",
            results=[
                CalibrationResult(model="A", attempt=1, passed=False),
                CalibrationResult(model="A", attempt=2, passed=False),
                CalibrationResult(model="A", attempt=3, passed=True),
                CalibrationResult(model="B", attempt=1, passed=False),
                CalibrationResult(model="B", attempt=2, passed=False),
            ],
        )
        # A passed within 5, B did not
        self.assertEqual(s.pass_at_5, 0.5)

    def test_in_target_band(self):
        # pass@5 = 0.33 (1 of 3 models) -> in band
        s = CalibrationSummary(
            task_id="test",
            results=[
                CalibrationResult(model="A", attempt=1, passed=True),
                CalibrationResult(model="B", attempt=1, passed=False),
                CalibrationResult(model="C", attempt=1, passed=False),
            ],
        )
        self.assertTrue(s.in_target_band)

    def test_not_in_target_band(self):
        # pass@5 = 1.0 (all models pass) -> NOT in band
        s = CalibrationSummary(
            task_id="test",
            results=[
                CalibrationResult(model="A", attempt=1, passed=True),
                CalibrationResult(model="B", attempt=1, passed=True),
            ],
        )
        self.assertFalse(s.in_target_band)

    def test_dominant_failure_mode(self):
        s = CalibrationSummary(
            task_id="test",
            results=[
                CalibrationResult(passed=False, failure_mode="wrong_output"),
                CalibrationResult(passed=False, failure_mode="wrong_output"),
                CalibrationResult(passed=False, failure_mode="timeout"),
            ],
        )
        self.assertEqual(s.dominant_failure_mode, "wrong_output")

    def test_dominant_failure_mode_empty(self):
        s = CalibrationSummary(task_id="test", results=[])
        self.assertEqual(s.dominant_failure_mode, "")

    def test_median_time(self):
        s = CalibrationSummary(
            task_id="test",
            results=[
                CalibrationResult(passed=True, time_sec=10.0),
                CalibrationResult(passed=True, time_sec=30.0),
                CalibrationResult(passed=True, time_sec=20.0),
            ],
        )
        self.assertEqual(s.median_time, 20.0)

    def test_median_time_no_passes(self):
        s = CalibrationSummary(
            task_id="test",
            results=[CalibrationResult(passed=False, time_sec=10.0)],
        )
        self.assertEqual(s.median_time, 0.0)

    def test_pass_at_1_empty(self):
        s = CalibrationSummary(task_id="test", results=[])
        self.assertEqual(s.pass_at_1, 0.0)

    def test_pass_at_5_empty(self):
        s = CalibrationSummary(task_id="test", results=[])
        self.assertEqual(s.pass_at_5, 0.0)

    def test_to_dict(self):
        s = CalibrationSummary(
            task_id="test",
            results=[
                CalibrationResult(model="A", attempt=1, passed=True, time_sec=50.0),
            ],
        )
        d = s.to_dict()
        self.assertEqual(d["task_id"], "test")
        self.assertEqual(d["pass_at_1"], 1.0)
        self.assertEqual(d["total_attempts"], 1)
        self.assertIn("A", d["models_tested"])

    def test_save_and_load_roundtrip(self):
        s = CalibrationSummary(
            task_id="test",
            results=[
                CalibrationResult(
                    model="A", attempt=1, passed=True, time_sec=50.0
                ),
            ],
        )
        with tempfile.TemporaryDirectory() as tmp:
            save_calibration(s, tmp)
            loaded = load_calibration(tmp)
            self.assertEqual(loaded.task_id, "test")
            self.assertEqual(len(loaded.results), 1)
            self.assertTrue(loaded.results[0].passed)

    def test_load_nonexistent(self):
        with tempfile.TemporaryDirectory() as tmp:
            loaded = load_calibration(tmp)
            self.assertEqual(loaded.task_id, "")
            self.assertEqual(len(loaded.results), 0)


if __name__ == "__main__":
    unittest.main()
