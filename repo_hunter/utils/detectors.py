from typing import Optional, Union, List, Dict
"""Smart repo detection — inspired by repo2docker's buildpack heuristics."""

import re
from pathlib import Path

# Priority-ordered language detection (first match wins, like repo2docker)
LANGUAGE_TRIGGERS = [
    ("Dockerfile", "docker"),
    ("Project.toml", "julia"),
    ("REQUIRE", "julia"),
    ("default.nix", "nix"),
    ("install.R", "r"),
    ("DESCRIPTION", "r"),
    ("environment.yml", "python"),
    ("Pipfile", "python"),
    ("Pipfile.lock", "python"),
    ("requirements.txt", "python"),
    ("setup.py", "python"),
    ("setup.cfg", "python"),
    ("pyproject.toml", "python"),
    ("package.json", "javascript"),
    ("tsconfig.json", "typescript"),
    ("Cargo.toml", "rust"),
    ("go.mod", "go"),
    ("pom.xml", "java"),
    ("build.gradle", "java"),
    ("build.gradle.kts", "kotlin"),
    ("build.sbt", "scala"),
    ("Gemfile", "ruby"),
    ("pubspec.yaml", "dart"),
    ("Podfile", "objc"),
    ("CMakeLists.txt", "cpp"),
    ("configure.ac", "cpp"),
    ("configure.in", "cpp"),
    ("Makefile.am", "cpp"),
    ("meson.build", "cpp"),
    ("SConstruct", "cpp"),
    ("lakefile.lean", "lean"),
    ("lean-toolchain", "lean"),
    ("Makefile.PL", "perl"),
    ("cpanfile", "perl"),
    ("Makefile", "cpp"),
    ("Package.swift", "swift"),
    ("composer.json", "php"),
    ("mix.exs", "elixir"),
    ("rebar.config", "erlang"),
    (".hhconfig", "hack"),
    ("dune-project", "ocaml"),
    ("stack.yaml", "haskell"),
    ("build.zig", "zig"),
]

# Glob patterns for languages that can't use exact filename triggers
_GLOB_LANG_PATTERNS = [
    ("*.csproj", "csharp"),
    ("*.sln", "csharp"),
    ("*.fsproj", "csharp"),
    ("*.xcodeproj", "xcode"),
    ("*.xcworkspace", "xcode"),
    ("*.cabal", "haskell"),
    ("*.rockspec", "lua"),
]

INSTALL_METHODS = {
    "environment.yml": "conda env create -f environment.yml",
    "Pipfile": "pipenv install",
    "Pipfile.lock": "pipenv install",
    "requirements.txt": "pip install -r requirements.txt",
    "setup.py": "pip install -e .",
    "setup.cfg": "pip install -e .",
    "pyproject.toml": "pip install -e .",
    "package.json": "npm install",
    "Cargo.toml": "cargo build",
    "go.mod": "go build ./...",
    "Gemfile": "bundle install",
    "composer.json": "composer install",
    "pom.xml": "mvn install",
    "build.gradle": "gradle build",
    "mix.exs": "mix deps.get",
    "build.sbt": "sbt compile",
    "pubspec.yaml": "dart pub get",
    "rebar.config": "rebar3 compile",
    "stack.yaml": "stack build",
    "dune-project": "opam install . --deps-only && dune build",
    "build.zig": "zig build",
    "cpanfile": "cpanm --installdeps .",
    ".hhconfig": "composer install",
    "lakefile.lean": "lake build",
}

EXCLUDE_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", "venv", "env",
    ".tox", ".nox", ".eggs", ".mypy_cache", ".pytest_cache",
    "dist", "build", ".build", "target", ".next", ".nuxt",
    ".cache", ".ruff_cache", "htmlcov", ".coverage",
    "vendor", "bower_components",
}


def _find_project_root(path: Path) -> Path:
    """Find the actual project root, which may be nested one or two levels deep.

    Checks trigger files and glob patterns at *path* first, then scans
    immediate subdirectories, then two levels deep.  Returns *path* as
    fallback when nothing is found.
    """
    # Check if any trigger file exists at the given path
    for filename, _ in LANGUAGE_TRIGGERS:
        if (path / filename).exists():
            return path

    # Check glob-pattern files at root
    for pattern, _ in _GLOB_LANG_PATTERNS:
        if list(path.glob(pattern)):
            return path

    # Scan immediate subdirectories (skip .git, EXCLUDE_DIRS, dot-dirs)
    try:
        subdirs = [
            d for d in path.iterdir()
            if d.is_dir() and not d.name.startswith(".") and d.name not in EXCLUDE_DIRS
        ]
    except (OSError, PermissionError):
        return path

    for subdir in subdirs:
        for filename, _ in LANGUAGE_TRIGGERS:
            if (subdir / filename).exists():
                return subdir
        for pattern, _ in _GLOB_LANG_PATTERNS:
            if list(subdir.glob(pattern)):
                return subdir

    # Scan 2 levels deep (subdir/sub2)
    for subdir in subdirs:
        try:
            sub2dirs = [
                d for d in subdir.iterdir()
                if d.is_dir() and not d.name.startswith(".") and d.name not in EXCLUDE_DIRS
            ]
        except (OSError, PermissionError):
            continue
        for sub2 in sub2dirs:
            for filename, _ in LANGUAGE_TRIGGERS:
                if (sub2 / filename).exists():
                    return sub2
            for pattern, _ in _GLOB_LANG_PATTERNS:
                if list(sub2.glob(pattern)):
                    return sub2

    return path


def find_project_root(path: Path) -> Path:
    """Public API: find the actual project root (may be nested)."""
    return _find_project_root(path)


