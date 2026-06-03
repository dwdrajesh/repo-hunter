from typing import List, Optional
"""Model discovery — find and test available models on the API gateway.

Caches working models for 7 days. Re-discovers on error or cache expiry.
"""

import json
import os
import time
import urllib.request
import urllib.error


MODEL_CACHE_FILE = os.path.expanduser("~/.config/repo-hunter/models_cache.json")
MODEL_CACHE_EXPIRY_DAYS = 7


# Models we know how to use, grouped by family
# Only Meta models are supported
KNOWN_MODELS = {
    "llama4": {
        "pattern": "Llama-4",
        "family": "Llama 4",
        "style": "bold green",
    },
    "llama3": {
        "pattern": "Llama-3",
        "family": "Llama 3",
        "style": "bold cyan",
    },
    "avocado": {
        "pattern": "avocado",
        "family": "Avocado",
        "style": "bold yellow",
    },
}

# Rank models within each family (higher = better)
MODEL_RANK = {
    "Llama-4-Maverick": 100,
    "Llama-4-Scout": 90,
    "Llama-3.3-70B": 80,
    "Llama-3.3-8B": 50,
    "avocado-tier5": 95,
    "avocado-tier4": 85,
}


def sanitize_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if not url.startswith("http"):
        url = "https://" + url
    return url


def discover_models(base_url: str, api_key: str, console=None, force_refresh: bool = False) -> List[dict]:
    """Discover, filter, and test models on the API gateway.

    Caches results for 7 days. Returns cached if fresh.
    """
    def status(msg):
        if console:
            console.print(f"  [dim]{msg}[/dim]")

    # Check cache first
    if not force_refresh:
        cached = _load_model_cache()
        if cached:
            status(f"Using cached model list ({len(cached)} models, less than 7 days old)")
            return cached

    # 1. Fetch available models
    status("Fetching available models...")
    available = _fetch_models(base_url, api_key)
    if not available:
        status("[red]Could not fetch model list from API[/red]")
        # Fall back to cache even if expired
        cached = _load_model_cache(ignore_expiry=True)
        if cached:
            status(f"[yellow]Using expired cache as fallback ({len(cached)} models)[/yellow]")
            return cached
        return []

    status(f"Found {len(available)} models on gateway")

    # 2. Filter to known/supported models
    supported = _filter_supported(available)
    if not supported:
        status("[red]No supported models found (looking for Llama, Avocado)[/red]")
        return []

    status(f"Matched {len(supported)} supported models")

    # 3. Test each with a quick health check
    status("Testing model availability...")
    working = []
    for model in supported:
        ok = _test_model(base_url, api_key, model["id"])
        if ok:
            model["status"] = "ok"
            working.append(model)
            status(f"  [green]✓[/green] {model['id']}")
        else:
            status(f"  [red]✗[/red] {model['id']}")

    if not working:
        status("[red]No models passed health check[/red]")
        return []

    status(f"[green]{len(working)} models ready[/green]")

    # 4. Sort by rank (best first)
    working.sort(key=lambda m: m.get("rank", 0), reverse=True)

    # 5. Cache results
    _save_model_cache(working)

    return working


def invalidate_model_cache():
    """Force re-discovery on next run. Call when a model errors during use."""
    try:
        if os.path.exists(MODEL_CACHE_FILE):
            os.remove(MODEL_CACHE_FILE)
    except OSError:
        pass


def _load_model_cache(ignore_expiry: bool = False) -> Optional[List[dict]]:
    try:
        if not os.path.exists(MODEL_CACHE_FILE):
            return None
        with open(MODEL_CACHE_FILE) as f:
            data = json.load(f)
        if not ignore_expiry:
            cached_at = data.get("_cached_at", 0)
            age_days = (time.time() - cached_at) / 86400
            if age_days > MODEL_CACHE_EXPIRY_DAYS:
                return None
        return data.get("models", [])
    except (json.JSONDecodeError, OSError):
        return None


def _save_model_cache(models: List[dict]):
    try:
        config_dir = os.path.dirname(MODEL_CACHE_FILE)
        os.makedirs(config_dir, exist_ok=True)
        with open(MODEL_CACHE_FILE, "w") as f:
            json.dump({"_cached_at": time.time(), "models": models}, f, indent=2)
    except OSError:
        pass


def _fetch_models(base_url: str, api_key: str) -> List[str]:
    try:
        req = urllib.request.Request(
            f"{base_url}/models",
            headers={"Authorization": f"Bearer {api_key}"},
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
            return [m["id"] for m in data.get("data", [])]
    except Exception:
        return []


def _filter_supported(available: List[str]) -> List[dict]:
    supported = []
    for model_id in available:
        for key, info in KNOWN_MODELS.items():
            if info["pattern"].lower() in model_id.lower():
                rank = _get_rank(model_id)
                badge = _get_badge(model_id, rank)
                note = _get_note(model_id, info["family"])
                supported.append({
                    "id": model_id,
                    "family": info["family"],
                    "style": info["style"],
                    "rank": rank,
                    "badge": badge,
                    "note": note,
                })
                break
    return supported


def _test_model(base_url: str, api_key: str, model_id: str) -> bool:
    try:
        payload = json.dumps({
            "model": model_id,
            "messages": [{"role": "user", "content": "Say OK"}],
            "max_tokens": 5,
        }).encode()

        req = urllib.request.Request(
            f"{base_url}/chat/completions",
            data=payload,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status == 200
    except Exception:
        return False


def _get_rank(model_id: str) -> int:
    for prefix, rank in MODEL_RANK.items():
        if prefix.lower() in model_id.lower():
            return rank
    return 50


def _get_badge(model_id: str, rank: int) -> str:
    if rank >= 95:
        return "✦ recommended"
    if rank >= 85:
        return "capable"
    if rank >= 75:
        return "reliable"
    return "available"


def _get_note(model_id: str, family: str) -> str:
    mid = model_id.lower()

    if "maverick" in mid:
        return "128 experts · strongest reasoning · $0"
    if "scout" in mid:
        return "16 experts · fast & efficient · $0"
    if "70b" in mid:
        return "Battle-tested · fast · proven quality · $0"
    if "8b" in mid:
        return "Ultra-fast · lightweight · $0"
    if "tier5" in mid:
        return "Most capable Avocado · $0"
    if "tier4" in mid:
        return "Fast Avocado · good for quick analysis · $0"
    return f"{family} model · $0"
