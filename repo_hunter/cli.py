from typing import Optional, Tuple, List
"""Repo Hunter CLI — AI-powered repo orientation and task scaffolding."""

import argparse
import json
import os
import sys
from pathlib import Path

from repo_hunter.core.logger import log
from repo_hunter.core.models import discover_models, sanitize_url


CONFIG_FILE = os.path.expanduser("~/.config/repo-hunter/credentials")


def display_intro(repo_url: str, user_task: Optional[str] = None, sources: List[str] = None):
    """Show what Repo Hunter is about to do. When user_task is set, the panel reflects
    the task focus instead of the generic discovery messaging."""
    repo_name = repo_url.rstrip("/").split("/")[-1].replace(".git", "")

    try:
        from rich.console import Console
        from rich.panel import Panel

        console = Console()
        console.print()

        sources_text = ""
        if sources and set(sources) != {"historian", "scout", "explorer"}:
            sources_text = f"\n[dim]Sources: {', '.join(sources)}[/dim]"

        if user_task:
            intro = (
                f"[bold]I'll analyze [cyan]{repo_name}[/cyan] to find candidates matching your task:[/bold]\n"
                f"[yellow]🎯 {user_task}[/yellow]{sources_text}\n"
                f"\n"
                f"[dim]Clone → Detect language & deps → Read CI configs & docs →\n"
                f"Find candidates related to your task → Present matches ranked by relevance[/dim]"
            )
        else:
            intro = (
                f"[bold]I'll analyze [cyan]{repo_name}[/cyan] and find dockerizable, testable\n"
                f"bugs and features you can build and verify in a container.[/bold]{sources_text}\n"
                f"\n"
                f"[dim]Clone → Detect language & deps → Read CI configs & docs →\n"
                f"Reason about dockerization & testing → Present findings[/dim]"
            )

        console.print(Panel(
            intro,
            title="[bold white]🔧 Repo Hunter[/bold white]",
            border_style="white",
            padding=(1, 3),
            width=min(console.width, 90),
        ))

    except ImportError:
        if user_task:
            print(f"\n  Repo Hunter — analyzing {repo_name} for: {user_task}\n")
        else:
            print(f"\n  Repo Hunter — analyzing {repo_name}...\n")


def ensure_credentials() -> Tuple[str, str]:
    """Ensure API credentials exist. Prompt on first run. Bounce if user can't provide."""
    api_key = os.environ.get("OPENAI_API_KEY", "")
    base_url = os.environ.get("OPENAI_API_BASE", "")

    if not api_key or not base_url:
        api_key, base_url = _load_saved_credentials()

    if api_key and base_url:
        return api_key, sanitize_url(base_url)

    try:
        from rich.console import Console
        from rich.panel import Panel

        console = Console()
        console.print()

        setup = (
            "[bold]Repo Hunter needs an LLM to analyze repos intelligently.[/bold]\n"
            "\n"
            "Set OPENAI_API_KEY and OPENAI_API_BASE environment variables\n"
            "to use Repo Hunter with your preferred OpenAI-compatible API endpoint.\n"
            "\n"
            "[dim]Check your API provider's documentation for credential setup.[/dim]"
        )

        console.print(Panel(
            setup,
            title="[bold white]🔧 First-Time Setup[/bold white]",
            border_style="yellow",
            padding=(1, 3),
            width=min(console.width, 80),
        ))
        console.print()
    except ImportError:
        print("\n  First-Time Setup")
        print("  You need API credentials. Check ~/.secrets.\n")

    base_url = input("  API Base URL: ").strip()
    if not base_url:
        _bounce("No API base URL provided.")

    api_key = input("  API Key: ").strip()
    if not api_key:
        _bounce("No API key provided.")

    base_url = sanitize_url(base_url)
    _save_credentials(api_key, base_url)

    try:
        from rich.console import Console
        Console().print("\n  [green]✓ Saved to ~/.config/repo-hunter/credentials — you won't be asked again.[/green]\n")
    except ImportError:
        print("\n  ✓ Saved. You won't be asked again.\n")

    return api_key, base_url


def setup_and_pick_model(api_key: str, base_url: str) -> Tuple[str, str]:
    """Discover available models and let user pick primary and secondary.
    
    Returns (primary_model_id, secondary_model_id) where primary defaults to Avocado.
    """
    try:
        from rich.console import Console
        from rich.table import Table
        console = Console()
    except ImportError:
        console = None

    if console:
        console.print()
        console.print("  [dim]Sanitizing API URL...[/dim]")
        console.print(f"  [dim]→ {base_url}[/dim]")

    # Discover and test models
    models = discover_models(base_url, api_key, console)

    if not models:
        _bounce("No working models found on the API gateway. Check your credentials and try again.")

    # Avocado is only available via llmvm (not the HTTP gateway).
    # It's used automatically for hardening when llmvm is available,
    # Check fallback providers for hardening and rate-limit resilience
    avocado_via_llmvm = False
    metacode_available = False
    try:
        from repo_hunter.core.llm_providers import LlmvmProvider, MetaCodeProvider
        llmvm = LlmvmProvider()
        avocado_via_llmvm = llmvm.available
        metacode = MetaCodeProvider()
        metacode_available = metacode.available
    except Exception:
        pass

    # Primary defaults to best gateway model
    primary = models[0]

    if console:
        console.print()
        console.print(f"  [bold]Primary model (auto-selected):[/bold]")
        console.print(f"  [green]✓ Using {primary['id']}[/green]  [dim]({primary['note']})[/dim]")
        chain = []
        if metacode_available:
            chain.append("Avocado (MetaCode)")
        if avocado_via_llmvm:
            chain.append("Avocado (llmvm)")
        chain.append(f"{primary['id']} (gateway)")
        console.print(f"  [dim]  ✦ Provider chain: {' → '.join(chain)}[/dim]")
        console.print()

    # Secondary model picker (exclude primary from choices)
    secondary_choices = [m for m in models if m["id"] != primary["id"]]

    if console:
        console.print("  [bold]Choose secondary model (critique + validation):[/bold]")
        console.print()

        table = Table(
            show_header=False,
            box=None,
            padding=(0, 2),
            width=min(console.width, 85),
        )
        table.add_column("Key", style="bold", width=3)
        table.add_column("Model", width=30)
        table.add_column("Notes", style="dim")

        for i, m in enumerate(secondary_choices, 1):
            badge = f"[{m['style']}]{m['id']}[/{m['style']}]"
            if m.get("badge"):
                badge += f"  [{m['style']}]({m['badge']})[/{m['style']}]"
            table.add_row(f"[{i}]", badge, m["note"])

        console.print(table)
        console.print()
    else:
        print("\n  Choose secondary model:")
        for i, m in enumerate(secondary_choices, 1):
            print(f"  [{i}] {m['id']} — {m['note']}")
        print()

    choice = input(f"  Select [1-{len(secondary_choices)}]: ").strip()

    try:
        idx = int(choice) - 1
        if 0 <= idx < len(secondary_choices):
            secondary = secondary_choices[idx]
        else:
            secondary = secondary_choices[0]
    except (ValueError, IndexError):
        secondary = secondary_choices[0]

    if console:
        console.print(f"  [green]✓ Using {secondary['id']} for validation[/green]")
        console.print()

    return primary["id"], secondary["id"]