def _has_cpp_sources(path: Path) -> bool:
    """Fallback: check if directory contains C++ source files."""
    try:
        # Look for C++ files in common source directories
        patterns = ["*.cpp", "*.cc", "*.cxx", "*.h", "*.hpp", "*.hxx"]
        search_dirs = [path, path / "src", path / "include", path / "lib"]

        found = 0
        for search_dir in search_dirs:
            if not search_dir.exists():
                continue
            for pattern in patterns:
                for _ in search_dir.glob(pattern):
                    found += 1
                    if found >= 3:  # Found enough evidence
                        return True
                if found >= 3:
                    break
            if found >= 3:
                break

        # Also check one level deep
        if found < 3:
            for item in path.iterdir():
                if item.is_dir() and item.name not in EXCLUDE_DIRS:
                    for pattern in patterns:
                        try:
                            if list(item.glob(pattern)):
                                found += 1
                                if found >= 3:
                                    return True
                        except (OSError, PermissionError):
                            continue
                    if found >= 3:
                        break

        return found >= 3
    except (OSError, PermissionError):
        return False


def _has_c_sources(path: Path) -> bool:
    """Fallback: check if directory contains C source files (not C++)."""
    try:
        search_dirs = [path, path / "src", path / "lib"]

        found = 0
        for search_dir in search_dirs:
            if not search_dir.exists():
                continue
            for _ in search_dir.glob("*.c"):
                found += 1
                if found >= 3:
                    return True

        # Also check one level deep
        if found < 3:
            for item in path.iterdir():
                if item.is_dir() and item.name not in EXCLUDE_DIRS:
                    try:
                        for _ in item.glob("*.c"):
                            found += 1
                            if found >= 3:
                                return True
                    except (OSError, PermissionError):
                        continue

        return found >= 3
    except (OSError, PermissionError):
        return False


def _gradle_language(path: Path) -> str:
    """Determine if a Gradle project is Java, Kotlin, or Android."""
    kotlin_markers = [
        "kotlin-android", 'kotlin("android")', 'kotlin("jvm")',
        "org.jetbrains.kotlin", "apply plugin: 'kotlin'",
        'apply plugin: "kotlin-android"', "kotlin-kapt",
    ]
    android_markers = ["com.android.application", "com.android.library"]

    has_kotlin = False
    has_android = False

    # Check build.gradle / build.gradle.kts
    for gradle_name in ("build.gradle", "build.gradle.kts"):
        gradle_file = path / gradle_name
        if gradle_file.exists():
            try:
                content = gradle_file.read_text(errors="ignore")[:5000]
                if any(m in content for m in kotlin_markers):
                    has_kotlin = True
                if any(m in content for m in android_markers):
                    has_android = True
            except OSError:
                pass

    # Also check settings.gradle for Kotlin DSL markers
    for settings_name in ("settings.gradle", "settings.gradle.kts"):
        settings_file = path / settings_name
        if settings_file.exists():
            try:
                content = settings_file.read_text(errors="ignore")[:3000]
                if "kotlin" in content.lower():
                    has_kotlin = True
            except OSError:
                pass

    if has_kotlin:
        return "kotlin"
    if has_android:
        return "java"
    return "java"


def _makefile_is_c_only(filepath: Path) -> bool:
    """Returns True if Makefile references gcc but NOT C++ indicators."""
    try:
        content = filepath.read_text(errors="ignore")[:2000]
        has_gcc = "gcc" in content
        has_cpp = any(kw in content for kw in ["g++", "c++", ".cpp", ".cc", ".cxx", ".hpp"])
        return has_gcc and not has_cpp
    except OSError:
        return False


def _has_dotnet_project(path: Path) -> bool:
    """Check for .NET project files."""
    for pattern in ("*.csproj", "*.fsproj", "*.sln"):
        if list(path.glob(pattern)):
            return True
    return False


def _has_xcode_project(path: Path) -> bool:
    """Check for Xcode project directories."""
    for pattern in ("*.xcodeproj", "*.xcworkspace"):
        if list(path.glob(pattern)):
            return True
    return False


def _xcode_language(path: Path) -> str:
    """Determine if an Xcode project is Swift or Objective-C by counting source files."""
    swift_count = 0
    objc_count = 0
    try:
        for f in path.rglob("*.swift"):
            if not any(p.name in EXCLUDE_DIRS for p in f.parents):
                swift_count += 1
                if swift_count > 20:
                    break
        for ext in ("*.m", "*.mm"):
            for f in path.rglob(ext):
                if not any(p.name in EXCLUDE_DIRS for p in f.parents):
                    objc_count += 1
                    if objc_count > 20:
                        break
    except (OSError, PermissionError):
        pass

    if swift_count == 0 and objc_count == 0:
        return "objc"
    if swift_count > objc_count:
        return "swift"
    return "objc"


def _has_cabal_project(path: Path) -> bool:
    """Check for Haskell .cabal files."""
    return bool(list(path.glob("*.cabal")))


def detect_language(path: Path) -> str:
    project_root = _find_project_root(path)

    for filename, lang in LANGUAGE_TRIGGERS:
        if (project_root / filename).exists():
            if filename == "DESCRIPTION":
                if not _is_r_description(project_root / filename):
                    continue
            if filename == "Makefile" and lang == "cpp":
                if not _makefile_is_cpp(project_root / filename):
                    continue
                # Check if it's pure C (not C++)
                if _makefile_is_c_only(project_root / filename):
                    return "c"
            if filename == "build.gradle" and lang == "java":
                return _gradle_language(project_root)
            return lang

    # Glob-based fallbacks
    if _has_dotnet_project(project_root):
        return "csharp"
    if _has_xcode_project(project_root):
        return _xcode_language(project_root)
    if _has_cabal_project(project_root):
        return "haskell"
    if list(project_root.glob("*.rockspec")):
        return "lua"

    # Fallback: scan for source files
    if _has_cpp_sources(project_root):
        return "cpp"
    if _has_c_sources(project_root):
        return "c"

    return "unknown"


def detect_python_version(path: Path) -> Optional[str]:
    # runtime.txt (repo2docker convention)
    runtime = path / "runtime.txt"
    if runtime.exists():
        content = runtime.read_text().strip()
        match = re.match(r"python-(\d+\.\d+(?:\.\d+)?)", content)
        if match:
            return match.group(1)

    # pyproject.toml requires-python
    pyproject = path / "pyproject.toml"
    if pyproject.exists():
        version = _extract_python_version_from_pyproject(pyproject)
        if version:
            return version

    # setup.cfg python_requires
    setup_cfg = path / "setup.cfg"
    if setup_cfg.exists():
        version = _extract_from_ini(setup_cfg, "python_requires")
        if version:
            return _clean_version_spec(version)

    # Pipfile [requires] python_version
    pipfile = path / "Pipfile"
    if pipfile.exists():
        version = _extract_from_pipfile(pipfile)
        if version:
            return version

    # environment.yml python=X.Y in dependencies
    env_yml = path / "environment.yml"
    if env_yml.exists():
        version = _extract_from_env_yml(env_yml)
        if version:
            return version

    return None


