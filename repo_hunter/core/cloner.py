import shutil
import subprocess
import time
from pathlib import Path

from repo_hunter.core.logger import get_logger, log

CACHE_DIR = Path("/tmp/.repo-hunter")


def clone_repo(url: str) -> Path:
    """Shallow clone repo to /tmp/.repo-hunter/<name>/"""
    name = url.rstrip("/").split("/")[-1]
    if name.endswith(".git"):
        name = name[:-4]

    dest = CACHE_DIR / name

    if dest.exists():
        log("cloner", "cache_hit", message=f"reusing {dest}")
        print(f"Using cached clone at {dest}")
        return dest

    dest.parent.mkdir(parents=True, exist_ok=True)

    cmd = ["git", "clone", "--depth", "1", url, str(dest)]
    start = time.time()
    result = subprocess.run(cmd, capture_output=True, text=True)
    duration_ms = int((time.time() - start) * 1000)

    logger = get_logger()
    if logger:
        logger.log_subprocess(
            "cloner", "git_clone", cmd,
            exit_code=result.returncode, duration_ms=duration_ms,
            stderr_tail=result.stderr or "",
            url=url, dest=str(dest),
        )

    if result.returncode != 0:
        raise RuntimeError(f"Clone failed: {result.stderr}")

    return dest


def clear_cache():
    """Remove all cached clones."""
    if CACHE_DIR.exists():
        shutil.rmtree(CACHE_DIR)
        print(f"Cleared cache at {CACHE_DIR}")
    else:
        print("No cache to clear.")
