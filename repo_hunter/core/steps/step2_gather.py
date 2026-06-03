from typing import Optional, Union, List
"""Step 2: Gather — read goldmine files for LLM context.

Input:  { language, python_version, install_method, test_command, key_deps, ... }
Python: read README, CI configs, Makefile, Dockerfile, conftest.py, CONTRIBUTING.md
LLM:    "Given detection results AND these file contents, how to dockerize? Test? Gotchas?"
Output: file contents + docker/test reasoning
"""

import re
from pathlib import Path

from repo_hunter.core.pipeline import Step


# Language-neutral goldmine files
BASE_GOLDMINE_FILES = {
    "readme": {
        "names": ["README.md", "README.rst", "README.txt", "README", "readme.md"],
        "max_bytes": 3000,
        "why": "Purpose, quickstart, known limitations",
    },
    "contributing": {
        "names": ["CONTRIBUTING.md", "CONTRIBUTING.rst", "CONTRIBUTING", "contributing.md"],
        "max_bytes": 2000,
        "why": "How to set up dev environment",
    },
    "makefile": {
        "names": ["Makefile", "makefile", "Justfile"],
        "max_bytes": 2000,
        "why": "Developer convenience commands",
    },
    "dockerfile": {
        "names": ["Dockerfile", "dockerfile"],
        "max_bytes": 2000,
        "why": "How devs themselves containerize",
    },
    "docker_compose": {
        "names": ["docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"],
        "max_bytes": 2000,
        "why": "Services needed (databases, redis, etc.)",
    },
}