def detect_install_method(path: Path) -> str:
    for filename, method in INSTALL_METHODS.items():
        if (path / filename).exists():
            return method
    return "unknown"


def detect_test_framework(path: Path, language: str) -> dict:
    result = {"framework": "unknown", "command": "unknown", "config_file": None}

    if language == "python":
        result = _detect_python_tests(path)
    elif language in ("javascript", "typescript"):
        result = _detect_js_tests(path)
    elif language == "rust":
        result = {"framework": "cargo test", "command": "cargo test", "config_file": "Cargo.toml"}
    elif language == "go":
        result = {"framework": "go test", "command": "go test ./...", "config_file": "go.mod"}
    elif language == "ruby":
        result = _detect_ruby_tests(path)
    elif language == "java":
        if (path / "pom.xml").exists():
            result = {"framework": "maven", "command": "mvn test", "config_file": "pom.xml"}
        elif (path / "build.gradle").exists():
            result = {"framework": "gradle", "command": "gradle test", "config_file": "build.gradle"}
    elif language == "cpp":
        result = _detect_cpp_tests(path)
    elif language == "kotlin":
        if (path / "build.gradle.kts").exists() or (path / "build.gradle").exists():
            gradle_file = "build.gradle.kts" if (path / "build.gradle.kts").exists() else "build.gradle"
            result = {"framework": "gradle", "command": "./gradlew test", "config_file": gradle_file}
    elif language == "scala":
        if (path / "build.sbt").exists():
            result = {"framework": "sbt", "command": "sbt test", "config_file": "build.sbt"}
        elif (path / "pom.xml").exists():
            result = {"framework": "maven", "command": "mvn test", "config_file": "pom.xml"}
    elif language == "csharp":
        result = {"framework": "dotnet", "command": "dotnet test", "config_file": None}
    elif language == "php":
        if (path / "phpunit.xml").exists() or (path / "phpunit.xml.dist").exists():
            config = "phpunit.xml" if (path / "phpunit.xml").exists() else "phpunit.xml.dist"
            result = {"framework": "phpunit", "command": "vendor/bin/phpunit", "config_file": config}
        elif (path / "composer.json").exists():
            result = {"framework": "phpunit", "command": "composer test", "config_file": "composer.json"}
    elif language == "elixir":
        result = {"framework": "exunit", "command": "mix test", "config_file": "mix.exs"}
    elif language == "swift":
        if (path / "Package.swift").exists():
            result = {"framework": "xctest", "command": "swift test", "config_file": "Package.swift"}
    elif language == "dart":
        result = {"framework": "dart_test", "command": "dart test", "config_file": "pubspec.yaml"}
    elif language == "erlang":
        if (path / "rebar.config").exists():
            result = {"framework": "eunit", "command": "rebar3 eunit", "config_file": "rebar.config"}
    elif language == "haskell":
        if (path / "stack.yaml").exists():
            result = {"framework": "hspec", "command": "stack test", "config_file": "stack.yaml"}
        else:
            result = {"framework": "cabal", "command": "cabal test", "config_file": None}
    elif language == "hack":
        result = {"framework": "hacktest", "command": "vendor/bin/hacktest", "config_file": ".hhconfig"}
    elif language == "objc":
        result = {"framework": "xctest", "command": "xcodebuild test", "config_file": None}
    elif language == "zig":
        result = {"framework": "zig_test", "command": "zig build test", "config_file": "build.zig"}
    elif language == "ocaml":
        result = {"framework": "alcotest", "command": "dune runtest", "config_file": "dune-project"}
    elif language == "perl":
        result = {"framework": "prove", "command": "prove -l t/", "config_file": None}
    elif language == "lua":
        result = {"framework": "busted", "command": "busted", "config_file": None}
    elif language == "nim":
        result = {"framework": "nim_test", "command": "nimble test", "config_file": None}
    elif language == "lean":
        if (path / "lakefile.lean").exists() or (path / "lakefile.toml").exists():
            config = "lakefile.lean" if (path / "lakefile.lean").exists() else "lakefile.toml"
            result = {"framework": "lake", "command": "lake build", "config_file": config}
    elif language == "c":
        result = _detect_c_tests(path)

    return result


def parse_dependencies(path: Path, language: str) -> dict:
    deps = {
        "install_method": detect_install_method(path),
        "config_file": None,
        "key_deps": [],
        "python_version": None,
        "system_deps": [],
    }

    if language == "python":
        deps["python_version"] = detect_python_version(path)
        deps.update(_parse_python_deps(path))
    elif language in ("javascript", "typescript"):
        deps.update(_parse_js_deps(path))
    elif language == "rust":
        deps.update(_parse_rust_deps(path))
    elif language == "go":
        deps.update(_parse_go_deps(path))
    elif language in ("java", "kotlin"):
        deps.update(_parse_gradle_deps(path))
    elif language == "ruby":
        deps.update(_parse_ruby_deps(path))
    elif language == "php":
        deps.update(_parse_php_deps(path))
    elif language == "csharp":
        deps.update(_parse_csharp_deps(path))
    elif language == "scala":
        deps.update(_parse_scala_deps(path))
    elif language == "swift":
        deps.update(_parse_swift_deps(path))
    elif language == "dart":
        deps.update(_parse_dart_deps(path))
    elif language == "elixir":
        deps.update(_parse_elixir_deps(path))
    elif language in ("cpp", "c"):
        deps.update(_parse_cmake_deps(path))

    return deps