def pick_discovery_sources(console=None) -> List[str]:
    """Interactive picker for discovery sources.
    
    Returns list of selected source names.
    Defaults to all sources selected.
    """
    try:
        from rich.console import Console
        from rich.table import Table
        if console is None:
            console = Console()
    except ImportError:
        console = None
    
    sources_info = [
        ("historian", "🟢 Historian", "Mines merged PRs for bug fixes with test+source changes (SWE-Bench gold standard)"),
        ("scout", "🟡 Scout", "Evaluates open GitHub issues with LLM (broad coverage)"),
        ("explorer", "🟡 Explorer", "Analyzes source code following import graph (finds hidden issues)"),
    ]
    
    if console:
        console.print()
        console.print("  [bold]Select discovery sources:[/bold]")
        console.print("  [dim]Press Enter to select all (recommended), or specify numbers (e.g., '1,3'):[/dim]")
        console.print()
        
        table = Table(show_header=False, box=None, padding=(0, 2))
        table.add_column("Key", style="bold", width=3)
        table.add_column("Source", width=20)
        table.add_column("Description", style="dim")
        
        for i, (key, label, desc) in enumerate(sources_info, 1):
            table.add_row(f"[{i}]", label, desc)
        
        console.print(table)
        console.print()
    else:
        print("\n  Select discovery sources:")
        for i, (key, label, desc) in enumerate(sources_info, 1):
            print(f"  [{i}] {label} — {desc}")
        print()
    
    choice = input("  Select [1-3] (default: all): ").strip()
    
    if not choice:
        # Default: all sources
        return [key for key, _, _ in sources_info]
    
    try:
        indices = [int(x.strip()) - 1 for x in choice.split(",")]
        selected = [sources_info[i][0] for i in indices if 0 <= i < len(sources_info)]
        return selected if selected else [key for key, _, _ in sources_info]
    except (ValueError, IndexError):
        return [key for key, _, _ in sources_info]


def confirm_hardening(console=None) -> bool:
    """Ask user if they want to harden problems.
    
    Returns True if hardening should be applied, False to skip.
    Defaults to True (hardening on).
    """
    try:
        from rich.console import Console
        from rich.prompt import Confirm
        if console is None:
            console = Console()
    except ImportError:
        console = None
    
    if console:
        console.print()
        result = Confirm.ask(
            "  [bold]Harden problems?[/bold] [dim](adds complexity twists to block obvious solutions)[/dim]",
            default=True,
            console=console
        )
    else:
        result = input("  Harden problems? [Y/n]: ").strip().lower() != 'n'
    
    return result


def _load_saved_credentials() -> Tuple[str, str]:
    try:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE) as f:
                data = {}
                for line in f.read().strip().splitlines():
                    if "=" in line:
                        k, _, v = line.partition("=")
                        data[k.strip()] = v.strip()
                return data.get("api_key", ""), data.get("base_url", "")
    except OSError:
        pass
    return "", ""


def _save_credentials(api_key: str, base_url: str):
    config_dir = os.path.dirname(CONFIG_FILE)
    os.makedirs(config_dir, exist_ok=True)
    with open(CONFIG_FILE, "w") as f:
        f.write(f"api_key={api_key}\nbase_url={base_url}\n")
    os.chmod(CONFIG_FILE, 0o600)


def _bounce(reason: str):
    try:
        from rich.console import Console
        console = Console()
        console.print(f"\n  [red]✗ {reason}[/red]")
        console.print("  [dim]Repo Hunter needs an LLM to deliver value. Come back with credentials.[/dim]\n")
    except ImportError:
        print(f"\n  ✗ {reason}\n")
    sys.exit(1)


def _pick_repo_from_curated_list() -> Optional[str]:
    """Show picker with curated repos when no URL provided. Returns selected URL or None."""
    try:
        from rich.console import Console
        console = Console()
    except ImportError:
        console = None

    # Read bundled curated repos JSON
    data_file = Path(__file__).parent / "data" / "curated_repos.json"
    repos = []  # List of (display_name, url, description)
    
    if data_file.exists():
        try:
            import json
            data = json.loads(data_file.read_text())
            # Take top 25
            for item in data[:25]:
                repos.append((item["name"], item["url"], item.get("description", "")))
        except Exception:
            pass
    
    # Fallback to hardcoded list if file read fails
    if not repos:
        repos = [
            ("Docusaurus", "https://github.com/facebook/docusaurus", "A modern static website generator"),
            ("Jest", "https://github.com/jestjs/jest", "Delightful JavaScript Testing"),
            ("React", "https://github.com/facebook/react", "A JavaScript library for building user interfaces"),
            ("Relay", "https://github.com/facebook/relay", "A JavaScript framework for building data-driven React applications"),
            ("Watchman", "https://github.com/facebook/watchman", "Watches files and records, or triggers actions, when they change"),
        ]
    
    if console:
        console.print()
        console.print("  [bold]No URL provided. Pick a repo to analyze:[/bold]")
        console.print()
        for i, (name, url, desc) in enumerate(repos, 1):
            console.print(f"  [{i}] [cyan]{name}[/cyan]")
            if desc:
                console.print(f"      [dim]{desc[:80]}[/dim]")
            console.print(f"      [dim]{url}[/dim]")
        console.print(f"  [{len(repos) + 1}] Enter custom URL")
        console.print(f"  [{len(repos) + 2}] Quit")
        console.print()
        
        choice = input(f"  Select [1-{len(repos) + 2}]: ").strip()
    else:
        print("\nNo URL provided. Pick a repo:")
        for i, (name, url, desc) in enumerate(repos, 1):
            print(f"  [{i}] {name}")
            if desc:
                print(f"      {desc[:80]}")
            print(f"      {url}")
        print(f"  [{len(repos) + 1}] Enter custom URL")
        print(f"  [{len(repos) + 2}] Quit")
        choice = input(f"  Select [1-{len(repos) + 2}]: ").strip()
    
    try:
        idx = int(choice) - 1
        if 0 <= idx < len(repos):
            return repos[idx][1]
        elif idx == len(repos):
            # Custom URL
            custom = input("  Enter repo URL: ").strip()
            return custom if custom else None
        else:
            return None
    except (ValueError, IndexError):
        return None


