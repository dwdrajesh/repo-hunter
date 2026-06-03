from typing import Optional, Set, Tuple, List, Dict
"""Explorer Agent — progressive codebase crawl following the import graph.

Starts at entry points, analyzes each file for bugs/features/improvements,
follows dependencies, stops when user finds something worth working on.
"""

import re
import time
from collections import deque
from pathlib import Path

from repo_hunter.core.llm import LLMConfig
from repo_hunter.core.rubric import COMPLEXITY_RUBRIC


EXPLORER_PROMPT = """You are the Explorer. You read ONE source file and look for problems that would be GOOD CHALLENGES FOR A FRONTIER MODEL to attempt.

Findings can be of any type — bug, feature, or improvement — but ALL must clear the same depth bar. Surface-level findings ("add a null check", "improve error handling", "consider adding retry") are WORTHLESS regardless of type — reject them.

Only report findings that meet ALL of these:

1. CONCRETE GROUNDING — you can point to a specific scenario, input, or design gap that proves this is a real opportunity. NOT "could be wrong if X" — must be "DOES break when X" or "the API DOES NOT support Y, which is a real need because Z".

2. VERIFIABLE OUTCOME — you can describe a test that would meaningfully discriminate between solved and unsolved. For bugs: a test that fails today. For features/improvements: a test that captures the intended new behavior.

3. CROSS-CUTTING REASONING — solving requires reasoning about at least one of:
   - Behavior in OTHER files (callers, callees, contracts)
   - Existing tests (does a test exist? would it need updating?)
   - State across function boundaries (lifecycle, ordering, side effects)
   - Backwards compatibility / API contract / type guarantees

""" + COMPLEXITY_RUBRIC + """

Respond with JSON:
{
  "findings": [
    {
      "type": "bug" | "feature" | "improvement",
      "title": "short description, <15 words",
      "line_range": "L42-L58",
      "function_name": "the function or class where this lives",
      "concrete_failure": "1 sentence. Specific scenario / input / design gap that grounds this finding. Cite line numbers.",
      "evidence_in_file": "1-2 sentences. Quote or paraphrase the exact lines that prove this finding is real. Not 'this could be wrong' — 'line N does X which means Y'.",
      "cross_cutting_reasoning": "1 sentence. Which OTHER files/functions/tests must be reasoned about to solve this correctly?",
      "code_snippet": "the 3-5 lines of actual code most relevant to this finding",
      "failing_test": "1 sentence. Concrete test description that would meaningfully discriminate solved vs unsolved.",
      "dockerizable": true/false (can THIS specific finding be verified in a Docker container? Consider: unit tests=yes for most languages. Instrumented/UI tests=usually no. Database deps=yes with docker-compose. GPU/emulator/macOS=no. Reason about the specific fix, not the language.),
      "testable": true/false,
      "confidence": 0.0-1.0,
      "complexity": "standard" | "hard",
      "difficulty_factors": "1 sentence — which factors drive the rating",
      "ai_solvability": 0.0-1.0
    }
  ],
  "imports": ["list", "of", "local", "modules", "this", "file", "imports"]
}

Hard rules — violate any and the finding is REJECTED:
- DROP findings with complexity "easy" — surface-level fixes are not what we want
- DROP findings whose "concrete_failure" sounds like "could", "may", "might" — must be definite
- DROP findings without cross_cutting_reasoning — single-file findings are too shallow
- DROP findings with confidence < 0.7 — speculation costs us trust
- If nothing meets the bar, return {"findings": [], "imports": [...]} — that's a VALID and PREFERRED outcome

The goal is QUALITY OVER VOLUME. Returning zero findings is better than returning weak ones.

Also include `relevance_score: 0.0-1.0` per finding — how related the finding is to the USER FOCUS (if any appears below). Default 1.0 when no USER FOCUS present."""


def _explorer_prompt(user_task: Optional[str]) -> str:
    """Build the system prompt, injecting USER FOCUS when --task was supplied."""
    if not user_task:
        return EXPLORER_PROMPT
    return (
        EXPLORER_PROMPT
        + '\n\nUSER FOCUS: The user is specifically looking for findings related to: "'
        + user_task.strip()
        + '". Score relevance_score per finding accordingly — 1.0 for direct matches, lower for tangentially related, 0.0 for unrelated.'
    )


