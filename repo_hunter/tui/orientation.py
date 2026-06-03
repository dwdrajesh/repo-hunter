from typing import Optional
"""Rich terminal display — premium orientation experience."""

from rich.console import Console
from rich.panel import Panel
from rich.text import Text

console = Console()
WIDTH = 88


def display_orientation(repo_url: str, profile: dict, reasoning: Optional[dict] = None):
    """Show repo orientation + LLM intelligence."""
    repo = profile["repo"]
    structure = profile["structure"]
    deps = profile["dependencies"]
    testing = profile["testing"]
    purpose = profile.get("purpose")
    docker = profile.get("docker", {})

    name = repo["name"]
    lang = repo["language"].capitalize()
    loc = repo["loc"]
    files = repo["file_count"]
    py_version = repo.get("language_version") or repo.get("python_version")

    w = min(console.width, WIDTH)

    # --- Repo Panel ---
    lines = []

    # Name + purpose inside the panel
    lines.append(f"[bold white]{name}[/bold white]")
    if purpose:
        lines.append(f"[dim]{purpose[:120]}[/dim]")
    lines.append(f"[dim]{files:,} files · {loc:,} LOC · {lang}[/dim]")
    lines.append("")

    # Structure
    lines.append("[bold]📁 Structure[/bold]")
    dirs = structure.get("directories", {})
    if dirs:
        for dirname, desc in list(dirs.items())[:8]:
            lines.append(f"   [cyan]{dirname}/[/cyan]  {desc}")
    lines.append("")

    # Entry points
    entry_points = structure.get("entry_points", [])
    if entry_points:
        lines.append("[bold]🎯 Entry Points[/bold]")
        for ep in entry_points[:4]:
            lines.append(f"   [yellow]{ep}[/yellow]")
        lines.append("")

    # Testing
    lines.append("[bold]🧪 Testing[/bold]")
    lines.append(f"   [green]{testing['framework']}[/green]  →  [bold]{testing['command']}[/bold]")
    if testing.get("ci_platform"):
        lines.append(f"   CI: {testing['ci_platform']}")
        ci_versions = testing.get("ci_python_versions") or testing.get("ci_language_versions")
        if ci_versions:
            lines.append(f"   CI {lang}: {', '.join(ci_versions)}")
    lines.append("")

    # Dependencies
    lines.append("[bold]📦 Dependencies[/bold]")
    version_str = lang
    if py_version:
        version_str += f" {py_version}+"
    lines.append(f"   {version_str}  →  [bold]{deps['install_method']}[/bold]")
    if deps.get("key_deps"):
        dep_list = ", ".join(deps["key_deps"][:8])
        if len(deps["key_deps"]) > 8:
            dep_list += f" [dim](+{len(deps['key_deps']) - 8} more)[/dim]"
        lines.append(f"   {dep_list}")
    if deps.get("system_deps"):
        lines.append(f"   [red]System: {', '.join(deps['system_deps'])}[/red]")
    lines.append("")

    # Docker
    lines.append("[bold]🐳 Docker[/bold]")
    lines.append(f"   Base: [bold]{docker.get('recommended_base_image', 'unknown')}[/bold]")
    if docker.get("has_existing_dockerfile"):
        lines.append("   [green]✓ Existing Dockerfile found — will use as reference[/green]")
    if docker.get("services_needed"):
        lines.append(f"   Services: {', '.join(docker['services_needed'])}")
    if docker.get("system_packages"):
        lines.append(f"   Packages: {', '.join(docker['system_packages'])}")

    content = "\n".join(lines)

    console.print()
    console.print(Panel(
        content,
        title="[bold green]Repo Profile[/bold green]",
        border_style="green",
        padding=(1, 3),
        width=w,
    ))

    # --- LLM Intelligence ---
    if reasoning and not reasoning.get("error"):
        display_intelligence(reasoning)
    elif reasoning and reasoning.get("error"):
        error_msg = reasoning["error"]
        if "429" in error_msg or "rate" in error_msg.lower():
            console.print(f"  [dim]⚠ LLM enrichment skipped (rate limited) — profile built from heuristics[/dim]")
        else:
            console.print(f"  [yellow]⚠ LLM enrichment failed: {error_msg[:100]}[/yellow]")

    console.print()


def display_intelligence(reasoning: dict):
    """Show the LLM's reasoning — the intelligence layer."""
    w = min(console.width, WIDTH)
    lines = []

    summary = reasoning.get("summary", "")
    if summary:
        lines.append(f"[bold]💡 What is this?[/bold]")
        lines.append(f"   {summary}")
        lines.append("")

    docker_strategy = reasoning.get("docker_strategy", "")
    if docker_strategy:
        lines.append(f"[bold]🐳 Docker Strategy[/bold]")
        lines.append(f"   {docker_strategy}")
        lines.append("")

    testable = reasoning.get("testable_areas", [])
    if testable:
        lines.append("[bold]🧪 Testable Areas[/bold]")
        for area in testable:
            lines.append(f"   • {area}")
        lines.append("")

    gotchas = reasoning.get("gotchas", [])
    if gotchas:
        lines.append("[bold]⚠️  Watch Out[/bold]")
        for g in gotchas:
            lines.append(f"   • {g}")
        lines.append("")

    whats_next = reasoning.get("whats_next", "")
    if whats_next:
        lines.append(f"[bold]👉 What's Next[/bold]")
        lines.append(f"   {whats_next}")

    tokens = reasoning.get("_tokens_used", 0)
    if tokens:
        lines.append("")
        lines.append(f"[dim]Tokens: {tokens:,}[/dim]")

    if lines:
        content = "\n".join(lines)
        console.print()
        console.print(Panel(
            content,
            title="[bold blue]Repo Hunter Analysis[/bold blue]",
            border_style="blue",
            padding=(1, 3),
            width=w,
        ))