class _BondoArgParser(argparse.ArgumentParser):
    """argparse subclass that catches the most common shell-quoting mistake:
    `bondo URL --task multi word desc` (unquoted) → bash splits into positional
    args and argparse errors with the unhelpful 'unrecognized arguments'.

    We intercept that exact case and append a one-line hint that tells the user
    exactly what to type. Everything else falls through to the default behavior.
    """

    def error(self, message):
        if "unrecognized arguments" in message and "--task" in sys.argv:
            sys.stderr.write(
                "\nHint: did you forget to quote your --task description?\n"
                '  Try: repo-hunter <url> --task "your full task description"\n\n'
            )
        super().error(message)


def _run():
    """Run the repo-hunter pipeline. Wrapped by main() for top-level error handling."""
    parser = _BondoArgParser(
        description="AI-powered repo orientation and task scaffolding",
        usage="repo-hunter <github-url> [options]",
    )
    parser.add_argument("url", nargs="?", help="GitHub repo URL")
    parser.add_argument("--version", action="version", version="repo-hunter 0.1.0")
    parser.add_argument("--clean", action="store_true", help="Clear cached clones")
    parser.add_argument("--task", type=str,
                        help='Focus discovery on this task (e.g. --task "fix race in url_for"). '
                             "Filters Scout, Historian, and Explorer to candidates relevant to your description.")
    parser.add_argument("--raw", action="store_true", help="Show raw profile JSON")
    parser.add_argument("--briefing", action="store_true", help="Show LLM-ready briefing document")
    parser.add_argument("--model", type=str, help="Model ID (skip discovery + picker)")
    parser.add_argument("--out", type=str, default=None,
                        help="Where to scaffold task folders (default: $REPO_HUNTER_TASK_DIR or ./repo-hunter-tasks)")
    parser.add_argument("--sources", type=str, default=None,
        help="Discovery sources to run (comma-separated: historian,scout,explorer). "
             "If not specified, shows interactive picker. "
             "Historian=mines closed bugs with fixes (highest quality). "
             "Scout=evaluates open GitHub issues (broad coverage). "
             "Explorer=analyzes code for hidden issues.")
    parser.add_argument("--no-harden", action="store_true",
        help="Skip hardening step without prompting. If not specified, asks interactively "
             "after candidates are found. Problems will be easier and may have obvious solutions. "
             "Only use for baseline benchmarking.")
    parser.add_argument("--auto", action="store_true",
        help="Skip all interactive prompts. Uses Llama-4-Scout for validation and all discovery sources.")
    parser.add_argument("--probe", action="store_true",
        help="Run contamination probes on Historian candidates. Tests whether the model has "
             "memorized the fix from training data. Probes run both before and after hardening. "
             "Results are attached to candidates as 'contamination' metadata and shown in the UI.")
    parser.add_argument("--probe-runs", type=int, default=3,
        help="Number of times to run each contamination probe for statistical stability (default: 3).")
    parser.add_argument("--save", type=str, default=None,
        help="Save discovery+hardening results to a JSON file for later resumption.")
    parser.add_argument("--resume", type=str, default=None,
        help="Resume from a saved discovery JSON file (skips clone, detect, discover, harden).")

    args = parser.parse_args()

    # Parse and validate sources - None means show interactive picker
    requested_sources = None
    if args.sources:
        requested_sources = [s.strip().lower() for s in args.sources.split(",")]
        valid_sources = {"historian", "scout", "explorer"}
        if not requested_sources or not set(requested_sources).issubset(valid_sources):
            _bounce(f"Invalid sources: {args.sources}. Choose from: {', '.join(sorted(valid_sources))}")

    # Kick off version check in background — non-blocking, prints at the end if behind.
    from repo_hunter.core.version_check import start_check_async
    start_check_async()

    if args.clean:
        from repo_hunter.core.cloner import clear_cache
        clear_cache()
        if not args.url:
            return 0

    if not args.url:
        # No URL provided - show repo picker
        args.url = _pick_repo_from_curated_list()
        if not args.url:
            return 0

    # If --out provided, thread it via env var so deeply-nested step5 sees it
    if args.out:
        os.environ["REPO_HUNTER_TASK_DIR"] = args.out

    # Credentials — required
    api_key, base_url = ensure_credentials()
    os.environ["OPENAI_API_KEY"] = api_key
    os.environ["OPENAI_API_BASE"] = base_url

    # Model selection — discover, test, pick (primary + secondary)
    if args.model:
        primary_model = args.model
        secondary_model = args.model
    elif getattr(args, 'auto', False):
        from repo_hunter.core.models import discover_models
        models = discover_models(api_key, base_url)
        primary_model = next((m["id"] for m in models if "Maverick" in m["id"]), models[0]["id"])
        secondary_model = next((m["id"] for m in models if "Scout" in m["id"]), models[-1]["id"])
        try:
            from rich.console import Console
            c = Console()
            c.print(f"\n  [green]✓ Auto-selected primary: {primary_model}[/green]")
            c.print(f"  [green]✓ Auto-selected secondary: {secondary_model}[/green]\n")
        except ImportError:
            pass
    else:
        primary_model, secondary_model = setup_and_pick_model(api_key, base_url)

    # Discovery source selection — interactive if not specified via CLI
    if requested_sources is None and getattr(args, 'auto', False):
        requested_sources = ["historian", "scout", "explorer"]
    elif requested_sources is None:
        try:
            from rich.console import Console
            console = Console()
        except ImportError:
            console = None
        requested_sources = pick_discovery_sources(console)
        if console:
            console.print(f"  [green]✓ Selected: {', '.join(requested_sources)}[/green]")
            console.print()

    # Ensure console is available for later use
    try:
        from rich.console import Console
        console = Console()
    except ImportError:
        console = None

    # Intro
    if not args.raw and not args.briefing:
        display_intro(args.url, user_task=args.task, sources=requested_sources)

    # Initialize logger early (before pipeline). Log lives in cwd so users
    # can grab and share it when something breaks.
    from repo_hunter.core.logger import init_logger, log
    import re
    from datetime import datetime
    # Extract owner/repo from URL for unique log names
    url_parts = args.url.rstrip("/").replace(".git", "").split("/")
    if len(url_parts) >= 2:
        repo_name = f"{url_parts[-2]}-{url_parts[-1]}"
    else:
        repo_name = url_parts[-1]
    repo_name = re.sub(r'[^a-zA-Z0-9_-]', '_', repo_name)[:100]
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    log_path = Path.cwd() / f"repo-hunter-{repo_name}-{timestamp}.log"
    logger = init_logger(log_path)
    logger.log("cli", "start",
               message=f"Analyzing {args.url}",
               url=args.url, primary_model=primary_model, secondary_model=secondary_model)

    # Show users where the log lives so they can share it on failure
    if not args.raw and not args.briefing:
        try:
            from rich.console import Console
            Console().print(f"  [dim]📝 Log: {log_path}[/dim]")
        except ImportError:
            print(f"  Log: {log_path}")

    # Resume from saved candidates — skip discovery entirely
    if args.resume:
        resume_path = args.resume
        if not os.path.exists(resume_path):
            _bounce(f"Resume file not found: {resume_path}")
        with open(resume_path) as f:
            saved = json.load(f)
        all_candidates = saved["candidates"]
        profile = saved.get("profile", {})
        saved_url = saved.get("url", args.url)
        user_task = saved.get("user_task", args.task)

        try:
            from rich.console import Console
            console = Console()
        except ImportError:
            console = None

        if console:
            console.print()
            console.print(f"  [green]✓ Resumed {len(all_candidates)} candidates from {resume_path}[/green]")
            console.print()

        from repo_hunter.tui.brief import prompt_one_by_one
        from repo_hunter.agents.brief import generate_brief

        rank = {"hard": 0, "standard": 1, "easy": 2}
        source_priority = {"historian": 0, "scout": 1, "explorer": 2}
        if user_task:
            all_candidates.sort(key=lambda c: (
                -float(c.get("relevance_score", 0.0)),
                rank.get(c.get("brief", {}).get("complexity", "standard"), 1),
                source_priority.get(c.get("source", ""), 3),
            ))
        else:
            all_candidates.sort(key=lambda c: (
                rank.get(c.get("brief", {}).get("complexity", "standard"), 1),
                source_priority.get(c.get("source", ""), 3),
            ))

        if console:
            console.print(
                f"  [bold]{len(all_candidates)} candidates — presenting one-by-one (hardest first):[/bold]"
            )

        selected = prompt_one_by_one(console, all_candidates)
        if selected:
            _run_dockerize(saved_url, profile, primary_model, selected, user_task=user_task)

        _display_footer(log_path)
        return 0

    # Run pipeline
    from repo_hunter.core.analyzer import analyze_from_url
    result = analyze_from_url(args.url, model=primary_model)

    profile = result.get("profile", result)
    reasoning = result.get("reasoning")
    
    logger.log("cli", "pipeline_complete", 
               message=f"Profile complete for {profile.get('repo', {}).get('name', 'unknown')}",
               repo=profile.get("repo", {}).get("name"))

    if args.raw:
        output = {k: v for k, v in profile.items() if k != "briefing"}
        if reasoning:
            output["_reasoning"] = reasoning
        print(json.dumps(output, indent=2, default=str))
        return 0
    elif args.briefing:
        print(profile.get("briefing", "No briefing generated."))
        return 0

    # Display orientation
    try:
        from repo_hunter.tui.orientation import display_orientation
        display_orientation(args.url, profile, reasoning)
    except ImportError:
        print(json.dumps(profile, indent=2, default=str))

    # Stage 1 complete — orient
    try:
        from rich.console import Console
        from repo_hunter.tui.journey import display_journey
        repo = profile.get("repo", {})
        lang = repo.get("language", "unknown")
        loc = repo.get("loc", 0)
        test_fw = profile.get("testing", {}).get("framework", "unknown")
        display_journey(
            Console(),
            just_completed_idx=0,
            completed_summary=f"orientation built · {lang} repo · {loc:,} LOC · test framework: {test_fw}",
            user_task=args.task,
        )
    except Exception:
        pass

    # Phase 2: parallel discovery union (all 3 sources, briefs, one-by-one pick).
    # When --task is set, every agent gets the user's task description as a focus
    # directive and candidates are filtered/ranked by relevance to it.
    _run_discovery_union(args.url, profile, primary_model, secondary_model,
                         user_task=args.task, sources=requested_sources,
                         probe=getattr(args, 'probe', False),
                         probe_runs=getattr(args, 'probe_runs', 3))

    # Footer: show log path + version-check notice (non-blocking, may be skipped)
    _display_footer(log_path)

    return 0


