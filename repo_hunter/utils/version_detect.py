from typing import Optional, Tuple, List, Dict
"""Runtime version detection — extract language/runtime versions from project metadata.

Prevents "wrong base image version" failures, which are the #1 or #2 failure mode
for 8 out of 12 languages in Dockerized builds.

For each language, checks multiple files in priority order, extracts versions via
regex, and maps them to Docker base image tags.

Usage:
    version, source = detect_runtime_version(repo_path, "python")
    base_image = map_version_to_base_image("python", version)
"""

import json
import re
from pathlib import Path


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def detect_runtime_version(repo_path: Path, language: str) -> Tuple[Optional[str], Optional[str]]:
    """Detect the runtime version for a given language from project metadata files.

    Returns (version, source_file) where source_file indicates which file
    provided the version. Returns (None, None) if no version was found.

    Files are checked in priority order; first match wins.
    """
    language = language.lower()
    detector = _DETECTORS.get(language)
    if not detector:
        return None, None
    return detector(repo_path)


def map_version_to_base_image(language: str, version: Optional[str]) -> str:
    """Map a detected runtime version to a Docker base image tag.

    Falls back to a sensible default when version is None.
    All Docker Hub official images are fully qualified with docker.io/library/
    so headless podman (no TTY) doesn't prompt for short-name resolution.
    """
    language = language.lower()
    mapper = _IMAGE_MAPPERS.get(language)
    if not mapper:
        image = _FALLBACK_IMAGES.get(language, "debian:bookworm-slim")
    else:
        image = mapper(version)
    return _fully_qualify_image(image)


def _fully_qualify_image(image: str) -> str:
    """Prefix Docker Hub official images with docker.io/library/ for podman compatibility."""
    if "/" not in image:
        return f"docker.io/library/{image}"
    return image


# ---------------------------------------------------------------------------
# Version range helpers
# ---------------------------------------------------------------------------

def _parse_version_bound(spec: str) -> Optional[str]:
    """Extract the lower-bound version from a version specifier.

    Handles: >=3.9, >=3.9,<3.12, ~>3.2, ^8.2, ==3.11.*, >=3.9.0, etc.
    Returns major.minor string (e.g., "3.9") or major.minor.patch if available.
    """
    spec = spec.strip()

    # Strip common prefixes/operators
    spec = spec.lstrip(">=<~^! ")

    # Find the first version number (with or without minor/patch)
    m = re.search(r"(\d+(?:\.\d+)*)", spec)
    return m.group(1) if m else None


def _pick_highest_version(versions: List[str]) -> str:
    """Pick the highest version from a list of version strings."""
    def version_key(v: str) -> Tuple[int, ...]:
        # Strip non-numeric suffixes (e.g., "nightly-2024-03-15")
        parts = re.findall(r"\d+", v)
        return tuple(int(p) for p in parts) if parts else (0,)

    return max(versions, key=version_key) if versions else versions[0]


def _major_minor(version: str) -> str:
    """Extract major.minor from a version string."""
    m = re.match(r"(\d+\.\d+)", version)
    return m.group(1) if m else version


def _major(version: str) -> str:
    """Extract major version from a version string."""
    m = re.match(r"(\d+)", version)
    return m.group(1) if m else version


def _read_file_safe(filepath: Path, max_bytes: int = 10000) -> Optional[str]:
    """Read a file safely, returning None on any error."""
    try:
        if filepath.exists():
            return filepath.read_bytes()[:max_bytes].decode(errors="ignore")
    except OSError:
        pass
    return None


def _read_tool_versions(repo_path: Path, tool_name: str) -> Optional[str]:
    """Read version from .tool-versions (asdf) for a specific tool."""
    content = _read_file_safe(repo_path / ".tool-versions")
    if not content:
        return None
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) >= 2 and parts[0] == tool_name:
            return parts[1]
    return None


