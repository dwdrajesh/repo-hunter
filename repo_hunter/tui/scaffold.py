"""Display + interactive prompts for Step 5 (Scaffold)."""

from pathlib import Path
from typing import Union, Optional, Optional, List, Dict

from rich.console import Console, Group
from rich.panel import Panel
from rich.text import Text
from rich.tree import Tree


WIDTH = 92


def display_scaffold_preview(console: Console, task_name: str, target_dir: Path) -> None:
    """Show the user EXACTLY what will be created and where, before any writes."""
    full_path = target_dir / task_name

    tree = Tree(
        f"[bold cyan]{task_name}/[/bold cyan]",
        guide_style="dim",
    )
    env = tree.add("[bold]environment/[/bold]")
    env.add("[white]Dockerfile[/white]                    [dim]· verified container with canary + base_commit reset[/dim]")
    tree.add("[bold yellow]instruction.md[/bold yellow]                  [dim yellow]· BLANK — you write this (no LLM allowed)[/dim yellow]")
    tree.add("[white]task.toml[/white]                       [dim]· metadata, timeouts, resource limits[/dim]")
    tests = tree.add("[bold]tests/[/bold]")
    tests.add("[white]config.json[/white]                 [dim]· base_commit, fail_to_pass, pass_to_pass[/dim]")
    tests.add("[white]test.sh[/white]                     [dim]· runs the test suite inside the container[/dim]")
    tests.add("[white]run_script.sh[/white]               [dim]· verifier entry point, writes reward.txt[/dim]")
    sol = tree.add("[bold]solution/[/bold]")
    sol.add("[white]solve.sh[/white]                    [dim]· oracle solution (paste fix PR diff or write yourself)[/dim]")
    tree.add("[bold green]RUNBOOK.md[/bold green]                      [dim green]· step-by-step for what to do next[/dim green]")

    header = Text()
    header.append("Task name:  ", style="bold")
    header.append(task_name, style="cyan")
    header.append("\n")
    header.append("Output dir: ", style="bold")
    header.append(str(target_dir), style="cyan")
    header.append("\n")
    header.append("Full path:  ", style="bold")
    header.append(str(full_path), style="cyan")

    body = Group(header, Text(""), tree)

    console.print()
    console.print(Panel(
        body,
        title="[bold white]📦 About to scaffold task[/bold white]",
        border_style="white",
        padding=(1, 3),
        width=min(console.width, WIDTH),
    ))


def prompt_output_dir(console: Console, default_dir: Path) -> Optional[Path]:
    """Ask the user to confirm `default_dir` or paste a different one.

    Returns the chosen Path, or None if the user cancelled.
    """
    console.print()
    # Escape brackets so Rich doesn't interpret [Y/n] as markup
    prompt = (
        "  [bold]Use this directory?[/bold] "
        "press [bold]Enter[/bold] to accept · "
        "type a [bold]path[/bold] to use a different one · "
        "[bold]q[/bold] to cancel: "
    )
    console.print(prompt, end="")
    response = input().strip()

    if response.lower() in ("q", "quit", "cancel"):
        return None
    if not response:
        return default_dir
    chosen = Path(response).expanduser().resolve()
    console.print(f"  [green]✓[/green] Using [cyan]{chosen}[/cyan]")
    return chosen


def display_scaffold_result(console: Console, result: dict) -> None:
    findings = result.get("findings", result)
    task_dir = findings.get("task_dir", "?")
    task_name = findings.get("task_name", "?")
    files = findings.get("emitted_files", [])
    fail_to_pass = findings.get("fail_to_pass", [])
    notes = findings.get("notes", [])

    n_files = len(files)
    n_fail = len(fail_to_pass)

    # Header — what was created, where
    header = Text()
    header.append("✓ ", style="bold green")
    header.append(f"Created {n_files} files at ", style="bold")
    header.append(str(task_dir), style="cyan")

    # Tree of what was actually written
    tree = Tree(f"[bold cyan]{task_name}/[/bold cyan]", guide_style="dim")
    sub_groups: Dict[str, Tree] = {}
    for rel in files:
        parts = rel.split("/")
        if len(parts) == 1:
            tree.add(f"[green]✓[/green] [white]{parts[0]}[/white]")
        else:
            group_name = parts[0]
            if group_name not in sub_groups:
                sub_groups[group_name] = tree.add(f"[bold]{group_name}/[/bold]")
            sub_groups[group_name].add(f"[green]✓[/green] [white]{'/'.join(parts[1:])}[/white]")

    # fail_to_pass section — a dim panel inside
    if fail_to_pass:
        fp_lines = [f"  [dim]·[/dim] {tid}" for tid in fail_to_pass[:5]]
        if n_fail > 5:
            fp_lines.append(f"  [dim]·[/dim] [dim]...and {n_fail - 5} more[/dim]")
        fail_section = "\n".join([f"[bold]Extracted {n_fail} fail_to_pass test{'s' if n_fail != 1 else ''}:[/bold]"] + fp_lines)
    else:
        fail_section = "[yellow]No fail_to_pass tests extracted — write them yourself in tests/config.json[/yellow]"

    # Notes — what the human needs to do
    notes_lines: List[str] = []
    if notes:
        notes_lines.append("[bold]What you need to do next:[/bold]")
        for n in notes:
            notes_lines.append(f"  [yellow]→[/yellow] {n}")

    # Compose
    parts: List[Union[Text, str, Tree]] = [header, "", tree, "", fail_section]
    if notes_lines:
        parts.extend(["", "\n".join(notes_lines)])
    parts.extend(["", f"[bold]→ Read the runbook:[/bold] [cyan]{task_dir}/RUNBOOK.md[/cyan]"])

    body = Group(*[p if not isinstance(p, str) else Text.from_markup(p) for p in parts])

    console.print()
    console.print(Panel(
        body,
        title=f"[bold white]📦 Step 5 complete · {task_name}[/bold white]",
        border_style="green",
        padding=(1, 3),
        width=min(console.width, WIDTH),
    ))
