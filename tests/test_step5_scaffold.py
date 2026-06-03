"""Tests for Step 5 (Scaffold) — pure helpers + end-to-end with a fake candidate."""

import json
import tempfile
import unittest
from pathlib import Path

from bondo.core.steps.step5_scaffold import (
    CANARY,
    ScaffoldStep,
    _build_hardening_test_section,
    _build_task_card,
    _extract_fail_to_pass,
    _extract_repo_full_name,
    _is_test_path,
    _slugify_task_name,
    _task_toml,
)


class TestSlugifyTaskName(unittest.TestCase):
    def test_basic_slug(self):
        c = {"title": "Nested Blueprint URL prefix not applied", "number": 4037}
        self.assertEqual(_slugify_task_name(c), "nested-blueprint-url-prefix-not-applied-4037")

    def test_no_number(self):
        c = {"title": "Some bug"}
        self.assertEqual(_slugify_task_name(c), "some-bug")

    def test_falls_back_to_brief_title(self):
        c = {"brief": {"title": "From brief"}}
        self.assertEqual(_slugify_task_name(c), "from-brief")

    def test_empty(self):
        self.assertEqual(_slugify_task_name({}), "task")

    def test_caps_length(self):
        c = {"title": "x" * 100}
        result = _slugify_task_name(c)
        self.assertLessEqual(len(result), 50)


class TestExtractRepoFullName(unittest.TestCase):
    def test_github_url(self):
        p = {"repo": {"url": "https://github.com/pallets/flask"}}
        self.assertEqual(_extract_repo_full_name(p), "pallets/flask")

    def test_github_url_with_git(self):
        p = {"repo": {"url": "https://github.com/pallets/flask.git"}}
        self.assertEqual(_extract_repo_full_name(p), "pallets/flask")

    def test_no_url_falls_back_to_name(self):
        p = {"repo": {"name": "flask"}}
        self.assertEqual(_extract_repo_full_name(p), "flask")


class TestIsTestPath(unittest.TestCase):
    def test_tests_dir(self):
        self.assertTrue(_is_test_path("tests/test_foo.py"))

    def test_underscore_test_suffix(self):
        self.assertTrue(_is_test_path("src/foo_test.py"))

    def test_jest_tests(self):
        self.assertTrue(_is_test_path("src/__tests__/Foo.test.js"))

    def test_source_file_not_test(self):
        self.assertFalse(_is_test_path("src/flask/blueprints.py"))


class TestExtractFailToPass(unittest.TestCase):
    def test_extracts_added_test_functions_from_patch(self):
        candidate = {
            "fix_pr": {
                "base_sha": "abc123",
                "files": [
                    {
                        "path": "tests/test_blueprints.py",
                        "patch": (
                            "@@ -10,3 +10,15 @@\n"
                            " def existing():\n"
                            "     pass\n"
                            "+def test_nested_url_prefix():\n"
                            "+    assert True\n"
                            "+\n"
                            "+def test_nested_url_prefix_with_subdomain():\n"
                            "+    assert True\n"
                        ),
                    },
                    {
                        "path": "src/flask/blueprints.py",  # source file — should be skipped
                        "patch": "+def helper():\n    pass",
                    },
                ],
            }
        }
        ids, files = _extract_fail_to_pass(candidate)
        self.assertEqual(ids, [
            "tests/test_blueprints.py::test_nested_url_prefix",
            "tests/test_blueprints.py::test_nested_url_prefix_with_subdomain",
        ])
        self.assertEqual(files, ["tests/test_blueprints.py"])

    def test_handles_indented_test_methods(self):
        candidate = {
            "fix_pr": {
                "base_sha": "abc",
                "files": [{
                    "path": "tests/test_x.py",
                    "patch": "+    def test_indented_method(self):\n+        pass\n",
                }],
            }
        }
        ids, _ = _extract_fail_to_pass(candidate)
        self.assertEqual(ids, ["tests/test_x.py::test_indented_method"])

    def test_no_fix_pr_returns_empty(self):
        ids, files = _extract_fail_to_pass({"title": "explorer finding"})
        self.assertEqual(ids, [])
        self.assertEqual(files, [])

    def test_dedupes(self):
        candidate = {
            "fix_pr": {
                "base_sha": "abc",
                "files": [{
                    "path": "tests/test_x.py",
                    "patch": "+def test_foo():\n    pass\n+def test_foo():\n    pass",
                }],
            }
        }
        ids, _ = _extract_fail_to_pass(candidate)
        self.assertEqual(ids, ["tests/test_x.py::test_foo"])