def _scan_ci_yaml_versions(repo_path: Path, pattern: re.Pattern) -> List[str]:
    """Scan CI YAML files for version patterns. Returns all matches."""
    versions = []
    ci_paths = [
        repo_path / ".github" / "workflows",
        repo_path / ".gitlab-ci.yml",
        repo_path / ".circleci" / "config.yml",
        repo_path / ".travis.yml",
    ]

    for ci_path in ci_paths:
        if ci_path.is_dir():
            for yml in sorted(list(ci_path.glob("*.yml")) + list(ci_path.glob("*.yaml"))):
                content = _read_file_safe(yml)
                if content:
                    versions.extend(pattern.findall(content))
        elif ci_path.is_file():
            content = _read_file_safe(ci_path)
            if content:
                versions.extend(pattern.findall(content))

    return versions


# ---------------------------------------------------------------------------
# Python
# ---------------------------------------------------------------------------

def _detect_python_version(repo_path: Path) -> Tuple[Optional[str], Optional[str]]:
    """Detect Python version from project metadata.

    Priority:
    1. .python-version (exact, most authoritative)
    2. pyproject.toml requires-python
    3. setup.cfg python_requires
    4. Pipfile [requires] python_version
    5. runtime.txt python-X.Y.Z
    6. .tool-versions python X.Y.Z
    7. CI YAML python-version
    """
    # 1. .python-version
    content = _read_file_safe(repo_path / ".python-version")
    if content:
        version = content.strip().splitlines()[0].strip()
        m = re.match(r"(\d+\.\d+(?:\.\d+)?)", version)
        if m:
            return m.group(1), ".python-version"

    # 2. pyproject.toml
    content = _read_file_safe(repo_path / "pyproject.toml")
    if content:
        m = re.search(r'requires-python\s*=\s*"([^"]+)"', content)
        if m:
            version = _parse_version_bound(m.group(1))
            if version:
                return version, "pyproject.toml"

    # 3. setup.cfg
    content = _read_file_safe(repo_path / "setup.cfg")
    if content:
        m = re.search(r'python_requires\s*=\s*(.+)', content)
        if m:
            version = _parse_version_bound(m.group(1).strip())
            if version:
                return version, "setup.cfg"

    # 4. Pipfile
    content = _read_file_safe(repo_path / "Pipfile")
    if content:
        m = re.search(r'python_version\s*=\s*"(\d+\.\d+(?:\.\d+)?)"', content)
        if m:
            return m.group(1), "Pipfile"

    # 5. runtime.txt
    content = _read_file_safe(repo_path / "runtime.txt")
    if content:
        m = re.match(r"python-(\d+\.\d+(?:\.\d+)?)", content.strip())
        if m:
            return m.group(1), "runtime.txt"

    # 6. .tool-versions
    tv = _read_tool_versions(repo_path, "python")
    if tv:
        m = re.match(r"(\d+\.\d+(?:\.\d+)?)", tv)
        if m:
            return m.group(1), ".tool-versions"

    # 7. CI YAML
    ci_pattern = re.compile(r'python-version:\s*["\']?(\d+\.\d+(?:\.\d+)?)["\']?')
    ci_versions = _scan_ci_yaml_versions(repo_path, ci_pattern)
    if ci_versions:
        return _pick_highest_version(ci_versions), "ci-yaml"

    return None, None


def _map_python_image(version: Optional[str]) -> str:
    """Map Python version to Docker base image.

    python:{major}.{minor}-slim-bookworm
    """
    if not version:
        return "python:3.11-slim-bookworm"
    mm = _major_minor(version)
    return f"python:{mm}-slim-bookworm"


# ---------------------------------------------------------------------------
# Java (Gradle)
# ---------------------------------------------------------------------------

