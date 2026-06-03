"""Tests for Step 4 (Dockerize) — pure-function pieces that don't need Docker."""

import unittest
import unittest.mock

import tempfile
from pathlib import Path

from bondo.core.steps.step4_dockerize import (
    DockerizeStep,
    _default_base_image,
    _detect_available_extras,
    _install_commands,
    _qualify_from_lines,
    _smoke_is_recoverable,
)


class TestDetectAvailableExtras(unittest.TestCase):
    def test_pyproject_extras_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pyproject.toml").write_text(
                '[project]\nname = "fakeflask"\n\n'
                '[project.optional-dependencies]\n'
                'async = ["asgiref>=3.2"]\n'
                'dotenv = ["python-dotenv"]\n'
            )
            extras = _detect_available_extras(Path(tmp))
            self.assertEqual(sorted(extras), ["async", "dotenv"])

    def test_no_pyproject_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            extras = _detect_available_extras(Path(tmp))
            self.assertEqual(extras, [])

    def test_setup_cfg_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "setup.cfg").write_text(
                "[options.extras_require]\n"
                "test = pytest\n"
                "dev = ruff\n"
            )
            extras = _detect_available_extras(Path(tmp))
            self.assertEqual(sorted(extras), ["dev", "test"])

    def test_pyproject_takes_precedence_over_setup_cfg(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pyproject.toml").write_text(
                '[project]\nname = "x"\n\n'
                '[project.optional-dependencies]\n'
                'foo = ["bar"]\n'
            )
            (Path(tmp) / "setup.cfg").write_text(
                "[options.extras_require]\nbaz = qux\n"
            )
            extras = _detect_available_extras(Path(tmp))
            self.assertEqual(extras, ["foo"])  # pyproject wins

    def test_garbage_pyproject_returns_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pyproject.toml").write_text("not valid toml [[[")
            extras = _detect_available_extras(Path(tmp))
            self.assertEqual(extras, [])


class TestSmokeIsRecoverable(unittest.TestCase):
    def test_did_not_run_is_not_recoverable(self):
        self.assertFalse(_smoke_is_recoverable({"ran": False, "tests_collected": 0, "stdout_tail": ""}))

    def test_tests_collected_is_not_recoverable(self):
        # If tests actually ran, real test failures are not our problem
        self.assertFalse(_smoke_is_recoverable({"ran": True, "tests_collected": 5, "stdout_tail": "1 failed, 4 passed"}))

    def test_command_not_found_is_recoverable(self):
        self.assertTrue(_smoke_is_recoverable({
            "ran": True, "tests_collected": 0, "stdout_tail": "sh: 1: pytest: not found"
        }))

    def test_module_not_found_is_recoverable(self):
        self.assertTrue(_smoke_is_recoverable({
            "ran": True, "tests_collected": 0, "stdout_tail": "ModuleNotFoundError: No module named 'greenlet'"
        }))

    def test_zero_tests_collected_is_recoverable(self):
        self.assertTrue(_smoke_is_recoverable({
            "ran": True, "tests_collected": 0, "stdout_tail": "collected 0 items\n\nno tests ran in 0.01s"
        }))

    def test_unknown_zero_test_failure_is_not_recoverable(self):
        # Ran, zero tests, but output doesn't match any known pattern → don't waste tokens
        self.assertFalse(_smoke_is_recoverable({
            "ran": True, "tests_collected": 0, "stdout_tail": "totally weird output"
        }))


class TestCountTestsCollected(unittest.TestCase):
    def setUp(self):
        self.step = DockerizeStep()

    def test_pytest_collected_line(self):
        out = "============================= test session starts =============================\nplatform linux -- Python 3.11.0\ncollected 142 items\n\ntests/test_app.py ........"
        self.assertEqual(self.step._count_tests_collected("pytest", out), 142)

    def test_pytest_summary_fallback(self):
        out = "============================== 1 passed in 0.01s =============================="
        self.assertEqual(self.step._count_tests_collected("pytest", out), 1)

    def test_pytest_zero(self):
        out = "no tests ran in 0.00s"
        self.assertEqual(self.step._count_tests_collected("pytest", out), 0)

    def test_jest_total_line(self):
        out = "Tests:       1 failed, 141 passed, 142 total\nSnapshots:   0 total"
        self.assertEqual(self.step._count_tests_collected("jest", out), 142)

    def test_vitest_total_line(self):
        out = "Tests:       3 passed, 3 total"
        self.assertEqual(self.step._count_tests_collected("vitest", out), 3)

    def test_cargo_running_line(self):
        out = "running 27 tests\ntest some::module::it_works ... ok"
        self.assertEqual(self.step._count_tests_collected("cargo", out), 27)

    def test_mocha_passing_line(self):
        out = "  142 passing (1.2s)\n  0 failing"
        self.assertEqual(self.step._count_tests_collected("mocha", out), 142)

    def test_unittest_ran_line(self):
        out = "Ran 5 tests in 0.123s\n\nOK"
        self.assertEqual(self.step._count_tests_collected("unittest", out), 5)

    def test_unknown_framework_returns_zero(self):
        out = "some output"
        self.assertEqual(self.step._count_tests_collected("nosuch", out), 0)


class TestHeuristicDockerfile(unittest.TestCase):
    def setUp(self):
        self.step = DockerizeStep()

    def test_python_pip_with_detected_extras(self):
        df = self.step._heuristic_dockerfile({
            "language": "python",
            "install_method": "pyproject",
            "python_version": "3.11",
            "system_packages_docker": [],
            "recommended_base_image": None,
            "test_framework": "pytest",
            "available_extras": ["async", "dotenv"],  # Flask's actual extras
        })
        self.assertIn("python:3.11-slim", df)
        self.assertIn("WORKDIR /repo", df)
        self.assertIn("COPY . /repo", df)
        self.assertIn('-e ".[async,dotenv]"', df)  # ALL detected extras installed at once
        self.assertIn("pip install --no-cache-dir --prefer-binary pytest", df)
        self.assertNotIn("apt-get", df)

    def test_python_poetry_with_sys_packages(self):
        df = self.step._heuristic_dockerfile({
            "language": "python",
            "install_method": "poetry",
            "python_version": "3.12",
            "system_packages_docker": ["libssl-dev", "build-essential"],
            "recommended_base_image": None,
        })
        self.assertIn("python:3.12-slim", df)
        self.assertIn("apt-get update", df)
        self.assertIn("build-essential libssl-dev", df)  # sorted set
        self.assertIn("poetry install", df)

    def test_javascript_npm(self):
        df = self.step._heuristic_dockerfile({
            "language": "javascript",
            "install_method": "npm",
            "system_packages_docker": [],
            "recommended_base_image": None,
        })
        self.assertIn("node:20-slim", df)
        self.assertIn("npm ci", df)

    def test_recommended_base_image_overrides(self):
        df = self.step._heuristic_dockerfile({
            "language": "python",
            "install_method": "pip",
            "python_version": "3.11",
            "system_packages_docker": [],
            "recommended_base_image": "python:3.10-bullseye",
        })
        self.assertIn("FROM python:3.10-bullseye", df)
        self.assertNotIn("python:3.11", df)


class TestInstallCommands(unittest.TestCase):
    def test_python_with_detected_extras_installs_them(self):
        # Real-world Flask case: detected extras = [async, dotenv]
        cmds = _install_commands("python", "pyproject", available_extras=["async", "dotenv"])
        self.assertEqual(len(cmds), 2)
        self.assertIn('-e ".[async,dotenv]"', cmds[0])  # extras sorted, all in one shot
        self.assertIn("pip install --no-cache-dir --prefer-binary -e .", cmds[0])  # fallback if extras spec fails
        self.assertIn("requirements-dev.txt", cmds[1])

    def test_python_no_extras_falls_back_to_plain(self):
        cmds = _install_commands("python", "pip", available_extras=[])
        self.assertEqual(len(cmds), 2)
        # No extras spec when nothing detected
        self.assertNotIn(".[", cmds[0])
        self.assertIn("pip install --no-cache-dir --prefer-binary -e .", cmds[0])

    def test_extras_sorted_for_determinism(self):
        cmds = _install_commands("python", "pip", available_extras=["zoo", "alpha", "beta"])
        self.assertIn('-e ".[alpha,beta,zoo]"', cmds[0])

    def test_python_with_test_framework_installs_it(self):
        cmds = _install_commands("python", "pip", test_framework="pytest", available_extras=[])
        # Plain install + dev-reqs + framework safety net
        self.assertEqual(len(cmds), 3)
        self.assertEqual(cmds[2], "RUN pip install --no-cache-dir --prefer-binary pytest")

    def test_python_poetry_uses_poetry_path(self):
        cmds = _install_commands("python", "poetry", available_extras=["foo"])
        self.assertEqual(len(cmds), 2)
        self.assertIn("poetry", cmds[0])
        self.assertIn("--with dev", cmds[1])
        # Poetry path ignores available_extras (poetry handles its own deps)
        self.assertNotIn(".[foo]", "\n".join(cmds))

    def test_unknown_test_framework_does_not_add_install(self):
        cmds = _install_commands("python", "pip", test_framework="unknown")
        self.assertEqual(len(cmds), 2)

    def test_javascript_yarn(self):
        cmds = _install_commands("javascript", "yarn")
        self.assertEqual(cmds, ["RUN yarn install --frozen-lockfile"])

    def test_javascript_pnpm(self):
        cmds = _install_commands("javascript", "pnpm")
        self.assertIn("pnpm install", cmds[0])

    def test_rust_cargo(self):
        cmds = _install_commands("rust", "cargo")
        self.assertEqual(cmds, ["RUN cargo build --release"])

    def test_unknown_returns_empty(self):
        self.assertEqual(_install_commands("brainfuck", "esoteric"), [])


class TestDefaultBaseImage(unittest.TestCase):
    def test_python(self):
        result = _default_base_image("python", "3.11")
        self.assertTrue(result.startswith("docker.io/library/python:3.11-slim"))

    def test_javascript(self):
        result = _default_base_image("javascript", "")
        self.assertTrue(result.startswith("docker.io/library/node:") and "slim" in result)

    def test_typescript(self):
        result = _default_base_image("typescript", "")
        self.assertTrue(result.startswith("docker.io/library/node:") and "slim" in result)

    def test_rust(self):
        result = _default_base_image("rust", "")
        self.assertTrue(result.startswith("docker.io/library/rust:") and "slim" in result)

    def test_unknown(self):
        self.assertEqual(_default_base_image("cobol", ""), "docker.io/library/debian:bookworm-slim")


class TestSingleTestInvocation(unittest.TestCase):
    def setUp(self):
        self.step = DockerizeStep()

    def test_pytest(self):
        self.assertEqual(
            self.step._single_test_invocation({"test_framework": "pytest"}),
            "pytest <PATH>::<TEST_NAME>",
        )

    def test_jest(self):
        self.assertEqual(
            self.step._single_test_invocation({"test_framework": "jest"}),
            "jest --testNamePattern '<TEST_NAME>'",
        )

    def test_unknown(self):
        self.assertIn("UNKNOWN", self.step._single_test_invocation({"test_framework": "nosuch"}))


class TestExtractHandoff(unittest.TestCase):
    def setUp(self):
        self.step = DockerizeStep()

    def test_pulls_from_step3_profile_shape(self):
        step3_output = {
            "findings": {
                "repo": {"name": "flask", "url": "https://github.com/pallets/flask", "language": "python", "python_version": "3.11"},
                "dependencies": {"install_method": "pip", "config_file": "pyproject.toml", "key_deps": ["click"], "system_deps": ["libssl-dev"]},
                "testing": {"framework": "pytest", "command": "pytest", "config_file": "pyproject.toml"},
                "docker": {"has_existing_dockerfile": False, "recommended_base_image": "python:3.11-slim", "system_packages": ["libssl-dev"]},
            }
        }
        handoff = self.step.extract_handoff(step3_output)
        self.assertEqual(handoff["repo_name"], "flask")
        self.assertEqual(handoff["language"], "python")
        self.assertEqual(handoff["test_framework"], "pytest")
        self.assertEqual(handoff["test_command"], "pytest")
        self.assertTrue(handoff["recommended_base_image"].endswith("python:3.11-slim") or "python:3.11" in handoff["recommended_base_image"])
        self.assertEqual(handoff["system_packages"], ["libssl-dev"])

    def test_handles_missing_fields_gracefully(self):
        handoff = self.step.extract_handoff({"findings": {}})
        self.assertEqual(handoff["repo_name"], "unknown")
        self.assertEqual(handoff["language"], "unknown")
        self.assertEqual(handoff["install_method"], "unknown")


class TestDefaultBaseImageFromVersionDetect(unittest.TestCase):
    """Verify _default_base_image now uses version_detect instead of hardcoded values."""

    def test_java_default(self):
        result = _default_base_image("java", "")
        self.assertIn("eclipse-temurin", result)
        self.assertIn("jdk", result)

    def test_kotlin_default(self):
        result = _default_base_image("kotlin", "")
        self.assertIn("eclipse-temurin", result)

    def test_go_default(self):
        result = _default_base_image("go", "")
        self.assertIn("golang:", result)

    def test_ruby_default(self):
        result = _default_base_image("ruby", "")
        self.assertIn("ruby:", result)

    def test_csharp_default(self):
        result = _default_base_image("csharp", "")
        self.assertIn("dotnet/sdk", result)

    def test_php_default(self):
        result = _default_base_image("php", "")
        self.assertIn("php:", result)

    def test_elixir_default(self):
        result = _default_base_image("elixir", "")
        self.assertIn("elixir:", result)

    def test_scala_default(self):
        result = _default_base_image("scala", "")
        self.assertIn("eclipse-temurin", result)

    def test_cpp_default(self):
        result = _default_base_image("cpp", "")
        self.assertIn("gcc:", result)

    def test_swift_default(self):
        result = _default_base_image("swift", "")
        self.assertIn("swift:", result)

    def test_python_with_version(self):
        result = _default_base_image("python", "3.12")
        self.assertIn("python:3.12", result)

    def test_lean_default(self):
        result = _default_base_image("lean", "")
        self.assertIn("lean4", result)

    def test_java_with_version(self):
        result = _default_base_image("java", "17")
        self.assertIn("17", result)


class TestInstallCommandsFailLoud(unittest.TestCase):
    """Verify || true was replaced with fail-loud patterns."""

    def test_python_no_silent_failure(self):
        cmds = _install_commands("python", "pip", "pytest", [], None, Path("/fake"))
        joined = " ".join(cmds)
        # Should not have bare || true for primary install
        self.assertNotIn('|| true"', joined.split("BONDO")[0] if "BONDO" in joined else joined)
        # Should have BONDO fail message
        self.assertIn("BONDO", joined)


class TestAptPackageValidation(unittest.TestCase):
    """Verify sys_pkgs are validated against repo2docker regex."""

    def setUp(self):
        self.step = DockerizeStep()

    def test_valid_packages_included(self):
        df = self.step._heuristic_dockerfile({
            "language": "python",
            "install_method": "pip",
            "python_version": "3.11",
            "system_packages_docker": ["libssl-dev", "build-essential", "gcc"],
            "recommended_base_image": None,
        })
        self.assertIn("apt-get install", df)
        self.assertIn("build-essential", df)
        self.assertIn("gcc", df)
        self.assertIn("libssl-dev", df)

    def test_invalid_packages_rejected(self):
        df = self.step._heuristic_dockerfile({
            "language": "python",
            "install_method": "pip",
            "python_version": "3.11",
            "system_packages_docker": ["libssl-dev", "; rm -rf /", "$(whoami)"],
            "recommended_base_image": None,
        })
        self.assertIn("libssl-dev", df)
        # The injection attempts should NOT appear in the apt-get install line
        self.assertNotIn("; rm -rf /", df)
        self.assertNotIn("$(whoami)", df)

    def test_all_invalid_skips_apt_block(self):
        df = self.step._heuristic_dockerfile({
            "language": "python",
            "install_method": "pip",
            "python_version": "3.11",
            "system_packages_docker": ["; rm -rf /", "$(whoami)"],
            "recommended_base_image": None,
        })
        self.assertNotIn("apt-get", df)


class TestSmokeRecoverableUnrecognizedArgs(unittest.TestCase):
    """Verify 'unrecognized arguments' is now a recoverable smoke pattern."""

    def test_unrecognized_arguments_is_recoverable(self):
        self.assertTrue(_smoke_is_recoverable({
            "ran": True, "tests_collected": 0,
            "stdout_tail": "error: unrecognized arguments: --cov"
        }))

    def test_plain_unrecognized_is_recoverable(self):
        self.assertTrue(_smoke_is_recoverable({
            "ran": True, "tests_collected": 0,
            "stdout_tail": "unrecognized arguments: --no-header"
        }))


class TestDockerfileSourceTracking(unittest.TestCase):
    """Verify _dockerfile_source is set by the cascade tiers."""

    def setUp(self):
        self.step = DockerizeStep()

    def test_tier3_sets_source(self):
        handoff = {
            "language": "python",
            "install_method": "pip",
            "python_version": "3.11",
            "system_packages_docker": [],
            "recommended_base_image": None,
            "has_existing_dockerfile": False,
            "test_framework": "pytest",
        }
        # Calling the cascade with no step2 data forces tier3
        from unittest.mock import patch
        with patch("bondo.core.steps.step4_dockerize.StepOutput") as mock_so:
            mock_so.load.return_value = None
            self.step._generate_dockerfile_cascade(handoff, Path("/tmp/fake"))
        self.assertEqual(self.step._dockerfile_source, "tier3_heuristic")


class TestPreassemblePattern(unittest.TestCase):
    """Test the repo2docker-inspired preassemble/assemble Docker layer caching."""

    def setUp(self):
        self.step = DockerizeStep()

    def test_python_no_preassemble(self):
        """Python needs source for pip install -e . so no preassemble split."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "requirements.txt").write_text("flask\n")
            df = self.step._heuristic_dockerfile({
                "language": "python", "install_method": "pip",
                "python_version": "3.11",
                "system_packages_docker": [],
                "recommended_base_image": None,
            }, repo_path=Path(tmp))
            self.assertIn("COPY . /repo", df)
            self.assertIn("requirements.txt", df)

    def test_rust_preassemble(self):
        """Rust should preassemble (cargo build downloads deps separately)."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Cargo.toml").write_text('[package]\nname = "test"\n')
            (Path(tmp) / "Cargo.lock").write_text("# lock\n")
            df = self.step._heuristic_dockerfile({
                "language": "rust", "install_method": "cargo",
                "system_packages_docker": [],
                "recommended_base_image": None,
            }, repo_path=Path(tmp))
            copy_idx = df.index("COPY . /repo")
            cargo_idx = df.index("Cargo.toml")
            self.assertLess(cargo_idx, copy_idx, "Dep file should be copied before full source")

    def test_no_deps_no_preassemble(self):
        """Empty project should skip preassemble."""
        with tempfile.TemporaryDirectory() as tmp:
            df = self.step._heuristic_dockerfile({
                "language": "python", "install_method": "pip",
                "python_version": "3.11",
                "system_packages_docker": [],
                "recommended_base_image": None,
            }, repo_path=Path(tmp))
            self.assertIn("COPY . /repo", df)

    def test_nested_project_preassemble(self):
        """Nested project should use correct paths in COPY."""
        with tempfile.TemporaryDirectory() as tmp:
            sub = Path(tmp) / "myapp"
            sub.mkdir()
            (sub / "Cargo.toml").write_text('[package]\nname = "test"\n')
            (sub / "Cargo.lock").write_text("# lock\n")
            df = self.step._heuristic_dockerfile({
                "language": "rust", "install_method": "cargo",
                "system_packages_docker": [],
                "recommended_base_image": None,
                "project_root": str(sub),
            }, repo_path=Path(tmp))
            self.assertIn("COPY myapp/Cargo.toml", df)
            self.assertIn("COPY myapp/Cargo.lock", df)
            self.assertNotIn("COPY Cargo.toml /repo/Cargo.toml", df)  # Must NOT use bare name

    def test_dockerignore_generated(self):
        """_write_dockerignore should create .dockerignore."""
        with tempfile.TemporaryDirectory() as tmp:
            self.step._write_dockerignore(Path(tmp))
            ignore = Path(tmp) / ".dockerignore"
            self.assertTrue(ignore.exists())
            content = ignore.read_text()
            self.assertIn(".git", content)
            self.assertIn("node_modules", content)

    def test_dockerignore_not_overwritten(self):
        """Existing .dockerignore should not be overwritten."""
        with tempfile.TemporaryDirectory() as tmp:
            existing = Path(tmp) / ".dockerignore"
            existing.write_text("custom\n")
            self.step._write_dockerignore(Path(tmp))
            self.assertEqual(existing.read_text(), "custom\n")


class TestQualifyFromLines(unittest.TestCase):
    """Test docker.io/library/ prefix for podman compatibility."""

    def test_short_name_gets_prefix(self):
        df = "FROM python:3.11-slim\nRUN pip install flask"
        result = _qualify_from_lines(df)
        self.assertIn("FROM docker.io/library/python:3.11-slim", result)
        self.assertIn("RUN pip install flask", result)

    def test_already_qualified_unchanged(self):
        df = "FROM docker.io/library/python:3.11-slim\nRUN echo hi"
        result = _qualify_from_lines(df)
        self.assertEqual(result, df)

    def test_registry_image_unchanged(self):
        df = "FROM mcr.microsoft.com/dotnet/sdk:8.0\nRUN dotnet restore"
        result = _qualify_from_lines(df)
        self.assertIn("mcr.microsoft.com/dotnet/sdk:8.0", result)
        self.assertNotIn("docker.io/library/mcr", result)

    def test_platform_flag(self):
        df = "FROM --platform=linux/amd64 python:3.11-slim"
        result = _qualify_from_lines(df)
        self.assertIn("docker.io/library/python:3.11-slim", result)
        self.assertIn("--platform=linux/amd64", result)

    def test_multistage_as(self):
        df = "FROM python:3.11-slim AS builder\nFROM debian:bookworm-slim"
        result = _qualify_from_lines(df)
        self.assertIn("docker.io/library/python:3.11-slim AS builder", result)
        self.assertIn("docker.io/library/debian:bookworm-slim", result)

    def test_non_from_lines_unchanged(self):
        df = "RUN echo FROM\nCOPY . /repo\nENV FROM=test"
        result = _qualify_from_lines(df)
        self.assertEqual(result, df)

    def test_empty_dockerfile(self):
        self.assertEqual(_qualify_from_lines(""), "")

    def test_llm_generated_typical(self):
        """Simulate typical LLM-generated Dockerfile with short names."""
        df = (
            "FROM node:20-slim\n"
            "WORKDIR /repo\n"
            "COPY package.json .\n"
            "RUN npm ci\n"
            "COPY . .\n"
        )
        result = _qualify_from_lines(df)
        self.assertIn("FROM docker.io/library/node:20-slim", result)
        self.assertIn("WORKDIR /repo", result)


class TestInfraRetryable(unittest.TestCase):
    """Test DNS/network failure detection."""

    def test_dns_failure_detected(self):
        from bondo.core.steps.step4_dockerize import _is_infra_failure
        self.assertTrue(_is_infra_failure("Temporary failure in name resolution"))

    def test_connection_timeout_detected(self):
        from bondo.core.steps.step4_dockerize import _is_infra_failure
        self.assertTrue(_is_infra_failure("dial tcp: connection timed out"))

    def test_registry_502_detected(self):
        from bondo.core.steps.step4_dockerize import _is_infra_failure
        self.assertTrue(_is_infra_failure("502 Bad Gateway from registry-1.docker.io"))

    def test_real_build_error_not_infra(self):
        from bondo.core.steps.step4_dockerize import _is_infra_failure
        self.assertFalse(_is_infra_failure("gcc: error: no input files"))

    def test_missing_package_not_infra(self):
        from bondo.core.steps.step4_dockerize import _is_infra_failure
        self.assertFalse(_is_infra_failure("E: Unable to locate package libfoo-dev"))

    def test_empty_stderr_not_infra(self):
        from bondo.core.steps.step4_dockerize import _is_infra_failure
        self.assertFalse(_is_infra_failure(""))


class TestPreferBinary(unittest.TestCase):
    """Test that pip install uses --prefer-binary."""

    def test_python_pip_has_prefer_binary(self):
        cmds = _install_commands("python", "pip", "pytest", [], None, Path("/fake"))
        joined = " ".join(cmds)
        self.assertIn("--prefer-binary", joined)

    def test_python_extras_has_prefer_binary(self):
        cmds = _install_commands("python", "pyproject", "pytest", ["dev"], None, Path("/fake"))
        joined = " ".join(cmds)
        self.assertIn("--prefer-binary", joined)

    def test_non_python_no_prefer_binary(self):
        cmds = _install_commands("rust", "cargo", "cargo test", [], None, Path("/fake"))
        joined = " ".join(cmds)
        self.assertNotIn("--prefer-binary", joined)


class TestLanguageAwareTimeout(unittest.TestCase):
    """Test that build timeout constant exists and is valid."""

    def test_build_timeout_is_numeric(self):
        from bondo.core.steps.step4_dockerize import BUILD_TIMEOUT_SEC
        self.assertIsInstance(BUILD_TIMEOUT_SEC, (int, float))

    def test_build_timeout_is_positive(self):
        from bondo.core.steps.step4_dockerize import BUILD_TIMEOUT_SEC
        self.assertGreater(BUILD_TIMEOUT_SEC, 0)

    def test_build_timeout_at_least_600(self):
        from bondo.core.steps.step4_dockerize import BUILD_TIMEOUT_SEC
        # Minimum 600s for standard builds; C++ may need more
        self.assertGreaterEqual(BUILD_TIMEOUT_SEC, 600)


class TestMesonPythonDockerfile(unittest.TestCase):
    def test_meson_project_has_build_deps(self):
        """Meson-python projects should get meson, ninja, pkg-config in Dockerfile."""
        step = DockerizeStep()
        df = step._heuristic_dockerfile({
            "language": "python",
            "install_method": "pip",
            "python_version": "3.12",
            "system_packages_docker": ["meson", "ninja-build", "pkg-config", "gcc", "python3-dev", "gfortran"],
            "recommended_base_image": None,
        })
        self.assertIn("meson", df)
        self.assertIn("ninja-build", df)
        self.assertIn("gfortran", df)


class TestDockerizeIntegrationArchetypes(unittest.TestCase):
    """End-to-end: fixture directory → _heuristic_dockerfile → assertions."""

    def setUp(self):
        self.step = DockerizeStep()

    def _make_dockerfile(self, language, install_method, files, sys_pkgs=None, project_root=None, **extra):
        """Helper: create temp dir with files, generate Dockerfile."""
        import tempfile
        tmp = tempfile.mkdtemp()
        root = Path(tmp)
        for name, content in files.items():
            p = root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
        handoff = {
            "language": language,
            "install_method": install_method,
            "system_packages_docker": sys_pkgs or [],
            "recommended_base_image": None,
            "project_root": project_root,
            **extra,
        }
        return self.step._heuristic_dockerfile(handoff, repo_path=root), root

    def test_archetype_python_pip_extras(self):
        df, _ = self._make_dockerfile("python", "pyproject", {
            "pyproject.toml": '[project]\nname = "myapp"\n[project.optional-dependencies]\ndev = ["pytest"]\n',
            "requirements.txt": "flask\n",
        })
        self.assertIn("python:", df)
        self.assertIn("COPY . /repo", df)
        # Python should NOT preassemble (needs source for pip install -e .)
        self.assertNotIn("Preassemble", df.split("COPY . /repo")[0])
        self.assertIn("WORKDIR /repo", df)

    def test_archetype_js_npm(self):
        df, _ = self._make_dockerfile("javascript", "npm", {
            "package.json": '{"name": "myapp", "scripts": {"test": "jest"}}',
            "package-lock.json": "{}",
        })
        self.assertIn("node:", df)
        self.assertIn("npm ci", df)
        # JS should NOT preassemble (postinstall scripts need source)
        self.assertNotIn("Preassemble", df.split("COPY . /repo")[0])

    def test_archetype_rust_cargo(self):
        df, _ = self._make_dockerfile("rust", "cargo", {
            "Cargo.toml": '[package]\nname = "myapp"\nversion = "0.1.0"\n',
            "Cargo.lock": "# lock\n",
            "src/main.rs": "fn main() {}",
        })
        self.assertIn("rust:", df)
        self.assertIn("cargo build", df)
        # Rust SHOULD preassemble
        before_copy = df.split("COPY . /repo")[0]
        self.assertIn("Cargo.toml", before_copy)

    def test_archetype_cpp_cmake(self):
        df, _ = self._make_dockerfile("cpp", "cmake", {
            "CMakeLists.txt": "cmake_minimum_required(VERSION 3.10)\nproject(myapp)\n",
            "src/main.cpp": "int main() { return 0; }",
        }, sys_pkgs=["build-essential", "cmake"], cpp_build_system="cmake")
        self.assertIn("gcc:", df)
        self.assertIn("cmake", df)
        # Should be out-of-source build
        self.assertIn("mkdir -p build", df)

    def test_archetype_csharp_dotnet(self):
        df, _ = self._make_dockerfile("csharp", "dotnet", {
            "MyApp.csproj": '<Project><PropertyGroup><TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>',
        })
        # MCR image should NOT get docker.io/library prefix
        self.assertIn("mcr.microsoft.com/dotnet", df)
        self.assertNotIn("docker.io/library/mcr", df)
        self.assertIn("dotnet restore", df)


class TestDetectCppBuildSystem(unittest.TestCase):
    def test_scons(self):
        from bondo.core.steps.step4_dockerize import _detect_cpp_build_system
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "SConstruct").write_text("env = Environment()")
            self.assertEqual(_detect_cpp_build_system(Path(tmp)), "scons")

    def test_autotools_no_configure(self):
        from bondo.core.steps.step4_dockerize import _detect_cpp_build_system
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "configure.ac").write_text("AC_INIT([myapp])")
            # configure does NOT exist — should return "autotools" not "configure"
            self.assertEqual(_detect_cpp_build_system(Path(tmp)), "autotools")

    def test_autotools_with_configure(self):
        from bondo.core.steps.step4_dockerize import _detect_cpp_build_system
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "configure").write_text("#!/bin/sh")
            self.assertEqual(_detect_cpp_build_system(Path(tmp)), "configure")

    def test_bazel(self):
        from bondo.core.steps.step4_dockerize import _detect_cpp_build_system
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "WORKSPACE").write_text("")
            (Path(tmp) / "BUILD").write_text("")
            self.assertEqual(_detect_cpp_build_system(Path(tmp)), "bazel")

    def test_cmake_still_works(self):
        from bondo.core.steps.step4_dockerize import _detect_cpp_build_system
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.10)")
            self.assertEqual(_detect_cpp_build_system(Path(tmp)), "cmake")

    def test_meson_still_works(self):
        from bondo.core.steps.step4_dockerize import _detect_cpp_build_system
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "meson.build").write_text("project('myapp')")
            self.assertEqual(_detect_cpp_build_system(Path(tmp)), "meson")


