"""Step 0: Clone — get the repo locally.

Input:  { url }
Python: git clone --depth 1
LLM:    none
Output: { repo_path, url, repo_name, clone_time }
"""

import time
from pathlib import Path

from repo_hunter.core.cloner import clone_repo
from repo_hunter.core.pipeline import Step


class CloneStep(Step):
    name = "step0_clone"

    def extract_handoff(self, previous_data: dict) -> dict:
        return {"url": previous_data.get("url", "")}

    def gather(self, handoff: dict, repo_path: Path) -> dict:
        url = handoff["url"]
        start = time.time()
        cloned_path = clone_repo(url)
        elapsed = round(time.time() - start, 2)

        repo_name = url.rstrip("/").split("/")[-1].replace(".git", "")

        return {
            "url": url,
            "repo_name": repo_name,
            "repo_path": str(cloned_path),
            "clone_time_sec": elapsed,
        }
