from typing import Optional
"""Repo analyzer — orchestrates the step pipeline with live feedback."""

from pathlib import Path

from repo_hunter.core.pipeline import Pipeline
from repo_hunter.core.steps.step0_clone import CloneStep
from repo_hunter.core.steps.step1_detect import DetectStep
from repo_hunter.core.steps.step2_gather import GatherStep
from repo_hunter.core.steps.step3_analyze import AnalyzeStep


def build_pipeline() -> Pipeline:
    return Pipeline([
        CloneStep(),
        DetectStep(),
        GatherStep(),
        AnalyzeStep(),
    ])


STEP_LABELS = {
    "step0_clone": ("Cloner", "Cloning repository..."),
    "step1_detect": ("Librarian", "Detecting language, deps, test framework..."),
    "step2_gather": ("Librarian", "Reading docs, CI configs, key files..."),
    "step3_analyze": ("Analyzer", "Synthesizing profile & reasoning with AI..."),
}


def analyze_from_url(url: str, model: Optional[str] = None) -> dict:
    """Run full pipeline with live progress feedback."""
    try:
        from rich.console import Console
        console = Console()
        has_rich = True
    except ImportError:
        console = None
        has_rich = False

    pipeline = build_pipeline()
    initial = {"url": url}
    current = initial
    repo_path = Path("/tmp/.repo-hunter")

    if has_rich:
        console.print()

    for step in pipeline.steps:
        agent, desc = STEP_LABELS.get(step.name, ("Bondo", "Processing..."))

        if has_rich:
            console.print(f"  [dim]{agent}:[/dim] [bold]{desc}[/bold]", end="")

        current = step.run(current, repo_path, model)

        if has_rich:
            # Overwrite with checkmark
            findings = current.get("findings", {})
            detail = _step_detail(step.name, findings)
            console.print(f"\r  [green]✓[/green] [dim]{agent}:[/dim] {detail}    ")

    if has_rich:
        console.print()

    findings = current.get("findings", current)
    reasoning = current.get("reasoning")

    return {
        "profile": findings,
        "reasoning": reasoning,
    }


def _step_detail(step_name: str, findings: dict) -> str:
    if step_name == "step0_clone":
        return f"Cloned to {findings.get('repo_path', '/tmp/.repo-hunter/')}"
    if step_name == "step1_detect":
        lang = findings.get("language", "unknown")
        deps = len(findings.get("key_deps", []))
        test = findings.get("test_framework", "unknown")
        return f"{lang} · {deps} deps · {test}"
    if step_name == "step2_gather":
        files = findings.get("files_found", [])
        ci = findings.get("ci_platform")
        parts = [f"{len(files)} config files"]
        if ci:
            parts.append(f"CI: {ci}")
        return " · ".join(parts)
    if step_name == "step3_analyze":
        return "Profile complete"
    return "Done"
