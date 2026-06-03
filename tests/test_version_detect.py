"""Tests for bondo/utils/version_detect.py — runtime version detection and
Docker base image mapping for all supported languages."""

import json
import tempfile
import unittest
from pathlib import Path

from bondo.utils.version_detect import (
    _major,
    _major_minor,
    _parse_version_bound,
    _pick_highest_version,
    detect_runtime_version,
    map_version_to_base_image,
)


# ---------------------------------------------------------------------------
# Helper utilities
# ---------------------------------------------------------------------------

class TestParseVersionBound(unittest.TestCase):
    def test_gte(self):
        self.assertEqual(_parse_version_bound(">=3.9"), "3.9")

    def test_gte_with_upper(self):
        self.assertEqual(_parse_version_bound(">=3.9,<3.12"), "3.9")

    def test_tilde(self):
        self.assertEqual(_parse_version_bound("~>3.2"), "3.2")

    def test_caret(self):
        self.assertEqual(_parse_version_bound("^8.2"), "8.2")

    def test_exact(self):
        self.assertEqual(_parse_version_bound("3.11.5"), "3.11.5")

    def test_wildcard(self):
        self.assertEqual(_parse_version_bound("==3.11.*"), "3.11")

    def test_bare(self):
        self.assertEqual(_parse_version_bound("3.9"), "3.9")


class TestPickHighestVersion(unittest.TestCase):
    def test_simple(self):
        self.assertEqual(_pick_highest_version(["3.9", "3.11", "3.10"]), "3.11")

    def test_with_patch(self):
        self.assertEqual(_pick_highest_version(["3.9.1", "3.9.18", "3.9.2"]), "3.9.18")

    def test_major_versions(self):
        self.assertEqual(_pick_highest_version(["11", "17", "8", "21"]), "21")

    def test_single(self):
        self.assertEqual(_pick_highest_version(["3.11"]), "3.11")


class TestMajorMinor(unittest.TestCase):
    def test_three_part(self):
        self.assertEqual(_major_minor("3.11.5"), "3.11")

    def test_two_part(self):
        self.assertEqual(_major_minor("3.11"), "3.11")

    def test_one_part(self):
        self.assertEqual(_major("21"), "21")


# ---------------------------------------------------------------------------
# Python
# ---------------------------------------------------------------------------