def _display_footer(log_path: Path) -> None:
    """Show log path + version update notice at end of run."""
    try:
        from rich.console import Console
        from repo_hunter.core.version_check import display_update_notice
        console = Console()
        console.print()
        console.print(f"  [dim]📝 Full log: {log_path}[/dim]")
        display_update_notice(console)
    except ImportError:
        print(f"\n  Log: {log_path}")


# ===========================================================================
# Discovery union — all sources run in parallel, briefs generated, presented one-by-one
# ===========================================================================


def _run_discovery_union(url: str, profile: dict, primary_model: str, secondary_model: str,
                         user_task: Optional[str] = None,
                         sources: List[str] = None,
                         probe: bool = False,
                         probe_runs: int = 3):
    """Run discovery sources in parallel, generate briefs, present one-by-one.

    Uses primary_model for discovery and hardening, secondary_model for validation.

    When `user_task` is set: each agent gets the task as a focus directive in its
    LLM/heuristic context, and the post-discovery filter keeps only candidates with
    relevance_score >= TASK_RELEVANCE_THRESHOLD, sorted relevance-descending.

    `sources` controls which discovery sources to run (historian, scout, explorer).
    Defaults to all three if not specified.

    When `probe` is True, contamination probes run on Historian candidates
    before hardening. Results are attached as `contamination` metadata.
    """
    # Import here to avoid circular imports
    import sys
    # Check if --no-harden was passed via CLI by inspecting sys.argv
    no_harden_flag = "--no-harden" in sys.argv
    # Default to all sources if not specified
    if sources is None:
        sources = ["historian", "scout", "explorer"]
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from pathlib import Path

    from rich.progress import Progress, SpinnerColumn, TextColumn, TimeElapsedColumn

    from repo_hunter.utils.github import discover_token
    from repo_hunter.agents.brief import generate_brief
    from repo_hunter.tui.brief import prompt_one_by_one

    try:
        from rich.console import Console
        console = Console()
    except ImportError:
        console = None

    token = discover_token(console)
    repo_name = url.rstrip("/").split("/")[-1].replace(".git", "")
    repo_path = Path(f"/tmp/.repo-hunter/{repo_name}")

    if console:
        console.print()
        if user_task:
            console.print(f"  [bold]🎯 Task focus:[/bold] {user_task}")
        source_list = ", ".join(sources)
        console.print(f"  [bold]Discovery — running {len(sources)} source(s) in parallel: {source_list}[/bold]")
        console.print()

    all_candidates: List[dict] = []

    # Build sources config dynamically based on user selection
    sources_config = {
        "historian": lambda task_id: (task_id, lambda: _discover_via_historian(url, token, lambda t: upd(task_id, t), user_task=user_task)),
        "scout": lambda task_id: (task_id, lambda: _discover_via_scout(url, profile, primary_model, repo_path, token, lambda t: upd(task_id, t), user_task=user_task)),
        "explorer": lambda task_id: (task_id, lambda: _discover_via_explorer(url, profile, primary_model, repo_path, lambda t: upd(task_id, t), user_task=user_task)),
    }

    # Live spinner per source so the user sees progress, not a hang
    with Progress(
        SpinnerColumn(),
        TextColumn("  [bold]{task.fields[source]:<10}[/bold] {task.description}"),
        TimeElapsedColumn(),
        console=console,
        transient=False,
    ) as progress:
        # Create progress tasks only for requested sources
        task_ids = {}
        for name in sources:
            task_id = progress.add_task("starting...", source=name, total=None)
            task_ids[name] = task_id

        def upd(task_id, text):
            progress.update(task_id, description=text)

        # Build sources dict with actual task IDs
        sources_dict = {}
        for name in sources:
            task_id = task_ids[name]
            sources_dict[name] = sources_config[name](task_id)

        with ThreadPoolExecutor(max_workers=len(sources_dict)) as ex:
            futures = {ex.submit(fn): (name, task_id) for name, (task_id, fn) in sources_dict.items()}
            for fut in as_completed(futures):
                name, task_id = futures[fut]
                try:
                    cands = fut.result() or []
                    upd(task_id, f"[green]✓[/green] {len(cands)} candidates")
                except Exception as e:
                    upd(task_id, f"[red]✗ failed: {e}[/red] [dim](see log for details)[/dim]")
                    log("discovery", "source_failed",
                        message=f"{name}: {type(e).__name__}: {e}",
                        source=name, status="FAIL")
                    cands = []
                progress.update(task_id, completed=1, total=1)
                all_candidates.extend(cands)
                log("discovery", "source_complete", 
                    message=f"{name}: {len(cands)} candidates",
                    source=name, count=len(cands))

    # Calculate counts only for sources that were run
    source_counts = {}
    for source_name in sources:
        count = len([c for c in all_candidates if c.get("source") == source_name])
        source_counts[source_name] = count

    log("discovery", "complete",
        message=f"total={len(all_candidates)} " + " ".join(f"{k}={v}" for k, v in source_counts.items()),
        total=len(all_candidates), **source_counts)

    if not all_candidates:
        if console:
            console.print()
            console.print("  [yellow]No candidates from any discovery source.[/yellow]")
        return

    # Score seed quality and filter weak seeds before hardening
    from repo_hunter.core.seed_quality import score_seed_quality

    for c in all_candidates:
        c["seed_quality"] = score_seed_quality(c)

    great_count = sum(1 for c in all_candidates if c["seed_quality"] == "great")
    good_count = sum(1 for c in all_candidates if c["seed_quality"] == "good")
    weak_count = sum(1 for c in all_candidates if c["seed_quality"] == "weak")

    if weak_count > 0:
        all_candidates = [c for c in all_candidates if c["seed_quality"] != "weak"]
        log("discovery", "weak_seeds_filtered",
            message=f"filtered {weak_count} weak seeds (typo/null-check/version-bump)",
            status="ok")

    if console:
        console.print()
        total_before = great_count + good_count + weak_count
        parts = []
        if great_count:
            parts.append(f"[green]{great_count} great[/green]")
        if good_count:
            parts.append(f"[cyan]{good_count} good[/cyan]")
        if weak_count:
            parts.append(f"[dim]{weak_count} weak filtered[/dim]")
        console.print(f"  [dim]Seed quality: {total_before} candidates ({', '.join(parts)})[/dim]")

    if not all_candidates:
        if console:
            console.print()
            console.print("  [yellow]All candidates were weak seeds — nothing to harden.[/yellow]")
        return

    # If user supplied --task, filter by relevance and rank descending. The user
    # is expected to have repo knowledge — if absolutely nothing matches that's a
    # signal we should surface (don't synthesize false positives).
    if user_task:
        TASK_RELEVANCE_THRESHOLD = 0.3  # lower bar, user knows the repo; rank desc and let them choose
        before = len(all_candidates)
        scored = [(c.get("relevance_score", 0.0), c) for c in all_candidates]
        all_candidates = [c for score, c in scored if score >= TASK_RELEVANCE_THRESHOLD]
        all_candidates.sort(key=lambda c: c.get("relevance_score", 0.0), reverse=True)
        log("discovery", "task_filtered",
            message=f'kept {len(all_candidates)}/{before} (threshold>={TASK_RELEVANCE_THRESHOLD})',
            user_task=user_task[:60])
        if console:
            console.print()
            console.print(f"  [dim]🎯 Task filter: kept {len(all_candidates)}/{before} candidates "
                          f"(relevance ≥ {TASK_RELEVANCE_THRESHOLD}, ranked best-match first)[/dim]")
        if not all_candidates:
            if console:
                console.print()
                console.print(f"  [yellow]No candidates matched your task focus:[/yellow] [dim]\"{user_task}\"[/dim]")
                console.print("  [dim]Try a broader description, or run without --task to see everything.[/dim]")
            return

    # Contamination probing — runs BEFORE hardening on Historian candidates.
    # This is a standalone pre-gate that tests whether the model has memorized
    # the fix from training data. Even if --no-harden is set, probing still
    # provides valuable contamination metadata for benchmark integrity.
    if probe:
        historian_candidates = [c for c in all_candidates if c.get("source") == "historian" and c.get("fix_pr")]
        if historian_candidates:
            from repo_hunter.agents.prober import probe_candidate

            repo_name_parts = url.rstrip("/").split("/")
            probe_repo_name = "/".join(repo_name_parts[-2:]) if len(repo_name_parts) >= 2 else url

            if console:
                console.print()
                console.print(f"  [bold]Contamination probing {len(historian_candidates)} Historian candidate(s) "
                              f"(model: {secondary_model}, {probe_runs} runs each)...[/bold]")

            with Progress(
                SpinnerColumn(),
                TextColumn("  [bold]probing[/bold]  {task.completed}/{task.total} candidates"),
                TimeElapsedColumn(),
                console=console,
                transient=False,
            ) as progress:
                probe_task = progress.add_task("", total=len(historian_candidates))
                for c in historian_candidates:
                    report = probe_candidate(
                        candidate=c,
                        model=secondary_model,
                        repo_name=probe_repo_name,
                        n_runs=probe_runs,
                    )
                    c["contamination"] = report.to_dict()
                    progress.advance(probe_task)

            # Display contamination summary
            if console:
                contaminated = [c for c in historian_candidates
                                if c.get("contamination", {}).get("recommendation") == "reject"]
                flagged = [c for c in historian_candidates
                           if c.get("contamination", {}).get("recommendation") == "flag"]
                clean = [c for c in historian_candidates
                         if c.get("contamination", {}).get("recommendation") == "accept"]
                console.print()
                console.print(f"  [dim]Contamination results: "
                              f"[green]{len(clean)} clean[/green] · "
                              f"[yellow]{len(flagged)} flagged[/yellow] · "
                              f"[red]{len(contaminated)} rejected[/red][/dim]")

                # Remove rejected candidates
                if contaminated:
                    before_count = len(all_candidates)
                    rejected_nums = {c.get("number") for c in contaminated}
                    all_candidates = [c for c in all_candidates
                                      if c.get("number") not in rejected_nums or c.get("source") != "historian"]
                    console.print(f"  [dim]Removed {before_count - len(all_candidates)} contaminated candidate(s)[/dim]")

                    if not all_candidates:
                        console.print()
                        console.print("  [yellow]All candidates were contaminated. No candidates to present.[/yellow]")
                        return

            log("probing", "complete",
                message=f"probed={len(historian_candidates)} clean={len(clean)} flagged={len(flagged)} rejected={len(contaminated)}",
                status="ok")

    # Harden candidates — add complexity twists
    # Hardening confirmation — interactive if --no-harden not specified
    # (Ask AFTER candidates are found so user knows what they're hardening)
    skip_hardening = no_harden_flag
    if not no_harden_flag and all_candidates:
        try:
            from rich.prompt import Confirm
            if console:
                console.print()
                skip_hardening = not Confirm.ask(
                    f"  [bold]Harden {len(all_candidates)} candidate(s)?[/bold] [dim](adds complexity twists to block obvious solutions)[/dim]",
                    default=True,
                    console=console
                )
            else:
                skip_hardening = input(f"  Harden {len(all_candidates)} candidate(s)? [Y/n]: ").strip().lower() == 'n'
        except ImportError:
            skip_hardening = False
    
    if skip_hardening:
        log("hardening", "skipped", message="User skipped hardening")
        if console:
            console.print()
            console.print("  [yellow]⚠ Skipping hardening[/yellow]")
            console.print("  [dim]Problems will be easier and may have obvious solutions.[/dim]")
    else:
        if console:
            console.print()
            console.print(f"  [dim]Hardening {len(all_candidates)} candidates...[/dim]")

        from repo_hunter.agents.hardener import harden_candidate

        # Staggered parallel hardening — 2 workers with 2s offset between launches.
        # Avoids dogpiling the rate limit while staying faster than pure sequential.
        import time as _time
        from concurrent.futures import ThreadPoolExecutor, as_completed

        total = len(all_candidates)
        _completed = [0]  # mutable counter for closure

        def _harden_one(idx, c):
            result = harden_candidate(c, profile, primary_model, secondary_model,
                                      user_task=user_task)
            _completed[0] += 1
            title = (c.get("title") or "")[:40]
            status = "[green]✓[/green]" if result else "[yellow]✗[/yellow]"
            complexity = result.get("complexity", "?") if result else "skipped"
            if console:
                console.print(f"  {status} [{_completed[0]}/{total}] {title} → {complexity}")
            return idx, result

        hardened_results: List[Optional[dict]] = [None] * total
        with ThreadPoolExecutor(max_workers=2) as ex:
            futures = []
            for i, c in enumerate(all_candidates):
                if i > 0:
                    _time.sleep(2)  # stagger to avoid simultaneous 429s
                futures.append(ex.submit(_harden_one, i, c))
            for future in as_completed(futures):
                idx, result = future.result()
                hardened_results[idx] = result

        # Filter out None results (candidates that couldn't be hardened or would be solved by known fix)
        skipped = len([c for c in hardened_results if c is None])
        all_candidates = [c for c in hardened_results if c is not None]
        status = "ok" if skipped == 0 else "warn"
        log("hardening", "complete", 
            message=f"{len(all_candidates)}/{len(hardened_results)} succeeded ({skipped} skipped: fix would work)",
            attempted=len(hardened_results),
            succeeded=len(all_candidates),
            skipped=skipped,
            status=status)

    # Generate briefs in parallel — also with live progress
    if console:
        console.print()
        console.print(f"  [dim]Synthesizing {len(all_candidates)} challenge briefs...[/dim]")

    # Sequential brief generation with live status
    for i, c in enumerate(all_candidates, 1):
        title = (c.get("title") or "")[:40]
        if console:
            console.print(f"  [dim]  [{i}/{len(all_candidates)}] brief: {title}...[/dim]")
        c["brief"] = generate_brief(c, secondary_model).to_dict()

    # Drop candidates whose brief generation failed completely (no title at all)
    all_candidates = [c for c in all_candidates if c.get("brief", {}).get("title")]
    if not all_candidates:
        if console:
            console.print("  [yellow]All briefs failed to generate.[/yellow]")
        return

    # Sort: when --task is set, relevance to the user's task wins; otherwise
    # rank by complexity (hardest first) then source priority.
    rank = {"hard": 0, "standard": 1, "easy": 2}
    source_priority = {"historian": 0, "scout": 1, "explorer": 2}
    if user_task:
        all_candidates.sort(key=lambda c: (
            -float(c.get("relevance_score", 0.0)),  # higher relevance first
            rank.get(c.get("brief", {}).get("complexity", "standard"), 1),
            source_priority.get(c.get("source", ""), 3),
        ))
    else:
        all_candidates.sort(key=lambda c: (
            rank.get(c.get("brief", {}).get("complexity", "standard"), 1),
            source_priority.get(c.get("source", ""), 3),
        ))

    # Save candidates pool if --save was requested
    save_path = None
    # Check sys.argv for --save flag since we're in a nested function
    import sys as _sys
    for i, arg in enumerate(_sys.argv):
        if arg == "--save" and i + 1 < len(_sys.argv):
            save_path = _sys.argv[i + 1]
            break
    if save_path:
        save_data = {
            "url": url,
            "user_task": user_task,
            "primary_model": primary_model,
            "secondary_model": secondary_model,
            "candidates": all_candidates,
            "profile": profile,
        }
        with open(save_path, "w") as f:
            json.dump(save_data, f, indent=2, default=str)
        if console:
            console.print()
            console.print(f"  [green]✓ Saved {len(all_candidates)} candidates to {save_path}[/green]")
            console.print(f"  [dim]Resume later with: repo-hunter --resume {save_path}[/dim]")
        return

    if console:
        console.print()
        console.print(
            f"  [bold]{len(all_candidates)} total candidates — presenting one-by-one (hardest first):[/bold]"
        )

    selected = prompt_one_by_one(console, all_candidates)
    if selected:
        # Stage 2 complete — discover
        try:
            from repo_hunter.tui.journey import display_journey
            brief = selected.get("brief", {})
            cx = brief.get("complexity", "?")
            title = brief.get("title", selected.get("title", ""))[:80]
            display_journey(
                console,
                just_completed_idx=1,
                completed_summary=f"picked candidate · complexity: {cx} · \"{title}\"",
            )
        except Exception:
            pass

        _run_dockerize(url, profile, primary_model, selected, user_task=user_task)