def _detect_java_gradle_version(content: str) -> Optional[str]:
    """Extract Java version from build.gradle or build.gradle.kts content."""
    # jvmToolchain(17)
    m = re.search(r'jvmToolchain\s*\(\s*(\d+)\s*\)', content)
    if m:
        return m.group(1)

    # sourceCompatibility = JavaVersion.VERSION_17
    m = re.search(r'sourceCompatibility\s*=\s*JavaVersion\.VERSION_(\d+)', content)
    if m:
        return m.group(1)

    # sourceCompatibility = '17' or sourceCompatibility = "17"
    m = re.search(r'sourceCompatibility\s*=\s*["\'](\d+)["\']', content)
    if m:
        return m.group(1)

    # sourceCompatibility = 17 (no quotes)
    m = re.search(r'sourceCompatibility\s*=\s*(\d+)\b', content)
    if m:
        return m.group(1)

    # targetCompatibility variants (same patterns)
    m = re.search(r'targetCompatibility\s*=\s*JavaVersion\.VERSION_(\d+)', content)
    if m:
        return m.group(1)
    m = re.search(r'targetCompatibility\s*=\s*["\'](\d+)["\']', content)
    if m:
        return m.group(1)

    # kotlinOptions { jvmTarget = "17" }
    m = re.search(r'jvmTarget\s*=\s*["\'](\d+)["\']', content)
    if m:
        return m.group(1)

    return None


def _detect_java_version(repo_path: Path) -> Tuple[Optional[str], Optional[str]]:
    """Detect Java/JDK version from project metadata.

    Priority:
    1. build.gradle(.kts) -> sourceCompatibility, jvmToolchain, targetCompatibility
    2. gradle.properties -> javaVersion
    3. pom.xml -> maven.compiler.source, release, java.version
    4. .mvn/wrapper/maven-wrapper.properties (Maven version, not JDK)
    5. .tool-versions -> java temurin-17.0.10+7
    6. CI YAML -> java-version
    """
    # 1. build.gradle / build.gradle.kts
    for gradle_name in ("build.gradle.kts", "build.gradle"):
        content = _read_file_safe(repo_path / gradle_name)
        if content:
            version = _detect_java_gradle_version(content)
            if version:
                return version, gradle_name

    # 2. gradle.properties
    content = _read_file_safe(repo_path / "gradle.properties")
    if content:
        m = re.search(r'javaVersion\s*=\s*(\d+)', content)
        if m:
            return m.group(1), "gradle.properties"
        # Also check for org.gradle.java.home or toolchain version
        m = re.search(r'java\.toolchain\.languageVersion\s*=\s*(\d+)', content)
        if m:
            return m.group(1), "gradle.properties"

    # 3. pom.xml
    content = _read_file_safe(repo_path / "pom.xml")
    if content:
        # <maven.compiler.source>17</maven.compiler.source>
        m = re.search(r'<maven\.compiler\.source>(\d+)</maven\.compiler\.source>', content)
        if m:
            return m.group(1), "pom.xml"
        # <release>17</release>
        m = re.search(r'<release>(\d+)</release>', content)
        if m:
            return m.group(1), "pom.xml"
        # <java.version>17</java.version>
        m = re.search(r'<java\.version>(\d+)</java\.version>', content)
        if m:
            return m.group(1), "pom.xml"
        # <source>17</source> and <target>17</target>
        m = re.search(r'<source>(\d+)</source>', content)
        if m:
            return m.group(1), "pom.xml"

    # 4. .tool-versions
    tv = _read_tool_versions(repo_path, "java")
    if tv:
        # "temurin-17.0.10+7" -> "17"
        m = re.search(r"(\d+)(?:\.\d+)*", tv)
        if m:
            return m.group(1), ".tool-versions"

    # 5. CI YAML
    ci_pattern = re.compile(r'java-version:\s*["\']?(\d+)["\']?')
    ci_versions = _scan_ci_yaml_versions(repo_path, ci_pattern)
    if ci_versions:
        return _pick_highest_version(ci_versions), "ci-yaml"

    return None, None