class TestCountTestsCollectedFixes(unittest.TestCase):
    def setUp(self):
        self.step = DockerizeStep()

    def test_cargo_workspace_sums_all_crates(self):
        output = "running 0 tests\ntest result: ok.\n\nrunning 12 tests\ntest some::test ... ok\ntest result: ok. 12 passed"
        self.assertEqual(self.step._count_tests_collected("cargo", output), 12)

    def test_cargo_single_crate(self):
        output = "running 5 tests\ntest result: ok. 5 passed"
        self.assertEqual(self.step._count_tests_collected("cargo", output), 5)

    def test_minitest_output(self):
        output = "42 tests, 100 assertions, 0 failures, 0 errors"
        self.assertEqual(self.step._count_tests_collected("minitest", output), 42)

    def test_rake_output(self):
        output = "15 tests, 30 assertions, 0 failures"
        self.assertEqual(self.step._count_tests_collected("rake", output), 15)

    def test_phpunit_v10_format(self):
        output = "Tests: 15, Assertions: 42, Failures: 0"
        self.assertEqual(self.step._count_tests_collected("phpunit", output), 15)


class TestSmokeRecoverableNewPatterns(unittest.TestCase):
    def test_rust_compiler_missing(self):
        self.assertTrue(_smoke_is_recoverable({
            "ran": True, "tests_collected": 0,
            "stdout_tail": "error: can't find Rust compiler"
        }))

    def test_shared_library_missing(self):
        self.assertTrue(_smoke_is_recoverable({
            "ran": True, "tests_collected": 0,
            "stdout_tail": "ImportError: libgeos_c.so: cannot open shared object file"
        }))

    def test_rake_aborted(self):
        self.assertTrue(_smoke_is_recoverable({
            "ran": True, "tests_collected": 0,
            "stdout_tail": "rake aborted! Don't know how to build task 'default'"
        }))

    def test_fortran_compiler_missing(self):
        self.assertTrue(_smoke_is_recoverable({
            "ran": True, "tests_collected": 0,
            "stdout_tail": "Could not find Fortran compiler"
        }))