def detect_entry_points(path: Path, language: str) -> List[str]:
    entries = []

    test_dirs = {"tests", "test", "spec", "__tests__", "test_suite", "specs"}
    noise_dirs = {"docs_src", "examples", "example", "samples", "docs", "doc",
                  "demo", "demos", "fixtures", "benchmarks", "bench"}

    if language == "python":
        for name in ["__main__.py", "cli.py", "app.py", "main.py", "manage.py", "run.py"]:
            for f in path.rglob(name):
                rel = f.relative_to(path)
                parts = set(rel.parts)
                if parts & EXCLUDE_DIRS or parts & test_dirs or parts & noise_dirs:
                    continue
                entries.append(str(rel))

        # pyproject.toml [project.scripts]
        pyproject = path / "pyproject.toml"
        if pyproject.exists():
            entries.extend(_extract_scripts_from_pyproject(pyproject))

    elif language in ("javascript", "typescript"):
        pkg = path / "package.json"
        if pkg.exists():
            main = _extract_json_field(pkg, "main")
            if main:
                entries.append(main)
            # bin entries
            bins = _extract_json_field(pkg, "bin")
            if isinstance(bins, str):
                entries.append(bins)

    elif language == "go":
        for f in (path / "cmd").rglob("main.go") if (path / "cmd").exists() else []:
            entries.append(str(f.relative_to(path)))
        if (path / "main.go").exists():
            entries.append("main.go")

    elif language == "rust":
        if (path / "src" / "main.rs").exists():
            entries.append("src/main.rs")
        if (path / "src" / "lib.rs").exists():
            entries.append("src/lib.rs")

    elif language in ("java", "kotlin"):
        # Search src/main/ for main methods
        src_main = path / "src" / "main"
        if src_main.exists():
            for f in src_main.rglob("*.java"):
                try:
                    content = f.read_text(errors="ignore")[:2000]
                    if "public static void main" in content:
                        entries.append(str(f.relative_to(path)))
                except OSError:
                    pass
            for f in src_main.rglob("*.kt"):
                try:
                    content = f.read_text(errors="ignore")[:2000]
                    if "fun main(" in content:
                        entries.append(str(f.relative_to(path)))
                except OSError:
                    pass

    elif language == "csharp":
        for name in ("Program.cs", "Startup.cs"):
            for f in path.rglob(name):
                rel = f.relative_to(path)
                parts = set(rel.parts)
                if parts & EXCLUDE_DIRS or parts & test_dirs or parts & noise_dirs:
                    continue
                entries.append(str(rel))

    elif language == "php":
        for name in ("index.php", "artisan"):
            if (path / name).exists():
                entries.append(name)
        if (path / "public" / "index.php").exists():
            entries.append("public/index.php")

    elif language == "ruby":
        bin_dir = path / "bin"
        if bin_dir.exists() and bin_dir.is_dir():
            try:
                for f in bin_dir.iterdir():
                    if f.is_file():
                        entries.append(str(f.relative_to(path)))
            except (OSError, PermissionError):
                pass
        if (path / "config.ru").exists():
            entries.append("config.ru")
        if (path / "Rakefile").exists():
            entries.append("Rakefile")

    elif language == "swift":
        for f in path.rglob("main.swift"):
            rel = f.relative_to(path)
            parts = set(rel.parts)
            if parts & EXCLUDE_DIRS or parts & test_dirs or parts & noise_dirs:
                continue
            entries.append(str(rel))
        # Check for @main attribute
        for f in path.rglob("*.swift"):
            rel = f.relative_to(path)
            parts = set(rel.parts)
            if parts & EXCLUDE_DIRS or parts & test_dirs or parts & noise_dirs:
                continue
            try:
                content = f.read_text(errors="ignore")[:1000]
                if "@main" in content:
                    entries.append(str(rel))
                    break
            except OSError:
                pass

    elif language == "scala":
        src_main = path / "src" / "main"
        search_root = src_main if src_main.exists() else path
        for f in search_root.rglob("*.scala"):
            rel = f.relative_to(path)
            parts = set(rel.parts)
            if parts & EXCLUDE_DIRS or parts & test_dirs or parts & noise_dirs:
                continue
            try:
                content = f.read_text(errors="ignore")[:2000]
                if "def main" in content or "extends App" in content:
                    entries.append(str(rel))
            except OSError:
                pass

    elif language == "dart":
        for candidate in ("lib/main.dart", "bin/main.dart"):
            if (path / candidate).exists():
                entries.append(candidate)

    elif language == "elixir":
        for f in path.rglob("application.ex"):
            rel = f.relative_to(path)
            parts = set(rel.parts)
            if parts & EXCLUDE_DIRS or parts & test_dirs or parts & noise_dirs:
                continue
            if "lib" in rel.parts:
                entries.append(str(rel))

    elif language == "lean":
        for name in ["Main.lean"]:
            for f in path.rglob(name):
                rel = f.relative_to(path)
                parts = set(rel.parts)
                if parts & EXCLUDE_DIRS or parts & test_dirs or parts & noise_dirs:
                    continue
                entries.append(str(rel))

    return entries[:10]  # cap at 10


def count_loc(path: Path) -> int:
    total = 0
    code_extensions = {
        ".py", ".js", ".ts", ".jsx", ".tsx", ".rs", ".go", ".java",
        ".rb", ".php", ".c", ".cpp", ".h", ".hpp", ".swift", ".kt",
        ".scala", ".r", ".jl", ".ex", ".exs", ".cs", ".sh", ".bash",
        ".m", ".mm", ".dart", ".hs", ".erl", ".hrl", ".zig",
        ".ml", ".mli", ".nim", ".pl", ".pm", ".hack", ".hh", ".lean",
    }
    for f in path.rglob("*"):
        if f.is_file() and f.suffix.lower() in code_extensions:
            if any(p.name in EXCLUDE_DIRS for p in f.parents):
                continue
            try:
                with f.open(errors="ignore") as fh:
                    total += sum(1 for _ in fh)
            except (OSError, PermissionError):
                pass
    return total


def count_files(path: Path) -> int:
    count = 0
    for f in path.rglob("*"):
        if f.is_file():
            if any(p.name in EXCLUDE_DIRS for p in f.parents):
                continue
            count += 1
    return count


def extract_readme_purpose(path: Path) -> Optional[str]:
    for name in ["README.md", "README.rst", "README.txt", "README", "readme.md"]:
        readme = path / name
        if readme.exists():
            try:
                content = readme.read_text(errors="ignore")
                return _extract_first_description(content)
            except OSError:
                pass
    return None