def _map_java_image(version: Optional[str]) -> str:
    """Map Java version to Docker base image.

    eclipse-temurin:{version}-jdk-jammy
    """
    if not version:
        return "eclipse-temurin:21-jdk-jammy"
    return f"eclipse-temurin:{version}-jdk-jammy"


# ---------------------------------------------------------------------------
# Node.js
# ---------------------------------------------------------------------------

def _detect_node_version(repo_path: Path) -> Tuple[Optional[str], Optional[str]]:
    """Detect Node.js version from project metadata.

    Priority:
    1. .nvmrc
    2. .node-version
    3. package.json engines.node
    4. .tool-versions nodejs
    5. CI YAML node-version
    """
    # 1. .nvmrc
    content = _read_file_safe(repo_path / ".nvmrc")
    if content:
        version = content.strip().splitlines()[0].strip()
        # Strip leading 'v' if present
        version = version.lstrip("v")
        m = re.match(r"(\d+)(?:\.\d+)*", version)
        if m:
            return version, ".nvmrc"

    # 2. .node-version
    content = _read_file_safe(repo_path / ".node-version")
    if content:
        version = content.strip().splitlines()[0].strip().lstrip("v")
        m = re.match(r"(\d+)(?:\.\d+)*", version)
        if m:
            return version, ".node-version"

    # 3. package.json engines.node
    content = _read_file_safe(repo_path / "package.json")
    if content:
        try:
            data = json.loads(content)
            node_spec = data.get("engines", {}).get("node", "")
            if node_spec:
                version = _parse_version_bound(node_spec)
                if version:
                    return version, "package.json"
        except (json.JSONDecodeError, TypeError):
            pass

    # 4. .tool-versions
    tv = _read_tool_versions(repo_path, "nodejs")
    if tv:
        m = re.match(r"(\d+(?:\.\d+)*)", tv)
        if m:
            return m.group(1), ".tool-versions"

    # 5. CI YAML
    ci_pattern = re.compile(r'node-version:\s*["\']?(\d+(?:\.\d+)*)["\']?')
    ci_versions = _scan_ci_yaml_versions(repo_path, ci_pattern)
    if ci_versions:
        return _pick_highest_version(ci_versions), "ci-yaml"

    return None, None


def _map_node_image(version: Optional[str]) -> str:
    """Map Node.js version to Docker base image.

    node:{major}-slim
    """
    if not version:
        return "node:20-slim"
    major = _major(version)
    return f"node:{major}-slim"


# ---------------------------------------------------------------------------
# Rust
# ---------------------------------------------------------------------------

def _detect_rust_version(repo_path: Path) -> Tuple[Optional[str], Optional[str]]:
    """Detect Rust version from project metadata.

    Priority:
    1. rust-toolchain.toml -> channel
    2. rust-toolchain (plain text)
    3. Cargo.toml -> rust-version (MSRV)
    """
    # 1. rust-toolchain.toml
    content = _read_file_safe(repo_path / "rust-toolchain.toml")
    if content:
        m = re.search(r'channel\s*=\s*"([^"]+)"', content)
        if m:
            return m.group(1), "rust-toolchain.toml"

    # 2. rust-toolchain (plain text)
    content = _read_file_safe(repo_path / "rust-toolchain")
    if content:
        version = content.strip().splitlines()[0].strip()
        if version:
            return version, "rust-toolchain"

    # 3. Cargo.toml rust-version (MSRV)
    content = _read_file_safe(repo_path / "Cargo.toml")
    if content:
        m = re.search(r'rust-version\s*=\s*"([^"]+)"', content)
        if m:
            return m.group(1), "Cargo.toml"

    return None, None


def _map_rust_image(version: Optional[str]) -> str:
    """Map Rust version to Docker base image.

    rust:{version}-slim-bookworm for stable channels.
    For nightly, use rust:latest (nightly needs custom setup).
    """
    if not version:
        return "rust:1.78-slim-bookworm"
    if "nightly" in version:
        # Nightly requires rustup installation — use a base Rust image
        # and let the Dockerfile install the specific nightly
        return "rust:latest"
    # Strip "stable-" prefix if present
    clean = version.removeprefix("stable-")
    return f"rust:{clean}-slim-bookworm"


