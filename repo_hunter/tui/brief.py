"""Render a Challenge Brief panel — the curator's decision surface.

CONTAMINATION INVARIANT: this renderer reads brief fields only. The new
`source` and `evidence` fields contain grounded data (issue body excerpts,
fix-PR file lists, code snippets) — these are SHOWN to the curator so they
can sniff-test for hallucinated candidates, but they MUST NOT be copied into
`instruction.md`. The runbook reminds the human about this.
"""

from typing import Optional, Tuple, List

from rich.console import Console
from rich.panel import Panel


WIDTH = 92


COMPLEXITY_COLOR = {
    "hard":     "bright_red",
    "standard": "yellow",
    "easy":     "dim",
}


# How to label each candidate source in the UI. Color signals reliability:
# green = grounded in real git history; yellow = LLM-discovered, verify first.
SOURCE_BADGE = {
    "historian": ("green",  "🟢 Historian", "real merged fix PR in git history (auto-populated test + patch)"),
    "scout":     ("yellow", "🟡 Scout",     "LLM-discovered from open GitHub issue — VERIFY before committing"),
    "explorer":  ("yellow", "🟡 Explorer",  "LLM-discovered from source code analysis — VERIFY before committing"),
    "unknown":   ("dim",    "◯ unknown",    "source not recorded"),
}


def render_brief_panel(console: Console, index: int, brief: dict) -> None:
    """Render one candidate as a curator-grade Challenge Brief.

    Layout (top-to-bottom):
        Title
        Source badge (historian / scout / explorer + reliability hint)
        THE CHALLENGE
        REASONING REQUIRED
        WHY A FRONTIER MODEL MIGHT STRUGGLE
        VERIFICATION
        EVIDENCE / EXAMPLE  ← grounded data so the curator can sniff for hallucination
        signals row (complexity · dockerizable · testable)
    """
    if not brief or not brief.get("title"):
        return

    title = brief.get("title", "")
    symptom = brief.get("symptom", "")
    challenge = brief.get("challenge", "")
    reasoning = brief.get("reasoning_required", "")
    why_hard = brief.get("why_hard", "")
    verification = brief.get("verification", "")
    complexity = (brief.get("complexity") or "standard").lower()
    dockerizable = bool(brief.get("dockerizable", True))
    testable = bool(brief.get("testable", True))
    error = brief.get("error")
    source = (brief.get("source") or "unknown").lower()
    evidence = brief.get("evidence", "")

    if error:
        # Generation failed — show a minimal informative panel, don't render fake content
        console.print()
        console.print(Panel(
            f"[bold]{title}[/bold]\n\n[red]Brief generation failed:[/red] [dim]{error}[/dim]",
            title=f"[bold]\\[{index}][/bold]",
            border_style="red",
            padding=(1, 3),
            width=min(console.width, WIDTH),
        ))
        return

    # Bottom signal row — the curator's filter signals
    cx_color = COMPLEXITY_COLOR.get(complexity, "yellow")
    docker_mark = "[green]✓[/green]" if dockerizable else "[red]✗[/red]"
    test_mark = "[green]✓[/green]" if testable else "[red]✗[/red]"
    signals = (
        f"[{cx_color}]complexity: {complexity}[/{cx_color}]  ·  "
        f"dockerizable: {docker_mark}  ·  testable: {test_mark}"
    )

    # Source badge — color signals trust tier (green=git-grounded, yellow=LLM-discovered)
    badge_color, badge_label, badge_hint = SOURCE_BADGE.get(source, SOURCE_BADGE["unknown"])

    sections: List[str] = []
    sections.append(f"[bold]{title}[/bold]")
    sections.append(f"[{badge_color}]Source: {badge_label}[/{badge_color}] [dim]— {badge_hint}[/dim]")

    # THE PROBLEM goes first — the trigger/expected/actual statement is what lets
    # a curator decide in 5 seconds whether this is the kind of bug worth working on.
    if symptom:
        sections.append("")
        sections.append("[bold]THE PROBLEM[/bold]")
        sections.append(symptom)

    if challenge:
        sections.append("")
        sections.append("[bold dim]THE CHALLENGE[/bold dim]")
        sections.append(challenge)

    if reasoning:
        sections.append("")
        sections.append("[bold dim]REASONING REQUIRED[/bold dim]")
        sections.append(reasoning)

    if why_hard:
        sections.append("")
        sections.append("[bold dim]WHY A FRONTIER MODEL MIGHT STRUGGLE[/bold dim]")
        sections.append(why_hard)

    if verification:
        sections.append("")
        sections.append("[bold dim]VERIFICATION[/bold dim]")
        sections.append(verification)

    if evidence:
        sections.append("")
        sections.append("[bold dim]EVIDENCE (grounded — sniff-test before picking)[/bold dim]")
        sections.append(f"[dim]{evidence}[/dim]")

    sections.append("")
    sections.append(signals)

    border = COMPLEXITY_COLOR.get(complexity, "yellow")
    console.print()
    console.print(Panel(
        "\n".join(sections),
        title=f"[bold]\\[{index}][/bold]",
        border_style=border,
        padding=(1, 3),
        width=min(console.width, WIDTH),
    ))


