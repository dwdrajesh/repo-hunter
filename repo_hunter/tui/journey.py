from typing import Optional, List
"""Eval-groundwork journey display — keeps the user oriented across stages.

Bondo's purpose is to build up everything needed to evaluate a frontier model on
a real, verified problem. That's a 6-stage journey. After each stage completes,
this module renders a compact panel showing:

  - Where the user is in the journey (✓ done · → current · ◯ pending)
  - What just got produced (1-line summary)
  - What the next stage will do (1-line description)

The user should never wonder "what stage am I in?" or "what comes next?"
"""

from rich.console import Console
from rich.panel import Panel


# The 5 stages of building a model evaluation from scratch.
# Order matters: each stage depends on artifacts produced by the previous.
STAGES = [
    ("orient",   "Read the repo — detect language, deps, test framework, structure"),
    ("discover", "Find a high-quality problem worth challenging a frontier model with"),
    ("env",      "Build a verified Docker container where the test suite runs cleanly"),
    ("scaffold", "Emit the task directory + runbook for the human"),
    ("verify",   "Human writes instruction.md, then run your evaluation harness"),
]


def display_journey(
    console: Console,
    just_completed_idx: int,
    completed_summary: str = "",
    user_task: Optional[str] = None,
) -> None:
    """Render the journey-progress panel after a stage completes.

    Args:
        console: rich console
        just_completed_idx: 0-based index of the stage that just finished
                            (0=orient, 1=discover, 2=env, ...)
        completed_summary: 1-line factual summary of what this stage produced
        user_task: When set, the "Next:" line reflects the user's task focus
                   instead of the generic stage description.
    """
    if not console:
        return

    # Build the strip: ✓ for done, → for next, ◯ for pending
    strip_parts: List[str] = []
    for i, (name, _) in enumerate(STAGES):
        if i <= just_completed_idx:
            strip_parts.append(f"[green]✓[/green] [bold]{name}[/bold]")
        elif i == just_completed_idx + 1:
            strip_parts.append(f"[yellow]→[/yellow] [bold]{name}[/bold]")
        else:
            strip_parts.append(f"[dim]◯ {name}[/dim]")
    strip = "  ".join(strip_parts)

    completed_name, completed_desc = STAGES[just_completed_idx]
    next_part: str = ""
    if just_completed_idx + 1 < len(STAGES):
        next_name, next_desc = STAGES[just_completed_idx + 1]
        # Override the generic "discover" description with task-aware wording when
        # the user supplied --task — they want to know we're focused on their problem.
        if user_task and next_name == "discover":
            short = user_task if len(user_task) <= 70 else user_task[:67] + "..."
            next_desc = f'Find candidates matching your task: "{short}"'
        next_part = f"[bold]Next:[/bold] {next_desc}"
    else:
        next_part = "[bold green]All stages complete — eval pipeline finished.[/bold green]"

    body_lines = [strip, ""]
    if completed_summary:
        body_lines.append(f"[bold]Just done:[/bold] {completed_summary}")
    else:
        body_lines.append(f"[bold]Just done:[/bold] {completed_desc}")
    body_lines.append(next_part)

    console.print()
    console.print(Panel(
        "\n".join(body_lines),
        title=f"[bold white]Eval groundwork · stage {just_completed_idx + 1}/{len(STAGES)} complete[/bold white]",
        border_style="white",
        padding=(1, 3),
        width=min(console.width, 100),
    ))