EXCLUDE_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", "venv",
    ".tox", ".nox", ".eggs", ".mypy_cache", ".pytest_cache",
    "dist", "build", ".build", "target",
    "vendor", ".gradle", "out",
    "cmake-build-debug", "cmake-build-release", "CMakeFiles",
    "Pods", ".bundle",
}

# Map detected language to source file extensions
LANG_EXTENSIONS = {
    "python": {".py"},
    "java": {".java"},
    "kotlin": {".kt", ".kts"},
    "go": {".go"},
    "rust": {".rs"},
    "javascript": {".js", ".jsx", ".mjs"},
    "typescript": {".ts", ".tsx"},
    "ruby": {".rb"},
    "cpp": {".cpp", ".cc", ".cxx", ".c", ".h", ".hpp", ".hxx"},
    "c": {".c", ".h"},
    "php": {".php"},
    "swift": {".swift"},
    "scala": {".scala"},
    "elixir": {".ex", ".exs"},
    "csharp": {".cs"},
    "node": {".js", ".jsx", ".mjs", ".ts", ".tsx"},
    "dart": {".dart"},
    "haskell": {".hs", ".lhs"},
    "erlang": {".erl", ".hrl"},
    "hack": {".hack", ".hh", ".php"},
    "objc": {".m", ".mm", ".h"},
    "zig": {".zig"},
    "ocaml": {".ml", ".mli"},
    "nim": {".nim"},
    "perl": {".pl", ".pm", ".t"},
    "lua": {".lua"},
    "r": {".r", ".R"},
    "julia": {".jl"},
    "docker": {".py", ".sh", ".yml", ".yaml"},
    "nix": {".nix"},
    "lean": {".lean"},
}

# Language-specific boilerplate files to skip (like __init__.py for Python)
LANG_BOILERPLATE = {
    "python": {"__init__.py"},
    "typescript": {"index.ts", "index.tsx"},
    "javascript": {"index.js", "index.jsx"},
    "rust": {"mod.rs", "lib.rs"},
    "java": {"package-info.java"},
    "go": {"doc.go"},
    "scala": {"package.scala"},
    "csharp": {"AssemblyInfo.cs"},
    "elixir": {"mix.exs"},
    "dart": {},
    "haskell": {},
    "erlang": {},
    "lean": set(),
}

# Language-specific test file patterns (beyond directory-based detection)
LANG_TEST_PATTERNS = {
    "python": ["test_", "_test."],
    "java": ["/test/", "Test.java", "Tests.java"],
    "kotlin": ["Test.kt", "Tests.kt"],
    "go": ["_test.go"],
    "rust": ["_test.rs"],
    "typescript": [".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx"],
    "javascript": [".test.js", ".test.jsx", ".spec.js", ".spec.jsx"],
    "ruby": ["_spec.rb", "_test.rb"],
    "cpp": ["_test.cpp", "_test.cc", "_test.cxx"],
    "csharp": ["Tests.cs", "Test.cs"],
    "php": ["Test.php"],
    "scala": ["Spec.scala", "Test.scala", "Suite.scala"],
    "elixir": ["_test.exs"],
    "swift": ["Tests.swift", "Test.swift"],
    "dart": ["_test.dart"],
    "haskell": ["Spec.hs", "Test.hs"],
    "erlang": ["_SUITE.erl", "_test.erl"],
    "hack": ["Test.hack", "Test.php"],
    "objc": ["Tests.m", "Test.m"],
    "zig": ["test.zig"],
    "ocaml": ["test_", "_test.ml"],
    "perl": [".t"],
    "lua": ["_spec.lua", "_test.lua"],
    "nim": ["_test.nim", "test_"],
    "r": ["test-", "test_"],
    "lean": ["Test.lean", "Tests.lean", "test_"],
}

# Markdown code fence language names
LANG_FENCE = {
    "python": "python", "java": "java", "kotlin": "kotlin",
    "go": "go", "rust": "rust", "javascript": "javascript",
    "typescript": "typescript", "ruby": "ruby", "cpp": "cpp",
    "c": "c", "php": "php", "swift": "swift", "scala": "scala",
    "elixir": "elixir", "csharp": "csharp",
    "dart": "dart", "haskell": "haskell", "erlang": "erlang",
    "hack": "hack", "objc": "objectivec", "zig": "zig",
    "ocaml": "ocaml", "nim": "nim", "perl": "perl",
    "lua": "lua", "r": "r", "julia": "julia",
    "lean": "lean",
}