# -- Per-source discovery wrappers (silent — no UI prompts inside) ----------


def _discover_via_historian(url: str, token, on_progress=None, user_task: Optional[str] = None) -> List[dict]:
    """Mine candidates via PR-first approach (primary) + label-based fallback."""
    from repo_hunter.miners.pr_miner import run_pr_miner

    # Primary: PR-first mining (no label dependency)
    if on_progress:
        on_progress("mining merged PRs (PR-first)...")
    result = run_pr_miner(
        url, token=token, max_prs=500, top_n=15,
        on_progress=on_progress, user_task=user_task,
    )
    candidates = result.candidates

    if candidates:
        if on_progress:
            on_progress(f"PR miner: {len(candidates)} candidates ({result.prs_searched} PRs searched)")
        return candidates

    # Fallback: old label-based approach
    if on_progress:
        on_progress("PR miner found 0, trying label-based fallback...")
    from repo_hunter.agents.historian import run_historian
    fallback = run_historian(url, token=token, max_bugs=20, on_progress=on_progress, console=None,
                              user_task=user_task)
    return fallback.candidates


def _discover_via_scout(url: str, profile: dict, primary_model: str, repo_path, token,
                        on_progress=None, user_task: Optional[str] = None) -> List[dict]:
    from repo_hunter.utils.github import fetch_issues
    from repo_hunter.filters.prefilter import prefilter_issues
    from repo_hunter.agents.scout import run_scout

    if on_progress: on_progress("fetching open issues...")
    issues = fetch_issues(url, token, console=None)
    if not issues:
        if on_progress: on_progress("no open issues found")
        return []

    if on_progress: on_progress(f"prefiltering {len(issues)} issues...")
    survivors, _ = prefilter_issues(issues)
    if not survivors:
        if on_progress: on_progress("all issues filtered out")
        return []

    if on_progress: on_progress(f"evaluating {len(survivors)} survivors with LLM...")

    def on_batch(result, batch_num, total_batches):
        if on_progress:
            on_progress(f"batch {batch_num}/{total_batches} · {len(result.all_candidates)} candidates so far")

    result = run_scout(survivors, profile, primary_model, repo_path=repo_path,
                       on_batch_complete=on_batch, user_task=user_task)
    for c in result.all_candidates:
        c.setdefault("source", "scout")
    return result.all_candidates