class TestDetectPythonVersion(unittest.TestCase):
    def test_python_version_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".python-version").write_text("3.12.1\n")
            version, source = detect_runtime_version(Path(tmp), "python")
            self.assertEqual(version, "3.12.1")
            self.assertEqual(source, ".python-version")

    def test_pyproject_requires_python(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pyproject.toml").write_text(
                '[project]\nname = "x"\nrequires-python = ">=3.9"\n'
            )
            version, source = detect_runtime_version(Path(tmp), "python")
            self.assertEqual(version, "3.9")
            self.assertEqual(source, "pyproject.toml")

    def test_pyproject_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pyproject.toml").write_text(
                '[project]\nrequires-python = ">=3.10,<3.13"\n'
            )
            version, _ = detect_runtime_version(Path(tmp), "python")
            self.assertEqual(version, "3.10")

    def test_setup_cfg(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "setup.cfg").write_text(
                "[options]\npython_requires = >=3.8\n"
            )
            version, source = detect_runtime_version(Path(tmp), "python")
            self.assertEqual(version, "3.8")
            self.assertEqual(source, "setup.cfg")

    def test_pipfile(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Pipfile").write_text(
                '[requires]\npython_version = "3.11"\n'
            )
            version, source = detect_runtime_version(Path(tmp), "python")
            self.assertEqual(version, "3.11")
            self.assertEqual(source, "Pipfile")

    def test_runtime_txt(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "runtime.txt").write_text("python-3.9.18\n")
            version, source = detect_runtime_version(Path(tmp), "python")
            self.assertEqual(version, "3.9.18")
            self.assertEqual(source, "runtime.txt")

    def test_tool_versions(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".tool-versions").write_text("python 3.11.7\nnodejs 20.11.0\n")
            version, source = detect_runtime_version(Path(tmp), "python")
            self.assertEqual(version, "3.11.7")
            self.assertEqual(source, ".tool-versions")

    def test_ci_yaml(self):
        with tempfile.TemporaryDirectory() as tmp:
            wf = Path(tmp) / ".github" / "workflows"
            wf.mkdir(parents=True)
            (wf / "ci.yml").write_text(
                "jobs:\n  test:\n    steps:\n"
                "      - uses: actions/setup-python@v4\n"
                "        with:\n"
                "          python-version: '3.11'\n"
            )
            version, source = detect_runtime_version(Path(tmp), "python")
            self.assertEqual(version, "3.11")
            self.assertEqual(source, "ci-yaml")

    def test_priority_order(self):
        """'.python-version' should take priority over pyproject.toml."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".python-version").write_text("3.12\n")
            (Path(tmp) / "pyproject.toml").write_text(
                '[project]\nrequires-python = ">=3.9"\n'
            )
            version, source = detect_runtime_version(Path(tmp), "python")
            self.assertEqual(version, "3.12")
            self.assertEqual(source, ".python-version")

    def test_no_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            version, source = detect_runtime_version(Path(tmp), "python")
            self.assertIsNone(version)
            self.assertIsNone(source)


class TestMapPythonImage(unittest.TestCase):
    def test_with_version(self):
        self.assertEqual(map_version_to_base_image("python", "3.11"), "docker.io/library/python:3.11-slim-bookworm")

    def test_with_patch_version(self):
        self.assertEqual(map_version_to_base_image("python", "3.9.18"), "docker.io/library/python:3.9-slim-bookworm")

    def test_no_version(self):
        self.assertEqual(map_version_to_base_image("python", None), "docker.io/library/python:3.11-slim-bookworm")


# ---------------------------------------------------------------------------
# Java
# ---------------------------------------------------------------------------

class TestDetectJavaVersion(unittest.TestCase):
    def test_gradle_jvm_toolchain(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.gradle.kts").write_text(
                'kotlin {\n    jvmToolchain(17)\n}\n'
            )
            version, source = detect_runtime_version(Path(tmp), "java")
            self.assertEqual(version, "17")
            self.assertEqual(source, "build.gradle.kts")

    def test_gradle_source_compat_enum(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.gradle").write_text(
                "sourceCompatibility = JavaVersion.VERSION_11\n"
            )
            version, _ = detect_runtime_version(Path(tmp), "java")
            self.assertEqual(version, "11")

    def test_gradle_source_compat_string(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.gradle").write_text(
                "sourceCompatibility = '17'\n"
            )
            version, _ = detect_runtime_version(Path(tmp), "java")
            self.assertEqual(version, "17")

    def test_gradle_properties(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "gradle.properties").write_text("javaVersion=21\n")
            version, source = detect_runtime_version(Path(tmp), "java")
            self.assertEqual(version, "21")
            self.assertEqual(source, "gradle.properties")

    def test_pom_compiler_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pom.xml").write_text(
                "<project>\n"
                "  <properties>\n"
                "    <maven.compiler.source>17</maven.compiler.source>\n"
                "  </properties>\n"
                "</project>\n"
            )
            version, source = detect_runtime_version(Path(tmp), "java")
            self.assertEqual(version, "17")
            self.assertEqual(source, "pom.xml")

    def test_pom_java_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pom.xml").write_text(
                "<project>\n"
                "  <properties>\n"
                "    <java.version>11</java.version>\n"
                "  </properties>\n"
                "</project>\n"
            )
            version, _ = detect_runtime_version(Path(tmp), "java")
            self.assertEqual(version, "11")

    def test_pom_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pom.xml").write_text(
                "<project>\n"
                "  <properties>\n"
                "    <release>21</release>\n"
                "  </properties>\n"
                "</project>\n"
            )
            version, _ = detect_runtime_version(Path(tmp), "java")
            self.assertEqual(version, "21")

    def test_tool_versions_temurin(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".tool-versions").write_text("java temurin-17.0.10+7\n")
            version, source = detect_runtime_version(Path(tmp), "java")
            self.assertEqual(version, "17")
            self.assertEqual(source, ".tool-versions")

    def test_no_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            version, _ = detect_runtime_version(Path(tmp), "java")
            self.assertIsNone(version)


class TestMapJavaImage(unittest.TestCase):
    def test_with_version(self):
        self.assertEqual(map_version_to_base_image("java", "17"), "docker.io/library/eclipse-temurin:17-jdk-jammy")

    def test_no_version(self):
        self.assertEqual(map_version_to_base_image("java", None), "docker.io/library/eclipse-temurin:21-jdk-jammy")


# ---------------------------------------------------------------------------
# Node.js
# ---------------------------------------------------------------------------

class TestDetectNodeVersion(unittest.TestCase):
    def test_nvmrc(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".nvmrc").write_text("18.17.0\n")
            version, source = detect_runtime_version(Path(tmp), "javascript")
            self.assertEqual(version, "18.17.0")
            self.assertEqual(source, ".nvmrc")

    def test_nvmrc_with_v(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".nvmrc").write_text("v20\n")
            version, _ = detect_runtime_version(Path(tmp), "javascript")
            self.assertEqual(version, "20")

    def test_node_version_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".node-version").write_text("20.11.0\n")
            version, source = detect_runtime_version(Path(tmp), "javascript")
            self.assertEqual(version, "20.11.0")
            self.assertEqual(source, ".node-version")

    def test_package_json_engines(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "package.json").write_text(json.dumps({
                "name": "test",
                "engines": {"node": ">=18"}
            }))
            version, source = detect_runtime_version(Path(tmp), "javascript")
            self.assertEqual(version, "18")
            self.assertEqual(source, "package.json")

    def test_tool_versions(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".tool-versions").write_text("nodejs 20.11.0\n")
            version, source = detect_runtime_version(Path(tmp), "javascript")
            self.assertEqual(version, "20.11.0")
            self.assertEqual(source, ".tool-versions")

    def test_typescript_alias(self):
        """typescript should use the same node detector."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".nvmrc").write_text("20\n")
            version, _ = detect_runtime_version(Path(tmp), "typescript")
            self.assertEqual(version, "20")


