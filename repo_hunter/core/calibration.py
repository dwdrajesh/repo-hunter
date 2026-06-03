from typing import List
"""Baseline calibration — measure and track model solve rates on hardened tasks.

This module defines the calibration data model and storage format.
The actual evaluation (running the model against the task) happens externally;
this module records and analyzes the results.

Usage:
    from repo_hunter.core.calibration import CalibrationResult, CalibrationSummary

    result = CalibrationResult(
        task_id="jasan_pallets__flask-abc1234-ve5e8f59",
        model="Llama-4-Maverick",
        passed=True,
        attempt=1,
        time_sec=145.2,
        tokens_used=12500,
    )
"""

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class CalibrationResult:
    """Single evaluation attempt result."""

    task_id: str = ""
    model: str = ""
    passed: bool = False
    attempt: int = 1
    time_sec: float = 0.0
    tokens_used: int = 0
    failure_mode: str = ""  # "wrong_output", "timeout", "crash", "partial"
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "model": self.model,
            "passed": self.passed,
            "attempt": self.attempt,
            "time_sec": self.time_sec,
            "tokens_used": self.tokens_used,
            "failure_mode": self.failure_mode,
            "timestamp": self.timestamp,
        }


@dataclass
class CalibrationSummary:
    """Aggregated calibration metrics for a task across multiple attempts/models."""

    task_id: str = ""
    results: List[CalibrationResult] = field(default_factory=list)

    @property
    def pass_at_1(self) -> float:
        """Pass rate on first attempt across all models."""
        first_attempts = [r for r in self.results if r.attempt == 1]
        if not first_attempts:
            return 0.0
        return sum(1 for r in first_attempts if r.passed) / len(first_attempts)

    @property
    def pass_at_5(self) -> float:
        """Pass rate within 5 attempts (any model that passed in attempts 1-5)."""
        models = set(r.model for r in self.results)
        if not models:
            return 0.0
        passed = 0
        for model in models:
            model_results = [
                r for r in self.results if r.model == model and r.attempt <= 5
            ]
            if any(r.passed for r in model_results):
                passed += 1
        return passed / len(models)

    @property
    def median_time(self) -> float:
        """Median time to first pass across successful attempts."""
        times = sorted(r.time_sec for r in self.results if r.passed)
        if not times:
            return 0.0
        mid = len(times) // 2
        return times[mid]

    @property
    def dominant_failure_mode(self) -> str:
        """Most common failure mode among failed attempts."""
        failures = [
            r.failure_mode for r in self.results if not r.passed and r.failure_mode
        ]
        if not failures:
            return ""
        from collections import Counter

        return Counter(failures).most_common(1)[0][0]

    @property
    def in_target_band(self) -> bool:
        """Check if pass@5 <= 40% (target difficulty band for frontier models)."""
        return self.pass_at_5 <= 0.40

    def to_dict(self) -> dict:
        return {
            "task_id": self.task_id,
            "pass_at_1": round(self.pass_at_1, 3),
            "pass_at_5": round(self.pass_at_5, 3),
            "median_time_sec": round(self.median_time, 1),
            "dominant_failure_mode": self.dominant_failure_mode,
            "in_target_band": self.in_target_band,
            "total_attempts": len(self.results),
            "models_tested": list(set(r.model for r in self.results)),
        }


def load_calibration(task_dir: str) -> CalibrationSummary:
    """Load calibration results from a task directory's calibration.json."""
    import json
    from pathlib import Path

    cal_path = Path(task_dir) / "calibration.json"
    if not cal_path.exists():
        return CalibrationSummary()
    data = json.loads(cal_path.read_text())
    summary = CalibrationSummary(task_id=data.get("task_id", ""))
    for r in data.get("results", []):
        summary.results.append(CalibrationResult(**r))
    return summary


def save_calibration(summary: CalibrationSummary, task_dir: str) -> None:
    """Save calibration results to a task directory."""
    import json
    from pathlib import Path

    cal_path = Path(task_dir) / "calibration.json"
    data = summary.to_dict()
    data["results"] = [r.to_dict() for r in summary.results]
    cal_path.write_text(json.dumps(data, indent=2))
