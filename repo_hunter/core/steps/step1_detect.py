from typing import List
"""Step 1: Detect — identify language, deps, test framework, entry points.

Input:  { repo_path, url, repo_name }
Python: language detection, version, deps, tests, entry points, file counts
LLM:    "Given these raw findings, what did I miss? What system deps are implied?"
Output: enriched detection findings
"""

from pathlib import Path

from repo_hunter.core.pipeline import Step
from repo_hunter.data.system_deps import infer_system_deps
from repo_hunter.utils.detectors import (
    count_files,
    count_loc,
    detect_entry_points,
    detect_install_method,
    detect_language,
    detect_python_version,
    detect_test_framework,
    find_project_root,
    parse_dependencies,
)
from repo_hunter.utils.version_detect import detect_runtime_version, map_version_to_base_image



def _detect_python_build_deps(path: Path) -> List[str]:
    """Parse pyproject.toml [build-system] to detect build backend system deps.

    Projects using meson-python, scikit-build, or Cython need additional
    system packages beyond what pip alone requires.
    """
    pyproject = path / "pyproject.toml"
    if not pyproject.exists():
        return []

    try:
        content = pyproject.read_text(errors="ignore")[:5000]
    except OSError:
        return []

    deps = []
    content_lower = content.lower()

    # Meson-python backend (numpy, scipy, etc.)
    if "mesonpy" in content_lower or "meson-python" in content_lower:
        deps.extend(["meson", "ninja-build", "pkg-config"])

    # Cython in build requires
    if "cython" in content_lower:
        deps.extend(["gcc", "python3-dev"])

    # Fortran (numpy, scipy)
    if "meson.build" in content_lower or (path / "meson.build").exists():
        # Check if meson.build references Fortran
        meson_content = ""
        meson_file = path / "meson.build"
        if meson_file.exists():
            try:
                meson_content = meson_file.read_text(errors="ignore")[:5000].lower()
            except OSError:
                pass
        if "fortran" in meson_content or "gfortran" in content_lower:
            deps.append("gfortran")

    # BLAS/LAPACK (numpy, scipy)
    if any(x in content_lower for x in ["openblas", "blas", "lapack"]):
        deps.extend(["libopenblas-dev"])

    # scikit-build backend
    if "scikit-build" in content_lower or "skbuild" in content_lower:
        deps.extend(["cmake", "ninja-build"])

    # pybind11 (C++ extensions)
    if "pybind11" in content_lower:
        deps.extend(["g++", "python3-dev"])

    # setuptools with C extensions (check for ext_modules pattern)
    if "cffi" in content_lower:
        deps.extend(["libffi-dev"])

    return list(set(deps))


class DetectStep(Step):
    name = "step1_detect"

    def extract_handoff(self, previous_data: dict) -> dict:
        findings = previous_data.get("findings", previous_data)
        return {
            "url": findings.get("url", ""),
            "repo_name": findings.get("repo_name", ""),
            "repo_path": findings.get("repo_path", ""),
        }

    def gather(self, handoff: dict, repo_path: Path) -> dict:
        path = Path(handoff.get("repo_path", repo_path))
        project_root = find_project_root(path)

        language = detect_language(project_root)
        runtime_version, version_source = detect_runtime_version(project_root, language)
        recommended_base_image = map_version_to_base_image(language, runtime_version) if runtime_version else None
        python_version = detect_python_version(project_root) if "python" in language else None
        install_method = detect_install_method(project_root)
        test_info = detect_test_framework(project_root, language)
        deps = parse_dependencies(project_root, language)
        entry_points = detect_entry_points(project_root, language)
        file_count = count_files(path)  # still scan whole repo
        loc = count_loc(path)  # still scan whole repo

        system_deps = set(infer_system_deps(language, deps.get("key_deps", [])))

        # Detect Python build backend and its system requirements
        if language == "python":
            build_backend_deps = _detect_python_build_deps(project_root)
            system_deps.update(build_backend_deps)

        return {
            "url": handoff.get("url"),
            "repo_name": handoff.get("repo_name"),
            "repo_path": handoff.get("repo_path"),
            "language": language,
            "runtime_version": runtime_version,
            "version_source": version_source,
            "recommended_base_image": recommended_base_image,
            "python_version": python_version,
            "install_method": install_method,
            "test_framework": test_info["framework"],
            "test_command": test_info["command"],
            "test_config_file": test_info.get("config_file"),
            "deps_config_file": deps.get("config_file"),
            "key_deps": deps.get("key_deps", []),
            "system_deps_inferred": sorted(system_deps),
            "entry_points": entry_points,
            "file_count": file_count,
            "loc": loc,
            "project_root": str(project_root) if project_root != path else None,
        }