def _discover_via_explorer(url: str, profile: dict, primary_model: str, repo_path,
                           on_progress=None, user_task: Optional[str] = None) -> List[dict]:
    from repo_hunter.agents.explorer import run_explorer

    # Cap explorer — most expensive source (1 LLM call per file)
    files_seen = {"count": 0}
    findings_seen = {"count": 0}
    MAX_FILES = 15
    MAX_FINDINGS = 8

    def should_continue() -> bool:
        return files_seen["count"] < MAX_FILES and findings_seen["count"] < MAX_FINDINGS

    def on_file_start(filepath: str, queue_size: int, pending_count: int = 0):
        if on_progress:
            on_progress(f"reading {filepath} · {files_seen['count']}/{MAX_FILES} files · {findings_seen['count']} findings")

    def on_file_done(filepath: str, num_findings: int):
        files_seen["count"] += 1
        findings_seen["count"] += num_findings
        if on_progress:
            on_progress(f"{files_seen['count']}/{MAX_FILES} files analyzed · {findings_seen['count']} findings")

    result = run_explorer(
        repo_path=repo_path,
        repo_profile=profile,
        model=primary_model,
        on_file_start=on_file_start,
        on_finding=None,       # collect only, no interactive picks
        on_file_done=on_file_done,
        should_continue=should_continue,
        user_task=user_task,
    )
    return result.findings