class TestEndToEndScaffold(unittest.TestCase):
    def test_emits_full_task_directory(self):
        candidate = {
            "number": 4037,
            "title": "Nested Blueprint URL prefix not applied",
            "url": "https://github.com/pallets/flask/issues/4037",
            "source": "historian",
            "brief": {"complexity": "hard", "title": "Nested Blueprint URL prefix"},
            "fix_pr": {
                "number":   5050,
                "url":      "https://github.com/pallets/flask/pull/5050",
                "base_sha": "abc123def456",
                "head_sha": "789xyz",
                "files": [{
                    "path": "tests/test_blueprints.py",
                    "patch": "+def test_nested_url_prefix():\n    assert True",
                    "additions": 3, "deletions": 0,
                }],
                "test_files":   ["tests/test_blueprints.py"],
                "source_files": ["src/flask/blueprints.py"],
            },
        }
        dockerize_result = {
            "findings": {
                "dockerfile":      "FROM python:3.10-slim\nCOPY . /repo",
                "build_succeeded": True,
            }
        }
        profile = {
            "repo":    {"url": "https://github.com/pallets/flask", "name": "flask"},
            "testing": {"command": "pytest"},
        }

        with tempfile.TemporaryDirectory() as tmp:
            step = ScaffoldStep()
            handoff = {
                "selected":         candidate,
                "dockerize_result": dockerize_result,
                "profile":          profile,
                "output_root":      tmp,
            }
            result = step.run(handoff, Path(tmp), model=None)
            findings = result["findings"]
            task_dir = Path(findings["task_dir"])

            # All expected files written
            self.assertTrue((task_dir / "environment" / "Dockerfile").exists())
            self.assertTrue((task_dir / "instruction.md").exists())
            self.assertTrue((task_dir / "task.toml").exists())
            self.assertTrue((task_dir / "tests" / "config.json").exists())
            self.assertTrue((task_dir / "tests" / "test.sh").exists())
            self.assertTrue((task_dir / "tests" / "run_script.sh").exists())
            self.assertTrue((task_dir / "solution" / "solve.sh").exists())
            self.assertTrue((task_dir / "RUNBOOK.md").exists())

            # Canary string present in Dockerfile
            df = (task_dir / "environment" / "Dockerfile").read_text()
            self.assertIn("t-bench-canary", df)
            # base_commit reset added
            self.assertIn("git reset --hard abc123def456", df)

            # instruction.md is BLANK (just a HUMAN: comment, no LLM content)
            instr = (task_dir / "instruction.md").read_text()
            self.assertIn("HUMAN", instr)
            self.assertNotIn("Nested Blueprint", instr)  # no problem text leaked from LLM

            # config.json has fail_to_pass populated
            cfg = json.loads((task_dir / "tests" / "config.json").read_text())
            self.assertEqual(cfg["base_commit"], "abc123def456")
            self.assertEqual(cfg["fail_to_pass"], ["tests/test_blueprints.py::test_nested_url_prefix"])
            self.assertEqual(cfg["repo"], "pallets/flask")

            # RUNBOOK.md exists and references the task name
            runbook = (task_dir / "RUNBOOK.md").read_text()
            self.assertIn(findings["task_name"], runbook)
            self.assertIn("instruction.md", runbook)
            self.assertIn("evaluation harness", runbook)

    def test_emits_scaffold_for_explorer_candidate_without_fix_pr(self):
        """No fix PR → still emit a usable scaffold with TODOs."""
        candidate = {
            "title":  "Some explorer finding",
            "source": "code_analysis",
            "brief":  {"complexity": "standard"},
        }
        dockerize_result = {"findings": {"dockerfile": "FROM python:3.11", "build_succeeded": True}}
        profile = {"repo": {"url": "https://github.com/x/y"}, "testing": {"command": "pytest"}}

        with tempfile.TemporaryDirectory() as tmp:
            step = ScaffoldStep()
            result = step.run({
                "selected": candidate, "dockerize_result": dockerize_result,
                "profile": profile, "output_root": tmp,
            }, Path(tmp), model=None)
            findings = result["findings"]

            # Still produced
            self.assertTrue(Path(findings["task_dir"]).exists())
            # fail_to_pass empty (no fix PR to mine)
            self.assertEqual(findings["fail_to_pass"], [])
            # Notes mention what user needs to do
            notes_str = " ".join(findings["notes"])
            self.assertIn("fail_to_pass", notes_str)
            self.assertIn("instruction.md", notes_str)