# ---------------------------------------------------------------------------
# Go
# ---------------------------------------------------------------------------

def _detect_go_version(repo_path: Path) -> Tuple[Optional[str], Optional[str]]:
    """Detect Go version from project metadata.

    Priority:
    1. go.mod -> go directive
    2. .go-version
    3. .tool-versions golang
    4. CI YAML go-version
    """
    # 1. go.mod
    content = _read_file_safe(repo_path / "go.mod")
    if content:
        m = re.search(r'^go\s+(\d+\.\d+(?:\.\d+)?)', content, re.MULTILINE)
        if m:
            return m.group(1), "go.mod"

    # 2. .go-version
    content = _read_file_safe(repo_path / ".go-version")
    if content:
        version = content.strip().splitlines()[0].strip()
        m = re.match(r"(\d+\.\d+(?:\.\d+)?)", version)
        if m:
            return m.group(1), ".go-version"

    # 3. .tool-versions
    tv = _read_tool_versions(repo_path, "golang")
    if tv:
        m = re.match(r"(\d+\.\d+(?:\.\d+)?)", tv)
        if m:
            return m.group(1), ".tool-versions"

    # 4. CI YAML
    ci_pattern = re.compile(r'go-version:\s*["\']?(\d+\.\d+(?:\.\d+)?)["\']?')
    ci_versions = _scan_ci_yaml_versions(repo_path, ci_pattern)
    if ci_versions:
        return _pick_highest_version(ci_versions), "ci-yaml"

    return None, None


def _map_go_image(version: Optional[str]) -> str:
    """Map Go version to Docker base image.

    golang:{version}-bookworm
    """
    if not version:
        return "golang:1.22-bookworm"
    mm = _major_minor(version)
    return f"golang:{mm}-bookworm"


# ---------------------------------------------------------------------------
# Ruby
# ---------------------------------------------------------------------------

def _detect_ruby_version(repo_path: Path) -> Tuple[Optional[str], Optional[str]]:
    """Detect Ruby version from project metadata.

    Priority:
    1. .ruby-version
    2. Gemfile ruby directive
    3. .tool-versions ruby
    """
    # 1. .ruby-version
    content = _read_file_safe(repo_path / ".ruby-version")
    if content:
        version = content.strip().splitlines()[0].strip()
        m = re.match(r"(\d+\.\d+(?:\.\d+)?)", version)
        if m:
            return m.group(1), ".ruby-version"

    # 2. Gemfile
    content = _read_file_safe(repo_path / "Gemfile")
    if content:
        # ruby "3.2.2" or ruby "~> 3.2"
        m = re.search(r'ruby\s+["\']([^"\']+)["\']', content)
        if m:
            version = _parse_version_bound(m.group(1))
            if version:
                return version, "Gemfile"

    # 3. .tool-versions
    tv = _read_tool_versions(repo_path, "ruby")
    if tv:
        m = re.match(r"(\d+\.\d+(?:\.\d+)?)", tv)
        if m:
            return m.group(1), ".tool-versions"

    return None, None


def _map_ruby_image(version: Optional[str]) -> str:
    """Map Ruby version to Docker base image.

    ruby:{version}-slim-bookworm
    """
    if not version:
        return "ruby:3.3-slim-bookworm"
    mm = _major_minor(version)
    return f"ruby:{mm}-slim-bookworm"


# ---------------------------------------------------------------------------
# C# / .NET
# ---------------------------------------------------------------------------

