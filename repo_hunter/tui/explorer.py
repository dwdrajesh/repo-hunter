from typing import Optional, Union, Tuple, List
"""Explorer display — progressive crawl with interactive findings."""

from rich.console import Console
from rich.panel import Panel

console = Console()
WIDTH = 88

# Module-level state for the picked finding (so cli.py can pick it up after run_explorer returns)
_PICKED_FINDING: Optional[dict] = None

# Track all findings presented to user (for review at end)
_PRESENTED_FINDINGS: List[Tuple[dict, str]] = []  # (finding, filepath)


def get_picked_finding() -> Optional[dict]:
    """Return the finding the user picked, or None. Resets after read."""
    global _PICKED_FINDING, _PRESENTED_FINDINGS
    f = _PICKED_FINDING
    _PICKED_FINDING = None
    _PRESENTED_FINDINGS = []
    return f


def reset_picked_finding():
    global _PICKED_FINDING, _PRESENTED_FINDINGS
    _PICKED_FINDING = None
    _PRESENTED_FINDINGS = []


def display_explorer_intro() -> bool:
    """Ask user if they want deep analysis. Returns True if yes."""
    w = min(console.width, WIDTH)

    intro = (
        "[bold]No open issues found in this repo.[/bold]\n"
        "\n"
        "Repo Hunter can do a deep code exploration — starting from entry points,\n"
        "following the import graph, looking for bugs, features, and\n"
        "improvements that are dockerizable and testable.\n"
        "\n"
        "[dim]This reads source files one by one and reasons about them.\n"
        "Findings are presented as they're discovered. You can pick\n"
        "one at any time or let the exploration continue.[/dim]"
    )

    console.print()
    console.print(Panel(
        intro,
        title="[bold blue]🔬 Deep Exploration[/bold blue]",
        border_style="blue",
        padding=(1, 3),
        width=w,
    ))

    console.print()
    choice = input("  Run deep exploration? [y/n]: ").strip().lower()
    return choice in ("y", "yes", "")


def on_file_start(filepath: str, queue_size: int, pending_count: int = 0):
    """Called when explorer starts analyzing a file."""
    extra = ""
    if pending_count > 0:
        extra = f", {pending_count} queued, hunting for high-impact"
    console.print(f"  [dim]⠋ Reading[/dim] [cyan]{filepath}[/cyan] [dim]({queue_size} in queue{extra})[/dim]")


def on_file_done(filepath: str, num_findings: int):
    """Called when explorer finishes a file."""
    if num_findings == 0:
        console.print(f"  [dim]  → nothing actionable[/dim]")


def on_finding(finding: dict, filepath: str) -> str:
    """Called when explorer finds something. Returns 'pick', 'skip', 'quit', or 'restart'."""
    global _PRESENTED_FINDINGS
    _PRESENTED_FINDINGS.append((finding.copy(), filepath))
    
    w = min(console.width, WIDTH)

    type_icon = {"bug": "🐛", "feature": "✨", "improvement": "🔧"}.get(finding.get("type", ""), "💡")
    type_label = finding.get("type", "finding").capitalize()
    confidence = finding.get("confidence", 0)
    warning = " [yellow]⚠️[/yellow]" if confidence < 0.8 else ""

    lines = []
    lines.append(f"{type_icon} [bold]{finding.get('title', '')}[/bold]{warning}")
    lines.append("")
    lines.append(f"   [bold]Where:[/bold]  [cyan]{filepath}[/cyan]  [dim]{finding.get('line_range', '')}[/dim]")
    func = finding.get("function_name", "")
    if func:
        lines.append(f"   [bold]In:[/bold]     [yellow]{func}[/yellow]")
    lines.append("")
    # Prefer the new evidence-rich fields; fall back to old shape for compat
    failure = finding.get("concrete_failure") or finding.get("explanation", "")
    if failure:
        lines.append(f"   [bold]Fails:[/bold] {failure}")

    evidence = finding.get("evidence_in_file", "")
    if evidence:
        lines.append(f"   [bold]Evidence:[/bold] {evidence}")

    cross = finding.get("cross_cutting_reasoning", "")
    if cross:
        lines.append(f"   [bold]Why hard:[/bold] {cross}")

    snippet = finding.get("code_snippet", "")
    if snippet:
        lines.append("")
        lines.append("   [dim]Code:[/dim]")
        for code_line in snippet.strip().splitlines()[:5]:
            lines.append(f"   [dim]  {code_line}[/dim]")

    test = finding.get("failing_test") or finding.get("how_to_test", "")
    if test:
        lines.append("")
        lines.append(f"   [bold]Test that fails today:[/bold] {test}")

    difficulty_factors = finding.get("difficulty_factors", "")
    if difficulty_factors:
        lines.append("")
        lines.append(f"   [dim]Why {finding.get('complexity', 'standard')}: {difficulty_factors}[/dim]")

    ai_solv = finding.get("ai_solvability", 0)
    lines.append("")
    lines.append(f"   [dim]{type_label} | {finding.get('complexity', 'standard')} | {confidence:.0%} Union[confidence, AI] solvability: {ai_solv:.0%} | Dockerizable ✓ | Testable ✓[/dim]")

    content = "\n".join(lines)

    console.print()
    console.print(Panel(
        content,
        title="[bold green]Finding[/bold green]",
        border_style="green",
        padding=(1, 3),
        width=w,
    ))

    console.print()
    choice = input("  [p]ick, [s]kip, [b]ack to start, or [q]uit: ").strip().lower()

    if choice in ("p", "pick"):
        global _PICKED_FINDING
        finding["file"] = filepath  # ensure file path is on the finding
        _PICKED_FINDING = finding
        console.print("  [green]✓ Selected — kicking off Step 4: Dockerize[/green]")
        return "pick"
    elif choice in ("b", "back", "restart"):
        return "restart"
    elif choice in ("q", "quit"):
        return "quit"
    return "skip"


def display_explorer_summary(result):
    """Show summary after exploration completes."""
    global _PICKED_FINDING, _PRESENTED_FINDINGS
    w = min(console.width, WIDTH)

    bugs = len(result.bugs)
    features = len(result.features)
    files = len(result.files_explored)
    tokens = result.total_tokens

    lines = []
    lines.append(f"[bold]Explored {files} files[/bold]")

    total_findings = bugs + features
    if total_findings == 0:
        lines.append("No dockerizable + testable findings")
    else:
        parts = []
        if bugs:
            parts.append(f"{bugs} bug{'s' if bugs != 1 else ''}")
        if features:
            parts.append(f"{features} feature{'s' if features != 1 else ''}/improvement{'s' if features != 1 else ''}")
        lines.append(f"Found {', '.join(parts)}")

    if tokens:
        lines.append(f"[dim]Tokens: {tokens:,}[/dim]")

    if not result.findings:
        lines.append("")
        lines.append("[dim]Try --task to specify what to work on.[/dim]")

    content = "\n".join(lines)

    console.print()
    console.print(Panel(
        content,
        title="[bold blue]Exploration Complete[/bold blue]",
        border_style="blue",
        padding=(1, 3),
        width=w,
    ))