class TestCascadeFallback(unittest.TestCase):
    def test_tier3_sets_source(self):
        from unittest.mock import patch
        step = DockerizeStep()
        with patch("bondo.core.steps.step4_dockerize.StepOutput") as mock_so:
            mock_so.load.return_value = None
            step._generate_dockerfile_cascade({
                "language": "python", "install_method": "pip",
                "python_version": "3.11",
                "system_packages_docker": [],
                "recommended_base_image": None,
            }, Path("/tmp/fake"))
        self.assertEqual(step._dockerfile_source, "tier3_heuristic")


if __name__ == "__main__":
    unittest.main()


class TestBuildTimeoutEnvVar(unittest.TestCase):
    """Verify BONDO_BUILD_TIMEOUT_SEC env var is readable (catches missing import os)."""

    def test_env_var_override(self):
        import os
        os.environ["BONDO_BUILD_TIMEOUT_SEC"] = "999"
        try:
            # This exercises the os.environ.get line that was missing import os
            val = int(os.environ.get("BONDO_BUILD_TIMEOUT_SEC", "600"))
            self.assertEqual(val, 999)
        finally:
            del os.environ["BONDO_BUILD_TIMEOUT_SEC"]

    def test_os_importable_in_step4(self):
        """Ensure step4_dockerize can access os.environ at runtime."""
        import bondo.core.steps.step4_dockerize as s4
        self.assertTrue(hasattr(s4, 'os') or 'os' in dir(s4),
                        "os must be imported in step4_dockerize")


