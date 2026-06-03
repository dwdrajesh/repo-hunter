from typing import Optional
"""Step 3: Analyze — synthesize everything into the final repo profile.

Input:  { detection data + gathered files + CI insights + docker hints }
Python: classify dirs, synthesize structure, build final profile
LLM:    "Given everything, produce the final profile. What's testable? Purpose? Key areas?"
Output: the complete repo profile (profile.json)
"""

import json
from pathlib import Path

from repo_hunter.core.llm import STEP3_PROMPT, LLMConfig
from repo_hunter.core.pipeline import Step
from repo_hunter.utils.detectors import classify_directories, extract_readme_purpose
from repo_hunter.utils.version_detect import map_version_to_base_image


class AnalyzeStep(Step):
    name = "step3_analyze"

    def extract_handoff(self, previous_data: dict) -> dict:
        findings = previous_data.get("findings", previous_data)
        return {
            "repo_name": findings.get("repo_name", ""),
            "repo_path": findings.get("repo_path", ""),
            "url": findings.get("url", ""),
            "language": findings.get("language", "unknown"),
            "python_version": findings.get("python_version"),
            "install_method": findings.get("install_method", "unknown"),
            "test_framework": findings.get("test_framework", "unknown"),
            "test_command": findings.get("test_command", "unknown"),
            "test_config_file": findings.get("test_config_file"),
            "key_deps": findings.get("key_deps", []),
            "deps_config_file": findings.get("deps_config_file"),
            "system_deps_inferred": findings.get("system_deps_inferred", []),
            "entry_points": findings.get("entry_points", []),
            "file_count": findings.get("file_count", 0),
            "loc": findings.get("loc", 0),
            "ci_platform": findings.get("ci_platform"),
            "ci_test_command": findings.get("ci_test_command"),
            "ci_python_versions": findings.get("ci_python_versions", []),
            "has_dockerfile": findings.get("has_dockerfile", False),
            "docker_base_image": findings.get("docker_base_image"),
            "docker_services": findings.get("docker_services", []),
            "make_targets": findings.get("make_targets", []),
            "briefing": findings.get("briefing", ""),
            "project_root": findings.get("project_root"),
        }

    def gather(self, handoff: dict, repo_path: Path) -> dict:
        repo_root = Path(handoff.get("repo_path", repo_path))
        project_root_str = handoff.get("project_root")
        path = Path(project_root_str) if project_root_str else repo_root

        directories = classify_directories(path)
        purpose = extract_readme_purpose(path) or extract_readme_purpose(repo_root)

        best_test_command = handoff.get("ci_test_command") or handoff.get("test_command", "unknown")

        ci_versions = handoff.get("ci_python_versions", [])
        best_python_version = ci_versions[-1] if ci_versions else handoff.get("python_version")

        lang = handoff.get("language", "unknown")
        docker_base = (
            handoff.get("recommended_base_image")  # from version_detect in step1
            or handoff.get("docker_base_image")     # from existing Dockerfile
        )
        if not docker_base:
            runtime_ver = handoff.get("runtime_version") or best_python_version
            docker_base = map_version_to_base_image(lang, runtime_ver or "")
            if not docker_base:
                docker_base = "debian:bookworm-slim"

        source_dir = None
        test_dir = None
        docs_dir = None
        for dirname, classification in directories.items():
            if "Source" in classification and not source_dir:
                source_dir = f"{dirname}/"
            if "Test" in classification and not test_dir:
                test_dir = f"{dirname}/"
            if "Documentation" in classification and not docs_dir:
                docs_dir = f"{dirname}/"

        profile = {
            "repo": {
                "name": handoff.get("repo_name", path.name),
                "url": handoff.get("url", ""),
                "language": handoff.get("language", "unknown"),
                "language_version": best_python_version or handoff.get("language_version"),
                "loc": handoff.get("loc", 0),
                "file_count": handoff.get("file_count", 0),
                "project_root": handoff.get("project_root"),
            },
            "purpose": purpose,
            "structure": {
                "source_dir": source_dir,
                "test_dir": test_dir,
                "docs_dir": docs_dir,
                "entry_points": handoff.get("entry_points", []),
                "directories": directories,
            },
            "dependencies": {
                "install_method": handoff.get("install_method", "unknown"),
                "config_file": handoff.get("deps_config_file"),
                "key_deps": handoff.get("key_deps", []),
                "system_deps": handoff.get("system_deps_inferred", []),
            },
            "testing": {
                "framework": handoff.get("test_framework", "unknown"),
                "command": best_test_command,
                "config_file": handoff.get("test_config_file"),
                "ci_platform": handoff.get("ci_platform"),
                "ci_python_versions": ci_versions,
            },
            "docker": {
                "has_existing_dockerfile": handoff.get("has_dockerfile", False),
                "recommended_base_image": docker_base,
                "services_needed": handoff.get("docker_services", []),
                "system_packages": handoff.get("system_deps_inferred", []),
            },
            "developer_tools": {
                "make_targets": handoff.get("make_targets", []),
            },
            "briefing": handoff.get("briefing", ""),
        }

        return profile

    def reason(self, handoff: dict, findings: dict, model: Optional[str] = None) -> Optional[dict]:
        llm = LLMConfig.from_env(model)
        if not llm.available:
            return None

        briefing = handoff.get("briefing", "")
        if not briefing:
            briefing = json.dumps({
                "repo": findings.get("repo"),
                "purpose": findings.get("purpose"),
                "dependencies": findings.get("dependencies"),
                "testing": findings.get("testing"),
                "docker": findings.get("docker"),
            }, indent=2)

        # Cap briefing to avoid overwhelming the model
        if len(briefing) > 8000:
            briefing = briefing[:8000] + "\n\n[truncated]"

        result = llm.call(STEP3_PROMPT, briefing,
                          caller="step3", purpose="analyze_repo_profile",
                          json_mode=True)
        if not result:
            return None
        if not isinstance(result, dict):
            # LLM returned a non-dict shape (list, etc.) — wrap so consumers
            # and our own _tokens_used attachment can index it safely.
            from repo_hunter.core.logger import log
            log("step3", "non_dict_reasoning",
                message=f"LLM returned {type(result).__name__}; wrapping in dict",
                status="warn")
            result = {"raw": result}
        result["_tokens_used"] = llm.tokens_used
        return result