def _detect_dotnet_version(repo_path: Path) -> Tuple[Optional[str], Optional[str]]:
    """Detect .NET SDK version from project metadata.

    Priority:
    1. global.json -> sdk.version
    2. *.csproj -> TargetFramework
    """
    # 1. global.json
    content = _read_file_safe(repo_path / "global.json")
    if content:
        try:
            data = json.loads(content)
            sdk_version = data.get("sdk", {}).get("version", "")
            if sdk_version:
                m = re.match(r"(\d+)\.\d+", sdk_version)
                if m:
                    return m.group(1), "global.json"
        except (json.JSONDecodeError, TypeError):
            pass

    # 2. *.csproj -> TargetFramework
    csproj_files = list(repo_path.glob("*.csproj"))
    if not csproj_files:
        csproj_files = list(repo_path.glob("*/*.csproj"))
    for csproj in csproj_files:
        content = _read_file_safe(csproj)
        if content:
            # <TargetFramework>net8.0</TargetFramework>
            m = re.search(r'<TargetFramework>net(\d+)\.\d+</TargetFramework>', content)
            if m:
                return m.group(1), str(csproj.name)
            # <TargetFrameworks>net8.0;net7.0</TargetFrameworks> -> pick highest
            m = re.search(r'<TargetFrameworks>([^<]+)</TargetFrameworks>', content)
            if m:
                frameworks = m.group(1).split(";")
                versions = []
                for fw in frameworks:
                    vm = re.search(r'net(\d+)\.\d+', fw.strip())
                    if vm:
                        versions.append(vm.group(1))
                if versions:
                    return _pick_highest_version(versions), str(csproj.name)

    return None, None


def _map_dotnet_image(version: Optional[str]) -> str:
    """Map .NET version to Docker base image.

    mcr.microsoft.com/dotnet/sdk:{major}.0
    """
    if not version:
        return "mcr.microsoft.com/dotnet/sdk:8.0"
    return f"mcr.microsoft.com/dotnet/sdk:{version}.0"


# ---------------------------------------------------------------------------
# PHP
# ---------------------------------------------------------------------------

def _detect_php_version(repo_path: Path) -> Tuple[Optional[str], Optional[str]]:
    """Detect PHP version from project metadata.

    Priority:
    1. composer.json -> require.php
    2. .php-version
    """
    # 1. composer.json
    content = _read_file_safe(repo_path / "composer.json")
    if content:
        try:
            data = json.loads(content)
            php_spec = data.get("require", {}).get("php", "")
            if php_spec:
                version = _parse_version_bound(php_spec)
                if version:
                    return version, "composer.json"
        except (json.JSONDecodeError, TypeError):
            pass

    # 2. .php-version
    content = _read_file_safe(repo_path / ".php-version")
    if content:
        version = content.strip().splitlines()[0].strip()
        m = re.match(r"(\d+\.\d+(?:\.\d+)?)", version)
        if m:
            return m.group(1), ".php-version"

    return None, None


def _map_php_image(version: Optional[str]) -> str:
    """Map PHP version to Docker base image.

    php:{major}.{minor}-cli-bookworm
    """
    if not version:
        return "php:8.3-cli-bookworm"
    mm = _major_minor(version)
    return f"php:{mm}-cli-bookworm"


# ---------------------------------------------------------------------------
# Elixir
# ---------------------------------------------------------------------------

def _detect_elixir_version(repo_path: Path) -> Tuple[Optional[str], Optional[str]]:
    """Detect Elixir (and Erlang/OTP) version from project metadata.

    Priority:
    1. .tool-versions -> elixir X.Y.Z-otp-NN and erlang NN.X.X
    2. mix.exs -> elixir: "~> 1.15"

    Returns the Elixir version. OTP version is embedded in the returned string
    when available from .tool-versions (e.g., "1.16.1-otp-26").
    """
    # 1. .tool-versions (most precise, includes OTP version)
    tv_elixir = _read_tool_versions(repo_path, "elixir")
    if tv_elixir:
        return tv_elixir, ".tool-versions"

    # 2. mix.exs
    content = _read_file_safe(repo_path / "mix.exs")
    if content:
        m = re.search(r'elixir:\s*"([^"]+)"', content)
        if m:
            version = _parse_version_bound(m.group(1))
            if version:
                return version, "mix.exs"

    return None, None