class TestMapNodeImage(unittest.TestCase):
    def test_with_version(self):
        self.assertEqual(map_version_to_base_image("javascript", "20.11.0"), "docker.io/library/node:20-slim")

    def test_with_major_only(self):
        self.assertEqual(map_version_to_base_image("javascript", "18"), "docker.io/library/node:18-slim")

    def test_no_version(self):
        self.assertEqual(map_version_to_base_image("javascript", None), "docker.io/library/node:20-slim")


# ---------------------------------------------------------------------------
# Rust
# ---------------------------------------------------------------------------

class TestDetectRustVersion(unittest.TestCase):
    def test_rust_toolchain_toml(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "rust-toolchain.toml").write_text(
                '[toolchain]\nchannel = "1.78"\n'
            )
            version, source = detect_runtime_version(Path(tmp), "rust")
            self.assertEqual(version, "1.78")
            self.assertEqual(source, "rust-toolchain.toml")

    def test_rust_toolchain_nightly(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "rust-toolchain.toml").write_text(
                '[toolchain]\nchannel = "nightly-2024-03-15"\n'
            )
            version, source = detect_runtime_version(Path(tmp), "rust")
            self.assertEqual(version, "nightly-2024-03-15")
            self.assertEqual(source, "rust-toolchain.toml")

    def test_rust_toolchain_plain(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "rust-toolchain").write_text("1.75.0\n")
            version, source = detect_runtime_version(Path(tmp), "rust")
            self.assertEqual(version, "1.75.0")
            self.assertEqual(source, "rust-toolchain")

    def test_cargo_toml_msrv(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Cargo.toml").write_text(
                '[package]\nname = "x"\nrust-version = "1.70"\n'
            )
            version, source = detect_runtime_version(Path(tmp), "rust")
            self.assertEqual(version, "1.70")
            self.assertEqual(source, "Cargo.toml")


class TestMapRustImage(unittest.TestCase):
    def test_stable(self):
        self.assertEqual(map_version_to_base_image("rust", "1.78"), "docker.io/library/rust:1.78-slim-bookworm")

    def test_nightly(self):
        self.assertEqual(map_version_to_base_image("rust", "nightly-2024-03-15"), "docker.io/library/rust:latest")

    def test_no_version(self):
        self.assertEqual(map_version_to_base_image("rust", None), "docker.io/library/rust:1.78-slim-bookworm")


# ---------------------------------------------------------------------------
# Go
# ---------------------------------------------------------------------------