def _run_dockerize(url: str, profile: dict, primary_model: str, selected: dict,
                   user_task: Optional[str] = None):
    """Step 4: Dockerize the repo and verify tests can run inside the container.

    Param renamed from `model` → `primary_model` so the inner reference at the
    scaffold call site (line ~781) resolves. Previously this raised a silent
    NameError, swallowed by the surrounding try/except, which meant the scaffold
    step never actually ran for any user.
    """
    import subprocess
    from pathlib import Path

    from repo_hunter.core.steps.step4_dockerize import DockerizeStep

    try:
        from rich.console import Console
        console = Console()
    except ImportError:
        console = None

    repo_name = url.rstrip("/").split("/")[-1].replace(".git", "")
    repo_path = Path(f"/tmp/.repo-hunter/{repo_name}")
    issue_number = selected.get("number")

    if console:
        from repo_hunter.tui.dockerize import display_dockerize_intro
        display_dockerize_intro(console, repo_name, issue_number)

    # If this is a Historian candidate, check out the base_commit so we verify the
    # env at the SAME commit the emitted scaffold will run at — not HEAD.
    base_sha = (selected.get("fix_pr") or {}).get("base_sha")
    if base_sha and repo_path.exists():
        if console:
            console.print(f"  [dim]Checking out base_commit {base_sha[:8]} (broken state, before the fix)...[/dim]")
        try:
            subprocess.run(
                ["git", "-C", str(repo_path), "fetch", "--depth", "1", "origin", base_sha],
                capture_output=True, check=True, timeout=60,
            )
            subprocess.run(
                ["git", "-C", str(repo_path), "checkout", "--quiet", base_sha],
                capture_output=True, check=True, timeout=30,
            )
            if console:
                console.print(f"  [green]✓[/green] [dim]On base_commit {base_sha[:8]}[/dim]")
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
            if console:
                console.print(f"  [yellow]⚠[/yellow] [dim]Could not check out base_commit ({e}); building at HEAD instead[/dim]")

    # Pass the console so step4 can print live progress lines and elapsed-time
    # spinners around the long subprocess ops (docker build, docker run). Without
    # this, the user sees only the intro panel for minutes and can't tell whether
    # bondo is hung or compiling C++.
    step = DockerizeStep(console=console)
    result = step.run({"findings": profile}, repo_path, model=primary_model)
    
    # Log dockerize result
    findings = result.get("findings", result)
    tests = findings.get("smoke_test", {}).get("tests_collected", 0)
    status = "FAIL" if tests == 0 else "ok"
    log("dockerize", "complete",
        message=f"build_ok={findings.get('build_succeeded')} tests={tests}",
        build_succeeded=findings.get("build_succeeded"),
        build_attempts=findings.get("build_attempts"),
        tests_collected=tests,
        status=status)

    if console:
        from repo_hunter.tui.dockerize import display_dockerize_result
        display_dockerize_result(console, result, reasoning=result.get("reasoning"))
    else:
        import json
        print(json.dumps(result, indent=2, default=str))

    # Stage 3 complete — env. Only show if build actually succeeded.
    try:
        findings = result.get("findings", result)
        if findings.get("build_succeeded"):
            from repo_hunter.tui.journey import display_journey
            smoke = findings.get("smoke_test", {})
            tests = smoke.get("tests_collected", 0)
            exit_code = smoke.get("exit_code", -1)
            attempts = findings.get("build_attempts", 0)
            verdict = "all pass" if exit_code == 0 and tests > 0 else f"exit {exit_code}"
            summary = f"docker env built ({attempts} build attempt{'s' if attempts != 1 else ''}) · {tests} tests collected · {verdict}"
            display_journey(console, just_completed_idx=2, completed_summary=summary)

            # Step 5: Scaffold the task directory + runbook
            _run_scaffold(url, profile, primary_model, selected, result, user_task=user_task)
    except Exception:
        pass


