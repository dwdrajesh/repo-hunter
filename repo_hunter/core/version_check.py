from typing import Optional
"""Version check — detect if the editable install is behind origin/main.

Non-blocking: runs in a daemon thread on startup. Stores the result and
displays a soft "btw, new version available" footer at a clean boundary.

Silent on every failure mode (offline, not editable, detached HEAD, etc.).
Never blocks startup. 3-second hard cap on git operations.
"""

import subprocess
import threading
from pathlib import Path


GIT_TIMEOUT_SEC = 3

# Module-level result populated by the background thread.
# Read by display_update_notice() at a clean boundary in cli.py.
_result_lock = threading.Lock()
_result: Optional[dict] = None
_thread: Optional[threading.Thread] = None


def start_check_async() -> None:
    """Kick off the version check in a daemon thread. Returns immediately."""
    global _thread
    _thread = threading.Thread(target=_check_worker, daemon=True)
    _thread.start()


def display_update_notice(console=None) -> None:
    """If the background check found an update, print a soft notice.

    Call at a clean boundary (e.g., end of main). Waits up to 1s for the
    thread to finish — if still running, skip silently.
    """
    if _thread is not None:
        _thread.join(timeout=1.0)

    with _result_lock:
        result = _result

    if result is None:
        return

    behind = result["behind"]
    cmd = result["cmd"]
    suffix = result["suffix"]
    plural = "s" if behind != 1 else ""

    if console:
        try:
            console.print()
            console.print(
                f"  [dim]btw — new repo-hunter version available ({behind} commit{plural} behind{suffix})[/dim]"
            )
            console.print(f"  [dim]    update: {cmd}[/dim]")
            return
        except Exception:
            pass

    print(f"\n  btw — new repo-hunter version available ({behind} commit{plural} behind{suffix})")
    print(f"      update: {cmd}")


def _check_worker() -> None:
    """Background thread body. Populates _result if an update is available."""
    global _result

    source_dir = _find_source_dir()
    if source_dir is None:
        return

    try:
        branch = _git(source_dir, "rev-parse", "--abbrev-ref", "HEAD")
        if branch in ("HEAD", "", None):
            return  # detached HEAD — skip

        _git(source_dir, "fetch", "--quiet", "origin", "main")

        behind_str = _git(source_dir, "rev-list", "--count", "HEAD..origin/main")
        if behind_str is None:
            return
        behind = int(behind_str)
        if behind <= 0:
            return

        diff = _git(source_dir, "diff", "--name-only", "HEAD..origin/main")
        pyproject_changed = diff is not None and "pyproject.toml" in diff.splitlines()

        if pyproject_changed:
            cmd = f"cd {source_dir} && git pull && pipx install -e . --force"
            suffix = ", deps changed"
        else:
            cmd = f"cd {source_dir} && git pull"
            suffix = ""

        with _result_lock:
            _result = {"behind": behind, "cmd": cmd, "suffix": suffix}
    except (subprocess.SubprocessError, ValueError, OSError):
        return


def _find_source_dir() -> Optional[Path]:
    """Locate the bondo source repo root, if installed editable."""
    try:
        import repo_hunter
        package_dir = Path(bondo.__file__).resolve().parent
        repo_root = package_dir.parent
        if (repo_root / ".git").exists():
            return repo_root
    except Exception:
        pass
    return None


def _git(cwd: Path, *args: str) -> Optional[str]:
    """Run git with a hard timeout. Returns stripped stdout, or None on failure."""
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SEC,
        )
        if result.returncode != 0:
            return None
        return result.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return None