class TestDetectGoVersion(unittest.TestCase):
    def test_go_mod(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "go.mod").write_text("module example.com/foo\n\ngo 1.22\n")
            version, source = detect_runtime_version(Path(tmp), "go")
            self.assertEqual(version, "1.22")
            self.assertEqual(source, "go.mod")

    def test_go_mod_with_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "go.mod").write_text("module example.com/foo\n\ngo 1.21.5\n")
            version, _ = detect_runtime_version(Path(tmp), "go")
            self.assertEqual(version, "1.21.5")

    def test_go_version_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".go-version").write_text("1.22.1\n")
            version, source = detect_runtime_version(Path(tmp), "go")
            self.assertEqual(version, "1.22.1")
            self.assertEqual(source, ".go-version")

    def test_tool_versions(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".tool-versions").write_text("golang 1.22.1\n")
            version, source = detect_runtime_version(Path(tmp), "go")
            self.assertEqual(version, "1.22.1")
            self.assertEqual(source, ".tool-versions")


class TestMapGoImage(unittest.TestCase):
    def test_with_version(self):
        self.assertEqual(map_version_to_base_image("go", "1.22"), "docker.io/library/golang:1.22-bookworm")

    def test_with_patch(self):
        self.assertEqual(map_version_to_base_image("go", "1.21.5"), "docker.io/library/golang:1.21-bookworm")

    def test_no_version(self):
        self.assertEqual(map_version_to_base_image("go", None), "docker.io/library/golang:1.22-bookworm")


# ---------------------------------------------------------------------------
# Ruby
# ---------------------------------------------------------------------------

class TestDetectRubyVersion(unittest.TestCase):
    def test_ruby_version_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".ruby-version").write_text("3.2.2\n")
            version, source = detect_runtime_version(Path(tmp), "ruby")
            self.assertEqual(version, "3.2.2")
            self.assertEqual(source, ".ruby-version")

    def test_gemfile_exact(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Gemfile").write_text(
                'source "https://rubygems.org"\nruby "3.2.2"\n'
            )
            version, source = detect_runtime_version(Path(tmp), "ruby")
            self.assertEqual(version, "3.2.2")
            self.assertEqual(source, "Gemfile")

    def test_gemfile_pessimistic(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Gemfile").write_text(
                'source "https://rubygems.org"\nruby "~> 3.2"\n'
            )
            version, source = detect_runtime_version(Path(tmp), "ruby")
            self.assertEqual(version, "3.2")
            self.assertEqual(source, "Gemfile")

    def test_tool_versions(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".tool-versions").write_text("ruby 3.2.2\n")
            version, source = detect_runtime_version(Path(tmp), "ruby")
            self.assertEqual(version, "3.2.2")
            self.assertEqual(source, ".tool-versions")


class TestMapRubyImage(unittest.TestCase):
    def test_with_version(self):
        self.assertEqual(map_version_to_base_image("ruby", "3.2.2"), "docker.io/library/ruby:3.2-slim-bookworm")

    def test_no_version(self):
        self.assertEqual(map_version_to_base_image("ruby", None), "docker.io/library/ruby:3.3-slim-bookworm")


# ---------------------------------------------------------------------------
# C# / .NET
# ---------------------------------------------------------------------------

class TestDetectDotnetVersion(unittest.TestCase):
    def test_global_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "global.json").write_text(json.dumps({
                "sdk": {"version": "8.0.201"}
            }))
            version, source = detect_runtime_version(Path(tmp), "csharp")
            self.assertEqual(version, "8")
            self.assertEqual(source, "global.json")

    def test_csproj(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "App.csproj").write_text(
                '<Project Sdk="Microsoft.NET.Sdk">\n'
                '  <PropertyGroup>\n'
                '    <TargetFramework>net8.0</TargetFramework>\n'
                '  </PropertyGroup>\n'
                '</Project>\n'
            )
            version, source = detect_runtime_version(Path(tmp), "csharp")
            self.assertEqual(version, "8")
            self.assertEqual(source, "App.csproj")

    def test_csproj_multi_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "App.csproj").write_text(
                '<Project Sdk="Microsoft.NET.Sdk">\n'
                '  <PropertyGroup>\n'
                '    <TargetFrameworks>net7.0;net8.0</TargetFrameworks>\n'
                '  </PropertyGroup>\n'
                '</Project>\n'
            )
            version, _ = detect_runtime_version(Path(tmp), "csharp")
            self.assertEqual(version, "8")

    def test_no_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            version, _ = detect_runtime_version(Path(tmp), "csharp")
            self.assertIsNone(version)