def _run_scaffold(url: str, profile: dict, primary_model: str, selected: dict, dockerize_result: dict,
                  user_task: Optional[str] = None):
    """Step 5: Emit the task directory + RUNBOOK for the human.

    Param uses `primary_model` (not bare `model`) so the name is consistent with
    every caller in this file. This eliminates a recurring footgun where editors
    inside this function reach for `primary_model` (because that's what it's
    called everywhere upstream), get a silent NameError, and the surrounding
    `try/except` swallows it. See CHANGELOG entries 2026-04-21 / -22 / -23.
    """
    from pathlib import Path
    from repo_hunter.core.steps.step5_scaffold import ScaffoldStep, _slugify_task_name

    try:
        from rich.console import Console
        console = Console()
    except ImportError:
        console = None

    repo_name = url.rstrip("/").split("/")[-1].replace(".git", "")
    repo_path = Path(f"/tmp/.repo-hunter/{repo_name}")

    # Resolve output dir: env var (set by --out flag) > $REPO_HUNTER_TASK_DIR > ./repo-hunter-tasks
    default_root = os.environ.get("REPO_HUNTER_TASK_DIR") or "./repo-hunter-tasks"
    output_root = Path(default_root).expanduser().resolve()
    # Pass full context so the AAI hackathon naming convention can be assembled
    # ({user_id}_{org}__{repo}-{base_sha7}-v{env_sha7}). Falls back to a friendly
    # slug only when context is missing.
    task_name = _slugify_task_name(
        selected,
        profile=profile,
        dockerize_result=dockerize_result,
        repo_path=repo_path,
    )

    # Show the preview + prompt the user to confirm or change the dir
    if console:
        from repo_hunter.tui.scaffold import display_scaffold_preview, prompt_output_dir
        display_scaffold_preview(console, task_name, output_root)
        chosen = prompt_output_dir(console, output_root)
        if chosen is None:
            console.print("  [dim]Scaffold cancelled by user.[/dim]")
            return
        output_root = chosen

    step = ScaffoldStep()
    handoff_input = {
        "selected":         selected,
        "dockerize_result": dockerize_result,
        "profile":          profile,
        "output_root":      str(output_root),
        "user_task":        user_task,
    }
    result = step.run(handoff_input, repo_path, model=primary_model)

    if console:
        from repo_hunter.tui.scaffold import display_scaffold_result
        display_scaffold_result(console, result)

        # Stage 4 complete — scaffold
        from repo_hunter.tui.journey import display_journey
        findings = result.get("findings", result)
        n_files = len(findings.get("emitted_files", []))
        n_fail = len(findings.get("fail_to_pass", []))
        task_dir = findings.get("task_dir", "?")
        summary = f"task scaffolded · {n_files} files written · {n_fail} fail_to_pass tests extracted · see {task_dir}/RUNBOOK.md"
        display_journey(console, just_completed_idx=3, completed_summary=summary)


def main() -> int:
    """Entry point — wraps _run() with a top-level error handler so users always see the log path."""
    try:
        return _run() or 0
    except KeyboardInterrupt:
        print("\n  Interrupted.")
        return 130
    except SystemExit:
        raise
    except Exception as e:
        # Find the log path the run created (best-effort)
        from repo_hunter.core.logger import get_logger
        logger = get_logger()
        log_path = logger.log_path if logger else None

        try:
            from rich.console import Console
            console = Console()
            console.print()
            console.print(f"  [red]✗ Repo Hunter crashed: {type(e).__name__}: {e}[/red]")
            if log_path:
                console.print(f"  [dim]📝 Log: {log_path}[/dim]")
                console.print("  [dim]   Share this file when reporting the issue.[/dim]")
        except ImportError:
            print(f"\n  ✗ Repo Hunter crashed: {type(e).__name__}: {e}")
            if log_path:
                print(f"  Log: {log_path}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