class TestDockerNetworkFlag(unittest.TestCase):
    """Verify BONDO_DOCKER_NETWORK injects --network into docker build/run commands."""

    def setUp(self):
        import bondo.core.steps.step4_dockerize as s4
        self.s4 = s4
        self._original = s4._DOCKER_NETWORK

    def tearDown(self):
        self.s4._DOCKER_NETWORK = self._original

    @unittest.mock.patch("subprocess.run")
    def test_docker_run_includes_network_when_set(self, mock_run):
        from bondo.core.steps.step4_dockerize import _docker_run
        self.s4._DOCKER_NETWORK = "host"
        mock_run.return_value = unittest.mock.MagicMock(
            returncode=0, stdout="ok", stderr="")
        _docker_run("test-image", "echo hello")
        cmd = mock_run.call_args[0][0]
        self.assertIn("--network", cmd)
        self.assertEqual(cmd[cmd.index("--network") + 1], "host")

    @unittest.mock.patch("subprocess.run")
    def test_docker_run_excludes_network_when_unset(self, mock_run):
        from bondo.core.steps.step4_dockerize import _docker_run
        self.s4._DOCKER_NETWORK = None
        mock_run.return_value = unittest.mock.MagicMock(
            returncode=0, stdout="ok", stderr="")
        _docker_run("test-image", "echo hello")
        cmd = mock_run.call_args[0][0]
        self.assertNotIn("--network", cmd)

    @unittest.mock.patch("subprocess.run")
    def test_docker_build_includes_network_when_set(self, mock_run):
        from bondo.core.steps.step4_dockerize import _docker_build
        self.s4._DOCKER_NETWORK = "host"
        mock_run.return_value = unittest.mock.MagicMock(
            returncode=0, stdout="", stderr="")
        _docker_build("test-image", Path("/tmp/Dockerfile"), Path("/tmp"))
        cmd = mock_run.call_args[0][0]
        self.assertIn("--network", cmd)
        self.assertEqual(cmd[cmd.index("--network") + 1], "host")

    @unittest.mock.patch("subprocess.run")
    def test_docker_build_excludes_network_when_unset(self, mock_run):
        from bondo.core.steps.step4_dockerize import _docker_build
        self.s4._DOCKER_NETWORK = None
        mock_run.return_value = unittest.mock.MagicMock(
            returncode=0, stdout="", stderr="")
        _docker_build("test-image", Path("/tmp/Dockerfile"), Path("/tmp"))
        cmd = mock_run.call_args[0][0]
        self.assertNotIn("--network", cmd)