class TestMapDotnetImage(unittest.TestCase):
    def test_with_version(self):
        self.assertEqual(map_version_to_base_image("csharp", "8"), "mcr.microsoft.com/dotnet/sdk:8.0")

    def test_no_version(self):
        self.assertEqual(map_version_to_base_image("csharp", None), "mcr.microsoft.com/dotnet/sdk:8.0")


# ---------------------------------------------------------------------------
# PHP
# ---------------------------------------------------------------------------

class TestDetectPhpVersion(unittest.TestCase):
    def test_composer_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "composer.json").write_text(json.dumps({
                "require": {"php": "^8.2"}
            }))
            version, source = detect_runtime_version(Path(tmp), "php")
            self.assertEqual(version, "8.2")
            self.assertEqual(source, "composer.json")

    def test_php_version_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".php-version").write_text("8.1.25\n")
            version, source = detect_runtime_version(Path(tmp), "php")
            self.assertEqual(version, "8.1.25")
            self.assertEqual(source, ".php-version")


class TestMapPhpImage(unittest.TestCase):
    def test_with_version(self):
        self.assertEqual(map_version_to_base_image("php", "8.2"), "docker.io/library/php:8.2-cli-bookworm")

    def test_no_version(self):
        self.assertEqual(map_version_to_base_image("php", None), "docker.io/library/php:8.3-cli-bookworm")


# ---------------------------------------------------------------------------
# Elixir
# ---------------------------------------------------------------------------

class TestDetectElixirVersion(unittest.TestCase):
    def test_tool_versions_with_otp(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".tool-versions").write_text(
                "elixir 1.16.1-otp-26\nerlang 26.2.2\n"
            )
            version, source = detect_runtime_version(Path(tmp), "elixir")
            self.assertEqual(version, "1.16.1-otp-26")
            self.assertEqual(source, ".tool-versions")

    def test_mix_exs(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "mix.exs").write_text(
                'defmodule MyApp.MixProject do\n'
                '  def project do\n'
                '    [elixir: "~> 1.15"]\n'
                '  end\n'
                'end\n'
            )
            version, source = detect_runtime_version(Path(tmp), "elixir")
            self.assertEqual(version, "1.15")
            self.assertEqual(source, "mix.exs")


class TestMapElixirImage(unittest.TestCase):
    def test_with_otp(self):
        self.assertEqual(
            map_version_to_base_image("elixir", "1.16.1-otp-26"),
            "docker.io/library/elixir:1.16.1-erlang-26-debian-bookworm-slim"
        )

    def test_plain_version(self):
        self.assertEqual(
            map_version_to_base_image("elixir", "1.15"),
            "docker.io/library/elixir:1.15-slim"
        )

    def test_no_version(self):
        self.assertEqual(map_version_to_base_image("elixir", None), "docker.io/library/elixir:1.16-slim")


# ---------------------------------------------------------------------------
# Swift
# ---------------------------------------------------------------------------

class TestDetectSwiftVersion(unittest.TestCase):
    def test_package_swift(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Package.swift").write_text(
                "// swift-tools-version:5.9\n"
                "import PackageDescription\n"
            )
            version, source = detect_runtime_version(Path(tmp), "swift")
            self.assertEqual(version, "5.9")
            self.assertEqual(source, "Package.swift")

    def test_swift_version_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".swift-version").write_text("5.10\n")
            version, source = detect_runtime_version(Path(tmp), "swift")
            self.assertEqual(version, "5.10")
            self.assertEqual(source, ".swift-version")


class TestMapSwiftImage(unittest.TestCase):
    def test_with_version(self):
        self.assertEqual(map_version_to_base_image("swift", "5.9"), "docker.io/library/swift:5.9-bookworm")

    def test_no_version(self):
        self.assertEqual(map_version_to_base_image("swift", None), "docker.io/library/swift:5.10-bookworm")


# ---------------------------------------------------------------------------
# Scala
# ---------------------------------------------------------------------------

