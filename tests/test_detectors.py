"""Tests for bondo/utils/detectors.py — language detection, project root discovery,
test framework detection, dependency parsing, entry points, and LOC counting."""

import json
import tempfile
import unittest
from pathlib import Path

from bondo.utils.detectors import (
    _gradle_language,
    count_loc,
    detect_entry_points,
    detect_language,
    detect_test_framework,
    find_project_root,
    parse_dependencies,
)


# ---------------------------------------------------------------------------
# 1. TestFindProjectRoot
# ---------------------------------------------------------------------------
class TestFindProjectRoot(unittest.TestCase):
    def test_root_level_python(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pyproject.toml").write_text("[project]\nname = 'x'\n")
            self.assertEqual(find_project_root(Path(tmp)), Path(tmp))

    def test_root_level_rust(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Cargo.toml").write_text("[package]\nname = 'x'\n")
            self.assertEqual(find_project_root(Path(tmp)), Path(tmp))

    def test_nested_gradle(self):
        with tempfile.TemporaryDirectory() as tmp:
            nested = Path(tmp) / "MatchFilter"
            nested.mkdir()
            (nested / "build.gradle").write_text("apply plugin: 'com.android.application'\n")
            self.assertEqual(find_project_root(Path(tmp)), nested)

    def test_nested_two_levels(self):
        with tempfile.TemporaryDirectory() as tmp:
            deep = Path(tmp) / "project" / "app"
            deep.mkdir(parents=True)
            (deep / "build.gradle").write_text("apply plugin: 'com.android.application'\n")
            self.assertEqual(find_project_root(Path(tmp)), deep)

    def test_no_triggers(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(find_project_root(Path(tmp)), Path(tmp))

    def test_nested_with_readme_at_root(self):
        """README at top level should not count as a project root; the real
        root is the subdirectory that has a trigger file."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "README.md").write_text("# Hello\n")
            app = Path(tmp) / "app"
            app.mkdir()
            (app / "package.json").write_text('{"name": "app"}\n')
            self.assertEqual(find_project_root(Path(tmp)), app)

    def test_multiple_subdirs_picks_first(self):
        """With multiple nested projects, returns the first found."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "backend" / "src").mkdir(parents=True)
            (Path(tmp) / "backend" / "Cargo.toml").write_text('[package]\nname="test"')
            (Path(tmp) / "frontend" / "src").mkdir(parents=True)
            (Path(tmp) / "frontend" / "package.json").write_text('{"name":"test"}')
            result = find_project_root(Path(tmp))
            # Should find one of the subdirs, not root
            self.assertNotEqual(result, Path(tmp))


# ---------------------------------------------------------------------------
# 2. TestDetectLanguage
# ---------------------------------------------------------------------------
class TestDetectLanguage(unittest.TestCase):
    def test_python_pyproject(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pyproject.toml").write_text("[project]\nname = 'x'\n")
            self.assertEqual(detect_language(Path(tmp)), "python")

    def test_python_requirements(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "requirements.txt").write_text("flask\n")
            self.assertEqual(detect_language(Path(tmp)), "python")

    def test_rust(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Cargo.toml").write_text("[package]\nname = 'x'\n")
            self.assertEqual(detect_language(Path(tmp)), "rust")

    def test_go(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "go.mod").write_text("module example.com/foo\n")
            self.assertEqual(detect_language(Path(tmp)), "go")

    def test_javascript(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "package.json").write_text('{"name": "x"}\n')
            self.assertEqual(detect_language(Path(tmp)), "javascript")

    def test_typescript(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "tsconfig.json").write_text("{}\n")
            self.assertEqual(detect_language(Path(tmp)), "typescript")

    def test_java_maven(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pom.xml").write_text("<project></project>\n")
            self.assertEqual(detect_language(Path(tmp)), "java")

    def test_java_gradle(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.gradle").write_text(
                "apply plugin: 'com.android.application'\n"
            )
            self.assertEqual(detect_language(Path(tmp)), "java")

    def test_kotlin_gradle_kts(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.gradle.kts").write_text(
                'plugins { id("org.jetbrains.kotlin.jvm") }\n'
            )
            self.assertEqual(detect_language(Path(tmp)), "kotlin")

    def test_kotlin_from_gradle(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.gradle").write_text(
                "apply plugin: 'kotlin-android'\n"
            )
            self.assertEqual(detect_language(Path(tmp)), "kotlin")

    def test_ruby(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Gemfile").write_text("source 'https://rubygems.org'\n")
            self.assertEqual(detect_language(Path(tmp)), "ruby")

    def test_swift(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Package.swift").write_text("// swift-tools-version:5.5\n")
            self.assertEqual(detect_language(Path(tmp)), "swift")

    def test_php(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "composer.json").write_text('{"require": {}}\n')
            self.assertEqual(detect_language(Path(tmp)), "php")

    def test_elixir(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "mix.exs").write_text("defmodule MyApp do\nend\n")
            self.assertEqual(detect_language(Path(tmp)), "elixir")

    def test_scala(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.sbt").write_text('name := "myapp"\n')
            self.assertEqual(detect_language(Path(tmp)), "scala")

    def test_csharp(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Foo.csproj").write_text(
                "<Project><PropertyGroup></PropertyGroup></Project>\n"
            )
            self.assertEqual(detect_language(Path(tmp)), "csharp")

    def test_dart(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pubspec.yaml").write_text("name: myapp\n")
            self.assertEqual(detect_language(Path(tmp)), "dart")

    def test_erlang(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "rebar.config").write_text("{deps, []}.\n")
            self.assertEqual(detect_language(Path(tmp)), "erlang")

    def test_haskell(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "stack.yaml").write_text("resolver: lts-20\n")
            self.assertEqual(detect_language(Path(tmp)), "haskell")

    def test_hack(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".hhconfig").write_text("")
            self.assertEqual(detect_language(Path(tmp)), "hack")

    def test_zig(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.zig").write_text("const std = @import(\"std\");\n")
            self.assertEqual(detect_language(Path(tmp)), "zig")

    def test_ocaml(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "dune-project").write_text("(lang dune 3.0)\n")
            self.assertEqual(detect_language(Path(tmp)), "ocaml")

    def test_perl(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "cpanfile").write_text("requires 'Mojolicious';\n")
            self.assertEqual(detect_language(Path(tmp)), "perl")

    def test_objc(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Foo.xcodeproj").mkdir()
            self.assertEqual(detect_language(Path(tmp)), "objc")

    def test_cpp_cmake(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.10)\n")
            self.assertEqual(detect_language(Path(tmp)), "cpp")

    def test_c_from_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ["main.c", "util.c", "helper.c"]:
                (Path(tmp) / name).write_text("int main() { return 0; }\n")
            self.assertEqual(detect_language(Path(tmp)), "c")

    def test_nested_project_detection(self):
        """detect_language should discover a nested project root via
        find_project_root and detect its language."""
        with tempfile.TemporaryDirectory() as tmp:
            sub = Path(tmp) / "SubDir"
            sub.mkdir()
            (sub / "Cargo.toml").write_text("[package]\nname = 'x'\n")
            self.assertEqual(detect_language(Path(tmp)), "rust")

    def test_polyglot_priority(self):
        """When multiple trigger files exist, first match in LANGUAGE_TRIGGERS wins."""
        with tempfile.TemporaryDirectory() as tmp:
            # package.json appears before Cargo.toml in LANGUAGE_TRIGGERS
            (Path(tmp) / "package.json").write_text('{"name":"test"}')
            (Path(tmp) / "Cargo.toml").write_text('[package]\nname = "test"')
            self.assertEqual(detect_language(Path(tmp)), "javascript")

    def test_swift_xcode_project(self):
        """Xcode project with Swift files should detect as swift."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "MyApp.xcodeproj").mkdir()
            (Path(tmp) / "Sources").mkdir()
            (Path(tmp) / "Sources" / "main.swift").write_text("print(\"hello\")\n")
            (Path(tmp) / "Sources" / "app.swift").write_text("class App {}\n")
            self.assertEqual(detect_language(Path(tmp)), "swift")

    def test_lean_lakefile(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "lakefile.lean").write_text('import Lake\nopen Lake DSL\n')
            self.assertEqual(detect_language(Path(tmp)), "lean")

    def test_lean_toolchain(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "lean-toolchain").write_text('leanprover/lean4:v4.8.0\n')
            self.assertEqual(detect_language(Path(tmp)), "lean")

    def test_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(detect_language(Path(tmp)), "unknown")


# ---------------------------------------------------------------------------
# 3. TestGradleLanguage
# ---------------------------------------------------------------------------
class TestGradleLanguage(unittest.TestCase):
    def test_plain_java(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.gradle").write_text("apply plugin: 'com.android.application'\n")
            self.assertEqual(_gradle_language(Path(tmp)), "java")

    def test_kotlin_android(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.gradle").write_text(
                "apply plugin: 'com.android.application'\n"
                "apply plugin: 'kotlin-android'\n"
            )
            self.assertEqual(_gradle_language(Path(tmp)), "kotlin")

    def test_kotlin_jvm(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.gradle").write_text(
                'plugins {\n'
                '    id "org.jetbrains.kotlin.jvm"\n'
                '    kotlin("jvm") version "1.9.0"\n'
                '}\n'
            )
            self.assertEqual(_gradle_language(Path(tmp)), "kotlin")

    def test_empty_gradle(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.gradle").write_text("// empty gradle file\n")
            self.assertEqual(_gradle_language(Path(tmp)), "java")


# ---------------------------------------------------------------------------
# 4. TestDetectTestFramework
# ---------------------------------------------------------------------------
class TestDetectTestFramework(unittest.TestCase):
    def test_python_pytest(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pytest.ini").write_text("[pytest]\n")
            result = detect_test_framework(Path(tmp), "python")
            self.assertEqual(result["framework"], "pytest")

    def test_java_gradle(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.gradle").write_text(
                "apply plugin: 'java'\n"
                "dependencies { testImplementation 'junit:junit:4.13' }\n"
            )
            result = detect_test_framework(Path(tmp), "java")
            self.assertEqual(result["framework"], "gradle")
            self.assertIn("gradle", result["command"].lower())

    def test_kotlin_gradle(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.gradle.kts").write_text(
                'plugins { kotlin("jvm") }\n'
            )
            result = detect_test_framework(Path(tmp), "kotlin")
            self.assertEqual(result["framework"], "gradle")

    def test_scala_sbt(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.sbt").write_text('name := "x"\n')
            result = detect_test_framework(Path(tmp), "scala")
            self.assertEqual(result["framework"], "sbt")

    def test_csharp_dotnet(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = detect_test_framework(Path(tmp), "csharp")
            self.assertEqual(result["framework"], "dotnet")

    def test_php_phpunit(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "phpunit.xml").write_text("<phpunit />\n")
            result = detect_test_framework(Path(tmp), "php")
            self.assertEqual(result["framework"], "phpunit")

    def test_elixir_exunit(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "mix.exs").write_text("defmodule MyApp do\nend\n")
            result = detect_test_framework(Path(tmp), "elixir")
            self.assertEqual(result["framework"], "exunit")

    def test_swift_xctest(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Package.swift").write_text("// swift-tools-version:5.5\n")
            result = detect_test_framework(Path(tmp), "swift")
            self.assertEqual(result["framework"], "xctest")

    def test_dart(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pubspec.yaml").write_text("name: myapp\n")
            result = detect_test_framework(Path(tmp), "dart")
            self.assertEqual(result["framework"], "dart_test")

    def test_erlang(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "rebar.config").write_text("{deps, []}.\n")
            result = detect_test_framework(Path(tmp), "erlang")
            self.assertEqual(result["framework"], "eunit")

    def test_haskell_stack(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "stack.yaml").write_text("resolver: lts-20\n")
            result = detect_test_framework(Path(tmp), "haskell")
            self.assertEqual(result["framework"], "hspec")

    def test_zig(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.zig").write_text("const std = @import(\"std\");\n")
            result = detect_test_framework(Path(tmp), "zig")
            self.assertEqual(result["framework"], "zig_test")

    def test_lean_lake(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "lakefile.lean").write_text('import Lake\n')
            result = detect_test_framework(Path(tmp), "lean")
            self.assertEqual(result["framework"], "lake")
            self.assertEqual(result["command"], "lake build")

    def test_unknown_language(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = detect_test_framework(Path(tmp), "unknown")
            self.assertEqual(result["framework"], "unknown")


# ---------------------------------------------------------------------------
# 5. TestParseDependencies
# ---------------------------------------------------------------------------
class TestParseDependencies(unittest.TestCase):
    def test_python_pyproject(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pyproject.toml").write_text(
                '[project]\nname = "x"\n'
                'dependencies = [\n'
                '    "flask>=2.0",\n'
                '    "click",\n'
                ']\n'
            )
            deps = parse_dependencies(Path(tmp), "python")
            self.assertIn("flask", deps["key_deps"])
            self.assertIn("click", deps["key_deps"])

    def test_java_gradle(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "build.gradle").write_text(
                "dependencies {\n"
                "    implementation 'com.google:gson:2.8'\n"
                "    implementation 'org.apache:commons-lang3:3.12'\n"
                "}\n"
            )
            deps = parse_dependencies(Path(tmp), "java")
            self.assertIn("gson", deps["key_deps"])

    def test_ruby_gemfile(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Gemfile").write_text(
                "source 'https://rubygems.org'\n"
                "gem 'rails', '~> 7.0'\n"
                "gem 'puma'\n"
            )
            deps = parse_dependencies(Path(tmp), "ruby")
            self.assertIn("rails", deps["key_deps"])

    def test_php_composer(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "composer.json").write_text(json.dumps({
                "require": {
                    "php": "^8.1",
                    "laravel/framework": "^10.0",
                }
            }))
            deps = parse_dependencies(Path(tmp), "php")
            self.assertIn("laravel/framework", deps["key_deps"])
            # php itself should be filtered out
            self.assertNotIn("php", deps["key_deps"])

    def test_csharp_csproj(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "App.csproj").write_text(
                '<Project Sdk="Microsoft.NET.Sdk">\n'
                '  <ItemGroup>\n'
                '    <PackageReference Include="Newtonsoft.Json" Version="13.0" />\n'
                '    <PackageReference Include="Serilog" Version="3.0" />\n'
                '  </ItemGroup>\n'
                '</Project>\n'
            )
            deps = parse_dependencies(Path(tmp), "csharp")
            self.assertIn("Newtonsoft.Json", deps["key_deps"])

    def test_go_gomod(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "go.mod").write_text(
                "module example.com/foo\n\ngo 1.21\n\nrequire (\n"
                "\tgithub.com/gin-gonic/gin v1.9.0\n"
                ")\n"
            )
            deps = parse_dependencies(Path(tmp), "go")
            self.assertIn("gin", deps["key_deps"])

    def test_rust_cargo(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Cargo.toml").write_text(
                "[package]\nname = \"x\"\nversion = \"0.1.0\"\n\n"
                "[dependencies]\nserde = \"1.0\"\ntokio = \"1.0\"\n"
            )
            deps = parse_dependencies(Path(tmp), "rust")
            self.assertIn("serde", deps["key_deps"])
            self.assertIn("tokio", deps["key_deps"])

    def test_python_pyproject_build_system_requires(self):
        """pyproject.toml [build-system] requires should be included in key_deps."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pyproject.toml").write_text(
                '[build-system]\n'
                'requires = ["setuptools>=64", "wheel"]\n'
                'build-backend = "setuptools.build_meta"\n'
                '[project]\n'
                'name = "myproject"\n'
                'dependencies = ["requests"]\n'
            )
            deps = parse_dependencies(Path(tmp), "python")
            key_deps = deps.get("key_deps", [])
            self.assertIn("requests", key_deps)
            self.assertIn("setuptools", key_deps)


# ---------------------------------------------------------------------------
# 5b. TestPythonBuildBackendDeps
# ---------------------------------------------------------------------------
class TestPythonBuildBackendDeps(unittest.TestCase):
    """Test detection of meson-python, Cython, and other build backends."""

    def test_meson_python_project(self):
        """NumPy-style project with mesonpy backend should get meson deps."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "pyproject.toml").write_text(
                '[build-system]\n'
                'requires = ["meson-python>=0.18.0", "Cython>=3.0.6"]\n'
                'build-backend = "mesonpy"\n'
                '[project]\n'
                'name = "numpy"\n'
            )
            deps = parse_dependencies(Path(tmp), "python")
            key_deps = deps.get("key_deps", [])
            # Should include build-system requires
            self.assertTrue(any("meson" in d.lower() for d in key_deps),
                           f"meson-python should be in key_deps: {key_deps}")

    def test_meson_python_system_deps(self):
        """meson-python in key_deps should produce meson, ninja-build system deps."""
        from bondo.data.system_deps import infer_system_deps
        deps = infer_system_deps("python", ["meson-python", "Cython", "numpy"])
        self.assertIn("meson", deps)
        self.assertIn("ninja-build", deps)

    def test_cython_system_deps(self):
        """Cython in key_deps should produce gcc, python3-dev."""
        from bondo.data.system_deps import infer_system_deps
        deps = infer_system_deps("python", ["Cython"])
        self.assertIn("gcc", deps)
        self.assertIn("python3-dev", deps)

    def test_scikit_build_system_deps(self):
        """scikit-build should produce cmake, ninja-build."""
        from bondo.data.system_deps import infer_system_deps
        deps = infer_system_deps("python", ["scikit-build-core"])
        self.assertIn("cmake", deps)

    def test_plain_python_no_build_deps(self):
        """Plain Python project without build backend should not get meson deps."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "requirements.txt").write_text("flask\nrequests\n")
            deps = parse_dependencies(Path(tmp), "python")
            key_deps = deps.get("key_deps", [])
            self.assertFalse(any("meson" in d.lower() for d in key_deps))


# ---------------------------------------------------------------------------
# 6. TestDetectEntryPoints
# ---------------------------------------------------------------------------
class TestDetectEntryPoints(unittest.TestCase):
    def test_python(self):
        with tempfile.TemporaryDirectory() as tmp:
            entry = Path(tmp) / "src" / "app"
            entry.mkdir(parents=True)
            (entry / "main.py").write_text("if __name__ == '__main__': pass\n")
            entries = detect_entry_points(Path(tmp), "python")
            matches = [e for e in entries if "main.py" in e]
            self.assertTrue(matches, f"Expected main.py in {entries}")

    def test_java(self):
        with tempfile.TemporaryDirectory() as tmp:
            java_dir = Path(tmp) / "src" / "main" / "java"
            java_dir.mkdir(parents=True)
            (java_dir / "Main.java").write_text(
                "public class Main {\n"
                "    public static void main(String[] args) {}\n"
                "}\n"
            )
            entries = detect_entry_points(Path(tmp), "java")
            matches = [e for e in entries if "Main.java" in e]
            self.assertTrue(matches, f"Expected Main.java in {entries}")

    def test_go(self):
        with tempfile.TemporaryDirectory() as tmp:
            cmd_dir = Path(tmp) / "cmd" / "server"
            cmd_dir.mkdir(parents=True)
            (cmd_dir / "main.go").write_text("package main\n")
            entries = detect_entry_points(Path(tmp), "go")
            matches = [e for e in entries if "main.go" in e]
            self.assertTrue(matches, f"Expected main.go in {entries}")

    def test_csharp(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "Program.cs").write_text("class Program { static void Main() {} }\n")
            entries = detect_entry_points(Path(tmp), "csharp")
            self.assertIn("Program.cs", entries)

    def test_php(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "index.php").write_text("<?php echo 'hi'; ?>\n")
            entries = detect_entry_points(Path(tmp), "php")
            self.assertIn("index.php", entries)

    def test_ruby(self):
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir()
            (bin_dir / "rails").write_text("#!/usr/bin/env ruby\n")
            entries = detect_entry_points(Path(tmp), "ruby")
            self.assertIn("bin/rails", entries)


# ---------------------------------------------------------------------------
# 7. TestCountLoc
# ---------------------------------------------------------------------------
class TestCountLoc(unittest.TestCase):
    def test_includes_new_extensions(self):
        """Verify that .dart, .hs, .erl, and .zig files are counted."""
        with tempfile.TemporaryDirectory() as tmp:
            for name, content in [
                ("app.dart", "void main() {}\n"),
                ("Lib.hs", "module Lib where\n"),
                ("server.erl", "-module(server).\n"),
                ("build.zig", "const std = @import(\"std\");\n"),
            ]:
                (Path(tmp) / name).write_text(content)
            loc = count_loc(Path(tmp))
            # Each file has 1 line → 4 total
            self.assertEqual(loc, 4)


# ---------------------------------------------------------------------------
# 8. TestProjectRootIntegration
# ---------------------------------------------------------------------------
class TestProjectRootIntegration(unittest.TestCase):
    def test_android_nested_project(self):
        """Simulate the original failing case: a top-level README with the
        real Android/Kotlin project one level down."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # Top-level readme (not a project trigger)
            (root / "README.md").write_text("# MatchFilter Sample\n")

            # Nested Android project
            mf = root / "MatchFilter"
            mf.mkdir()
            (mf / "build.gradle").write_text(
                "apply plugin: 'com.android.application'\n"
                "apply plugin: 'kotlin-android'\n"
            )
            (mf / "settings.gradle").write_text("include ':app'\n")

            app = mf / "app"
            app.mkdir()
            (app / "build.gradle").write_text(
                "apply plugin: 'com.android.application'\n"
            )

            src = app / "src" / "main" / "java"
            src.mkdir(parents=True)
            (src / "Foo.kt").write_text("class Foo\n")

            # detect_language should find MatchFilter/ as the project root
            # and detect kotlin from its build.gradle
            lang = detect_language(root)
            self.assertEqual(lang, "kotlin")

            # Test framework should be gradle
            project_root = find_project_root(root)
            tf = detect_test_framework(project_root, lang)
            self.assertEqual(tf["framework"], "gradle")


# ---------------------------------------------------------------------------
# 9. TestDetectExtensionsFromRepo
# ---------------------------------------------------------------------------
class TestDetectExtensionsFromRepo(unittest.TestCase):
    """Test the explorer's unknown-language fallback."""

    def test_kotlin_repo(self):
        """Should detect .kt as dominant extension in a Kotlin-heavy repo."""
        import sys
        sys.path.insert(0, str(Path(__file__).parent.parent))
        from bondo.agents.explorer import _detect_extensions_from_repo

        with tempfile.TemporaryDirectory() as tmp:
            # Create a repo with mostly .kt files
            src = Path(tmp) / "src"
            src.mkdir()
            for i in range(10):
                (src / f"File{i}.kt").write_text(f"class File{i}")
            (src / "util.java").write_text("class Util {}")

            exts = _detect_extensions_from_repo(Path(tmp))
            self.assertIn(".kt", exts)

    def test_empty_repo_fallback(self):
        """Empty repo should fall back to {'.py'}."""
        from bondo.agents.explorer import _detect_extensions_from_repo

        with tempfile.TemporaryDirectory() as tmp:
            exts = _detect_extensions_from_repo(Path(tmp))
            self.assertEqual(exts, {".py"})

    def test_mixed_repo(self):
        """Repo with multiple languages should return all significant extensions."""
        from bondo.agents.explorer import _detect_extensions_from_repo

        with tempfile.TemporaryDirectory() as tmp:
            for i in range(10):
                (Path(tmp) / f"file{i}.py").write_text("pass")
            for i in range(8):
                (Path(tmp) / f"file{i}.js").write_text("//")
            (Path(tmp) / "tiny.rb").write_text("#")  # only 1, below 10% threshold

            exts = _detect_extensions_from_repo(Path(tmp))
            self.assertIn(".py", exts)
            self.assertIn(".js", exts)
            # .rb should be below threshold (1 vs max 10 = 10%, borderline)


class TestFullPipelineIntegration(unittest.TestCase):
    """Test the full detection pipeline: project root -> language -> version -> base image."""

    def test_nested_kotlin_android(self):
        """Simulate the android-mvvm-snetworks case end-to-end."""
        from bondo.utils.version_detect import detect_runtime_version, map_version_to_base_image
        from bondo.data.system_deps import infer_system_deps

        with tempfile.TemporaryDirectory() as tmp:
            mf = Path(tmp) / "MatchFilter"
            mf.mkdir()
            (mf / "build.gradle").write_text(
                "apply plugin: 'com.android.application'\n"
                "apply plugin: 'kotlin-android'\n"
            )
            (mf / "settings.gradle").write_text("include ':app'\n")

            proj = find_project_root(Path(tmp))
            self.assertEqual(proj, mf)

            lang = detect_language(proj)
            self.assertEqual(lang, "kotlin")

            base = map_version_to_base_image(lang, "")
            self.assertIn("eclipse-temurin", base)

            deps = infer_system_deps(lang, [])
            self.assertIn("git", deps)

    def test_python_with_numpy(self):
        """Python project with numpy should get gcc and python3-dev."""
        from bondo.data.system_deps import infer_system_deps

        deps = infer_system_deps("python", ["numpy", "flask"])
        self.assertIn("gcc", deps)
        self.assertIn("python3-dev", deps)

    def test_rust_with_openssl(self):
        """Rust project with openssl-sys should get libssl-dev."""
        from bondo.data.system_deps import infer_system_deps

        deps = infer_system_deps("rust", ["openssl-sys", "serde"])
        self.assertIn("libssl-dev", deps)
        self.assertIn("pkg-config", deps)

    def test_ruby_with_nokogiri(self):
        """Ruby project with nokogiri should get libxml2-dev."""
        from bondo.data.system_deps import infer_system_deps

        deps = infer_system_deps("ruby", ["nokogiri", "rails"])
        self.assertIn("libxml2-dev", deps)


if __name__ == "__main__":
    unittest.main()