def _search_candidates(candidates: List[dict], query: str) -> List[Tuple[int, dict]]:
    """Return (original_index, candidate) pairs whose brief matches the query."""
    query_lower = query.lower()
    matches = []
    for i, candidate in enumerate(candidates, 1):
        brief = candidate.get("brief", {})
        if not brief:
            continue
        searchable = " ".join(
            str(brief.get(f, ""))
            for f in ("title", "challenge", "reasoning_required", "why_hard")
        ).lower()
        if query_lower in searchable:
            matches.append((i, candidate))
    return matches


def _prompt_search_or_next(console: Console, candidates: List[dict]) -> Optional[dict]:
    """After all candidates are skipped, offer search or alternative repos."""
    while True:
        console.print("  [bold]What next?[/bold]")
        console.print()
        console.print("  [bold]\\[s][/bold]earch skipped tasks · [bold]\\[r][/bold]etry another repo · [bold]\\[q][/bold]uit")
        console.print()
        choice = input("  Select: ").strip().lower()

        if choice in ("q", "quit"):
            return None

        if choice in ("s", "search"):
            result = _do_search(console, candidates)
            if result is not None:
                return result
            continue

        if choice in ("r", "retry"):
            _show_repo_suggestions(console)
            return None

        console.print("  [dim]Unknown option — try s, r, or q.[/dim]")
        console.print()


def _do_search(console: Console, candidates: List[dict]) -> Optional[dict]:
    """Prompt for a keyword and let the user pick from matching candidates."""
    console.print()
    query = input("  Search tasks: ").strip()
    if not query:
        console.print("  [dim]Empty query — returning to menu.[/dim]")
        console.print()
        return None

    matches = _search_candidates(candidates, query)
    if not matches:
        console.print(f"  [dim]No tasks matched '{query}'.[/dim]")
        console.print()
        return None

    console.print(f"  [green]{len(matches)} match(es) for '{query}':[/green]")
    for idx, candidate in matches:
        title = candidate.get("brief", {}).get("title", "Untitled")
        complexity = (candidate.get("brief", {}).get("complexity") or "standard").lower()
        cx_color = COMPLEXITY_COLOR.get(complexity, "yellow")
        console.print(f"    [{cx_color}]\\[{idx}][/{cx_color}] {title}")

    console.print()
    pick = input("  Enter number to view, or press Enter to go back: ").strip()
    if not pick:
        console.print()
        return None

    try:
        pick_idx = int(pick)
    except ValueError:
        console.print("  [dim]Invalid number.[/dim]")
        console.print()
        return None

    for orig_idx, candidate in matches:
        if orig_idx == pick_idx:
            render_brief_panel(console, orig_idx, candidate.get("brief", {}))
            console.print()
            console.print(
                f"  [bold]\\[p][/bold]ick this · [bold]\\[b][/bold]ack to results: ",
                end="",
            )
            action = input().strip().lower()
            if action in ("p", "pick"):
                console.print("  [green]✓ Selected — kicking off Step 4: Dockerize[/green]")
                return candidate
            console.print()
            return None

    console.print(f"  [dim]No task with number {pick_idx} in results.[/dim]")
    console.print()
    return None


def _show_repo_suggestions(console: Console) -> None:
    """Show curated repo suggestions."""
    console.print()
    console.print("  [bold]Try another repo?[/bold]")
    console.print()

    suggestions = [
        ("Docusaurus", "https://github.com/facebook/docusaurus"),
        ("Jest", "https://github.com/jestjs/jest"),
        ("React", "https://github.com/facebook/react"),
        ("Relay", "https://github.com/facebook/relay"),
        ("Watchman", "https://github.com/facebook/watchman"),
    ]

    for i, (name, url) in enumerate(suggestions, 1):
        console.print(f"  [{i}] [cyan]{name}[/cyan] [dim]{url}[/dim]")
    console.print(f"  [6] Enter custom URL")
    console.print(f"  [7] Quit")
    console.print()

    choice = input("  Select [1-7]: ").strip()

    if choice == "6":
        custom = input("  Enter repo URL: ").strip()
        if custom:
            console.print(f"  [dim]Run: repo-hunter {custom}[/dim]")
    elif choice in ("1", "2", "3", "4", "5"):
        idx = int(choice) - 1
        name, url = suggestions[idx]
        console.print(f"  [dim]Run: repo-hunter {url}[/dim]")


def prompt_one_by_one(console: Console, candidates: List[dict]) -> Optional[dict]:
    """Stream candidates one-by-one with [p]/[s]/[q]. Returns picked candidate or None.

    The standard discovery UX — present each brief in turn so the user can
    accept the first interesting one without reading the whole list.
    """
    total = len(candidates)
    for i, candidate in enumerate(candidates, 1):
        brief = candidate.get("brief", {})
        if not brief or not brief.get("title"):
            continue

        render_brief_panel(console, i, brief)
        console.print()
        # Use plain print + input to avoid Rich/terminal mode issues
        import sys
        sys.stdout.write(f"  [{i}/{total}] [p]ick this · [s]kip · [q]uit: ")
        sys.stdout.flush()
        choice = input().strip().lower()

        if choice in ("p", "pick"):
            console.print("  [green]✓ Selected — kicking off Step 4: Dockerize[/green]")
            return candidate
        if choice in ("q", "quit"):
            console.print("  [dim]Discovery aborted by user.[/dim]")
            return None
        # default = skip

    console.print()
    console.print("  [dim]All candidates reviewed. Nothing picked.[/dim]")
    console.print()

    result = _prompt_search_or_next(console, candidates)
    if result is not None:
        return result

    return None