class TestDetectScalaVersion(unittest.TestCase):
    def test_build_sbt(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.sbt").write_text(
                'name := "myapp"\n'
                'scalaVersion := "2.13.12"\n'
            )
            version, source = detect_runtime_version(Path(tmp), "scala")
            self.assertEqual(version, "2.13.12")
            self.assertEqual(source, "build.sbt")


class TestMapScalaImage(unittest.TestCase):
    def test_always_jdk(self):
        """Scala base image is always JDK-based."""
        self.assertEqual(
            map_version_to_base_image("scala", "2.13.12"),
            "docker.io/library/eclipse-temurin:21-jdk-jammy"
        )


# ---------------------------------------------------------------------------
# Kotlin (delegates to Java)
# ---------------------------------------------------------------------------

class TestDetectKotlinVersion(unittest.TestCase):
    def test_gradle_kts_toolchain(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.gradle.kts").write_text(
                'kotlin {\n    jvmToolchain(17)\n}\n'
            )
            version, source = detect_runtime_version(Path(tmp), "kotlin")
            self.assertEqual(version, "17")
            self.assertEqual(source, "build.gradle.kts")


# ---------------------------------------------------------------------------
# Unknown / unsupported language
# ---------------------------------------------------------------------------

class TestUnsupportedLanguage(unittest.TestCase):
    def test_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            version, source = detect_runtime_version(Path(tmp), "brainfuck")
            self.assertIsNone(version)
            self.assertIsNone(source)

    def test_fallback_image(self):
        self.assertEqual(map_version_to_base_image("brainfuck", None), "docker.io/library/debian:bookworm-slim")

    def test_cpp_fallback(self):
        self.assertEqual(map_version_to_base_image("cpp", None), "docker.io/library/gcc:13")


# ---------------------------------------------------------------------------
# Integration: version flows to base image correctly
# ---------------------------------------------------------------------------

class TestEndToEnd(unittest.TestCase):
    def test_python_version_to_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".python-version").write_text("3.12\n")
            version, _ = detect_runtime_version(Path(tmp), "python")
            image = map_version_to_base_image("python", version)
            self.assertEqual(image, "docker.io/library/python:3.12-slim-bookworm")

    def test_java_version_to_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pom.xml").write_text(
                "<project><properties>"
                "<maven.compiler.source>17</maven.compiler.source>"
                "</properties></project>"
            )
            version, _ = detect_runtime_version(Path(tmp), "java")
            image = map_version_to_base_image("java", version)
            self.assertEqual(image, "docker.io/library/eclipse-temurin:17-jdk-jammy")

    def test_node_version_to_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".nvmrc").write_text("18\n")
            version, _ = detect_runtime_version(Path(tmp), "javascript")
            image = map_version_to_base_image("javascript", version)
            self.assertEqual(image, "docker.io/library/node:18-slim")


# ---------------------------------------------------------------------------
# Lean
# ---------------------------------------------------------------------------

class TestDetectLeanVersion(unittest.TestCase):
    def test_lean_toolchain(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "lean-toolchain").write_text("leanprover/lean4:v4.8.0\n")
            version, source = detect_runtime_version(Path(tmp), "lean")
            self.assertEqual(version, "4.8.0")
            self.assertEqual(source, "lean-toolchain")

    def test_lean_toolchain_stable(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "lean-toolchain").write_text("leanprover/lean4:stable\n")
            version, source = detect_runtime_version(Path(tmp), "lean")
            self.assertEqual(version, "stable")

    def test_no_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            version, source = detect_runtime_version(Path(tmp), "lean")
            self.assertIsNone(version)


class TestMapLeanImage(unittest.TestCase):
    def test_with_version(self):
        result = map_version_to_base_image("lean", "4.8.0")
        self.assertEqual(result, "ghcr.io/leanprover/lean4:v4.8.0")

    def test_stable(self):
        result = map_version_to_base_image("lean", "stable")
        self.assertEqual(result, "ghcr.io/leanprover/lean4:stable")

    def test_no_version(self):
        result = map_version_to_base_image("lean", "")
        self.assertIn("lean4", result)

    def test_ghcr_not_double_prefixed(self):
        """ghcr.io images should NOT get docker.io/library prefix."""
        result = map_version_to_base_image("lean", "4.8.0")
        self.assertNotIn("docker.io/library", result)
        self.assertTrue(result.startswith("ghcr.io/"))


if __name__ == "__main__":
    unittest.main()