# Language-specific goldmine files
LANG_GOLDMINE_FILES = {
    "python": {
        "pyproject": {"names": ["pyproject.toml"], "max_bytes": 3000, "why": "Build system, tool configs, optional deps"},
        "setup_cfg": {"names": ["setup.cfg"], "max_bytes": 2000, "why": "Build config, test config"},
        "conftest": {"names": ["conftest.py"], "max_bytes": 2000, "why": "Test fixtures, plugins, infrastructure"},
        "tox": {"names": ["tox.ini"], "max_bytes": 1500, "why": "Test matrix, environments"},
        "nox": {"names": ["noxfile.py"], "max_bytes": 1500, "why": "Test sessions, environments"},
    },
    "java": {
        "pom": {"names": ["pom.xml"], "max_bytes": 4000, "why": "Maven build config, dependencies, plugins"},
        "build_gradle": {"names": ["build.gradle", "build.gradle.kts"], "max_bytes": 3000, "why": "Gradle build config"},
        "settings_gradle": {"names": ["settings.gradle", "settings.gradle.kts"], "max_bytes": 1500, "why": "Multi-module project structure"},
    },
    "kotlin": {
        "build_gradle": {"names": ["build.gradle.kts", "build.gradle"], "max_bytes": 3000, "why": "Gradle build config"},
        "settings_gradle": {"names": ["settings.gradle.kts", "settings.gradle"], "max_bytes": 1500, "why": "Multi-module project structure"},
    },
    "go": {
        "go_mod": {"names": ["go.mod"], "max_bytes": 2000, "why": "Module path, Go version, dependencies"},
        "go_sum": {"names": ["go.sum"], "max_bytes": 1000, "why": "Dependency checksums"},
    },
    "rust": {
        "cargo": {"names": ["Cargo.toml"], "max_bytes": 3000, "why": "Package metadata, dependencies, features"},
        "rust_toolchain": {"names": ["rust-toolchain.toml", "rust-toolchain"], "max_bytes": 500, "why": "Required Rust version"},
        "build_rs": {"names": ["build.rs"], "max_bytes": 2000, "why": "Build script, native dependencies"},
    },
    "javascript": {
        "package_json": {"names": ["package.json"], "max_bytes": 3000, "why": "Dependencies, scripts, engines"},
        "jest_config": {"names": ["jest.config.js", "jest.config.ts", "jest.config.mjs"], "max_bytes": 1500, "why": "Test configuration"},
        "eslint": {"names": [".eslintrc.json", ".eslintrc.js", ".eslintrc.yml"], "max_bytes": 1500, "why": "Linting configuration"},
    },
    "typescript": {
        "package_json": {"names": ["package.json"], "max_bytes": 3000, "why": "Dependencies, scripts, engines"},
        "tsconfig": {"names": ["tsconfig.json"], "max_bytes": 2000, "why": "TypeScript compiler options"},
        "jest_config": {"names": ["jest.config.ts", "jest.config.js"], "max_bytes": 1500, "why": "Test configuration"},
    },
    "ruby": {
        "gemfile": {"names": ["Gemfile"], "max_bytes": 2000, "why": "Dependencies"},
        "rakefile": {"names": ["Rakefile"], "max_bytes": 1500, "why": "Task definitions"},
        "rspec": {"names": [".rspec"], "max_bytes": 500, "why": "Test config"},
    },
    "cpp": {
        "cmake": {"names": ["CMakeLists.txt"], "max_bytes": 3000, "why": "Build system configuration"},
        "conan": {"names": ["conanfile.txt", "conanfile.py"], "max_bytes": 2000, "why": "Package manager config"},
        "vcpkg": {"names": ["vcpkg.json"], "max_bytes": 1500, "why": "Package manager config"},
    },
    "csharp": {
        "directory_build": {"names": ["Directory.Build.props", "Directory.Packages.props"], "max_bytes": 2000, "why": ".NET build config"},
        "global_json": {"names": ["global.json"], "max_bytes": 1000, "why": ".NET SDK version"},
    },
    "php": {
        "composer": {"names": ["composer.json"], "max_bytes": 2000, "why": "Dependencies, autoloading"},
        "phpunit_config": {"names": ["phpunit.xml", "phpunit.xml.dist"], "max_bytes": 1500, "why": "Test configuration"},
    },
    "scala": {
        "build_sbt": {"names": ["build.sbt"], "max_bytes": 2000, "why": "SBT build definition"},
        "pom": {"names": ["pom.xml"], "max_bytes": 4000, "why": "Maven build config"},
    },
    "elixir": {
        "mix_exs": {"names": ["mix.exs"], "max_bytes": 2000, "why": "Project config, dependencies"},
    },
    "swift": {
        "package_swift": {"names": ["Package.swift"], "max_bytes": 3000, "why": "SPM dependencies, targets, platforms"},
    },
    "dart": {
        "pubspec": {"names": ["pubspec.yaml"], "max_bytes": 2000, "why": "Dependencies, SDK constraints"},
        "analysis_options": {"names": ["analysis_options.yaml"], "max_bytes": 1000, "why": "Linter rules"},
    },
    "objc": {
        "podfile": {"names": ["Podfile"], "max_bytes": 2000, "why": "CocoaPods dependencies"},
        "cartfile": {"names": ["Cartfile"], "max_bytes": 1500, "why": "Carthage dependencies"},
    },
    "haskell": {
        "stack": {"names": ["stack.yaml"], "max_bytes": 2000, "why": "Resolver, extra-deps"},
        "cabal": {"names": ["cabal.project"], "max_bytes": 1500, "why": "Project-wide config"},
    },
    "erlang": {
        "rebar": {"names": ["rebar.config"], "max_bytes": 2000, "why": "Dependencies, plugins, profiles"},
    },
    "hack": {
        "hhconfig": {"names": [".hhconfig"], "max_bytes": 1000, "why": "HHVM/Hack configuration"},
    },
    "zig": {
        "build_zig": {"names": ["build.zig"], "max_bytes": 2000, "why": "Build configuration"},
        "build_zig_zon": {"names": ["build.zig.zon"], "max_bytes": 1500, "why": "Package dependencies"},
    },
    "ocaml": {
        "dune_project": {"names": ["dune-project"], "max_bytes": 2000, "why": "Build system config"},
    },
    "perl": {
        "cpanfile": {"names": ["cpanfile"], "max_bytes": 1500, "why": "Dependencies"},
        "makefile_pl": {"names": ["Makefile.PL"], "max_bytes": 1500, "why": "Build/install config"},
        "dist_ini": {"names": ["dist.ini"], "max_bytes": 1500, "why": "Dist::Zilla config"},
    },
    "lua": {
        "luarocks_config": {"names": [".luacheckrc"], "max_bytes": 1000, "why": "Linter config"},
    },
    "lean": {
        "lakefile": {"names": ["lakefile.lean", "lakefile.toml"], "max_bytes": 3000, "why": "Build config, dependencies"},
        "lean_toolchain": {"names": ["lean-toolchain"], "max_bytes": 500, "why": "Lean version"},
    },
    "nim": {},
    "r": {
        "description": {"names": ["DESCRIPTION"], "max_bytes": 2000, "why": "Package metadata, dependencies"},
        "namespace": {"names": ["NAMESPACE"], "max_bytes": 1000, "why": "Exports and imports"},
    },
    "c": {
        "cmake": {"names": ["CMakeLists.txt"], "max_bytes": 3000, "why": "Build system configuration"},
        "conan": {"names": ["conanfile.txt", "conanfile.py"], "max_bytes": 2000, "why": "Package manager config"},
    },
}