class TestRefactoringRunbook(unittest.TestCase):
    def test_extract_runbook_stubs(self):
        section = _build_hardening_test_section({
            "was_hardened": True,
            "hardening_applied": ["Extract the parser logic"],
            "hardening_technique": "refactoring",
            "refactoring_type": "extract",
            "structural_constraints": ["original function must not be modified", "new parser module must exist"],
        })
        self.assertIn("extract", section.lower())
        self.assertIn("test_extraction_performed", section)
        self.assertIn("original function must not be modified", section)

    def test_consolidate_runbook_stubs(self):
        section = _build_hardening_test_section({
            "was_hardened": True,
            "hardening_applied": ["Unify duplicate parsers"],
            "hardening_technique": "refactoring",
            "refactoring_type": "consolidate",
        })
        self.assertIn("consolidat", section.lower())
        self.assertIn("test_consolidation_performed", section)

    def test_decompose_runbook_stubs(self):
        section = _build_hardening_test_section({
            "was_hardened": True,
            "hardening_applied": ["Split monolithic handler"],
            "hardening_technique": "refactoring",
            "refactoring_type": "decompose",
        })
        self.assertIn("decompos", section.lower())
        self.assertIn("test_decomposition_performed", section)

    def test_non_refactoring_has_no_structural_stubs(self):
        section = _build_hardening_test_section({
            "was_hardened": True,
            "hardening_applied": ["Added performance constraint"],
            "hardening_technique": "compositional",
        })
        self.assertNotIn("test_extraction_performed", section)
        self.assertNotIn("test_consolidation_performed", section)


