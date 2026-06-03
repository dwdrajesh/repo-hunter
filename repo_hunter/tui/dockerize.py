from typing import Optional
"""Rich terminal display for Step 4 (Dockerize) results."""

from rich.console import Console
from rich.panel import Panel
from rich.syntax import Syntax


WIDTH = 88


def display_dockerize_intro(console: Console, repo_name: str, issue_number: Optional[int] = None):
    """Banner shown before Step 4 runs."""
    issue_line = f" for issue #{issue_number}" if issue_number else ""
    intro = (
        f"[bold]Building a verified Docker environment for [cyan]{repo_name}[/cyan]{issue_line}.[/bold]\n"
        f"\n"
        f"[dim]Heuristic Dockerfile → docker build → LLM patch on failure → smoke test → single-test invocation[/dim]"
    )
    console.print()
    console.print(Panel(
        intro,
        title="[bold white]🐳 Step 4: Dockerize[/bold white]",
        border_style="white",
        padding=(1, 3),
        width=min(console.width, WIDTH + 2),
    ))


def display_dockerize_result(console: Console, result: dict, reasoning: Optional[dict] = None):
    """Show the outcome of dockerization."""
    findings = result.get("findings", result)
    succeeded = findings.get("build_succeeded", False)
    smoke = findings.get("smoke_test", {})
    diagnostics = findings.get("diagnostics", [])

    # --- Summary panel ---
    if succeeded and smoke.get("ran") and smoke.get("tests_collected", 0) > 0:
        status_color = "green"
        status_icon = "✓"
        status_text = f"Built + ran {smoke['tests_collected']} tests (exit {smoke['exit_code']})"
    elif succeeded and smoke.get("tests_collected", 0) == 0:
        status_color = "yellow"
        status_icon = "⚠"
        status_text = "Built but ZERO tests collected (silent failure)"
    elif succeeded:
        status_color = "yellow"
        status_icon = "⚠"
        status_text = "Built but smoke test did not run"
    else:
        status_color = "red"
        status_icon = "✗"
        status_text = f"Build failed after {findings.get('build_attempts', 0)} attempt(s)"

    summary_lines = [
        f"[{status_color}]{status_icon} {status_text}[/{status_color}]",
        "",
        f"  Image:                    [cyan]{findings.get('image_tag', '?')}[/cyan]",
        f"  Build attempts:           {findings.get('build_attempts', 0)}",
        f"  Tests collected:          {smoke.get('tests_collected', 0)}",
        f"  Single-test invocation:   [dim]{findings.get('single_test_invocation', '?')}[/dim]",
    ]
    console.print()
    console.print(Panel(
        "\n".join(summary_lines),
        title="[bold white]Dockerization Result[/bold white]",
        border_style=status_color,
        padding=(1, 3),
        width=min(console.width, WIDTH + 2),
    ))

    # --- Dockerfile shown if it exists ---
    dockerfile = findings.get("dockerfile", "")
    if dockerfile.strip():
        console.print()
        console.print("  [bold]Final Dockerfile:[/bold]")
        console.print(Syntax(dockerfile, "dockerfile", theme="monokai", line_numbers=False))

    # --- Diagnostics ---
    if diagnostics:
        console.print()
        console.print("  [bold]Diagnostics:[/bold]")
        for d in diagnostics:
            color = "red" if "fail" in d.lower() or "error" in d.lower() else "dim"
            console.print(f"  [{color}]• {d}[/{color}]")

    # --- Smoke test tail ---
    tail = smoke.get("stdout_tail", "").strip()
    if tail:
        console.print()
        console.print("  [bold]Smoke test output (tail):[/bold]")
        console.print(Panel(
            tail,
            border_style="dim",
            padding=(0, 2),
            width=min(console.width, WIDTH + 2),
        ))

    # --- LLM commentary ---
    # Defensive isinstance check: reasoning *should* be a dict but the LLM occasionally
    # returns a list — step3/step4 wrap those, but guard here as defense in depth.
    if reasoning and isinstance(reasoning, dict) and not reasoning.get("error"):
        commentary = reasoning.get("commentary") or reasoning.get("summary") or ""
        if not commentary and isinstance(reasoning, dict):
            # Sometimes the LLM returns whatever shape it wants — show first string value
            for v in reasoning.values():
                if isinstance(v, str) and v.strip():
                    commentary = v
                    break
        if commentary:
            console.print()
            console.print(Panel(
                commentary,
                title="[bold white]🤖 LLM commentary[/bold white]",
                border_style="dim",
                padding=(1, 3),
                width=min(console.width, WIDTH + 2),
            ))