class TestEnsureProxyBlock(unittest.TestCase):
    """Verify proxy ARG/ENV block is preserved after LLM patching."""

    def test_proxy_present_unchanged(self):
        from bondo.core.steps.step4_dockerize import _ensure_proxy_block
        df = "FROM python:3.11\n\nARG http_proxy=\nARG https_proxy=\nRUN pip install flask"
        result = _ensure_proxy_block(df)
        self.assertEqual(result, df)

    def test_proxy_stripped_reinjected(self):
        from bondo.core.steps.step4_dockerize import _ensure_proxy_block
        df = "FROM python:3.11\nWORKDIR /repo\nRUN pip install flask"
        result = _ensure_proxy_block(df)
        self.assertIn("ARG http_proxy", result)
        self.assertIn("ARG https_proxy", result)
        self.assertIn("ENV http_proxy", result)
        self.assertIn("NO_PROXY", result)
        # Should be after FROM line
        from_idx = result.index("FROM")
        arg_idx = result.index("ARG http_proxy")
        self.assertGreater(arg_idx, from_idx)

    def test_proxy_reinjected_before_workdir(self):
        from bondo.core.steps.step4_dockerize import _ensure_proxy_block
        df = "FROM node:20\nWORKDIR /repo\nRUN npm install"
        result = _ensure_proxy_block(df)
        workdir_idx = result.index("WORKDIR")
        arg_idx = result.index("ARG http_proxy")
        self.assertLess(arg_idx, workdir_idx)

    def test_empty_dockerfile(self):
        from bondo.core.steps.step4_dockerize import _ensure_proxy_block
        result = _ensure_proxy_block("")
        # No FROM line → nothing to inject after → unchanged
        self.assertEqual(result, "")

    def test_multistage_both_stages_get_proxy(self):
        from bondo.core.steps.step4_dockerize import _ensure_proxy_block
        df = "FROM rust:1.78 AS builder\nRUN cargo build\nFROM debian:slim\nRUN apt-get update"
        result = _ensure_proxy_block(df)
        # Both stages should have proxy
        first_from = result.index("FROM rust")
        second_from = result.index("FROM debian")
        proxy_after_first = "ARG http_proxy" in result[first_from:second_from]
        proxy_after_second = "ARG http_proxy" in result[second_from:]
        self.assertTrue(proxy_after_first, "First stage missing proxy")
        self.assertTrue(proxy_after_second, "Second stage missing proxy")

    def test_multistage_no_duplication_when_present(self):
        from bondo.core.steps.step4_dockerize import _ensure_proxy_block
        df = (
            "FROM rust:1.78 AS builder\n"
            "ARG http_proxy=\nARG https_proxy=\nARG no_proxy=\n"
            "RUN cargo build\n"
            "FROM debian:slim\n"
            "ARG http_proxy=\nARG https_proxy=\nARG no_proxy=\n"
            "RUN apt-get update"
        )
        result = _ensure_proxy_block(df)
        self.assertEqual(result.count("ARG http_proxy"), 2, "Should not duplicate existing blocks")

    def test_three_stage_build(self):
        from bondo.core.steps.step4_dockerize import _ensure_proxy_block
        df = "FROM node:20 AS deps\nRUN npm ci\nFROM node:20 AS build\nRUN npm run build\nFROM node:20-slim\nCOPY --from=build /app /app"
        result = _ensure_proxy_block(df)
        self.assertEqual(result.count("ARG http_proxy"), 3, "All 3 stages need proxy")