class TestTaskCardExport(unittest.TestCase):
    """Tests for rich metadata export — complexity, contamination, env_sha, task_card.json."""

    def _make_candidate(self, **overrides):
        base = {
            "title": "Test bug",
            "number": 42,
            "source": "historian",
            "type": "bug-fix",
            "brief": {"title": "Test bug", "complexity": "hard"},
        }
        base.update(overrides)
        return base

    def test_task_toml_includes_complexity(self):
        candidate = self._make_candidate(complexity_assessment={
            "overall": "hard",
            "score": 15,
            "locality": 3,
            "scope": 3,
            "judgment": 3,
            "verifiability": 2,
            "patterns": 2,
            "dependency_depth": 2,
            "confident": True,
            "reasoning": "Multi-file fix required",
        })
        toml_text = _task_toml("test-task", candidate, {"repo": {"language": "python"}})
        self.assertIn("[complexity]", toml_text)
        self.assertIn('overall = "hard"', toml_text)
        self.assertIn("score = 15", toml_text)
        self.assertIn("confident = true", toml_text)
        self.assertIn('reasoning = "Multi-file fix required"', toml_text)

    def test_task_toml_without_complexity(self):
        candidate = self._make_candidate()  # no complexity_assessment key
        toml_text = _task_toml("test-task", candidate, {"repo": {"language": "python"}})
        self.assertNotIn("[complexity]", toml_text)

    def test_task_toml_includes_contamination(self):
        candidate = self._make_candidate(contamination={
            "overall_level": "LOW",
            "overall_score": 0.2,
            "recommendation": "accept",
            "hardening_effective": True,
        })
        toml_text = _task_toml("test-task", candidate)
        self.assertIn("[contamination]", toml_text)
        self.assertIn('overall_level = "LOW"', toml_text)
        self.assertIn("overall_score = 0.2", toml_text)
        self.assertIn('recommendation = "accept"', toml_text)
        self.assertIn("hardening_effective = true", toml_text)

    def test_task_toml_without_contamination(self):
        candidate = self._make_candidate()
        toml_text = _task_toml("test-task", candidate)
        self.assertNotIn("[contamination]", toml_text)

    def test_task_toml_includes_env_sha(self):
        toml_text = _task_toml("test-task", self._make_candidate(), env_sha="e5e8f59")
        self.assertIn('env_sha = "e5e8f59"', toml_text)

    def test_task_toml_omits_env_sha_when_empty(self):
        toml_text = _task_toml("test-task", self._make_candidate())
        self.assertNotIn("env_sha", toml_text)

    def test_task_card_json_has_all_fields(self):
        candidate = self._make_candidate(
            complexity_assessment={"overall": "hard", "score": 15},
            contamination={"overall_level": "LOW", "overall_score": 0.2},
            was_hardened=True,
            hardening_technique="compositional",
            hardening_applied=["Added perf constraint"],
            cascade_steps=[{"role": "step1", "description": "first"}],
            refactoring_type=None,
        )
        profile = {"repo": {"language": "python", "loc": 5000, "url": "https://github.com/x/y"}}
        dockerize_result = {"findings": {"dockerfile": "FROM python:3.11", "build_succeeded": True}}

        raw = _build_task_card(candidate, profile, dockerize_result, "test-task-42")
        card = json.loads(raw)

        self.assertEqual(card["task_id"], "test-task-42")
        self.assertEqual(card["version"], "1.0")
        self.assertEqual(card["complexity"]["overall"], "hard")
        self.assertEqual(card["contamination"]["overall_level"], "LOW")
        self.assertTrue(card["hardening"]["was_hardened"])
        self.assertEqual(card["hardening"]["technique"], "compositional")
        self.assertEqual(card["hardening"]["twists_applied"], ["Added perf constraint"])
        self.assertEqual(card["repo"]["language"], "python")
        self.assertEqual(card["repo"]["url"], "https://github.com/x/y")
        self.assertIn("env_sha", card["environment"])
        self.assertEqual(card["source"], "historian")

    def test_task_card_json_empty_metadata(self):
        """Candidate without complexity/contamination still produces valid JSON."""
        candidate = self._make_candidate()
        profile = {"repo": {}}
        dockerize_result = {}

        raw = _build_task_card(candidate, profile, dockerize_result, "bare-task")
        card = json.loads(raw)

        self.assertEqual(card["task_id"], "bare-task")
        self.assertEqual(card["complexity"], {})
        self.assertEqual(card["contamination"], {})
        self.assertFalse(card["hardening"]["was_hardened"])

    def test_end_to_end_emits_task_card_json(self):
        """Integration: ScaffoldStep.run() writes task_card.json to disk."""
        candidate = self._make_candidate(
            complexity_assessment={"overall": "medium", "score": 10},
            contamination={"overall_level": "NONE", "overall_score": 0.0},
            fix_pr={"base_sha": "abc123", "number": 99, "files": []},
        )
        dockerize_result = {"findings": {"dockerfile": "FROM python:3.11", "build_succeeded": True}}
        profile = {"repo": {"url": "https://github.com/x/y", "language": "python"}, "testing": {"command": "pytest"}}

        with tempfile.TemporaryDirectory() as tmp:
            step = ScaffoldStep()
            result = step.run({
                "selected": candidate,
                "dockerize_result": dockerize_result,
                "profile": profile,
                "output_root": tmp,
            }, Path(tmp), model=None)
            findings = result["findings"]
            task_dir = Path(findings["task_dir"])

            # task_card.json exists
            card_path = task_dir / "task_card.json"
            self.assertTrue(card_path.exists())
            card = json.loads(card_path.read_text())
            self.assertEqual(card["complexity"]["overall"], "medium")
            self.assertEqual(card["contamination"]["overall_level"], "NONE")

            # task.toml has the new sections
            toml_text = (task_dir / "task.toml").read_text()
            self.assertIn("[complexity]", toml_text)
            self.assertIn("[contamination]", toml_text)
            self.assertIn("env_sha", toml_text)

            # task_card.json listed in emitted_files
            self.assertIn("task_card.json", findings["emitted_files"])


if __name__ == "__main__":
    unittest.main()