def classify_directories(path: Path) -> Dict[str, str]:
    dirs = {}
    for item in sorted(path.iterdir()):
        if not item.is_dir() or item.name.startswith(".") or item.name in EXCLUDE_DIRS:
            continue
        classification = _classify_dir(item)
        if classification:
            dirs[item.name] = classification
    return dirs


# --- Private helpers ---

def _is_r_description(filepath: Path) -> bool:
    try:
        content = filepath.read_text(errors="ignore")[:500]
        return "Package:" in content and "Type:" in content
    except OSError:
        return False


def _makefile_is_cpp(filepath: Path) -> bool:
    try:
        content = filepath.read_text(errors="ignore")[:2000]
        # Check for C++ compilers
        if any(kw in content for kw in ["g++", "gcc", "clang", "CXX", "CC="]):
            return True
        # Check for C++ source file references
        if any(ext in content for ext in [".cpp", ".cc", ".cxx", ".hpp", ".hxx"]):
            return True
        # Check for C++-specific make variables
        if any(kw in content for kw in ["CXXFLAGS", "CPPFLAGS", "LDFLAGS"]):
            return True
        # Check for autotools markers
        if any(kw in content for kw in ["automake", "autoconf", "libtool", "@CXXFLAGS@"]):
            return True
        # Check for pattern rules
        if "%.o:" in content and (".cpp" in content or ".cc" in content):
            return True
        return False
    except OSError:
        return False


def _extract_python_version_from_pyproject(filepath: Path) -> Optional[str]:
    try:
        content = filepath.read_text(errors="ignore")
        match = re.search(r'requires-python\s*=\s*"([^"]+)"', content)
        if match:
            return _clean_version_spec(match.group(1))
    except OSError:
        pass
    return None


def _clean_version_spec(spec: str) -> str:
    match = re.search(r"(\d+\.\d+(?:\.\d+)?)", spec)
    return match.group(1) if match else spec.strip(">=<! ")


def _extract_from_ini(filepath: Path, key: str) -> Optional[str]:
    try:
        for line in filepath.read_text(errors="ignore").splitlines():
            if line.strip().startswith(key):
                _, _, value = line.partition("=")
                return value.strip()
    except OSError:
        pass
    return None


def _extract_from_pipfile(filepath: Path) -> Optional[str]:
    try:
        content = filepath.read_text(errors="ignore")
        match = re.search(r'python_version\s*=\s*"(\d+\.\d+)"', content)
        if match:
            return match.group(1)
    except OSError:
        pass
    return None


def _extract_from_env_yml(filepath: Path) -> Optional[str]:
    try:
        for line in filepath.read_text(errors="ignore").splitlines():
            match = re.match(r"\s*-\s*python[=<>]=?(\d+\.\d+(?:\.\d+)?)", line)
            if match:
                return match.group(1)
    except OSError:
        pass
    return None


def _detect_python_tests(path: Path) -> dict:
    framework = "pytest"
    command = "pytest"
    config_file = None

    # Check pyproject.toml for pytest config
    pyproject = path / "pyproject.toml"
    if pyproject.exists():
        try:
            content = pyproject.read_text(errors="ignore")
            if "[tool.pytest" in content:
                config_file = "pyproject.toml"
                match = re.search(r"testpaths\s*=\s*\[([^\]]+)\]", content)
                if match:
                    test_path = match.group(1).strip().strip('"').strip("'").split(",")[0].strip().strip('"').strip("'")
                    command = f"pytest {test_path} -x"
        except OSError:
            pass

    # Check for pytest.ini
    if (path / "pytest.ini").exists():
        config_file = "pytest.ini"

    # Check setup.cfg for pytest
    setup_cfg = path / "setup.cfg"
    if setup_cfg.exists() and not config_file:
        try:
            if "[tool:pytest]" in setup_cfg.read_text(errors="ignore"):
                config_file = "setup.cfg"
        except OSError:
            pass

    # Check for tox.ini
    if (path / "tox.ini").exists() and not config_file:
        config_file = "tox.ini"

    # Check for conftest.py
    if (path / "conftest.py").exists() and not config_file:
        config_file = "conftest.py"

    # Detect test directory for command
    if command == "pytest":
        for test_dir in ["tests", "test", "spec"]:
            if (path / test_dir).exists():
                command = f"pytest {test_dir}/ -x"
                break

    # Check for unittest if no pytest indicators
    has_pytest = config_file or (path / "conftest.py").exists()
    if not has_pytest:
        # Look for unittest patterns
        for test_dir in ["tests", "test"]:
            test_path = path / test_dir
            if test_path.exists():
                for f in test_path.rglob("test_*.py"):
                    try:
                        content = f.read_text(errors="ignore")[:500]
                        if "unittest" in content and "pytest" not in content:
                            framework = "unittest"
                            command = f"python -m unittest discover {test_dir}"
                            break
                    except OSError:
                        pass

    return {"framework": framework, "command": command, "config_file": config_file}


def _detect_js_tests(path: Path) -> dict:
    pkg = path / "package.json"
    if not pkg.exists():
        return {"framework": "unknown", "command": "npm test", "config_file": None}

    try:
        import json
        data = json.loads(pkg.read_text(errors="ignore"))
        test_script = data.get("scripts", {}).get("test", "")

        if "jest" in test_script or (path / "jest.config.js").exists() or (path / "jest.config.ts").exists():
            return {"framework": "jest", "command": "npm test", "config_file": "package.json"}
        if "vitest" in test_script or (path / "vitest.config.ts").exists():
            return {"framework": "vitest", "command": "npm test", "config_file": "package.json"}
        if "mocha" in test_script or (path / ".mocharc.yml").exists():
            return {"framework": "mocha", "command": "npm test", "config_file": "package.json"}
        if test_script:
            return {"framework": "npm test", "command": "npm test", "config_file": "package.json"}
    except (OSError, ValueError):
        pass

    return {"framework": "unknown", "command": "npm test", "config_file": "package.json"}


