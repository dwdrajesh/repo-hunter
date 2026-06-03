from typing import Optional, List
"""Candidate display — streaming discovery with progress bar + growing list."""

from rich.console import Console
from rich.panel import Panel

console = Console()
WIDTH = 88


def display_scout_progress(result, batch_num: int, total_batches: int):
    """Called after each batch — update the progress display."""
    w = min(console.width, WIDTH)
    bugs = result.bugs_found
    features = result.features_found
    evaluated = result.total_evaluated
    target = f"{bugs}/3 bugs, {features}/2 features"

    # Progress bar
    pct = min(batch_num / max(total_batches, 1), 1.0)
    bar_width = 20
    filled = int(pct * bar_width)
    bar = "█" * filled + "░" * (bar_width - filled)

    console.print(
        f"\r  [dim]🔍 Scout:[/dim] {bar} {target} [dim](batch {batch_num}/{total_batches})[/dim]",
    )

    # Show new candidates from this batch
    all_candidates = result.all_candidates
    # Only show the latest additions (from this batch)
    # We track by showing all — the terminal scrolls naturally
    if all_candidates:
        latest = all_candidates[-1]
        _print_candidate_line(latest, len(all_candidates))


def display_final_candidates(result) -> Optional[dict]:
    """Show the final candidate list and let user pick."""
    w = min(console.width, WIDTH)

    if not result.all_candidates:
        console.print()
        console.print(Panel(
            "[yellow]No dockerizable + testable candidates found.[/yellow]\n\n"
            "[dim]Try a different repo, or use --task to specify what you want to work on.[/dim]",
            title="[bold yellow]Scout[/bold yellow]",
            border_style="yellow",
            padding=(1, 3),
            width=w,
        ))
        return None

    lines = []
    idx = 1

    # Bugs
    if result.bugs:
        lines.append("[bold]🐛 Bugs[/bold]")
        lines.append("─" * 40)
        for c in result.bugs:
            lines.extend(_format_candidate(c, idx))
            idx += 1
        lines.append("")

    # Features
    if result.features:
        lines.append("[bold]✨ Features[/bold]")
        lines.append("─" * 40)
        for c in result.features:
            lines.extend(_format_candidate(c, idx))
            idx += 1

    # Token usage
    if result.total_tokens:
        lines.append("")
        lines.append(f"[dim]Scout tokens: {result.total_tokens:,} | {result.total_evaluated} issues evaluated[/dim]")

    content = "\n".join(lines)
    total = len(result.all_candidates)

    console.print()
    console.print(Panel(
        content,
        title=f"[bold green]Found {total} Candidates[/bold green]",
        border_style="green",
        padding=(1, 3),
        width=w,
    ))

    # Selection
    console.print()
    choice = input(f"  Select [1-{total}] or [q]uit: ").strip()

    if choice.lower() == "q":
        return None

    try:
        idx = int(choice) - 1
        candidates = result.all_candidates
        if 0 <= idx < len(candidates):
            selected = candidates[idx]
            console.print(f"  [green]✓ Selected: {selected['one_liner']}[/green]")
            return selected
    except (ValueError, IndexError):
        pass

    console.print("  [dim]Invalid selection.[/dim]")
    return None


def _format_candidate(c: dict, idx: int) -> List[str]:
    """Format a single candidate as 3 lines."""
    lines = []

    # Line 1: title + issue number
    warning = " [yellow]⚠️[/yellow]" if c.get("warning") else ""
    title = c.get("one_liner", c.get("title", ""))[:60]
    lines.append(f"  [{idx}] {title}  [dim]#{c['number']}[/dim]{warning}")

    # Line 2: files
    files = c.get("files", [])
    if files:
        file_str = ", ".join(files[:3])
        lines.append(f"      [cyan]📁 {file_str}[/cyan]")

    # Line 3: metadata
    complexity = c.get("complexity", "standard")
    confidence = c.get("confidence", 0)
    ai_solv = c.get("ai_solvability", 0)
    reactions = c.get("reactions", 0)
    meta_parts = [complexity]
    if ai_solv:
        meta_parts.append(f"AI solvability: {ai_solv:.0%}")
    meta_parts.append(f"confidence: {confidence:.0%}")
    if reactions:
        meta_parts.append(f"👍 {reactions}")
    lines.append(f"      [dim]{' | '.join(meta_parts)}[/dim]")
    diff_factors = c.get("difficulty_factors", "")
    if diff_factors:
        lines.append(f"      [dim]{diff_factors}[/dim]")

    return lines


def display_suggested_features(suggestions: List[dict]):
    """Display LLM-suggested features for repos with 0 issues."""
    w = min(console.width, WIDTH)
    lines = []

    lines.append("[bold]✨ Suggested Features[/bold] [dim](from codebase analysis)[/dim]")
    lines.append("─" * 40)
    lines.append("")

    for i, s in enumerate(suggestions, 1):
        title = s.get("title", s.get("one_liner", ""))[:60]
        lines.append(f"  [{i}] {title}")
        files = s.get("files", [])
        if files:
            lines.append(f"      [cyan]📁 {', '.join(files[:3])}[/cyan]")
        complexity = s.get("complexity", "medium")
        lines.append(f"      [dim]Complexity: {complexity}[/dim]")
        lines.append("")

    lines.append("[dim]These are features Bondo identified as dockerizable + testable.[/dim]")
    lines.append("[dim]Use --task to work on any of these or describe your own.[/dim]")

    content = "\n".join(lines)

    console.print(Panel(
        content,
        title="[bold blue]No Issues Found — Feature Suggestions[/bold blue]",
        border_style="blue",
        padding=(1, 3),
        width=w,
    ))


def _print_candidate_line(c: dict, idx: int):
    """Print a single candidate during streaming."""
    warning = " ⚠️" if c.get("warning") else ""
    type_icon = "🐛" if c.get("type") == "bug" else "✨"
    title = c.get("one_liner", c.get("title", ""))[:50]
    console.print(
        f"      {type_icon} [{idx}] {title} [dim]#{c['number']}[/dim]{warning}"
    )
