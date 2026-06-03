from typing import Optional, Union, Tuple, List
"""Step 4: Dockerize — produce a verified Docker image where tests give a real pass/fail signal.

Input:  step3_analyze profile (language, install_method, test_command, system_deps, base_image hint)
Python: heuristic Dockerfile draft → docker build → smoke test → single-test discovery
LLM:    on build failure, feed Dockerfile + last 200 lines of stderr → patched Dockerfile
        retry up to MAX_BUILD_RETRIES, then surrender with diagnostics

Output: docker_env.json
  {
    "image_tag":            "bondo-env-<repo>:latest",
    "dockerfile":           "<final dockerfile contents>",
    "build_attempts":       N,
    "build_succeeded":      true/false,
    "smoke_test": {
        "ran":              true/false,
        "tests_collected":  int,
        "exit_code":        int,
        "stdout_tail":      "<last 100 lines>",
    },
    "single_test_invocation": "<framework-specific syntax for running ONE test>",
    "diagnostics":          [ "<failure modes encountered>" ]
  }
"""

import contextlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from repo_hunter.core.llm import LLMConfig
from repo_hunter.core.logger import get_logger, log, op
from repo_hunter.core.pipeline import Step, StepOutput
from repo_hunter.utils.version_detect import map_version_to_base_image


@contextlib.contextmanager
def _spin(console, label: str):
    """Live-spinner context for long subprocess ops. Yields a callable to set the
    final state. No-op when console is None — for headless / log-only runs.

    Usage:
        with _spin(self._console, f"Building Docker image (attempt 1/{MAX_BUILD_RETRIES})") as done:
            exit_code, _ = _docker_build(...)
            done(success=(exit_code == 0), info=f"{duration_s:.1f}s")
    """
    if console is None:
        yield (lambda **_: None)
        return

    try:
        from rich.progress import Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
    except ImportError:
        yield (lambda **_: None)
        return

    with Progress(
        SpinnerColumn(),
        TextColumn(f"  [bold]{label}[/bold]"),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    ) as progress:
        task = progress.add_task("", total=None)

        def done(success: bool = True, info: str = "") -> None:
            icon = "[green]✓[/green]" if success else "[red]✗[/red]"
            suffix = f" — {info}" if info else ""
            progress.update(
                task,
                description=f"  {icon} [bold]{label}[/bold]{suffix}",
                completed=1, total=1,
            )

        try:
            yield done
        finally:
            # If the caller never explicitly marked done (e.g., raised), close it
            # off so the spinner stops and the line is preserved in the scrollback.
            if not progress.tasks[task].finished:
                progress.update(task, completed=1, total=1)