def _detect_ruby_tests(path: Path) -> dict:
    if (path / "spec").exists():
        return {"framework": "rspec", "command": "bundle exec rspec", "config_file": "Gemfile"}
    if (path / "test").exists():
        return {"framework": "minitest", "command": "bundle exec rake test", "config_file": "Gemfile"}
    return {"framework": "unknown", "command": "bundle exec rake test", "config_file": None}


def _detect_cpp_tests(path: Path) -> dict:
    cmake = path / "CMakeLists.txt"
    if cmake.exists():
        try:
            content = cmake.read_text(errors="ignore")
            if "enable_testing" in content.lower() or "add_test" in content.lower():
                return {"framework": "ctest", "command": "cmake --build . && ctest", "config_file": "CMakeLists.txt"}
        except OSError:
            pass
        return {"framework": "cmake", "command": "cmake --build .", "config_file": "CMakeLists.txt"}
    return {"framework": "make", "command": "make test", "config_file": "Makefile"}


def _detect_c_tests(path: Path) -> dict:
    """Detect test framework for C projects."""
    cmake = path / "CMakeLists.txt"
    if cmake.exists():
        try:
            content = cmake.read_text(errors="ignore")
            content_lower = content.lower()
            if "enable_testing" in content_lower or "add_test" in content_lower:
                # Check for specific C test frameworks
                if "cmocka" in content_lower:
                    return {"framework": "cmocka", "command": "cmake --build . && ctest", "config_file": "CMakeLists.txt"}
                if "check" in content_lower and "find_package" in content_lower:
                    return {"framework": "check", "command": "cmake --build . && ctest", "config_file": "CMakeLists.txt"}
                if "unity" in content_lower:
                    return {"framework": "unity", "command": "cmake --build . && ctest", "config_file": "CMakeLists.txt"}
                return {"framework": "ctest", "command": "cmake --build . && ctest", "config_file": "CMakeLists.txt"}
        except OSError:
            pass
        return {"framework": "cmake", "command": "cmake --build .", "config_file": "CMakeLists.txt"}

    makefile = path / "Makefile"
    if makefile.exists():
        try:
            content = makefile.read_text(errors="ignore")
            if "test" in content.lower():
                return {"framework": "make", "command": "make test", "config_file": "Makefile"}
        except OSError:
            pass

    return {"framework": "make", "command": "make test", "config_file": "Makefile"}


def _parse_python_deps(path: Path) -> dict:
    result = {"config_file": None, "key_deps": []}

    # Try pyproject.toml first (most modern)
    pyproject = path / "pyproject.toml"
    if pyproject.exists():
        result["config_file"] = "pyproject.toml"
        try:
            content = pyproject.read_text(errors="ignore")
            all_deps: List[str] = []

            # [project] dependencies
            deps_match = re.search(r"dependencies\s*=\s*\[(.*?)\]", content, re.DOTALL)
            if deps_match:
                raw = deps_match.group(1)
                deps = re.findall(r'"([^"]+)"', raw)
                all_deps.extend(_clean_dep_name(d) for d in deps)

            # [build-system] requires — build backends like meson-python, Cython, setuptools
            build_req_match = re.search(
                r"\[build-system\].*?requires\s*=\s*\[(.*?)\]", content, re.DOTALL
            )
            if build_req_match:
                raw = build_req_match.group(1)
                build_deps = re.findall(r'"([^"]+)"', raw)
                all_deps.extend(_clean_dep_name(d) for d in build_deps)

            if all_deps:
                result["key_deps"] = all_deps[:20]
                return result
        except OSError:
            pass

    # Try requirements.txt
    req = path / "requirements.txt"
    if req.exists():
        result["config_file"] = "requirements.txt"
        try:
            lines = req.read_text(errors="ignore").splitlines()
            deps = []
            for line in lines:
                line = line.strip()
                if line and not line.startswith("#") and not line.startswith("-"):
                    deps.append(_clean_dep_name(line))
            result["key_deps"] = deps[:15]
            return result
        except OSError:
            pass

    # Try setup.cfg
    setup_cfg = path / "setup.cfg"
    if setup_cfg.exists():
        result["config_file"] = "setup.cfg"
        try:
            content = setup_cfg.read_text(errors="ignore")
            in_deps = False
            deps = []
            for line in content.splitlines():
                if "install_requires" in line:
                    in_deps = True
                    _, _, after = line.partition("=")
                    if after.strip():
                        deps.append(_clean_dep_name(after.strip()))
                    continue
                if in_deps:
                    if line and line[0] in (" ", "\t"):
                        deps.append(_clean_dep_name(line.strip()))
                    else:
                        break
            result["key_deps"] = deps[:15]
            return result
        except OSError:
            pass

    return result


def _parse_js_deps(path: Path) -> dict:
    pkg = path / "package.json"
    if not pkg.exists():
        return {"config_file": None, "key_deps": []}
    try:
        import json
        data = json.loads(pkg.read_text(errors="ignore"))
        deps = list(data.get("dependencies", {}).keys())[:15]
        return {"config_file": "package.json", "key_deps": deps}
    except (OSError, ValueError):
        return {"config_file": "package.json", "key_deps": []}


def _parse_rust_deps(path: Path) -> dict:
    cargo = path / "Cargo.toml"
    if not cargo.exists():
        return {"config_file": None, "key_deps": []}
    try:
        content = cargo.read_text(errors="ignore")
        deps = re.findall(r"^(\w[\w-]*)\s*=", content, re.MULTILINE)
        # Filter out non-dependency keys
        non_deps = {"name", "version", "edition", "authors", "description", "license", "repository", "readme"}
        deps = [d for d in deps if d not in non_deps][:15]
        return {"config_file": "Cargo.toml", "key_deps": deps}
    except OSError:
        return {"config_file": "Cargo.toml", "key_deps": []}


def _parse_go_deps(path: Path) -> dict:
    gomod = path / "go.mod"
    if not gomod.exists():
        return {"config_file": None, "key_deps": []}
    try:
        content = gomod.read_text(errors="ignore")
        deps = re.findall(r"^\t(\S+)", content, re.MULTILINE)
        short_deps = [d.split("/")[-1] for d in deps][:15]
        return {"config_file": "go.mod", "key_deps": short_deps}
    except OSError:
        return {"config_file": "go.mod", "key_deps": []}