class ExplorerResult:
    def __init__(self):
        self.findings: List[dict] = []
        self.files_explored: List[str] = []
        self.files_queued: int = 0
        self.total_tokens: int = 0

    @property
    def bugs(self) -> List[dict]:
        return [f for f in self.findings if f.get("type") == "bug"]

    @property
    def features(self) -> List[dict]:
        return [f for f in self.findings if f.get("type") in ("feature", "improvement")]


def _detect_extensions_from_repo(repo_path: Path) -> Set[str]:
    """When language is unknown, scan repo to find dominant source file extensions."""
    ext_counts: Dict[str, int] = {}
    all_known_exts = set()
    for exts in LANG_EXTENSIONS.values():
        all_known_exts.update(exts)

    for f in repo_path.rglob("*"):
        if f.is_file() and f.suffix in all_known_exts:
            if any(p.name in EXCLUDE_DIRS for p in f.parents):
                continue
            ext_counts[f.suffix] = ext_counts.get(f.suffix, 0) + 1

    if not ext_counts:
        return {".py"}  # ultimate fallback

    # Return extensions that appear at least 10% as often as the most common
    max_count = max(ext_counts.values())
    threshold = max(1, max_count // 10)
    return {ext for ext, count in ext_counts.items() if count >= threshold}


def run_explorer(
    repo_path: Path,
    repo_profile: dict,
    model: str,
    on_file_start=None,
    on_finding=None,
    on_file_done=None,
    should_continue=None,
    user_task: Optional[str] = None,
) -> ExplorerResult:
    """Crawl the codebase starting from entry points.

    Callbacks:
        on_file_start(filepath: str, queue_size: int)
        on_finding(finding: dict, filepath: str) -> "pick" | "skip" | "quit"
        on_file_done(filepath: str, num_findings: int)
        should_continue() -> bool

    When `user_task` is set: the system prompt injects a USER FOCUS clause and
    findings carry a `relevance_score` (0.0-1.0). File queue ordering also biases
    toward files whose path matches keywords from the user's task description.
    """
    llm = LLMConfig.from_env(model)
    if not llm.available:
        return ExplorerResult()

    result = ExplorerResult()
    # Tokenize user_task once for path-bias and keyword-fallback relevance scoring
    from repo_hunter.agents.historian import _tokenize_task, _keyword_relevance
    task_tokens = _tokenize_task(user_task) if user_task else set()
    explorer_prompt = _explorer_prompt(user_task)

    # Resolve project root (may differ from repo_path for nested projects)
    project_root_str = repo_profile.get("repo", {}).get("project_root")
    scan_root = Path(project_root_str) if project_root_str else repo_path

    # Derive language-aware settings from repo profile
    language = repo_profile.get("repo", {}).get("language", "unknown")
    if language in LANG_EXTENSIONS:
        extensions = LANG_EXTENSIONS[language]
    else:
        extensions = _detect_extensions_from_repo(scan_root)
    boilerplate = LANG_BOILERPLATE.get(language, set())
    test_patterns = LANG_TEST_PATTERNS.get(language, ["test_", "_test."])
    fence_lang = LANG_FENCE.get(language, language)

    # Build initial queue
    entry_points = repo_profile.get("structure", {}).get("entry_points", [])
    source_dir = repo_profile.get("structure", {}).get("source_dir", "")

    queue = deque()
    visited = set()
    queued_set = set()  # track what's already in queue to avoid duplicates

    def enqueue(filepath: str):
        if filepath not in queued_set and filepath not in visited:
            queue.append(filepath)
            queued_set.add(filepath)

    # 1. Seed with entry points (highest priority — analyzed first)
    #    entry_points and source_dir are relative to scan_root (project root)
    #    but queued paths must be relative to repo_path for later file reading
    for ep in entry_points:
        if "→" in ep or "→" in ep:
            continue
        filepath = scan_root / ep
        if filepath.exists() and filepath.suffix in extensions:
            enqueue(str(filepath.relative_to(repo_path)))

    # 2. Seed with ALL source files recursively (breadth-first by directory depth)
    if source_dir:
        src_path = scan_root / source_dir
        if src_path.exists():
            all_source = []
            for ext in extensions:
                all_source.extend(src_path.rglob(f"*{ext}"))
            all_source.sort(key=lambda f: (len(f.parts), f.name))
            for f in all_source:
                rel = str(f.relative_to(repo_path))
                if any(p in rel for p in EXCLUDE_DIRS):
                    continue
                if f.name in boilerplate:
                    continue  # skip boilerplate files
                enqueue(rel)

    # 3. Also check other source-like directories
    structure_dirs = repo_profile.get("structure", {}).get("directories", {})
    for dirname, classification in structure_dirs.items():
        if "Source" in classification and dirname + "/" != source_dir:
            alt_src = scan_root / dirname
            if alt_src.exists():
                alt_source = []
                for ext in extensions:
                    alt_source.extend(alt_src.rglob(f"*{ext}"))
                alt_source.sort(key=lambda f: (len(f.parts), f.name))
                for f in alt_source:
                    rel = str(f.relative_to(repo_path))
                    if any(p in rel for p in EXCLUDE_DIRS):
                        continue
                    if f.name in boilerplate:
                        continue
                    enqueue(rel)

    # 4. Fallback for multi-module repos (Maven/Gradle): search for src/main/<lang>
    #    patterns across subdirectories when queue is still empty
    if len(queue) == 0 and language in ("java", "kotlin", "scala", "csharp"):
        for module_dir in sorted(scan_root.iterdir()):
            if not module_dir.is_dir() or module_dir.name.startswith(".") or module_dir.name in EXCLUDE_DIRS:
                continue
            for src_pattern in ["src/main/java", "src/main/kotlin", "src/main/scala", "src"]:
                candidate_src = module_dir / src_pattern
                if candidate_src.exists():
                    all_source = []
                    for ext in extensions:
                        all_source.extend(candidate_src.rglob(f"*{ext}"))
                    all_source.sort(key=lambda f: (len(f.parts), f.name))
                    for f in all_source:
                        rel = str(f.relative_to(repo_path))
                        if any(p in rel for p in EXCLUDE_DIRS):
                            continue
                        if f.name in boilerplate:
                            continue
                        enqueue(rel)

    # 5. Generic fallback: scan top-level subdirs for source files directly
    #    Handles repos like RocksDB where source lives in db/, util/, cache/, etc.
    if len(queue) == 0:
        for subdir in sorted(scan_root.iterdir()):
            if not subdir.is_dir() or subdir.name.startswith(".") or subdir.name in EXCLUDE_DIRS:
                continue
            dir_source = []
            for ext in extensions:
                dir_source.extend(subdir.glob(f"*{ext}"))
            if dir_source:
                dir_source.sort(key=lambda f: f.name)
                for f in dir_source:
                    rel = str(f.relative_to(repo_path))
                    if any(p in rel for p in EXCLUDE_DIRS):
                        continue
                    if f.name in boilerplate:
                        continue
                    enqueue(rel)

    # Bias the file walk by user_task: re-sort the initial queue so files whose
    # path/name contains task tokens are analyzed first. Explorer is capped at
    # MAX_FILES (~15) — without this, it can burn its budget on irrelevant files
    # before reaching the ones the user actually cares about.
    if task_tokens and len(queue) > 1:
        ordered = sorted(
            queue,
            key=lambda fp: -_keyword_relevance(task_tokens, fp),
        )
        queue.clear()
        queue.extend(ordered)

    result.files_queued = len(queue)
    repo_context = _build_context(repo_profile)
    user_picked = False
    pending_findings: List[Tuple[dict, str]] = []  # (finding, filepath)
    presented_findings: List[Tuple[dict, str]] = []  # track all findings shown to user
    PENDING_THRESHOLD = 5

    while queue:
        if should_continue and not should_continue():
            break

        filepath = queue.popleft()
        if filepath in visited:
            continue
        visited.add(filepath)

        full_path = repo_path / filepath
        if not full_path.exists() or not full_path.is_file():
            continue

        if full_path.suffix not in extensions:
            continue
        if any(p in filepath for p in ["tests/", "test/"]):
            continue
        if any(filepath.endswith(p) or p in filepath for p in test_patterns):
            continue

        try:
            content = full_path.read_text(errors="ignore")
        except OSError:
            continue

        if len(content) < 50:
            continue

        if on_file_start:
            on_file_start(filepath, len(queue), len(pending_findings))

        if len(content) > 8000:
            comment_prefix = "//" if language in ("java", "kotlin", "go", "rust", "javascript", "typescript", "cpp", "c", "swift", "scala", "csharp", "php", "dart", "zig", "hack", "objc") else "#"
            content = content[:8000] + f"\n\n{comment_prefix} [truncated by Repo Hunter]"

        user_msg = f"REPO CONTEXT:\n{repo_context}\n\nFILE: {filepath}\n```{fence_lang}\n{content}\n```"
        
        # Retry loop for malformed LLM responses
        analysis = None
        findings = []
        imports = []
        MAX_RETRIES = 2
        
        for attempt in range(MAX_RETRIES + 1):
            analysis = llm.call(explorer_prompt, user_msg,
                                caller="explorer",
                                purpose=f"analyze_file:{filepath}",
                                json_mode=True)
            result.total_tokens = llm.tokens_used
            
            if not analysis:
                break
            
            if isinstance(analysis, dict) and analysis.get("error"):
                break
            
            # Handle both dict and list responses from LLM (different models format differently)
            if isinstance(analysis, list):
                findings = analysis
                imports = []
            elif isinstance(analysis, dict):
                findings = analysis.get("findings", [])
                imports = analysis.get("imports", [])
            else:
                findings = []
                imports = []
            
            # Validate response structure — check if findings contain non-dict items
            has_malformed_findings = any(not isinstance(f, dict) for f in findings)
            has_malformed_imports = any(not isinstance(i, str) for i in imports)
            
            if not has_malformed_findings and not has_malformed_imports:
                # Valid response, proceed
                break
            
            # Malformed response detected
            if attempt < MAX_RETRIES:
                time.sleep(15)
                continue
            else:
                # Exhausted retries, use empty lists
                findings = []
                imports = []
                break
        
        result.files_explored.append(filepath)

        if not analysis:
            if on_file_done:
                on_file_done(filepath, 0)
            continue
        
        if isinstance(analysis, dict) and analysis.get("error"):
            if on_file_done:
                on_file_done(filepath, 0)
            continue

        for imp in imports:
            imp_path = _resolve_import(imp, repo_path, source_dir, language)
            if imp_path:
                enqueue(imp_path)
                result.files_queued = len(queue) + len(visited)

        file_findings = 0
        for finding in findings:
            # Skip non-dict items (malformed LLM response)
            if not isinstance(finding, dict):
                continue
            if not finding.get("dockerizable") or not finding.get("testable"):
                continue
            if finding.get("confidence", 0) < 0.7:
                continue
            # Reject surface-level findings — type can be bug/feature/improvement,
            # but the depth bar (standard/hard + evidence) holds for all of them.
            if finding.get("complexity", "").lower() == "easy":
                continue
            if not (finding.get("concrete_failure") or finding.get("evidence_in_file")):
                continue

            finding["file"] = filepath
            finding["source"] = "explorer"
            # Carry the LLM-provided relevance through; if the LLM omitted it but
            # we have a user_task, fall back to keyword overlap on title + filepath.
            llm_score = finding.get("relevance_score")
            if llm_score is None:
                if task_tokens:
                    finding["relevance_score"] = _keyword_relevance(
                        task_tokens, finding.get("title", ""), filepath
                    )
                else:
                    finding["relevance_score"] = 1.0
            else:
                finding["relevance_score"] = float(llm_score)
            result.findings.append(finding)
            file_findings += 1

            is_hard = finding.get("complexity", "").lower() == "hard"
            is_high_value = finding.get("ai_solvability", 0) >= 0.8 and is_hard

            if (is_hard or is_high_value) and on_finding:
                # Hard findings jump the queue — present immediately
                presented_findings.append((finding, filepath))
                action = on_finding(finding, filepath)
                if action == "pick":
                    user_picked = True
                    break
                elif action == "quit":
                    return result
                elif action == "restart":
                    # Restart presentation from beginning
                    restart = True
                    break
            else:
                # Medium/low → queue silently
                pending_findings.append((finding, filepath))

        if user_picked:
            break
        
        if 'restart' in locals() and restart:
            break

        # Drain pending queue once threshold reached
        if len(pending_findings) >= PENDING_THRESHOLD and on_finding:
            # Track which findings are being presented
            for pf in pending_findings:
                presented_findings.append(pf)
            action = _drain_pending(pending_findings, on_finding)
            if action == "pick":
                user_picked = True
                break
            elif action == "quit":
                return result
            elif action == "restart":
                restart = True
                break

        if on_file_done:
            on_file_done(filepath, file_findings)

    # Handle restart - re-present all findings from the beginning
    if 'restart' in locals() and restart and on_finding:
        all_findings = presented_findings.copy()
        user_picked = False
        while all_findings and not user_picked:
            pending_findings = all_findings.copy()
            action = _drain_pending(pending_findings, on_finding)
            if action == "pick":
                user_picked = True
                break
            elif action == "quit":
                return result
            elif action == "restart":
                # Restart again - loop will continue with fresh copy
                continue
            break

    # Drain any remaining pending findings after all files explored
    if not user_picked and pending_findings and on_finding:
        for pf in pending_findings:
            presented_findings.append(pf)
        action = _drain_pending(pending_findings, on_finding)
        if action == "restart":
            # User wants to restart - re-present all findings
            all_findings = presented_findings.copy()
            while all_findings:
                pending_findings = all_findings.copy()
                action = _drain_pending(pending_findings, on_finding)
                if action == "pick":
                    user_picked = True
                    break
                elif action == "quit":
                    return result
                elif action == "restart":
                    continue
                break

    return result


def _drain_pending(pending: List[Tuple[dict, str]], on_finding) -> Optional[str]:
    """Present pending findings one by one. Returns 'pick', 'quit', 'restart', or None."""
    while pending:
        finding, filepath = pending.pop(0)
        action = on_finding(finding, filepath)
        if action == "pick":
            return "pick"
        elif action == "quit":
            return "quit"
        elif action == "restart":
            return "restart"
    return None


def _build_context(profile: dict) -> str:
    repo = profile.get("repo", {})
    deps = profile.get("dependencies", {})
    testing = profile.get("testing", {})

    return (
        f"Repo: {repo.get('name', 'unknown')} ({repo.get('language', 'unknown')})\n"
        f"Purpose: {profile.get('purpose', 'unknown')}\n"
        f"Test: {testing.get('command', 'unknown')}\n"
        f"Deps: {', '.join(deps.get('key_deps', [])[:8])}"
    )


def _resolve_import(module_name: str, repo_path: Path, source_dir: str, language: str = "python") -> Optional[str]:
    """Try to resolve a local import to a file path."""
    extensions = LANG_EXTENSIONS.get(language, {".py"})

    if language == "python":
        parts = module_name.replace(".", "/")
        candidates = [f"{parts}{ext}" for ext in extensions]
        candidates.append(f"{parts}/__init__.py")
        if source_dir:
            candidates.extend([f"{source_dir}{parts}{ext}" for ext in extensions])
            candidates.append(f"{source_dir}{parts}/__init__.py")
    elif language in ("java", "kotlin"):
        parts = module_name.replace(".", "/")
        candidates = [f"{parts}{ext}" for ext in extensions]
        if source_dir:
            candidates.extend([f"{source_dir}{parts}{ext}" for ext in extensions])
    elif language in ("go", "rust"):
        parts = module_name.replace("::", "/").replace(".", "/")
        candidates = [f"{parts}{ext}" for ext in extensions]
        if source_dir:
            candidates.extend([f"{source_dir}{parts}{ext}" for ext in extensions])
    else:
        parts = module_name.replace(".", "/")
        candidates = [f"{parts}{ext}" for ext in extensions]
        if source_dir:
            candidates.extend([f"{source_dir}{parts}{ext}" for ext in extensions])

    # Also try stripping the top-level package name
    # e.g. "flask.helpers" in a repo where source is "src/flask/"
    if "." in module_name:
        submodule = "/".join(module_name.split(".")[1:])
        if source_dir:
            for ext in extensions:
                candidates.append(f"{source_dir}{submodule}{ext}")
            if language == "python":
                candidates.append(f"{source_dir}{submodule}/__init__.py")

    # Try just the last component (e.g. "helpers" → "src/flask/helpers.py")
    last = module_name.split(".")[-1]
    if source_dir:
        for ext in extensions:
            candidates.append(f"{source_dir}{last}{ext}")

    for candidate in candidates:
        if candidate and (repo_path / candidate).exists():
            return candidate

    return None
