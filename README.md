# Bondo

One command to orient yourself in any repo, find real bugs, and scaffold evaluation tasks with verified Docker environments.

```bash
bondo https://github.com/pallets/flask
```

Bondo clones a repo, profiles its stack, discovers real bugs from 3 parallel sources (closed PRs, open issues, code analysis), builds a verified Docker environment, and emits a ready-to-use task directory with Dockerfile, tests, and runbook.

## Install

```bash
git clone https://github.com/mrjasan/bondo.git
cd bondo
pipx install -e .
```

**If you don't have pipx:**
```bash
brew install pipx   # or: pip install pipx
pipx ensurepath
```

### Verify, upgrade, uninstall
```bash
bondo --version                  # bondo 0.1.12
bondo --help

cd ~/path/to/bondo && git pull   # upgrade — editable install picks up changes live
cd ~ && pipx uninstall bondo     # uninstall (cd out of bondo dir or pipx will treat 'bondo' as a path)
```

## Quick Start

### 1. Set up API credentials

Bondo requires an OpenAI-compatible API endpoint that serves Meta models (Avocado, Llama 4, Llama 3). Only Meta model families are supported — other models on the endpoint will be filtered out.

```bash
export OPENAI_API_KEY="your-api-key"
export OPENAI_API_BASE="https://your-api-endpoint.com/v1"
```

Or just run `bondo` — on first run it prompts for these and saves them to `~/.config/bondo/credentials` (permissions `600`) so you only do it once.

### 2. (Optional) GitHub token

A GitHub token raises the API rate limit from 60 to 5,000 requests/hour. Without one, large repos may hit rate limits.

```bash
export GITHUB_TOKEN="ghp_..."
```

If you have the `gh` CLI installed and authenticated, Bondo auto-discovers your token from `~/.config/gh/hosts.yml`.

### 3. Run it

```bash
bondo https://github.com/facebook/docusaurus
```

Bondo will:
1. Clone the repo (shallow, cached at `/tmp/.bondo/`)
2. Detect language, deps, and test framework
3. Ask you to pick a secondary model for validation
4. Run 3 discovery sources in parallel (Historian, Scout, Explorer)
5. Present candidates one-by-one — pick one to dockerize
6. Build and verify a Docker environment
7. Scaffold a task directory with Dockerfile, tests, and runbook

## Usage

```
bondo [url] [options]
```

### No URL — repo picker

Run `bondo` with no arguments to get an interactive picker with 25 curated repos (React, Docusaurus, Jest, etc.) plus a custom URL option.

```bash
bondo
```

### Flags

| Flag | Description |
|---|---|
| `--clean` | Delete all cached clones from `/tmp/.bondo/`. Can combine with a URL. |
| `--raw` | Print the raw repo profile as JSON (no TUI, no discovery) |
| `--briefing` | Print the LLM-ready briefing document (no TUI, no discovery) |
| `--task "DESC"` | Focus discovery on a specific problem. Filters and ranks candidates by relevance. |
| `--sources LIST` | Discovery sources to run (comma-separated: `historian,scout,explorer`). Interactive picker if omitted. |
| `--no-harden` | Skip hardening step. Problems will be easier. Interactive confirmation if omitted. |
| `--probe` | Run contamination probes on Historian candidates before hardening. |
| `--probe-runs N` | Number of probe runs for statistical stability (default: 3). |
| `--model MODEL` | Use a specific model ID for all LLM calls. Skips model discovery and picker. |
| `--out DIR` | Override output directory for scaffolded tasks |
| `--version` | Print version and exit |

### Examples

```bash
# Analyze a repo end-to-end
bondo https://github.com/pallets/flask

# Clear cached clones, then analyze
bondo --clean https://github.com/pallets/flask

# Just the raw profile JSON (useful for scripting)
bondo https://github.com/pallets/flask --raw

# Just the LLM briefing document
bondo https://github.com/pallets/flask --briefing

# Force a specific model (skip discovery + picker)
bondo https://github.com/pallets/flask --model Llama-4-Maverick-17B-128E-Instruct-FP8

# Focus discovery on a specific problem
bondo https://github.com/pallets/flask --task "fix race condition in url_for"

# Only run Historian source (fastest, highest quality)
bondo https://github.com/pallets/flask --sources historian

# Skip hardening (baseline benchmarking)
bondo https://github.com/pallets/flask --no-harden

# Check for training data contamination
bondo https://github.com/pallets/flask --probe --probe-runs 5

# Scaffold tasks into a custom directory
bondo https://github.com/pallets/flask --out ~/my-tasks

# Clear cache only (no analysis)
bondo --clean
```

## How It Works

Bondo runs a 4-phase pipeline. All models are Meta-internal (Llama 4 + Avocado). No external models (Claude, GPT, etc.) are used.

**Phase 1 — Orient** (mostly local, one LLM call)
Clone the repo, detect language/deps/test framework (26+ languages supported, including Lean 4), detect runtime version from project metadata (26+ version files: `.python-version`, `go.mod`, `build.gradle`, `rust-toolchain.toml`, `lean-toolchain`, etc.), infer system dependencies (530+ package→apt mappings across 13 languages, including Python build-backend detection for meson-python/Cython/scikit-build projects), read CI configs and docs, synthesize a repo profile.

**Phase 2 — Discover** (3 parallel LLM-backed sources)
- **Historian**: Mines closed bugs with merged fix PRs — the SWE-Bench gold signal. Extracts base commit, fix diff, and test names.
- **Scout**: Fetches open GitHub issues, prefilters for quality, evaluates with LLM in batches.
- **Explorer**: Crawls source files following the import graph, looking for bugs and improvements.