def _parse_gradle_deps(path: Path) -> dict:
    """Parse dependencies from build.gradle or build.gradle.kts. Falls back to pom.xml."""
    for gradle_name in ("build.gradle.kts", "build.gradle"):
        gradle_file = path / gradle_name
        if gradle_file.exists():
            try:
                content = gradle_file.read_text(errors="ignore")
                # Match implementation("group:artifact:version"), api("..."), testImplementation("...")
                # Also: implementation 'group:artifact:version'
                deps = re.findall(
                    r'(?:Union[implementation, api]|Union[testImplementation, compileOnly]|runtimeOnly)'
                    r'\s*[\(]?\s*["\']([^"\']+)["\']',
                    content,
                )
                # Extract artifact name from group:artifact:version
                cleaned = []
                for d in deps:
                    parts = d.split(":")
                    if len(parts) >= 2:
                        cleaned.append(parts[1])
                    else:
                        cleaned.append(_clean_dep_name(d))
                return {"config_file": gradle_name, "key_deps": cleaned[:15]}
            except OSError:
                pass

    # Fallback to pom.xml
    pom = path / "pom.xml"
    if pom.exists():
        try:
            content = pom.read_text(errors="ignore")
            deps = re.findall(r"<artifactId>([^<]+)</artifactId>", content)
            return {"config_file": "pom.xml", "key_deps": deps[:15]}
        except OSError:
            pass

    return {"config_file": None, "key_deps": []}


def _parse_ruby_deps(path: Path) -> dict:
    """Parse dependencies from Gemfile."""
    gemfile = path / "Gemfile"
    if not gemfile.exists():
        return {"config_file": None, "key_deps": []}
    try:
        content = gemfile.read_text(errors="ignore")
        # Match gem 'name' or gem "name"
        deps = re.findall(r"gem\s+['\"]([^'\"]+)['\"]", content)
        return {"config_file": "Gemfile", "key_deps": deps[:15]}
    except OSError:
        return {"config_file": "Gemfile", "key_deps": []}


def _parse_php_deps(path: Path) -> dict:
    """Parse dependencies from composer.json require section."""
    composer = path / "composer.json"
    if not composer.exists():
        return {"config_file": None, "key_deps": []}
    try:
        import json
        data = json.loads(composer.read_text(errors="ignore"))
        deps = list(data.get("require", {}).keys())
        # Filter out php itself and ext-* entries
        deps = [d for d in deps if d != "php" and not d.startswith("ext-")][:15]
        return {"config_file": "composer.json", "key_deps": deps}
    except (OSError, ValueError):
        return {"config_file": "composer.json", "key_deps": []}


def _parse_csharp_deps(path: Path) -> dict:
    """Parse dependencies from first *.csproj for PackageReference entries."""
    result = {"config_file": None, "key_deps": []}
    try:
        csproj_files = list(path.glob("*.csproj"))
        if not csproj_files:
            # Try one level deep
            csproj_files = list(path.glob("*/*.csproj"))
        if not csproj_files:
            return result
        csproj = csproj_files[0]
        result["config_file"] = str(csproj.relative_to(path))
        content = csproj.read_text(errors="ignore")
        deps = re.findall(r'<PackageReference\s+Include="([^"]+)"', content)
        result["key_deps"] = deps[:15]
    except (OSError, ValueError):
        pass
    return result


def _parse_scala_deps(path: Path) -> dict:
    """Parse build.sbt for libraryDependencies."""
    sbt = path / "build.sbt"
    if not sbt.exists():
        return {"config_file": None, "key_deps": []}
    try:
        content = sbt.read_text(errors="ignore")
        # Match patterns like "org.example" %% "artifact" % "version"
        deps = re.findall(r'"[^"]+"\s*%%?\s*"([^"]+)"', content)
        return {"config_file": "build.sbt", "key_deps": deps[:15]}
    except OSError:
        return {"config_file": "build.sbt", "key_deps": []}


def _parse_swift_deps(path: Path) -> dict:
    """Parse Package.swift for .package( declarations."""
    pkg = path / "Package.swift"
    if not pkg.exists():
        return {"config_file": None, "key_deps": []}
    try:
        content = pkg.read_text(errors="ignore")
        # Match .package(url: "https://github.com/user/repo", ...)
        urls = re.findall(r'\.package\s*\(\s*url:\s*"([^"]+)"', content)
        deps = [url.rstrip("/").split("/")[-1].removesuffix(".git") for url in urls]
        # Also match .package(name: "Name", ...)
        names = re.findall(r'\.package\s*\(\s*name:\s*"([^"]+)"', content)
        deps.extend(names)
        return {"config_file": "Package.swift", "key_deps": deps[:15]}
    except OSError:
        return {"config_file": "Package.swift", "key_deps": []}


def _parse_dart_deps(path: Path) -> dict:
    """Parse pubspec.yaml dependencies section."""
    pubspec = path / "pubspec.yaml"
    if not pubspec.exists():
        return {"config_file": None, "key_deps": []}
    try:
        content = pubspec.read_text(errors="ignore")
        # Simple YAML parsing: find lines under dependencies: that are indented
        in_deps = False
        deps = []
        for line in content.splitlines():
            stripped = line.strip()
            if stripped == "dependencies:":
                in_deps = True
                continue
            if in_deps:
                # Stop at next top-level key
                if line and not line[0].isspace():
                    break
                # dep_name: version or dep_name:
                match = re.match(r"\s+(\w[\w_-]*):", line)
                if match:
                    dep_name = match.group(1)
                    if dep_name not in ("flutter", "sdk"):
                        deps.append(dep_name)
        return {"config_file": "pubspec.yaml", "key_deps": deps[:15]}
    except OSError:
        return {"config_file": "pubspec.yaml", "key_deps": []}


