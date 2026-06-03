from typing import Optional, List
"""Repo Hunter Pipeline — orchestrates the step-by-step analysis flow.

Each step: f(previous_output, instructions, repo) → output
Each step does Python work + optional LLM reasoning.
Full output saved per step. Handoffs derived on read by the consumer.
"""

import json
import time
from pathlib import Path


REPO_HUNTER_DIR = ".repo-hunter"
SCHEMA_VERSION = 1


class StepOutput:
    """Full output from a pipeline step."""

    def __init__(self, step_name: str, findings: dict, reasoning: Optional[dict] = None):
        self.step_name = step_name
        self.findings = findings
        self.reasoning = reasoning
        self.timestamp = time.time()

    def to_dict(self) -> dict:
        result = {
            "_schema": SCHEMA_VERSION,
            "_step": self.step_name,
            "_timestamp": self.timestamp,
            "findings": self.findings,
        }
        if self.reasoning:
            result["reasoning"] = self.reasoning
        return result

    def save(self, repo_path: Path):
        out_dir = repo_path / REPO_HUNTER_DIR
        out_dir.mkdir(exist_ok=True)
        filepath = out_dir / f"{self.step_name}.json"
        filepath.write_text(json.dumps(self.to_dict(), indent=2, default=str))
        return filepath

    @staticmethod
    def load(repo_path: Path, step_name: str) -> Optional[dict]:
        filepath = repo_path / REPO_HUNTER_DIR / f"{step_name}.json"
        if filepath.exists():
            data = json.loads(filepath.read_text())
            if data.get("_schema") == SCHEMA_VERSION:
                return data
        return None


class Step:
    """Base class for pipeline steps."""

    name: str = "unnamed"

    def extract_handoff(self, previous_data: dict) -> dict:
        """Consumer-defined: extract only what THIS step needs from previous output."""
        return previous_data

    def gather(self, handoff: dict, repo_path: Path) -> dict:
        """Python work — heuristics, file reading, counting. Fast, free."""
        raise NotImplementedError

    def reason(self, handoff: dict, findings: dict, model: Optional[str] = None) -> Optional[dict]:
        """LLM reasoning — enriches findings with intelligence. None in Phase 1."""
        return None

    def run(self, previous_data: dict, repo_path: Path, model: Optional[str] = None) -> dict:
        from repo_hunter.core.logger import op
        with op("pipeline", "step", name=self.name) as step_op:
            handoff = self.extract_handoff(previous_data)
            findings = self.gather(handoff, repo_path)
            reasoning = self.reason(handoff, findings, model)

            output = StepOutput(self.name, findings, reasoning)
            output.save(repo_path)
            step_op.set(reasoning=bool(reasoning))

            return output.to_dict()


class Pipeline:
    """Runs steps in sequence, passing outputs forward."""

    def __init__(self, steps: List[Step]):
        self.steps = steps

    def run(self, initial_input: dict, repo_path: Path, model: Optional[str] = None) -> dict:
        current = initial_input
        for step in self.steps:
            current = step.run(current, repo_path, model)
        return current