def _map_elixir_image(version: Optional[str]) -> str:
    """Map Elixir version to Docker base image.

    For .tool-versions format "1.16.1-otp-26":
      elixir:1.16.1-erlang-26-debian-bookworm-slim

    For plain version:
      elixir:{version}-slim
    """
    if not version:
        return "elixir:1.16-slim"

    # Check if OTP version is embedded (from .tool-versions)
    m = re.match(r"(\d+\.\d+(?:\.\d+)?)-otp-(\d+)", version)
    if m:
        elixir_ver = m.group(1)
        otp_ver = m.group(2)
        return f"elixir:{elixir_ver}-erlang-{otp_ver}-debian-bookworm-slim"

    mm = _major_minor(version)
    return f"elixir:{mm}-slim"


# ---------------------------------------------------------------------------
# Swift
# ---------------------------------------------------------------------------

def _detect_swift_version(repo_path: Path) -> Tuple[Optional[str], Optional[str]]:
    """Detect Swift version from project metadata.

    Priority:
    1. Package.swift line 1 -> // swift-tools-version:5.9
    2. .swift-version
    """
    # 1. Package.swift
    content = _read_file_safe(repo_path / "Package.swift")
    if content:
        first_line = content.splitlines()[0] if content.strip() else ""
        m = re.search(r'swift-tools-version:\s*(\d+\.\d+(?:\.\d+)?)', first_line)
        if m:
            return m.group(1), "Package.swift"

    # 2. .swift-version
    content = _read_file_safe(repo_path / ".swift-version")
    if content:
        version = content.strip().splitlines()[0].strip()
        m = re.match(r"(\d+\.\d+(?:\.\d+)?)", version)
        if m:
            return m.group(1), ".swift-version"

    return None, None


def _map_swift_image(version: Optional[str]) -> str:
    """Map Swift version to Docker base image.

    swift:{version}-bookworm
    """
    if not version:
        return "swift:5.10-bookworm"
    mm = _major_minor(version)
    return f"swift:{mm}-bookworm"


# ---------------------------------------------------------------------------
# Scala
# ---------------------------------------------------------------------------

def _detect_scala_version(repo_path: Path) -> Tuple[Optional[str], Optional[str]]:
    """Detect Scala version (and JDK version) from project metadata.

    Priority for Scala version:
    1. build.sbt -> scalaVersion := "2.13.12"
    2. project/build.properties -> sbt.version (sbt version, not Scala)

    For base image, we need JDK version — delegate to Java detector.
    Returns the Scala version for metadata, but base image uses JDK version.
    """
    # 1. build.sbt
    content = _read_file_safe(repo_path / "build.sbt")
    if content:
        m = re.search(r'scalaVersion\s*:=\s*"([^"]+)"', content)
        if m:
            return m.group(1), "build.sbt"

    return None, None


def _map_scala_image(version: Optional[str]) -> str:
    """Map Scala to Docker base image.

    Scala runs on JVM, so we use eclipse-temurin. The actual Scala/sbt
    installation happens in the Dockerfile install commands.
    """
    # For Scala, we use JDK base image. Default to JDK 21.
    return "eclipse-temurin:21-jdk-jammy"


# ---------------------------------------------------------------------------
# Kotlin
# ---------------------------------------------------------------------------

def _detect_kotlin_version(repo_path: Path) -> Tuple[Optional[str], Optional[str]]:
    """Detect Kotlin/JDK version. Kotlin runs on JVM, so we need JDK version.

    Delegates to Java detector since Kotlin uses the same JDK.
    """
    return _detect_java_version(repo_path)


def _map_kotlin_image(version: Optional[str]) -> str:
    """Map Kotlin to Docker base image. Same as Java."""
    return _map_java_image(version)


# ---------------------------------------------------------------------------
# Lean 4
# ---------------------------------------------------------------------------