def _parse_elixir_deps(path: Path) -> dict:
    """Parse mix.exs for {:dep_name, ...} patterns."""
    mix = path / "mix.exs"
    if not mix.exists():
        return {"config_file": None, "key_deps": []}
    try:
        content = mix.read_text(errors="ignore")
        # Match {:dep_name, "~> 1.0"} or {:dep_name, ">= 0.0.0"}
        deps = re.findall(r"\{:(\w+),", content)
        return {"config_file": "mix.exs", "key_deps": deps[:15]}
    except OSError:
        return {"config_file": "mix.exs", "key_deps": []}


def _parse_cmake_deps(path: Path) -> dict:
    """Parse CMakeLists.txt for find_package() calls."""
    cmake = path / "CMakeLists.txt"
    if not cmake.exists():
        return {"config_file": None, "key_deps": []}
    try:
        content = cmake.read_text(errors="ignore")
        deps = re.findall(r"find_package\s*\(\s*(\w+)", content)
        return {"config_file": "CMakeLists.txt", "key_deps": deps[:15]}
    except OSError:
        return {"config_file": "CMakeLists.txt", "key_deps": []}


def _clean_dep_name(dep: str) -> str:
    return re.split(r"[><=!~\[;]", dep.strip())[0].strip()


def _extract_first_description(content: str) -> Optional[str]:
    lines = content.splitlines()
    paragraphs = []
    current = []

    past_title = False
    for line in lines:
        stripped = line.strip()
        # Skip title lines (# heading, === underline, --- underline, badges)
        if stripped.startswith("#") or set(stripped) <= {"=", "-", ""} or "[![" in stripped or stripped.startswith("!["):
            if current:
                paragraphs.append(" ".join(current))
                current = []
            past_title = True
            continue
        if stripped == "":
            if current:
                paragraphs.append(" ".join(current))
                current = []
            continue
        if past_title:
            current.append(stripped)

    if current:
        paragraphs.append(" ".join(current))

    for p in paragraphs:
        if len(p) > 20 and not p.startswith("[") and not p.startswith("!["):
            return _strip_markdown(p[:300])

    return None


def _strip_markdown(text: str) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)  # **bold**
    text = re.sub(r"\*(.+?)\*", r"\1", text)       # *italic*
    text = re.sub(r"__(.+?)__", r"\1", text)       # __bold__
    text = re.sub(r"_(.+?)_", r"\1", text)         # _italic_
    text = re.sub(r"`(.+?)`", r"\1", text)         # `code`
    text = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", text)  # [text](url)
    text = re.sub(r"\(https?://[^\)]+\)", "", text) # bare (url)
    return text.strip()


def _extract_scripts_from_pyproject(filepath: Path) -> List[str]:
    try:
        content = filepath.read_text(errors="ignore")
        match = re.search(r"\[project\.scripts\](.*?)(\[|\Z)", content, re.DOTALL)
        if match:
            block = match.group(1)
            entries = re.findall(r'(\w+)\s*=\s*"([^"]+)"', block)
            return [f"{name} → {target}" for name, target in entries]
    except OSError:
        pass
    return []


def _extract_json_field(filepath: Path, field: str):
    try:
        import json
        data = json.loads(filepath.read_text(errors="ignore"))
        return data.get(field)
    except (OSError, ValueError):
        return None


def _classify_dir(dirpath: Path) -> Optional[str]:
    name = dirpath.name.lower()

    # Source directories
    if name in ("src", "lib", "source", "pkg", "internal", "app", "core"):
        lang = _sniff_dir_language(dirpath)
        return f"Source code ({lang})" if lang else "Source code"

    # Test directories
    if name in ("tests", "test", "spec", "__tests__", "test_suite", "specs"):
        return "Test suite"

    # Documentation
    if name in ("docs", "doc", "documentation", "wiki"):
        return "Documentation"

    # Examples
    if name in ("examples", "example", "samples", "sample", "demo", "demos"):
        return "Examples"

    # Scripts/tools
    if name in ("scripts", "tools", "bin", "cmd"):
        return "Scripts & tools"

    # CI/Config
    if name in (".github", ".circleci", ".gitlab"):
        return "CI/CD configuration"

    # Benchmarks
    if name in ("benchmarks", "bench", "perf"):
        return "Benchmarks"

    # Static assets
    if name in ("static", "public", "assets", "media", "images"):
        return "Static assets"

    # Templates
    if name in ("templates", "views", "pages"):
        return "Templates"

    # Unknown dir name -- check if it contains code (likely a source package)
    lang = _sniff_dir_language(dirpath)
    if lang:
        has_init = (dirpath / "__init__.py").exists()
        has_code = (any(dirpath.glob("*.py")) or any(dirpath.glob("*.js")) or any(dirpath.glob("*.rs"))
                    or any(dirpath.glob("*.java")) or any(dirpath.glob("*.go")) or any(dirpath.glob("*.kt"))
                    or any(dirpath.glob("*.cpp")) or any(dirpath.glob("*.c")) or any(dirpath.glob("*.ts"))
                    or any(dirpath.glob("*.rb")) or any(dirpath.glob("*.swift")) or any(dirpath.glob("*.scala"))
                    or any(dirpath.glob("*.php")) or any(dirpath.glob("*.cs")) or any(dirpath.glob("*.ex")))
        if has_init or has_code:
            return f"Source code ({lang})"

    return None


def _sniff_dir_language(dirpath: Path) -> Optional[str]:
    extensions = {}
    for f in dirpath.rglob("*"):
        if f.is_file() and f.suffix:
            extensions[f.suffix] = extensions.get(f.suffix, 0) + 1
    if not extensions:
        return None

    top = max(extensions, key=extensions.get)
    lang_map = {
        ".py": "Python", ".js": "JavaScript", ".ts": "TypeScript",
        ".rs": "Rust", ".go": "Go", ".java": "Java", ".rb": "Ruby",
        ".cpp": "C++", ".c": "C", ".swift": "Swift", ".kt": "Kotlin",
        ".php": "PHP", ".ex": "Elixir", ".cs": "C#",
        ".m": "Objective-C", ".dart": "Dart", ".hs": "Haskell",
        ".erl": "Erlang", ".zig": "Zig", ".ml": "OCaml",
        ".nim": "Nim", ".pl": "Perl", ".hack": "Hack",
        ".lua": "Lua", ".sbt": "Scala", ".lean": "Lean",
    }
    return lang_map.get(top)