# Dependency manifest files to COPY first for Docker layer caching.
# Patterns are relative to the Docker build context (repo root).
# This is the repo2docker "preassemble" pattern: dep files change rarely,
# source changes often -> Docker reuses the cached dependency-install layer.
PREASSEMBLE_FILES = {
    "python": ["pyproject.toml", "setup.py", "setup.cfg", "requirements*.txt", "Pipfile*", "poetry.lock"],
    "javascript": ["package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml"],
    "typescript": ["package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "tsconfig.json"],
    "rust": ["Cargo.toml", "Cargo.lock"],
    "go": ["go.mod", "go.sum"],
    "java": ["pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "gradle.properties"],
    "kotlin": ["pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "gradle.properties"],
    "ruby": ["Gemfile", "Gemfile.lock"],
    "php": ["composer.json", "composer.lock"],
    "csharp": ["*.csproj", "*.sln", "Directory.Build.props", "global.json"],
    "scala": ["build.sbt", "project/build.properties", "project/plugins.sbt"],
    "elixir": ["mix.exs", "mix.lock"],
    "swift": ["Package.swift", "Package.resolved"],
    "lean": ["lakefile.lean", "lean-toolchain", "lake-manifest.json"],
    "dart": ["pubspec.yaml", "pubspec.lock"],
    "cpp": ["CMakeLists.txt", "conanfile.txt", "conanfile.py", "meson.build", "vcpkg.json"],
    "c": ["CMakeLists.txt", "Makefile", "conanfile.txt"],
}

MAX_BUILD_RETRIES = 10
MAX_SMOKE_RETRIES = 3
BUILD_TIMEOUT_SEC = 600
SMOKE_TEST_TIMEOUT_SEC = 300

# Optional network mode for docker build/run (e.g., "host" for rootless podman on devvms).
# When unset, omits --network entirely (works on macOS Docker Desktop).
_DOCKER_NETWORK = os.environ.get("REPO_HUNTER_DOCKER_NETWORK")
STDERR_TAIL_LINES = 200
STDOUT_TAIL_LINES = 100

# Patterns that indicate a smoke test failure is a missing-deps / setup problem
# (not real test failures we should respect). These trigger the LLM patch loop.
SMOKE_RECOVERABLE_PATTERNS = (
    "command not found",
    ": not found",        # `sh: 1: pytest: not found`
    "executable file not found",  # docker exec format
    "no such file or directory",
    "modulenotfounderror",
    "importerror",
    "no module named",
    "no tests ran",
    "collected 0 items",
    "could not find a version",
    "permission denied",
    "could not import",
    "missing dependencies",
    "executable not found",
    # Java
    "classnotfoundexception",
    "noclassdeffounderror",
    "package does not exist",
    # Go
    "cannot find package",
    "no required module provides package",
    # Rust
    "unresolved import",
    "can't find crate",
    # TypeScript/Node
    "cannot find module",
    "err_module_not_found",
    # C++
    "no such file or directory",
    "undefined reference to",
    # Ruby
    "cannot load such file",
    "loaderror",
    # General
    "command not found",
    # Non-Python zero-test patterns
    "no tests found",            # Jest
    "0 passing",                 # Mocha
    "running 0 tests",           # Cargo
    "no tests to run",           # Go
    "tests run: 0",              # JUnit/Maven
    "0 tests completed",         # Gradle
    # Argument/config mismatches (e.g., pytest plugin config)
    "unrecognized arguments",
    "error: unrecognized arguments",
    # Rust/maturin
    "can't find rust compiler",
    "cant find rust compiler",
    "rustc is not installed",
    # Fortran/meson
    "could not find fortran compiler",
    "not found, tried pkgconfig",
    # Shared libraries
    "cannot open shared object",
    "error while loading shared libraries",
    # Gradle
    "could not resolve all dependencies",
    # Ruby
    "rake aborted",
    # Workspace/monorepo
    "workspace .* not found",
    # waf
    "project was not configured",
    # General
    "compilation failed",
    "build failed",
)

# Infrastructure failures that should be retried WITHOUT LLM patching.
# These are network/DNS issues, not Dockerfile bugs — the LLM can't fix them.
INFRA_RETRYABLE_PATTERNS = (
    "temporary failure in name resolution",
    "could not resolve host",
    "name or service not known",
    "connection timed out",
    "network is unreachable",
    "tls handshake timeout",
    "502 bad gateway",
    "503 service unavailable",
    "connection refused",
    "failed to fetch",
    "unable to connect to",
    "getaddrinfo",
    "errno 111",
    "connection reset by peer",
)


def _is_infra_failure(stderr: str) -> bool:
    """Check if a build failure is an infrastructure issue (DNS, network, registry)."""
    lower = stderr.lower()
    return any(pattern in lower for pattern in INFRA_RETRYABLE_PATTERNS)


# ---------------------------------------------------------------------------
# LLM prompts (kept local — promote to bondo/core/llm.py later if reused)
# ---------------------------------------------------------------------------

STEP4_PATCH_PROMPT = """You are the Dockerfile Patcher. A previous Dockerfile failed to build. You receive:
1. The Dockerfile that failed.
2. The last lines of stderr from `docker build`.

Produce a SURGICAL patch — change only what's needed to fix the error.

Respond with JSON containing exactly these fields:

{
  "dockerfile": "<full updated Dockerfile contents>",
  "diagnosis": "1 sentence. What broke and why.",
  "fix": "1 sentence. What you changed to fix it."
}

Rules:
- Do not rewrite the whole file. Patch the specific failing layer.
- Common fixes: missing apt package, wrong base image tag, wrong install order, missing build-essential, locale issue.
- Output the FULL Dockerfile (not just the patch), so we can write it directly to disk.
- If the error is non-Dockerfile (e.g., test failure, network), set diagnosis accordingly and return the unchanged Dockerfile.
- IMPORTANT: Never remove the ARG http_proxy / ARG https_proxy / ENV proxy block near the top. These are required for network access during builds."""


STEP4_SMOKE_PATCH_PROMPT = """You are the Dockerfile Patcher. A Docker image built successfully, but the smoke test (running the project's test command in a fresh container) failed in a way that suggests a SETUP problem, not a real test failure.

You receive:
1. The Dockerfile that built.
2. The test command that was run inside the container.
3. The combined stdout+stderr tail from running it.

Your job: patch the Dockerfile so the test command can actually run. Common causes:
- Test runner binary missing (e.g., `pytest: not found`) → install it (`pip install pytest`).
- Module import errors (`ModuleNotFoundError: greenlet`) → install the missing package.
- Test extras not installed (zero tests collected) → install with `[test]`/`[dev]` extras.
- Missing system tooling (e.g., `git` for setuptools_scm) → apt-get install it.
- Wrong working directory → use WORKDIR or COPY differently.
- Java: `mvn: command not found` → install maven (`apt-get install -y maven`)
- Java: `ClassNotFoundException` → check classpath and dependencies in pom.xml
- Go: `cannot find package` → run `go mod download`
- Rust: `can't find crate` → run `cargo build` first
- Node: `Cannot find module` → run `npm install`
- Ruby: `cannot load such file` → run `bundle install`

Respond with JSON containing exactly these fields:

{
  "dockerfile": "<full updated Dockerfile contents>",
  "diagnosis": "1 sentence. What's missing/broken in the env.",
  "fix": "1 sentence. What you added to fix it."
}

Rules:
- Output the FULL Dockerfile (we write it to disk).
- Be SURGICAL — add what's missing, do not restructure working layers.
- DO NOT modify the test command itself (locked).
- If the failure looks like a real test failure (assertion errors, expected vs actual diffs), say so in diagnosis and return the unchanged Dockerfile — that's not your job to fix.
- IMPORTANT: Never remove the ARG http_proxy / ARG https_proxy / ENV proxy block near the top. These are required for network access during builds."""


# ---------------------------------------------------------------------------
# Step
# ---------------------------------------------------------------------------


class DockerizeStep(Step):
    name = "step4_dockerize"

    def __init__(self, console=None):
        self._model: Optional[str] = None  # threaded in via run() so gather() can call LLM
        # Optional Rich console — when set, every phase boundary inside step4 prints
        # a status line and long subprocess ops show a live spinner with elapsed time.
        # Without it, all output goes to the structured log file only (current behavior).
        self._console = console

    # -- Step API override to pass model into gather ------------------------

    def run(self, previous_data: dict, repo_path: Path, model: Optional[str] = None) -> dict:
        self._model = model
        return super().run(previous_data, repo_path, model)

    # -- Console UX helpers (no-op when console isn't attached) -------------

    def _say(self, message: str) -> None:
        """Print a phase-boundary line. Cheap, instant feedback."""
        if self._console:
            try:
                self._console.print(message)
            except Exception:
                pass

    # -- handoff -------------------------------------------------------------

    def extract_handoff(self, previous_data: dict) -> dict:
        findings = previous_data.get("findings", previous_data)
        repo = findings.get("repo", {})
        deps = findings.get("dependencies", {})
        testing = findings.get("testing", {})
        docker = findings.get("docker", {})

        return {
            "repo_name":              repo.get("name", "unknown"),
            "repo_url":               repo.get("url", ""),
            "language":               repo.get("language", "unknown"),
            "python_version":         repo.get("language_version") or repo.get("python_version"),
            "install_method":         deps.get("install_method", "unknown"),
            "deps_config_file":       deps.get("config_file"),
            "key_deps":               deps.get("key_deps", []),
            "system_packages":        deps.get("system_deps", []),
            "test_framework":         testing.get("framework", "unknown"),
            "test_command":           testing.get("command", "unknown"),
            "test_config_file":       testing.get("config_file"),
            "has_existing_dockerfile":docker.get("has_existing_dockerfile", False),
            "recommended_base_image": docker.get("recommended_base_image"),
            "system_packages_docker": docker.get("system_packages", []),
            "project_root":          repo.get("project_root"),
        }

    # -- gather (orchestrates everything) -----------------------------------

    def gather(self, handoff: dict, repo_path: Path) -> dict:
        diagnostics: List[str] = []
        repo_path = Path(repo_path)

        # Pre-flight: is docker available?
        if not _docker_available():
            diagnostics.append("docker_not_installed")
            self._say("  [red]✗ Docker not found on PATH — install Docker first.[/red]")
            return _empty_result(handoff, diagnostics, error="docker not found in PATH")
        self._say("  [dim]→ Docker found. Detecting build system + extras...[/dim]")

        # Detect available optional-dependencies extras from pyproject.toml / setup.cfg.
        # Pip fails the whole install if you reference a non-existent extra, so we MUST
        # only request extras that actually exist in the project.
        extras = _detect_available_extras(repo_path)
        if extras:
            diagnostics.append(f"detected_extras: {','.join(extras)}")
            self._say(f"  [dim]   extras: {', '.join(extras)}[/dim]")
        handoff["available_extras"] = extras

        # Detect C/C++ build system so the Dockerfile actually configures + builds before
        # the smoke test runs. Without this, ctest fails with "could not load cache".
        cpp_build = _detect_cpp_build_system(repo_path)
        if cpp_build:
            diagnostics.append(f"detected_cpp_build_system: {cpp_build}")
            self._say(f"  [dim]   C/C++ build system: {cpp_build}[/dim]")
        handoff["cpp_build_system"] = cpp_build

        # Sanity-check the test command — defense in depth against upstream parsers
        # accidentally feeding us YAML metadata (e.g., `name: pytest and coverage`)
        # instead of a real shell command. Fall back to the framework default if so.
        original_cmd = handoff.get("test_command", "")
        if _looks_like_yaml_metadata(original_cmd):
            fallback = _framework_default_test_command(handoff.get("test_framework"))
            if fallback:
                handoff["test_command"] = fallback
                diagnostics.append(
                    f"test_command_was_yaml_metadata::original={original_cmd!r} fallback={fallback!r}"
                )
                log("dockerize", "test_command_fallback",
                    message=f'original="{original_cmd[:60]}" fallback="{fallback}"',
                    status="warn")
            else:
                diagnostics.append(
                    f"test_command_malformed_no_fallback::{original_cmd!r}"
                )
                log("dockerize", "test_command_unfixable",
                    message=f'malformed="{original_cmd[:60]}" framework={handoff.get("test_framework")}',
                    status="FAIL")

        # Warn on potential version conflicts
        language = handoff.get("language", "")
        base_image = handoff.get("recommended_base_image", "")
        if base_image and language:
            # Check if the base image tag matches what we'd expect
            if language == "python" and "python:" in base_image:
                # Extract version from base image
                m = re.search(r'python:(\d+\.\d+)', base_image)
                if m:
                    img_version = m.group(1)
                    detected_version = handoff.get("python_version")
                    if detected_version and detected_version != img_version:
                        diagnostics.append(f"version_mismatch::detected python {detected_version} but base image has {img_version}")

        # Generate .dockerignore to keep build context slim
        self._write_dockerignore(repo_path)

        # 4a. Dockerfile generation cascade (Tier 1→2→3)
        dockerfile = self._generate_dockerfile_cascade(handoff, repo_path)
        self._say(f"  [dim]→ Dockerfile drafted ({len(dockerfile)} bytes).[/dim]")

        # Track which source generated the Dockerfile
        if hasattr(self, '_dockerfile_source'):
            diagnostics.append(f"dockerfile_source::{self._dockerfile_source}")

        # 4b + 4c. Build loop with LLM patch fallback (handles build-time failures)
        build_result = self._build_loop(
            initial_dockerfile=dockerfile,
            handoff=handoff,
            repo_path=repo_path,
            diagnostics=diagnostics,
        )

        smoke = {"ran": False, "tests_collected": 0, "exit_code": -1, "stdout_tail": ""}
        smoke_attempts = 0

        # 4d + 4d.patch. Smoke test loop — if smoke fails recoverably, LLM patches Dockerfile and we rebuild
        if build_result["build_succeeded"]:
            smoke, build_result, smoke_attempts = self._smoke_loop(
                build_result=build_result,
                handoff=handoff,
                repo_path=repo_path,
                diagnostics=diagnostics,
            )

        # 4e. Single-test invocation pattern (pure mapping)
        single_test = self._single_test_invocation(handoff)

        return {
            "image_tag":              build_result["image_tag"],
            "dockerfile":             build_result["dockerfile"],
            "build_attempts":         build_result["attempts"],
            "smoke_attempts":         smoke_attempts,
            "build_succeeded":        build_result["build_succeeded"],
            "smoke_test":             smoke,
            "single_test_invocation": single_test,
            "diagnostics":            diagnostics,
        }

    # -- reason (LLM commentary on final state) -----------------------------

    def reason(self, handoff: dict, findings: dict, model: Optional[str] = None) -> Optional[dict]:
        llm = LLMConfig.from_env(model)
        if not llm.available:
            return None

        if not findings.get("build_succeeded"):
            commentary_prompt = (
                "The Docker build did not succeed after all retries. "
                "Diagnose the root cause from the diagnostics list and suggest a manual next step."
            )
        elif not findings.get("smoke_test", {}).get("ran"):
            commentary_prompt = "Build succeeded but smoke test did not run. Diagnose."
        elif findings.get("smoke_test", {}).get("tests_collected", 0) == 0:
            commentary_prompt = (
                "Build + smoke test ran but ZERO tests were collected. "
                "This is a silent failure — diagnose what's wrong with test discovery."
            )
        else:
            commentary_prompt = "Build + tests ran cleanly. One sentence on what makes this env solid."

        briefing = json.dumps({
            "handoff": handoff,
            "result": findings,
        }, indent=2, default=str)[:8000]

        result = llm.call(commentary_prompt, briefing,
                          caller="dockerize", purpose="final_commentary")
        if not result:
            return None
        if not isinstance(result, dict):
            # LLM returned a non-dict shape (list, string-of-list) — wrap so consumers
            # (and our own _tokens_used attachment) can index it safely.
            log("dockerize", "non_dict_reasoning",
                message=f"LLM returned {type(result).__name__}; wrapping in dict",
                status="warn")
            result = {"raw": result}
        result["_tokens_used"] = llm.tokens_used
        return result

    # -----------------------------------------------------------------------
    # .dockerignore generation
    # -----------------------------------------------------------------------

    def _write_dockerignore(self, repo_path: Path) -> None:
        """Generate .dockerignore to exclude build artifacts and VCS from Docker context."""
        ignore_path = repo_path / ".dockerignore"
        if ignore_path.exists():
            return  # Don't overwrite user's .dockerignore

        patterns = [
            ".git",
            ".gitignore",
            ".repo-hunter",
            "__pycache__",
            "*.pyc",
            "node_modules",
            ".venv",
            "venv",
            "target",  # Rust, Java
            "build",   # Gradle, CMake
            ".gradle",
            ".build",  # Swift
            "dist",
            ".tox",
            ".nox",
            ".eggs",
            "*.egg-info",
            ".mypy_cache",
            ".pytest_cache",
            ".coverage",
            "htmlcov",
            "*.log",
        ]
        ignore_path.write_text("\n".join(patterns) + "\n")

    # -----------------------------------------------------------------------
    # 4a. Dockerfile generation cascade (Tier 1 → 2 → 3)
    # -----------------------------------------------------------------------

    def _generate_dockerfile_cascade(self, handoff: dict, repo_path: Path) -> str:
        """Try multiple strategies to generate the best Dockerfile, in confidence order."""

        # Load step2's raw output for file contents and CI config
        step2_data = StepOutput.load(repo_path, "step2_gather")
        files_content = {}
        ci_config_raw = None
        if step2_data:
            findings = step2_data.get("findings", step2_data)
            files_content = findings.get("files_content", {})
            ci_config_raw = findings.get("ci_config")

        # Tier 1: Adapt existing Dockerfile via LLM
        if handoff.get("has_existing_dockerfile") and "dockerfile" in files_content:
            existing_df = files_content["dockerfile"].get("content", "")
            if existing_df.strip():
                self._say("  [dim]→ Tier 1: Adapting existing Dockerfile via LLM...[/dim]")
                adapted = self._adapt_existing_dockerfile(existing_df, handoff)
                if adapted:
                    self._say("  [green]✓[/green] [dim]Tier 1: Adapted existing Dockerfile.[/dim]")
                    return adapted

        # Tier 2: Extract from CI config via LLM
        if ci_config_raw and ci_config_raw.strip():
            self._say("  [dim]→ Tier 2: Generating Dockerfile from CI config via LLM...[/dim]")
            ci_generated = self._generate_from_ci(ci_config_raw, handoff)
            if ci_generated:
                self._say("  [green]✓[/green] [dim]Tier 2: Generated Dockerfile from CI config.[/dim]")
                return ci_generated

        # Tier 3: Fall back to enhanced heuristic
        self._say("  [dim]→ Tier 3: Using heuristic Dockerfile template.[/dim]")
        self._dockerfile_source = "tier3_heuristic"
        return self._heuristic_dockerfile(handoff, repo_path)

    def _adapt_existing_dockerfile(self, existing_df: str, handoff: dict) -> Optional[str]:
        """Tier 1: Adapt the repo's existing Dockerfile for test execution."""
        llm = LLMConfig.from_env(self._model)
        if not llm.available:
            return None

        test_cmd = handoff.get("test_command", "unknown")
        framework = handoff.get("test_framework", "unknown")
        language = handoff.get("language", "unknown")

        prompt = f"""This repo already has a Dockerfile. Adapt it so the test suite can run inside the container.

Requirements:
1. Keep the existing base image and build steps — they work
2. Ensure dev/test dependencies are installed (not just production deps)
3. The test command `{test_cmd}` (framework: {framework}) must be available
4. Include ALL source code in the image (COPY . /repo or equivalent)
5. Do NOT add CMD or ENTRYPOINT — tests are run via docker run

If the Dockerfile already supports testing, return it unchanged.
If it's a multi-stage build, ensure the test stage has dev deps.

Output JSON: {{"dockerfile": "the full adapted Dockerfile", "changes": "what you changed and why"}}"""

        result = llm.call(
            system=prompt,
            user=existing_df,
            caller="dockerize",
            purpose="adapt_existing_dockerfile",
            json_mode=True,
        )

        if isinstance(result, dict) and result.get("dockerfile"):
            self._dockerfile_source = "tier1_existing_dockerfile"
            return result["dockerfile"]
        return None

    def _generate_from_ci(self, ci_config: str, handoff: dict) -> Optional[str]:
        """Tier 2: Generate a Dockerfile from CI configuration."""
        llm = LLMConfig.from_env(self._model)
        if not llm.available:
            return None

        test_cmd = handoff.get("test_command", "unknown")
        language = handoff.get("language", "unknown")
        base_image = handoff.get("recommended_base_image") or _default_base_image(language, "")

        prompt = f"""Convert this CI configuration into a Dockerfile.

Target: a Docker image where `{test_cmd}` can run successfully.
Language: {language}
Suggested base image: {base_image}

Rules:
1. Extract the exact setup steps from the CI config (apt-get, pip install, npm install, etc.)
2. Use the base image suggested above unless the CI config specifies a different one
3. Include WORKDIR /repo and COPY . /repo
4. Install ALL dependencies (including dev/test)
5. Do NOT add CMD or ENTRYPOINT
6. Use --no-cache-dir for pip, --no-install-recommends for apt-get
7. Clean up apt lists after install

Output JSON: {{"dockerfile": "the full Dockerfile", "extracted_steps": "what CI steps you used"}}"""

        result = llm.call(
            system=prompt,
            user=ci_config,
            caller="dockerize",
            purpose="generate_from_ci",
            json_mode=True,
        )

        if isinstance(result, dict) and result.get("dockerfile"):
            self._dockerfile_source = "tier2_ci_config"
            return result["dockerfile"]
        return None

    # -----------------------------------------------------------------------
    # 4a-fallback. Heuristic Dockerfile templates
    # -----------------------------------------------------------------------

    def _heuristic_dockerfile(self, handoff: dict, repo_path: Optional[Path] = None) -> str:
        language = (handoff.get("language") or "").lower()
        install = (handoff.get("install_method") or "").lower()
        py_version = handoff.get("python_version") or "3.11"
        lang_version = py_version if language == "python" else ""
        sys_pkgs = list(handoff.get("system_packages_docker") or handoff.get("system_packages") or [])
        available_extras = handoff.get("available_extras") or []
        cpp_build = handoff.get("cpp_build_system")

        base = handoff.get("recommended_base_image") or _default_base_image(language, lang_version)

        # For C/C++ projects, ensure the build toolchain is in the image even if
        # the analyzer didn't surface it as a system_dep.
        if language in ("cpp", "c", "c++") and cpp_build:
            sys_pkgs += _cpp_toolchain_packages(cpp_build)

        lines = [f"FROM {base}", ""]

        # Proxy plumbing — declared near the top so EVERY downstream RUN layer
        # (apt-get, pip, npm, cargo, ...) sees the proxy. `docker build` auto-injects
        # these as --build-arg when ~/.docker/config.json has a `proxies` block,
        # and the matching ENV makes them effective during the build.
        # If unset, ARG defaults to empty string → no-op (safe on hosts w/o proxy).
        lines += [
            "ARG http_proxy=",
            "ARG https_proxy=",
            "ARG no_proxy=",
            "ENV http_proxy=${http_proxy} \\",
            "    https_proxy=${https_proxy} \\",
            "    HTTP_PROXY=${http_proxy} \\",
            "    HTTPS_PROXY=${https_proxy} \\",
            "    no_proxy=${no_proxy} \\",
            "    NO_PROXY=${no_proxy}",
            "",
        ]

        # For nested projects, WORKDIR into the project subdirectory
        project_root = handoff.get("project_root")
        if project_root:
            # project_root is an absolute path; extract the relative part
            project_subdir = Path(project_root).name
            lines += [f"WORKDIR /repo/{project_subdir}", ""]
        else:
            lines += ["WORKDIR /repo", ""]

        if sys_pkgs:
            # Validate package names (repo2docker pattern — prevents shell injection)
            valid_pkg_re = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9.+\-]+$')
            validated = [p for p in sorted(set(sys_pkgs)) if valid_pkg_re.match(p)]
            rejected = [p for p in sys_pkgs if not valid_pkg_re.match(p)]
            if rejected:
                log("step4", "invalid_apt_packages",
                    message=f"rejected {len(rejected)} invalid apt package names: {rejected[:5]}",
                    status="warn")
            if validated:
                pkgs = " ".join(validated)
                lines += [
                    "RUN apt-get update && \\",
                    f"    apt-get install -y --no-install-recommends {pkgs} && \\",
                    "    rm -rf /var/lib/apt/lists/*",
                    "",
                ]

        # --- Preassemble: copy dep files first for Docker layer caching ---
        # This is the repo2docker pattern: dep files change rarely, source changes often.
        # If only source changes, Docker reuses the cached dependency-install layer.
        dep_patterns = PREASSEMBLE_FILES.get(language, [])
        preassemble_files: List[str] = []

        if dep_patterns and repo_path:
            # For nested projects, dep files are under the project subdir
            search_root = repo_path
            if project_root:
                search_root = Path(project_root)

            for pattern in dep_patterns:
                if '*' in pattern:
                    # Glob pattern — find matching files; verify each exists individually
                    for f in search_root.glob(pattern):
                        rel = str(f.relative_to(repo_path))
                        preassemble_files.append(rel)
                else:
                    # Exact filename — may contain '/' for subdir patterns (e.g., project/build.properties)
                    candidate = search_root / pattern
                    if candidate.exists():
                        rel = str(candidate.relative_to(repo_path))
                        preassemble_files.append(rel)

        # Also include gradle wrapper directory if it exists
        if language in ("java", "kotlin", "scala") and repo_path:
            gradle_wrapper = (Path(project_root) if project_root else repo_path) / "gradle"
            if gradle_wrapper.exists():
                preassemble_files.append(str(gradle_wrapper.relative_to(repo_path)))

        # Languages where install can trigger build scripts needing source code
        # (postinstall in Node, pip install -e . in Python, mix compile in Elixir).
        # For these, we COPY source first, then install — preassemble only helps
        # with dep download, not the full install.
        needs_source_for_install = language in (
            "javascript", "typescript", "node",  # postinstall scripts
            "python",   # pip install -e . needs source
            "elixir",   # mix compile needs source
            "lean",     # lake build needs source
        )

        if preassemble_files and not needs_source_for_install:
            lines.append("# Preassemble: dep files first for layer caching")
            for f in preassemble_files:
                lines.append(f"COPY {f} /repo/{f}")
            lines.append("")

            lines += _install_commands(
                language, install,
                test_framework=handoff.get("test_framework"),
                available_extras=available_extras,
                cpp_build_system=cpp_build,
                repo_path=repo_path or Path("."),
            )

            lines += ["", "COPY . /repo"]
        else:
            # Fallback: no dep files found, copy everything first
            lines += ["COPY . /repo", ""]
            lines += _install_commands(
                language, install,
                test_framework=handoff.get("test_framework"),
                available_extras=available_extras,
                cpp_build_system=cpp_build,
                repo_path=repo_path or Path("."),
            )

        return "\n".join(lines).rstrip() + "\n"

    # -----------------------------------------------------------------------
    # 4b + 4c. Build loop
    # -----------------------------------------------------------------------

    def _build_loop(
        self,
        initial_dockerfile: str,
        handoff: dict,
        repo_path: Path,
        diagnostics: List[str],
    ) -> dict:
        """Build, on failure ask LLM to patch, retry up to MAX_BUILD_RETRIES.

        429/rate-limited LLM patch failures do NOT count toward the attempt limit —
        we allow extra loop iterations so transient rate limits don't eat real retries.
        """
        repo_name = handoff["repo_name"].lower().replace("/", "-").replace("_", "-")
        image_tag = f"bondo-env-{repo_name}:latest"
        bondo_dir = repo_path / ".repo-hunter"
        bondo_dir.mkdir(exist_ok=True)
        dockerfile_path = bondo_dir / "Dockerfile"

        dockerfile = initial_dockerfile
        real_attempts = 0
        last_stderr = ""

        # Build timeout: env var override > language-aware default > constant
        lang = (handoff.get("language") or "").lower()
        default_timeout = 1200 if lang in ("cpp", "c", "c++", "scala") else BUILD_TIMEOUT_SEC
        build_timeout = int(os.environ.get("REPO_HUNTER_BUILD_TIMEOUT_SEC", str(default_timeout)))

        # Extra loop budget so 429-failed LLM calls can retry without eating real attempts
        max_iterations = MAX_BUILD_RETRIES * 2

        for _iteration in range(1, max_iterations + 1):
            real_attempts += 1
            with op("dockerize", "build_attempt", attempt=real_attempts, image=image_tag) as build_op:
                dockerfile_path.write_text(_ensure_proxy_block(_qualify_from_lines(dockerfile)))
                log("dockerize", "write_dockerfile",
                    message=f"path={dockerfile_path} bytes={len(dockerfile)}")

                # Live spinner with elapsed time so the user knows the build isn't hung —
                # rocksdb-class C++ projects can take 5-10 min and the spinner reassures.
                build_label = f"Building Docker image (attempt {real_attempts}/{MAX_BUILD_RETRIES})"
                t_start = time.time()
                with _spin(self._console, build_label) as spin_done:
                    exit_code, stderr_tail = _docker_build(
                        image_tag, dockerfile_path, repo_path, timeout=build_timeout,
                    )
                    duration_s = time.time() - t_start
                    spin_done(
                        success=(exit_code == 0),
                        info=f"{duration_s:.1f}s" if exit_code == 0 else f"exit {exit_code} after {duration_s:.1f}s",
                    )
                build_op.set(exit_code=exit_code)

                if exit_code == 0:
                    return {
                        "image_tag":       image_tag,
                        "dockerfile":      dockerfile,
                        "attempts":        real_attempts,
                        "build_succeeded": True,
                    }

                build_op.fail()
                last_stderr = stderr_tail
                diagnostics.append(f"build_attempt_{real_attempts}_failed")

            # Check for infrastructure failures (DNS, network, registry) — retry
            # without LLM patching since the LLM can't fix transient network issues.
            if _is_infra_failure(last_stderr):
                log("dockerize", "infra_retry",
                    message="infrastructure failure detected — retrying without LLM patch",
                    status="warn")
                self._say("  [yellow]⟳ Infrastructure failure (DNS/network) — retrying without LLM patch...[/yellow]")
                time.sleep(10)  # brief pause before retry
                continue  # retry same Dockerfile, don't call LLM

            # Ask LLM to patch — only if model available
            self._say("  [dim]→ Asking LLM to patch the Dockerfile...[/dim]")
            patched = self._llm_patch_dockerfile(dockerfile, stderr_tail, diagnostics)

            if not patched:
                # LLM failed to return a patch (possibly rate-limited / 429).
                # Check diagnostics for rate-limit indicators — don't count this attempt.
                last_diag = diagnostics[-1] if diagnostics else ""
                if "rate" in last_diag.lower() or "429" in last_diag:
                    real_attempts -= 1  # undo: LLM was rate-limited, not a real attempt
                    log("dockerize", "llm_patch_failed_not_counted",
                        message="LLM patch failed (rate-limited) — not counting toward attempt limit",
                        status="warn")
                    self._say("  [yellow]⟳ LLM rate-limited — retrying without counting this attempt.[/yellow]")
                    continue
                # Non-rate-limit LLM failure — give up
                diagnostics.append("llm_patch_no_change_giving_up")
                log("dockerize", "patch_giveup",
                    message="LLM returned no patch after build failure", status="FAIL")
                self._say("  [yellow]✗ LLM had no patch to suggest — giving up on build retries.[/yellow]")
                break

            if patched.strip() == dockerfile.strip():
                diagnostics.append("llm_patch_no_change_giving_up")
                log("dockerize", "patch_giveup",
                    message="LLM returned no change after build failure", status="FAIL")
                self._say("  [yellow]✗ LLM had no patch to suggest — giving up on build retries.[/yellow]")
                break

            dockerfile = patched

            if real_attempts >= MAX_BUILD_RETRIES:
                break

        diagnostics.append(f"final_stderr_tail::{last_stderr[-500:]}")
        return {
            "image_tag":       image_tag,
            "dockerfile":      dockerfile,
            "attempts":        real_attempts,
            "build_succeeded": False,
        }

    def _llm_patch_dockerfile(self, dockerfile: str, stderr_tail: str, diagnostics: List[str]) -> Optional[str]:
        llm = LLMConfig.from_env(self._model)
        if not llm.available:
            diagnostics.append("llm_unavailable_for_patch")
            return None

        user_payload = (
            f"## Failed Dockerfile\n```\n{dockerfile}\n```\n\n"
            f"## Last stderr lines\n```\n{stderr_tail}\n```"
        )
        result = llm.call(STEP4_PATCH_PROMPT, user_payload,
                          caller="dockerize", purpose="patch_build_failure",
                          json_mode=True)
        if not result or not isinstance(result, dict) or "error" in result:
            diagnostics.append(f"llm_patch_error::{(result or {}).get('error', 'unknown') if isinstance(result, dict) else 'non-dict response'}")
            return None
        diag = result.get("diagnosis", "")
        fix = result.get("fix", "")
        diagnostics.append(f"llm_patch::{diag} → {fix}")
        log("dockerize", "llm_patch_applied",
            message=f'diagnosis="{diag[:80]}" fix="{fix[:80]}"')
        self._say(f"  [green]✓[/green] [dim]Patch: {fix[:100]}[/dim]")
        return result.get("dockerfile")

    # -----------------------------------------------------------------------
    # 4d-loop. Smoke test with LLM-patch retry on recoverable failures
    # -----------------------------------------------------------------------

    def _smoke_loop(
        self,
        build_result: dict,
        handoff: dict,
        repo_path: Path,
        diagnostics: List[str],
    ) -> Tuple[dict, dict, int]:
        """Run smoke test; if recoverable failure, ask LLM to patch Dockerfile and rebuild.

        Returns (smoke_result, build_result, smoke_attempts).
        Up to MAX_SMOKE_RETRIES patch+rebuild cycles.
        """
        smoke_attempts = 0
        current_build = build_result

        for attempt in range(1, MAX_SMOKE_RETRIES + 1):
            smoke_attempts = attempt
            with op("dockerize", "smoke_attempt", attempt=attempt,
                    image=current_build["image_tag"],
                    test_cmd=handoff["test_command"][:60]) as smoke_op:
                smoke_label = f"Running smoke test (attempt {attempt}/{MAX_SMOKE_RETRIES}): {handoff['test_command'][:50]}"
                t_start = time.time()
                with _spin(self._console, smoke_label) as spin_done:
                    smoke = self._smoke_test(
                        image_tag=current_build["image_tag"],
                        test_command=handoff["test_command"],
                        test_framework=handoff["test_framework"],
                        diagnostics=diagnostics,
                    )
                    duration_s = time.time() - t_start
                    n_tests = smoke.get("tests_collected", 0)
                    exit_code = smoke.get("exit_code", -1)
                    success = (exit_code == 0 and n_tests > 0)
                    info = (
                        f"{n_tests} tests collected in {duration_s:.1f}s"
                        if success
                        else f"exit {exit_code}, {n_tests} tests in {duration_s:.1f}s"
                    )
                    spin_done(success=success, info=info)
                smoke_op.set(
                    tests_collected=smoke.get("tests_collected", 0),
                    exit=smoke.get("exit_code", -1),
                )
                if smoke.get("exit_code") != 0 or smoke.get("tests_collected", 0) == 0:
                    smoke_op.fail()
                    # Dump the smoke output for debugging
                    if smoke.get("stdout_tail"):
                        smoke_op.dump("output_tail", smoke["stdout_tail"])

            if not _smoke_is_recoverable(smoke):
                # Either tests collected and ran (success or real test failure), or unrecoverable
                return smoke, current_build, smoke_attempts

            # Recoverable failure — ask LLM to patch and rebuild
            diagnostics.append(f"smoke_attempt_{attempt}_recoverable_failure")
            self._say("  [dim]→ Smoke test recoverable — asking LLM to patch and rebuild...[/dim]")
            patched_dockerfile = self._llm_patch_smoke_failure(
                dockerfile=current_build["dockerfile"],
                test_command=handoff["test_command"],
                smoke_output=smoke["stdout_tail"],
                diagnostics=diagnostics,
            )

            if not patched_dockerfile or patched_dockerfile.strip() == current_build["dockerfile"].strip():
                diagnostics.append("llm_smoke_patch_no_change_giving_up")
                self._say("  [yellow]✗ LLM had no smoke-fix patch — giving up on smoke retries.[/yellow]")
                return smoke, current_build, smoke_attempts

            # Rebuild with patched Dockerfile (single attempt — build_loop will internally retry on build errors)
            current_build = self._build_loop(
                initial_dockerfile=patched_dockerfile,
                handoff=handoff,
                repo_path=repo_path,
                diagnostics=diagnostics,
            )

            if not current_build["build_succeeded"]:
                diagnostics.append(f"smoke_patch_attempt_{attempt}_caused_build_failure")
                # Final smoke result reflects the inability to even build the patched version
                return smoke, current_build, smoke_attempts

        # Exhausted retries — return last smoke result
        return smoke, current_build, smoke_attempts

    def _llm_patch_smoke_failure(
        self,
        dockerfile: str,
        test_command: str,
        smoke_output: str,
        diagnostics: List[str],
    ) -> Optional[str]:
        llm = LLMConfig.from_env(self._model)
        if not llm.available:
            diagnostics.append("llm_unavailable_for_smoke_patch")
            return None

        user_payload = (
            f"## Dockerfile (built successfully)\n```\n{dockerfile}\n```\n\n"
            f"## Test command run inside the container\n```\n{test_command}\n```\n\n"
            f"## Combined stdout+stderr tail\n```\n{smoke_output}\n```"
        )
        result = llm.call(STEP4_SMOKE_PATCH_PROMPT, user_payload,
                          caller="dockerize", purpose="patch_smoke_failure",
                          json_mode=True)
        if not result or not isinstance(result, dict) or "error" in result:
            diagnostics.append(f"llm_smoke_patch_error::{(result or {}).get('error', 'unknown') if isinstance(result, dict) else 'non-dict response'}")
            return None
        diag = result.get("diagnosis", "")
        fix = result.get("fix", "")
        diagnostics.append(f"llm_smoke_patch::{diag} → {fix}")
        log("dockerize", "smoke_patch_applied",
            message=f'diagnosis="{diag[:80]}" fix="{fix[:80]}"')
        self._say(f"  [green]✓[/green] [dim]Smoke patch: {fix[:100]}[/dim]")
        return result.get("dockerfile")

    # -----------------------------------------------------------------------
    # 4d. Smoke test (single run, no retry — used by _smoke_loop)
    # -----------------------------------------------------------------------

    def _smoke_test(
        self,
        image_tag: str,
        test_command: str,
        test_framework: str,
        diagnostics: List[str],
    ) -> dict:
        if not test_command or test_command == "unknown":
            diagnostics.append("smoke_test_no_command")
            return {"ran": False, "tests_collected": 0, "exit_code": -1, "stdout_tail": ""}

        exit_code, stdout, stderr = _docker_run(image_tag, test_command)

        # Combine stdout + stderr — many test runners write summaries to stderr
        combined = stdout + "\n" + stderr
        tests_collected = self._count_tests_collected(test_framework, combined)

        if tests_collected == 0:
            diagnostics.append("smoke_test_zero_tests_collected")

        tail = "\n".join(combined.splitlines()[-STDOUT_TAIL_LINES:])
        return {
            "ran":              True,
            "tests_collected":  tests_collected,
            "exit_code":        exit_code,
            "stdout_tail":      tail,
        }

    # -----------------------------------------------------------------------
    # 4e. Single-test invocation patterns
    # -----------------------------------------------------------------------

    def _single_test_invocation(self, handoff: dict) -> str:
        framework = (handoff.get("test_framework") or "").lower()
        templates = {
            "pytest":     "pytest <PATH>::<TEST_NAME>",
            "unittest":   "python -m unittest <MODULE>.<CLASS>.<TEST_NAME>",
            "jest":       "jest --testNamePattern '<TEST_NAME>'",
            "mocha":      "mocha --grep '<TEST_NAME>'",
            "vitest":     "vitest run -t '<TEST_NAME>'",
            "cargo":      "cargo test <TEST_NAME>",
            "go":         "go test -run '<TEST_NAME>' ./<PKG>",
            "maven":      "mvn -Dtest=<CLASS>#<TEST_NAME> test",
            "gradle":     "gradle test --tests <CLASS>.<TEST_NAME>",
            "rspec":      "rspec <PATH>:<LINE>",
            "phpunit":    "phpunit --filter <TEST_NAME>",
            "ctest":      "ctest -R <TEST_NAME>",
            "dotnet":     "dotnet test --filter <TEST_NAME>",
            "sbt":        "sbt 'testOnly *<CLASS>'",
            "mix":        "mix test <PATH>:<LINE>",
        }
        return templates.get(framework, "<UNKNOWN — fill in for this framework>")

    # -----------------------------------------------------------------------
    # Test-output parsers (pure, unit-testable)
    # -----------------------------------------------------------------------

    def _count_tests_collected(self, framework: str, output: str) -> int:
        framework = (framework or "").lower()

        if framework == "pytest":
            # Modern pytest: "collected 142 items"
            m = re.search(r"collected\s+(\d+)\s+items?", output)
            if m:
                return int(m.group(1))
            # Fallback summary: "142 passed", "1 passed, 2 failed in 0.01s"
            m = re.search(r"(\d+)\s+passed", output)
            return int(m.group(1)) if m else 0

        if framework in ("jest", "vitest"):
            # "Tests:       1 failed, 141 passed, 142 total"
            m = re.search(r"Tests:.*?(\d+)\s+total", output)
            return int(m.group(1)) if m else 0

        if framework == "cargo":
            # "running 27 tests" — sum ALL crates in a workspace
            matches = re.findall(r"running\s+(\d+)\s+tests?", output)
            if matches:
                return sum(int(m) for m in matches)
            return 0

        if framework == "mocha":
            # "  142 passing"
            m = re.search(r"(\d+)\s+passing", output)
            return int(m.group(1)) if m else 0

        if framework == "go":
            # "ok    pkg/foo  0.123s" — count PASS lines as approximation
            return len(re.findall(r"^=== RUN\s", output, re.MULTILINE))

        if framework == "unittest":
            # "Ran 142 tests in 0.123s"
            m = re.search(r"Ran\s+(\d+)\s+tests?", output)
            return int(m.group(1)) if m else 0

        # JUnit/Maven: "Tests run: 142, Failures: 0, Errors: 0"
        m = re.search(r"Tests run:\s*(\d+)", output)
        if m:
            return int(m.group(1))

        # Gradle: "142 tests completed"
        m = re.search(r"(\d+)\s+tests?\s+completed", output)
        if m:
            return int(m.group(1))

        # RSpec: "142 examples, 0 failures"
        m = re.search(r"(\d+)\s+examples?", output)
        if m:
            return int(m.group(1))

        # Ruby minitest/rake: "42 tests, 100 assertions, 0 failures"
        if framework in ("minitest", "rake"):
            m = re.search(r"(\d+)\s+tests?,\s+\d+\s+assertions?", output)
            if m:
                return int(m.group(1))

        # PHPUnit: "OK (142 tests, 300 assertions)"
        m = re.search(r"OK\s*\((\d+)\s+tests?", output)
        if m:
            return int(m.group(1))

        # PHPUnit v10+: "Tests: 142, Assertions: 300"
        m = re.search(r"Tests:\s+(\d+)", output)
        if m:
            return int(m.group(1))

        # CTest: "100% tests passed, 0 tests failed out of 27"
        m = re.search(r"(\d+)\s+tests?\s+passed.*?out of\s+(\d+)", output)
        if m:
            return int(m.group(2))

        # dotnet: "Passed! - Failed: 0, Passed: 142"
        m = re.search(r"Passed:\s*(\d+)", output)
        if m:
            return int(m.group(1))

        # Catch2: "All tests passed (142 assertions in 27 test cases)"
        m = re.search(r"(\d+)\s+test cases?", output)
        if m:
            return int(m.group(1))

        return 0


# ===========================================================================
# Module-level helpers (no class state — easy to test)
# ===========================================================================


def _docker_available() -> bool:
    return shutil.which("docker") is not None


def _default_base_image(language: str, py_version: str = "") -> str:
    """Select Docker base image based on language and detected version."""
    version = py_version or ""
    result = map_version_to_base_image(language, version) if language != "unknown" else None
    return result or "debian:bookworm-slim"


def _install_commands(
    language: str,
    install_method: str,
    test_framework: Optional[str] = None,
    available_extras: Optional[List[str]] = None,
    cpp_build_system: Optional[str] = None,
    repo_path: Optional[Path] = None,
) -> List[str]:
    """Return Dockerfile lines for installing language deps.

    For Python: install ALL detected pyproject.toml/setup.cfg extras. Pip fails
    the whole install if you reference a non-existent extra, so we only request
    extras we KNOW exist (detected by `_detect_available_extras` in gather()).

    For C/C++: configure + build at image-build time so the test command (typically
    `ctest` or `make test`) finds the build artifacts. Otherwise tests fail with
    "could not load cache" / "no such file" before any test logic runs.
    """
    language = language.lower()
    install = install_method.lower()
    framework = (test_framework or "").lower()
    extras = available_extras or []
    if repo_path is None:
        repo_path = Path(".")

    if language == "python":
        cmds: List[str] = []

        # Poetry has its own dep resolver — use it directly
        if install == "poetry":
            cmds.extend([
                "RUN pip install --no-cache-dir poetry",
                "RUN poetry config virtualenvs.create false && "
                "(poetry install --no-interaction --no-ansi --with dev "
                "|| poetry install --no-interaction --no-ansi)",
            ])
        else:
            # Primary install line — uses DETECTED extras, not blind guessing.
            if extras:
                extras_spec = ",".join(sorted(extras))
                cmds.append(
                    f'RUN pip install --no-cache-dir --prefer-binary -e ".[{extras_spec}]" '
                    f'|| pip install --no-cache-dir --prefer-binary -e . '
                    f'|| pip install --no-cache-dir --prefer-binary -r requirements.txt '
                    f'|| {{ echo "BONDO: all install methods failed" && exit 1; }}'
                )
            else:
                # No extras found → targeted install based on what files exist
                has_pyproject = (repo_path / "pyproject.toml").exists()
                has_setup_py = (repo_path / "setup.py").exists()
                has_setup_cfg = (repo_path / "setup.cfg").exists()
                has_requirements = (repo_path / "requirements.txt").exists()

                if (has_pyproject or has_setup_py or has_setup_cfg) and has_requirements:
                    # Both editable install AND requirements — try editable first, fall back
                    cmds.append(
                        'RUN pip install --no-cache-dir --prefer-binary -e . '
                        '|| pip install --no-cache-dir --prefer-binary -r requirements.txt '
                        '|| { echo "BONDO: all install methods failed" && exit 1; }'
                    )
                elif has_pyproject or has_setup_py or has_setup_cfg:
                    cmds.append(
                        'RUN pip install --no-cache-dir --prefer-binary -e . '
                        '|| { echo "BONDO: editable install failed" && exit 1; }'
                    )
                elif has_requirements:
                    cmds.append(
                        'RUN pip install --no-cache-dir --prefer-binary -r requirements.txt '
                        '|| { echo "BONDO: requirements install failed" && exit 1; }'
                    )
                # else: nothing to install — skip
            # Common dev/test requirements files (separate layer — non-fatal)
            cmds.append(
                "RUN pip install --no-cache-dir --prefer-binary -r requirements-dev.txt "
                "|| pip install --no-cache-dir --prefer-binary -r requirements-test.txt "
                '|| echo "BONDO: no dev/test requirements file found (non-fatal)"'
            )

        # Belt-and-suspenders: ensure the detected test framework exists in the image
        if framework and framework not in ("unknown", ""):
            cmds.append(f"RUN pip install --no-cache-dir --prefer-binary {framework}")
        return cmds

    if language in ("javascript", "typescript", "node"):
        if install == "yarn":
            return ["RUN yarn install --frozen-lockfile"]
        if install == "pnpm":
            return ["RUN npm install -g pnpm && pnpm install --frozen-lockfile"]
        # Default to npm — npm install gets devDependencies by default
        return ["RUN npm ci || npm install"]

    if language == "rust":
        return ["RUN cargo build --release"]

    if language == "go":
        return ["RUN go mod download && go build ./..."]

    if language == "java":
        cmds = []
        if (repo_path / "pom.xml").exists():
            cmds.append("RUN apt-get update && apt-get install -y --no-install-recommends maven git && rm -rf /var/lib/apt/lists/*")
            cmds.append("RUN mvn install -DskipTests -B -q || mvn dependency:resolve -B -q")
        elif (repo_path / "gradlew").exists() or (repo_path / "build.gradle").exists() or (repo_path / "build.gradle.kts").exists():
            if (repo_path / "gradlew").exists():
                cmds.append("RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*")
                cmds.append("RUN chmod +x gradlew && ./gradlew dependencies --no-daemon -q || true")
            else:
                cmds.append("RUN apt-get update && apt-get install -y --no-install-recommends gradle git && rm -rf /var/lib/apt/lists/*")
                cmds.append("RUN gradle dependencies --no-daemon -q || true")
        return cmds

    if language == "kotlin":
        cmds = []
        if (repo_path / "build.gradle.kts").exists() or (repo_path / "build.gradle").exists():
            if (repo_path / "gradlew").exists():
                cmds.append("RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*")
                cmds.append("RUN chmod +x gradlew && ./gradlew dependencies --no-daemon -q || true")
            else:
                cmds.append("RUN apt-get update && apt-get install -y --no-install-recommends gradle git && rm -rf /var/lib/apt/lists/*")
                cmds.append("RUN gradle dependencies --no-daemon -q || true")
        elif (repo_path / "pom.xml").exists():
            cmds.append("RUN apt-get update && apt-get install -y --no-install-recommends maven git && rm -rf /var/lib/apt/lists/*")
            cmds.append("RUN mvn install -DskipTests -B -q || mvn dependency:resolve -B -q")
        return cmds

    if language == "ruby":
        return ["RUN bundle install --jobs 4"]

    if language in ("csharp", "c#", "cs"):
        return ["RUN dotnet restore && dotnet build --no-restore"]

    if language == "php":
        if (repo_path / "composer.json").exists():
            return [
                "RUN apt-get update && apt-get install -y --no-install-recommends curl unzip && rm -rf /var/lib/apt/lists/*",
                "RUN curl -sS https://getcomposer.org/Union[installer, php] -- --install-dir=/usr/local/bin --filename=composer",
                "RUN composer install --no-interaction --no-progress",
            ]
        return []

    if language == "scala":
        cmds = []
        if (repo_path / "build.sbt").exists():
            cmds.append("RUN apt-get update && apt-get install -y --no-install-recommends gnupg curl && "
                        "echo 'deb https://repo.scala-sbt.org/scalasbt/debian all main' > /etc/apt/sources.list.d/sbt.list && "
                        "curl -sL 'https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x2EE0EA64E40A89B84B2DF73499E82A75642AC823' | apt-key add && "
                        "apt-get update && apt-get install -y sbt && rm -rf /var/lib/apt/lists/*")
            cmds.append("RUN sbt compile")
        elif (repo_path / "pom.xml").exists():
            cmds.append("RUN mvn dependency:resolve -B -q")
        return cmds

    if language == "elixir":
        return [
            "ENV MIX_ENV=test",
            "RUN mix local.hex --force && mix local.rebar --force",
            "RUN mix deps.get && mix compile",
        ]

    if language == "lean":
        cmds = []
        cmds.append("RUN lake build")
        return cmds

    if language in ("cpp", "c", "c++"):
        # The build system dictates the configure + build commands. Without these,
        # the smoke test (ctest / make test) has nothing to run against.
        bs = (cpp_build_system or "").lower()
        if bs == "cmake":
            # Out-of-source build (many projects forbid in-source builds).
            # Cap parallel jobs to 4 to avoid OOM in containers.
            return [
                "RUN mkdir -p build && cd build && cmake .. -DCMAKE_BUILD_TYPE=Release",
                "RUN cd build && cmake --build . -j 4",
            ]
        if bs == "make":
            return ["RUN make -j 4"]
        if bs == "configure":
            return [
                "RUN ./configure",
                "RUN make -j 4",
            ]
        if bs == "meson":
            return [
                "RUN meson setup build",
                "RUN meson compile -C build",
            ]
        if bs == "scons":
            return ["RUN scons -j 4"]
        if bs == "waf":
            return ["RUN python3 waf configure && python3 waf build -j 4"]
        if bs == "bazel":
            return ["RUN echo 'Bazel project detected — heuristic build not supported. Use Tier 1 (existing Dockerfile) or LLM generation.'"]
        if bs == "autotools":
            return ["RUN autoreconf -fi && ./configure && make -j 4"]
        # No detected build system — let the test command try its luck.
        return []

    return []


def _cpp_toolchain_packages(build_system: str) -> List[str]:
    """Apt packages required to actually build a C/C++ project of the given flavor."""
    bs = (build_system or "").lower()
    base = ["build-essential"]
    if bs == "cmake":
        return base + ["cmake"]
    if bs == "meson":
        return base + ["meson", "ninja-build"]
    if bs in ("make", "configure"):
        return base
    if bs == "scons":
        return base + ["scons"]
    if bs == "waf":
        return base + ["python3"]
    if bs == "bazel":
        return base
    if bs == "autotools":
        return base + ["autoconf", "automake", "libtool"]
    return base


def _looks_like_yaml_metadata(cmd: str) -> bool:
    """True if `cmd` looks like a YAML metadata field rather than a shell command.

    Catches upstream parser bugs where `- name: pytest and coverage` leaks through
    as the test command (it's a label, not an executable line).
    """
    s = (cmd or "").strip()
    if not s or s == "unknown":
        return False  # let the existing "no command" path handle these
    # Reuse the centralized YAML key list from step2 to stay in sync
    try:
        from repo_hunter.core.steps.step2_gather import _is_yaml_metadata_key
        return _is_yaml_metadata_key(s)
    except ImportError:
        # Fallback if circular-import shenanigans
        return s.startswith(("name:", "run:", "uses:", "if:", "id:", "with:", "env:"))


def _framework_default_test_command(framework: Optional[str]) -> Optional[str]:
    """Reasonable bare-bones invocation when we can't trust the parsed test command.

    These are the safest possible defaults — they let the framework do its own discovery.
    """
    return {
        "pytest":      "pytest",
        "unittest":    "python -m unittest discover",
        "jest":        "jest",
        "vitest":      "vitest run",
        "ctest":       "ctest --output-on-failure",
        "go":          "go test ./...",
        "cargo":       "cargo test",
        "mocha":       "mocha",
        "rspec":       "rspec",
        "maven":       "mvn test -B",
        "gradle":      "gradle test --no-daemon",
        "phpunit":     "phpunit",
        "dotnet":      "dotnet test",
        "sbt":         "sbt test",
        "mix":         "mix test",
        "catch2":      "make test",
        "googletest":  "make test",
    }.get((framework or "").lower())


def _detect_cpp_build_system(repo_path: Path) -> Optional[str]:
    """Detect the dominant C/C++ build system by checking for marker files at the repo root.

    Returns one of: "cmake", "meson", "configure", "autotools", "scons", "waf", "bazel", "make", or None.
    Order matters — projects that ship multiple systems (e.g., CMakeLists.txt + Makefile)
    typically use the higher-level one as canonical.
    """
    if (repo_path / "CMakeLists.txt").exists():
        return "cmake"
    if (repo_path / "meson.build").exists():
        return "meson"
    if (repo_path / "configure").exists():
        return "configure"
    if (repo_path / "configure.ac").exists() or (repo_path / "configure.in").exists():
        return "autotools"  # needs autoreconf -fi first
    # SCons
    if (repo_path / "SConstruct").exists():
        return "scons"
    # waf
    if (repo_path / "wscript").exists():
        return "waf"
    # Bazel
    if (repo_path / "WORKSPACE").exists() or (repo_path / "WORKSPACE.bazel").exists():
        return "bazel"
    if (repo_path / "Makefile").exists() or (repo_path / "GNUmakefile").exists():
        return "make"
    return None


_PROXY_BLOCK = """\
ARG http_proxy=
ARG https_proxy=
ARG no_proxy=
ENV http_proxy=${http_proxy} \\
    https_proxy=${https_proxy} \\
    HTTP_PROXY=${http_proxy} \\
    HTTPS_PROXY=${https_proxy} \\
    no_proxy=${no_proxy} \\
    NO_PROXY=${no_proxy}
"""


def _ensure_proxy_block(dockerfile: str) -> str:
    """Inject proxy ARG/ENV block after EVERY FROM line in the Dockerfile.

    Without ARG http_proxy, Docker/podman builds behind a corporate proxy fail
    with DNS resolution errors even when ~/.docker/config.json has proxy config.
    The ARG declaration is required for build args to be visible in RUN layers.

    Multi-stage builds need the proxy in EVERY stage — each FROM resets the
    environment. Injecting only after the first FROM leaves subsequent stages
    without proxy access.
    """
    lines = dockerfile.split("\n")
    result = []
    for i, line in enumerate(lines):
        result.append(line)
        if line.strip().upper().startswith("FROM "):
            # Check if the next few lines already have the proxy block
            lookahead = "\n".join(lines[i + 1:i + 6])
            if "ARG http_proxy" not in lookahead:
                result.append("")
                result.append(_PROXY_BLOCK.rstrip())
    return "\n".join(result)


def _qualify_from_lines(dockerfile: str) -> str:
    """Fully qualify Docker Hub images in FROM lines for podman compatibility.

    Podman in enforcing mode rejects short names like `FROM python:3.11-slim`.
    This adds `docker.io/library/` to any FROM image that has no registry prefix.
    Handles `FROM --platform=X image:tag` and multi-stage `FROM image AS name`.
    """
    lines = dockerfile.split("\n")
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped.upper().startswith("FROM "):
            continue
        parts = stripped.split()
        # Find the image token (skip FROM and any --platform/--flag args)
        img_idx = 1
        while img_idx < len(parts) and parts[img_idx].startswith("--"):
            img_idx += 1
        if img_idx >= len(parts):
            continue
        image = parts[img_idx]
        if "/" not in image.split(":")[0]:
            parts[img_idx] = f"docker.io/library/{image}"
            lines[i] = " ".join(parts)
    return "\n".join(lines)


def _docker_build(
    image_tag: str,
    dockerfile_path: Path,
    build_context: Path,
    timeout: int = BUILD_TIMEOUT_SEC,
) -> Tuple[int, str]:
    """Run `docker build`. Returns (exit_code, stderr_tail). Logs subprocess invocation.

    Args:
        timeout: Build timeout in seconds. Defaults to BUILD_TIMEOUT_SEC (600).
                 Callers can pass a higher value for compiled languages (C++, Scala).
    """
    cmd = ["docker", "build"]
    if _DOCKER_NETWORK:
        cmd += ["--network", _DOCKER_NETWORK]
    cmd += ["-t", image_tag, "-f", str(dockerfile_path), str(build_context)]
    start = time.time()
    logger = get_logger()
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        duration_ms = int((time.time() - start) * 1000)
        # Docker build writes progress to stderr — combine stdout+stderr for the tail
        combined = (proc.stdout or "") + (proc.stderr or "")
        tail = "\n".join(combined.splitlines()[-STDERR_TAIL_LINES:])
        if logger:
            logger.log_subprocess(
                "dockerize", "docker_build", cmd,
                exit_code=proc.returncode, duration_ms=duration_ms,
                stderr_tail=tail if proc.returncode != 0 else "",
                image=image_tag,
            )
        return proc.returncode, tail
    except subprocess.TimeoutExpired:
        duration_ms = int((time.time() - start) * 1000)
        if logger:
            logger.log_subprocess(
                "dockerize", "docker_build", cmd,
                exit_code=124, duration_ms=duration_ms,
                stderr_tail=f"docker build timed out after {timeout}s",
            )
        return 124, f"docker build timed out after {timeout}s"
    except FileNotFoundError:
        if logger:
            logger.log_subprocess("dockerize", "docker_build", cmd, exit_code=127, stderr_tail="docker not on PATH")
        return 127, "docker command not found"


def _docker_run(image_tag: str, command: str) -> Tuple[int, str, str]:
    """Run `docker run --rm <image> sh -c '<command>'`. Returns (exit_code, stdout, stderr). Logs subprocess."""
    cmd = ["docker", "run", "--rm"]
    if _DOCKER_NETWORK:
        cmd += ["--network", _DOCKER_NETWORK]
    cmd += [image_tag, "sh", "-c", command]
    start = time.time()
    logger = get_logger()
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=SMOKE_TEST_TIMEOUT_SEC,
        )
        duration_ms = int((time.time() - start) * 1000)
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
        if logger:
            tail = "\n".join((stdout + "\n" + stderr).splitlines()[-STDOUT_TAIL_LINES:])
            logger.log_subprocess(
                "dockerize", "docker_run", cmd,
                exit_code=proc.returncode, duration_ms=duration_ms,
                stdout_tail=tail if proc.returncode != 0 else "",
                image=image_tag, inner_cmd=command,
            )
        return proc.returncode, stdout, stderr
    except subprocess.TimeoutExpired:
        duration_ms = int((time.time() - start) * 1000)
        if logger:
            logger.log_subprocess(
                "dockerize", "docker_run", cmd,
                exit_code=124, duration_ms=duration_ms,
                stderr_tail=f"docker run timed out after {SMOKE_TEST_TIMEOUT_SEC}s",
            )
        return 124, "", f"docker run timed out after {SMOKE_TEST_TIMEOUT_SEC}s"
    except FileNotFoundError:
        if logger:
            logger.log_subprocess("dockerize", "docker_run", cmd, exit_code=127, stderr_tail="docker not on PATH")
        return 127, "", "docker command not found"


def _detect_available_extras(repo_path: Path) -> List[str]:
    """Return the names of optional-dependencies extras defined by the project.

    Reads `[project.optional-dependencies]` from pyproject.toml (PEP 621) and
    `[options.extras_require]` from setup.cfg as a fallback. Returns [] if neither
    exists or parsing fails.

    Critical for Python repos: pip fails the entire install if you reference a
    non-existent extra. We must only request extras the project actually defines.
    """
    extras: List[str] = []

    pyproject = repo_path / "pyproject.toml"
    if pyproject.exists():
        try:
            try:
                import tomllib  # Python 3.11+
            except ImportError:
                import tomli as tomllib  # type: ignore
            data = tomllib.loads(pyproject.read_text(errors="ignore"))
            opt_deps = data.get("project", {}).get("optional-dependencies", {})
            extras.extend(sorted(opt_deps.keys()))
        except Exception:
            pass

    if not extras:
        setup_cfg = repo_path / "setup.cfg"
        if setup_cfg.exists():
            try:
                import configparser
                cfg = configparser.ConfigParser()
                cfg.read_string(setup_cfg.read_text(errors="ignore"))
                if cfg.has_section("options.extras_require"):
                    extras.extend(sorted(cfg.options("options.extras_require")))
            except Exception:
                pass

    return extras


def _smoke_is_recoverable(smoke: dict) -> bool:
    """A smoke failure is RECOVERABLE if it looks like a setup/env problem the LLM can patch.

    NOT recoverable when:
      - tests were collected (>0) — that's a real run; failures are real test failures, not our problem
      - smoke didn't even run (no command attempted)
    Recoverable when:
      - tests_collected == 0 AND output matches a known setup-failure pattern
    """
    if not smoke.get("ran"):
        return False
    if smoke.get("tests_collected", 0) > 0:
        return False  # real test outcome, leave it alone
    output = (smoke.get("stdout_tail") or "").lower()
    return any(pat in output for pat in SMOKE_RECOVERABLE_PATTERNS)


def _empty_result(handoff: dict, diagnostics: List[str], error: str) -> dict:
    diagnostics.append(error)
    repo_name = handoff.get("repo_name", "unknown").lower().replace("/", "-")
    return {
        "image_tag":              f"bondo-env-{repo_name}:latest",
        "dockerfile":             "",
        "build_attempts":         0,
        "build_succeeded":        False,
        "smoke_test":             {"ran": False, "tests_collected": 0, "exit_code": -1, "stdout_tail": ""},
        "single_test_invocation": "",
        "diagnostics":            diagnostics,
    }