def _detect_lean_version(repo_path: Path) -> Tuple[Optional[str], Optional[str]]:
    """Detect Lean 4 version from project metadata.

    Priority:
    1. lean-toolchain (e.g., "leanprover/lean4:v4.8.0")
    2. lakefile.lean (look for leanVersion)
    """
    content = _read_file_safe(repo_path / "lean-toolchain")
    if content:
        # Format: "leanprover/lean4:v4.8.0" or just "v4.8.0" or "leanprover/lean4:stable"
        line = content.strip().splitlines()[0].strip()
        m = re.search(r"v?(\d+\.\d+\.\d+)", line)
        if m:
            return m.group(1), "lean-toolchain"
        if "stable" in line:
            return "stable", "lean-toolchain"

    content = _read_file_safe(repo_path / "lakefile.lean")
    if content:
        m = re.search(r'leanVersion\s*:?=?\s*"v?(\d+\.\d+\.\d+)"', content)
        if m:
            return m.group(1), "lakefile.lean"

    return None, None


def _map_lean_image(version: Optional[str]) -> str:
    """Lean 4 uses the official ghcr.io image."""
    if not version or version == "stable":
        return "ghcr.io/leanprover/lean4:stable"
    return f"ghcr.io/leanprover/lean4:v{version}"


# ---------------------------------------------------------------------------
# Dispatcher tables
# ---------------------------------------------------------------------------

_DETECTORS: Dict[str, callable] = {
    "python": _detect_python_version,
    "java": _detect_java_version,
    "kotlin": _detect_kotlin_version,
    "javascript": _detect_node_version,
    "typescript": _detect_node_version,
    "node": _detect_node_version,
    "rust": _detect_rust_version,
    "go": _detect_go_version,
    "ruby": _detect_ruby_version,
    "csharp": _detect_dotnet_version,
    "c#": _detect_dotnet_version,
    "cs": _detect_dotnet_version,
    "php": _detect_php_version,
    "elixir": _detect_elixir_version,
    "swift": _detect_swift_version,
    "scala": _detect_scala_version,
    "lean": _detect_lean_version,
}

_IMAGE_MAPPERS: Dict[str, callable] = {
    "python": _map_python_image,
    "java": _map_java_image,
    "kotlin": _map_kotlin_image,
    "javascript": _map_node_image,
    "typescript": _map_node_image,
    "node": _map_node_image,
    "rust": _map_rust_image,
    "go": _map_go_image,
    "ruby": _map_ruby_image,
    "csharp": _map_dotnet_image,
    "c#": _map_dotnet_image,
    "cs": _map_dotnet_image,
    "php": _map_php_image,
    "elixir": _map_elixir_image,
    "swift": _map_swift_image,
    "scala": _map_scala_image,
    "lean": _map_lean_image,
}

_FALLBACK_IMAGES: Dict[str, str] = {
    "python": "python:3.11-slim-bookworm",
    "java": "eclipse-temurin:21-jdk-jammy",
    "kotlin": "eclipse-temurin:21-jdk-jammy",
    "javascript": "node:20-slim",
    "typescript": "node:20-slim",
    "node": "node:20-slim",
    "rust": "rust:1.78-slim-bookworm",
    "go": "golang:1.22-bookworm",
    "ruby": "ruby:3.3-slim-bookworm",
    "csharp": "mcr.microsoft.com/dotnet/sdk:8.0",
    "c#": "mcr.microsoft.com/dotnet/sdk:8.0",
    "cs": "mcr.microsoft.com/dotnet/sdk:8.0",
    "php": "php:8.3-cli-bookworm",
    "elixir": "elixir:1.16-slim",
    "swift": "swift:5.10-bookworm",
    "scala": "eclipse-temurin:21-jdk-jammy",
    "lean": "ghcr.io/leanprover/lean4:stable",
    "cpp": "gcc:13",
    "c": "gcc:13",
    "c++": "gcc:13",
}