def _get_goldmine_files(language: str) -> dict:
    """Return merged goldmine files for the given language."""
    files = dict(BASE_GOLDMINE_FILES)
    lang_specific = LANG_GOLDMINE_FILES.get(language, {})
    files.update(lang_specific)
    return files


class GatherStep(Step):
    name = "step2_gather"

    def extract_handoff(self, previous_data: dict) -> dict:
        findings = previous_data.get("findings", previous_data)
        return {
            "url": findings.get("url", ""),
            "repo_name": findings.get("repo_name", ""),
            "repo_path": findings.get("repo_path", ""),
            "language": findings.get("language", "unknown"),
            "python_version": findings.get("python_version"),
            "install_method": findings.get("install_method", "unknown"),
            "test_command": findings.get("test_command", "unknown"),
            "test_framework": findings.get("test_framework", "unknown"),
            "test_config_file": findings.get("test_config_file"),
            "deps_config_file": findings.get("deps_config_file"),
            "key_deps": findings.get("key_deps", []),
            "system_deps_inferred": findings.get("system_deps_inferred", []),
            "entry_points": findings.get("entry_points", []),
            "file_count": findings.get("file_count", 0),
            "loc": findings.get("loc", 0),
            "project_root": findings.get("project_root"),
            "runtime_version": findings.get("runtime_version"),
            "version_source": findings.get("version_source"),
            "recommended_base_image": findings.get("recommended_base_image"),
        }

    def gather(self, handoff: dict, repo_path: Path) -> dict:
        repo_root = Path(handoff.get("repo_path", repo_path))
        project_root_str = handoff.get("project_root")
        project_path = Path(project_root_str) if project_root_str else repo_root

        # Read goldmine files from project root (where build files live)
        language = handoff.get("language", "unknown")
        goldmine = _get_goldmine_files(language)
        files_found = {}
        for key, spec in goldmine.items():
            content = self._read_first_match(project_path, spec["names"], spec["max_bytes"])
            if content:
                files_found[key] = {
                    "content": content,
                    "why": spec["why"],
                }

        # Read CI configs from repo root (CI lives at git root, not nested project)
        ci_config = self._read_ci_config(repo_root)

        # Extract docker hints
        docker_hints = self._extract_docker_hints(files_found)

        # Extract makefile targets
        make_targets = self._extract_make_targets(files_found)

        # Extract CI test commands
        ci_test_info = self._extract_ci_test_info(ci_config, handoff)

        # Build the briefing document (LLM-ready)
        briefing = self._build_briefing(handoff, files_found, ci_config, docker_hints, ci_test_info, make_targets)

        return {
            **handoff,  # pass through all detection data
            "files_found": list(files_found.keys()),
            "files_content": files_found,
            "ci_platform": ci_config.get("platform"),
            "ci_config": ci_config.get("content"),
            "ci_test_command": ci_test_info.get("test_command"),
            "ci_python_versions": ci_test_info.get("language_versions", []),
            "has_dockerfile": "dockerfile" in files_found,
            "docker_base_image": docker_hints.get("base_image"),
            "docker_services": docker_hints.get("services", []),
            "make_targets": make_targets,
            "briefing": briefing,
        }

    def _read_first_match(self, path: Path, names: List[str], max_bytes: int) -> Optional[str]:
        for name in names:
            filepath = path / name
            if filepath.exists():
                try:
                    return filepath.read_bytes()[:max_bytes].decode(errors="ignore")
                except OSError:
                    pass
        return None

    def _read_ci_config(self, path: Path) -> dict:
        # GitHub Actions
        gh_dir = path / ".github" / "workflows"
        if gh_dir.exists():
            for yml in sorted(gh_dir.glob("*.yml")) + sorted(gh_dir.glob("*.yaml")):
                try:
                    content = yml.read_text(errors="ignore")[:3000]
                    return {"platform": "github_actions", "file": str(yml.name), "content": content}
                except OSError:
                    pass

        # GitLab CI
        gitlab = path / ".gitlab-ci.yml"
        if gitlab.exists():
            try:
                return {"platform": "gitlab", "file": ".gitlab-ci.yml", "content": gitlab.read_text(errors="ignore")[:3000]}
            except OSError:
                pass

        # CircleCI
        circle = path / ".circleci" / "config.yml"
        if circle.exists():
            try:
                return {"platform": "circleci", "file": ".circleci/config.yml", "content": circle.read_text(errors="ignore")[:3000]}
            except OSError:
                pass

        # Travis CI
        travis = path / ".travis.yml"
        if travis.exists():
            try:
                return {"platform": "travis", "file": ".travis.yml", "content": travis.read_text(errors="ignore")[:3000]}
            except OSError:
                pass

        return {}

    def _extract_docker_hints(self, files_found: dict) -> dict:
        hints = {}
        dockerfile = files_found.get("dockerfile", {}).get("content", "")
        if dockerfile:
            match = re.search(r"FROM\s+(\S+)", dockerfile)
            if match:
                hints["base_image"] = match.group(1)

        compose = files_found.get("docker_compose", {}).get("content", "")
        if compose:
            services = re.findall(r"^\s{2}(\w+):", compose, re.MULTILINE)
            hints["services"] = [s for s in services if s != "version"]

        return hints

    def _extract_make_targets(self, files_found: dict) -> List[str]:
        makefile = files_found.get("makefile", {}).get("content", "")
        if not makefile:
            return []
        targets = re.findall(r"^([a-zA-Z_][\w-]*):", makefile, re.MULTILINE)
        return targets[:20]

    def _extract_ci_test_info(self, ci_config: dict, handoff: Optional[dict] = None) -> dict:
        content = ci_config.get("content", "")
        if not content:
            return {}

        if handoff is None:
            handoff = {}

        result = {}

        # Extract language versions from CI matrix
        ci_versions = []
        if "python" in handoff.get("language", ""):
            ci_versions = re.findall(r'["\']?(3\.\d+)["\']?', content)
        elif handoff.get("language") in ("java", "kotlin", "scala"):
            ci_versions = re.findall(r'["\']?(Union[8, 11]|Union[17, 21]|22)\b', content)
        elif handoff.get("language") == "go":
            ci_versions = re.findall(r'["\']?(1\.\d{2})["\']?', content)
        elif handoff.get("language") in ("javascript", "typescript"):
            ci_versions = re.findall(r'["\']?(1[468]|2[02]|22)["\']?', content)
        elif handoff.get("language") == "rust":
            ci_versions = re.findall(r'["\']?(Union[stable, nightly]|1\.\d+)["\']?', content)

        if ci_versions:
            result["language_versions"] = sorted(set(ci_versions))

        # Extract test commands. We must NOT mistake YAML metadata fields
        # (`name:`, `uses:`, etc.) for shell commands — they often mention test
        # tools in their values (e.g., `- name: pytest and coverage`).
        from repo_hunter.core.logger import log

        test_cmds = []
        skipped = 0
        for line in content.splitlines():
            stripped = line.strip()
            # Strip YAML list marker if present
            candidate = stripped[2:].strip() if stripped.startswith("- ") else stripped

            # Skip YAML metadata keys — these are labels, not commands
            if _is_yaml_metadata_key(candidate):
                # Only count it as a "skip" if the line mentions a test keyword
                # (otherwise it's just unrelated YAML noise we'd never have looked at).
                if any(kw in candidate.lower() for kw in _TEST_KEYWORDS):
                    skipped += 1
                continue

            # Strip `run:` prefix (the actual command key in GitHub Actions)
            if candidate.startswith("run:"):
                candidate = candidate[len("run:"):].strip()
                if candidate in ("", "|", ">", "|+", "|-"):
                    continue  # multi-line content marker, not a command

            if any(kw in candidate.lower() for kw in _TEST_KEYWORDS):
                test_cmds.append(candidate)

        if skipped:
            log("step2", "ci_skipped_metadata",
                message=f"skipped {skipped} YAML metadata line(s) that mentioned test keywords",
                status="warn")

        if test_cmds:
            result["test_command"] = test_cmds[0]
            log("step2", "ci_test_command",
                message=f'accepted="{test_cmds[0][:80]}"')

        return result

    def _build_briefing(self, handoff: dict, files: dict, ci: dict, docker: dict, ci_test: dict, make: list) -> str:
        lines = []
        name = handoff.get("repo_name", "unknown")

        lines.append(f"# Repo Briefing: {name}")
        lines.append("")

        # Quick facts
        lines.append("## Quick Facts")
        lines.append(f"- Language: {handoff.get('language', 'unknown')}")
        version_key = "python_version" if handoff.get("language") == "python" else "language_version"
        version_val = handoff.get("python_version") or handoff.get("language_version")
        if version_val:
            lang_name = handoff.get('language', 'unknown').title()
            lines.append(f"- {lang_name} version: {version_val}")
        lines.append(f"- Install method: {handoff.get('install_method', 'unknown')}")
        lines.append(f"- Test framework: {handoff.get('test_framework', 'unknown')}")
        lines.append(f"- Test command: {handoff.get('test_command', 'unknown')}")
        if handoff.get("key_deps"):
            lines.append(f"- Key deps: {', '.join(handoff['key_deps'][:10])}")
        if handoff.get("system_deps_inferred"):
            lines.append(f"- System deps needed: {', '.join(handoff['system_deps_inferred'])}")
        if handoff.get("entry_points"):
            lines.append(f"- Entry points: {', '.join(handoff['entry_points'][:5])}")
        lines.append("")

        # File contents
        for key in files:
            label = key.replace("_", " ").title()
            if key in files:
                lines.append(f"## {label}")
                lines.append("~~~")
                lines.append(files[key]["content"])
                lines.append("~~~")
                lines.append("")

        # CI config
        if ci.get("content"):
            lines.append(f"## CI Configuration ({ci.get('platform', 'unknown')}: {ci.get('file', '')})")
            lines.append("~~~yaml")
            lines.append(ci["content"])
            lines.append("~~~")
            lines.append("")

        # CI insights
        if ci_test.get("test_command"):
            lines.append("## CI Test Insights")
            lines.append(f"- CI test command: {ci_test['test_command']}")
            if ci_test.get("language_versions"):
                lang_name = handoff.get('language', 'unknown').title()
                lines.append(f"- CI {lang_name} versions: {', '.join(ci_test['language_versions'])}")
            lines.append("")

        # Docker insights
        if docker:
            lines.append("## Docker Insights")
            if docker.get("base_image"):
                lines.append(f"- Existing base image: {docker['base_image']}")
            if docker.get("services"):
                lines.append(f"- Compose services: {', '.join(docker['services'])}")
            lines.append("")

        # Make targets
        if make:
            lines.append("## Makefile Targets")
            lines.append(f"- Available: {', '.join(make)}")
            lines.append("")

        return "\n".join(lines)


# Module-level — also used by step4_dockerize for test-command sanity checks
_YAML_METADATA_KEYS = (
    "name:", "uses:", "if:", "id:", "with:", "env:",
    "shell:", "working-directory:", "continue-on-error:",
    "timeout-minutes:", "needs:", "permissions:", "concurrency:",
    "outputs:", "defaults:", "strategy:", "matrix:", "container:",
    "services:", "steps:", "jobs:", "on:",
)

_TEST_KEYWORDS = (
    "pytest", "tox", "make test", "npm test", "cargo test",
    "go test", "ctest", "vitest", "mocha", "rspec",
    "jest", "gradle test", "mvn test", "mvn verify",
    "dotnet test", "mix test", "phpunit", "yarn test",
    "pnpm test", "sbt test", "bundle exec",
)


def _is_yaml_metadata_key(s: str) -> bool:
    """True if `s` starts with a known YAML metadata key (not a shell command)."""
    if not s:
        return True
    for k in _YAML_METADATA_KEYS:
        if s == k or s.startswith(k + " ") or s.startswith(k + "\t"):
            return True
    return False