Weak seeds (typo fixes, version bumps, null checks) are auto-filtered. Remaining candidates are hardened with a 3-pass adversarial flow (Maverick initial → Avocado critique → Maverick final) using 7 hardening techniques, then assessed with a 10-item Intrinsic Complexity Score (ICS, 0-100). Historian candidates are contamination-probed with 5 probe types — contaminated candidates are auto-rejected. You pick one interactively.

**Phase 3 — Dockerize**
Tries 3 tiers: adapt the repo's existing Dockerfile (Tier 1) → extract from CI config (Tier 2) → enhanced heuristic with preassemble/assemble layer caching (Tier 3). Generates .dockerignore, validates apt package names, detects nested project roots for correct WORKDIR. All images fully qualified with `docker.io/library/` prefix for podman compatibility. Self-healing retry loop with DNS/infra detection, proxy block preservation (re-injects ARG/ENV proxy after every FROM in multi-stage builds), language-aware timeouts (1200s for C++/Scala), `--prefer-binary` pip installs. LLM calls use a 3-provider chain: Avocado via MetaCode (primary) → Avocado via llmvm → Llama gateway, each with independent retry budgets.

**Phase 4 — Scaffold**
Emits a complete task directory with verified Dockerfile, test config, oracle solution scaffold, `task_card.json` (full complexity/contamination/hardening metadata), and a human-facing runbook. Hardened candidates get constraint enforcement test stubs in the runbook. See [Output](#output) for the file structure.

## Configuration

### Environment variables

| Variable | Purpose | Required? |
|---|---|---|
| `OPENAI_API_KEY` | API key for your OpenAI-compatible endpoint | Yes (or saved in credentials file) |
| `OPENAI_API_BASE` | Base URL of your API endpoint | Yes (or saved in credentials file) |
| `GITHUB_TOKEN` | GitHub personal access token (raises rate limit to 5,000 req/hr) | Optional (auto-discovered from `gh` CLI) |
| `BONDO_TASK_DIR` | Default output directory for scaffolded tasks | Optional (defaults to `./bondo-tasks`) |
| `BONDO_LLM_PROVIDER` | LLM provider backend (`llama-shim`, `llama-native`, `metagen`, `llmvm`, `hybrid`) | Optional (defaults to `llama-shim`) |
| `BONDO_HARDENER_MODE` | Hardening mode (`adversarial`, `single`, `legacy`) | Optional (defaults to `adversarial`) |
| `BONDO_BUILD_TIMEOUT_SEC` | Docker build timeout in seconds | Optional (defaults to 1200 for C++/Scala, 600 otherwise) |
| `BONDO_DOCKER_NETWORK` | Docker network mode for build/run (e.g., `host` for rootless podman on devvms) | Optional (omitted by default — works on macOS Docker Desktop) |

### Config files

| Path | What it stores |
|---|---|
| `~/.config/bondo/credentials` | Saved `api_key` and `base_url` from first-run setup |
| `~/.config/bondo/models_cache.json` | Cached list of working models (auto-refreshes every 7 days) |

### Clone cache

Repos are shallow-cloned to `/tmp/.bondo/<repo-name>/` and reused on subsequent runs. To clear:

```bash
bondo --clean
```

### Model selection

Bondo only supports Meta models — regardless of what your API endpoint offers, only these families will appear in the gateway model picker:

- **Llama 4** (Maverick, Scout)
- **Llama 3** (70B, 8B)
- **Avocado** (if served by your gateway — typically llmvm-only, see below)

Bondo uses a dual-model setup:
- **Primary model**: Auto-selected from the best available gateway model (typically Llama 4 Maverick). Used for discovery, analysis, and hardening passes 1 & 3.
- **Secondary model**: You pick from the remaining gateway models at runtime. Used for critique (hardening pass 2), validation, and brief generation.

**Avocado** is not available on most HTTP gateways — it's accessed via the `llmvm` CLI. When `llmvm` is installed, Bondo uses Avocado automatically for hardening (via `llmvm -pr openai -m avocado_dvsc_tester`). No setup needed beyond having `llmvm` on your PATH.

Use `--model` to skip the interactive picker and use one model for everything.

The model list is discovered from your API's `/models` endpoint, filtered to the supported Meta families above, health-checked, and cached for 7 days.

## Output

### Output directory precedence

1. `--out DIR` flag (highest priority)
2. `$BONDO_TASK_DIR` environment variable
3. `./bondo-tasks` (default, relative to cwd)

### Task directory structure

Each scaffolded task lives in a directory named per the AAI hackathon convention:
`{user_id}_{github_org}__{repo_name}-{base_commit_short}-v{environment_sha}/`
(e.g. `jdoe_pallets__flask-abc1234-vea4efc3`).

```
bondo-tasks/{user_id}_{org}__{repo}-{base_sha7}-v{env_sha7}/
  environment/
    Dockerfile          # Verified — builds and passes smoke tests
  instruction.md        # BLANK — you write this (must be human-authored, no LLM)
  task.toml             # Task metadata; tags include "SWEBench-External"
  tests/
    config.json         # Base commit, patch, test_patch, fail_to_pass, pass_to_pass
    test.sh             # Test runner script
    run_script.sh       # Verifier entry point (writes reward.txt)
  solution/
    solve.sh            # Gold patch — from fix PR if available, otherwise TODO
  RUNBOOK.md            # Step-by-step guide for what to do next
  README.md             # Submission template — task description, completion rates, observations
```

Start with `RUNBOOK.md` after Bondo finishes — it tells you what's auto-filled, what needs human input, and how to verify the task. Then fill in `README.md` once you've run the model evaluations.

---

## Changelog

See [CHANGELOG.md](CHANGELOG.md) for the full release history — what shipped, what broke, what got fixed, and why.
