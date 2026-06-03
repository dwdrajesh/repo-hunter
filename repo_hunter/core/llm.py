from typing import Optional
"""LLM integration — shared identity + step reasoning via OpenAI-compatible API."""

import json
import os
import random
import time
from dataclasses import dataclass, field


# Rate-limit retry config — applies to every LLM call.
# Exponential backoff with jitter so parallel callers don't dogpile after the same wake-up.
RATE_LIMIT_MAX_RETRIES = 4
RATE_LIMIT_BASE_BACKOFF_SEC = 15.0
RATE_LIMIT_MAX_BACKOFF_SEC = 60.0

# Proactive global throttling — prevents the 429 storm before it happens.
# Min interval between any two LLM calls, process-wide. Tune via env var.
import threading
_THROTTLE_LOCK = threading.Lock()
_LAST_CALL_TIME = 0.0
_BACKOFF_UNTIL = 0.0
MIN_INTERVAL_SEC = float(os.environ.get("BONDO_LLM_MIN_INTERVAL_SEC", "1.5"))
BACKOFF_ON_429_SEC = float(os.environ.get("BONDO_LLM_429_BACKOFF_SEC", "30.0"))


def _throttle() -> None:
    """Enforce min interval between calls AND honor any active burn-in pause."""
    global _LAST_CALL_TIME
    with _THROTTLE_LOCK:
        now = time.time()
        if now < _BACKOFF_UNTIL:
            time.sleep(_BACKOFF_UNTIL - now)
            now = time.time()
        elapsed = now - _LAST_CALL_TIME
        if elapsed < MIN_INTERVAL_SEC:
            time.sleep(MIN_INTERVAL_SEC - elapsed)
        _LAST_CALL_TIME = time.time()


def _record_429() -> None:
    """Extend the global backoff window when a 429 is observed."""
    global _BACKOFF_UNTIL
    with _THROTTLE_LOCK:
        _BACKOFF_UNTIL = max(_BACKOFF_UNTIL, time.time() + BACKOFF_ON_429_SEC)


def _is_rate_limit_error(exc: Exception, msg: str) -> bool:
    """Detect 429 / rate-limit across SDK error types and free-form messages."""
    name = type(exc).__name__.lower()
    if "ratelimit" in name:
        return True
    msg_lc = msg.lower()
    return "429" in msg_lc or "rate limit" in msg_lc or "rate_limit" in msg_lc

BONDO_IDENTITY = """You are an agent inside Repo Hunter, a tool that helps engineers quickly orient themselves in open-source repositories they've never seen before and find containerizable, testable problems to work on.

Your job: take raw analysis findings about a repo and add intelligence. Reason about what matters, what's tricky, how to dockerize it, and what an engineer should know before diving in.

Be concise. Be specific. No fluff. Think like a senior engineer who just spent 10 minutes reading the repo and is now briefing a teammate."""


@dataclass
class LLMConfig:
    model: str = ""
    base_url: str = ""
    api_key: str = ""
    tokens_used: int = 0

    @classmethod
    def from_env(cls, model: Optional[str] = None) -> "LLMConfig":
        base_url = os.environ.get("OPENAI_API_BASE", "").rstrip("/")
        api_key = os.environ.get("OPENAI_API_KEY", "")
        if not model:
            model = "Llama-3.3-70B-Instruct"
        return cls(model=model, base_url=base_url, api_key=api_key)

    @property
    def available(self) -> bool:
        return bool(self.base_url and self.api_key)

    def call(
        self,
        system_prompt: str,
        user_content: str,
        caller: str = "unknown",
        purpose: str = "unspecified",
        json_mode: bool = False,
        json_schema: Optional[dict] = None,
        max_tokens: Optional[int] = None,
    ) -> Optional[dict]:
        """Call the LLM. `caller` and `purpose` are required for traceable logs.

        caller:      the agent/step making the call (e.g., "scout", "dockerize", "step3")
        purpose:     free-text intent (e.g., "eval_batch_3", "patch_smoke_failure")
        json_mode:   when True, request structured JSON output. Each provider implements
                     its own JSON-strict mode (response_format for openai-shim,
                     guided_decode_json_schema_strict for MetaGen).
        json_schema: optional JSON Schema dict. When provided alongside json_mode=True,
                     callers get strict schema-enforced output (vs loose json_object).
                     Falls back to json_object if the API rejects strict schema.
        max_tokens:  override the default (BONDO_LLM_MAX_TOKENS) for this call. Useful
                     for short auxiliary calls like title-recovery.
        """
        if not self.available:
            return None

        full_system = BONDO_IDENTITY + "\n\n" + system_prompt
        effective_max_tokens = max_tokens if max_tokens is not None else int(os.environ.get("BONDO_LLM_MAX_TOKENS", "4096"))

        # Build provider chain: metacode (Avocado) → llmvm (Avocado) → gateway (Llama) → meta-code -p (Sonnet)
        from repo_hunter.core.llm_providers import get_provider, MetaCodeProvider, LlmvmProvider
        providers = []

        metacode = MetaCodeProvider()
        if metacode.available:
            providers.append(("metacode/avocado", metacode))

        llmvm = LlmvmProvider()
        if llmvm.available:
            providers.append(("llmvm/avocado", llmvm))

        gateway = get_provider()
        providers.append(("gateway", gateway))

        # Try each provider in order; retry within each on rate limits
        last_error_msg = ""
        for provider_label, provider in providers:
            for attempt in range(RATE_LIMIT_MAX_RETRIES + 1):
                _throttle()
                try:
                    start = time.time()
                    result = provider.complete(
                        system_prompt=full_system,
                        user_content=user_content,
                        model=self.model,
                        max_tokens=effective_max_tokens,
                        json_mode=json_mode,
                        json_schema=json_schema,
                    )
                    latency_ms = int((time.time() - start) * 1000)

                    if result.total_tokens:
                        self.tokens_used += result.total_tokens

                    effective_model = getattr(provider, "last_model_used", None) or self.model
                    full_label = f"{provider.name}+{effective_model}"

                    from repo_hunter.core.logger import get_logger, log
                    log("llm_provider", "call",
                        message=f"caller={caller} purpose={purpose} provider={full_label} latency_ms={latency_ms} tokens={result.prompt_tokens}/{result.completion_tokens}",
                        status="ok" if not result.error else "warn")
                    logger = get_logger()
                    if logger:
                        logger.log_llm_call(
                            caller=caller, purpose=purpose, model=effective_model,
                            prompt_tokens=result.prompt_tokens,
                            completion_tokens=result.completion_tokens,
                            latency_ms=latency_ms,
                        )

                    if result.error:
                        if _is_rate_limit_error(Exception(result.error), result.error) and attempt < RATE_LIMIT_MAX_RETRIES:
                            _record_429()
                            last_error_msg = result.error
                            backoff = min(
                                RATE_LIMIT_BASE_BACKOFF_SEC * (2 ** attempt) + random.uniform(0, 2),
                                RATE_LIMIT_MAX_BACKOFF_SEC,
                            )
                            time.sleep(backoff)
                            continue
                        last_error_msg = result.error
                        break  # non-rate-limit error — try next provider

                    if json_mode:
                        if result.parsed is not None:
                            return result.parsed
                        return {"error": "Provider returned no parsed JSON"}

                    return {"text": result.raw_text}

                except Exception as e:
                    error_msg = str(e)
                    last_error_msg = error_msg

                    if _is_rate_limit_error(e, error_msg) and attempt < RATE_LIMIT_MAX_RETRIES:
                        _record_429()
                        backoff = min(
                            RATE_LIMIT_BASE_BACKOFF_SEC * (2 ** attempt) + random.uniform(0, 2),
                            RATE_LIMIT_MAX_BACKOFF_SEC,
                        )
                        time.sleep(backoff)
                        continue

                    last_error_msg = error_msg
                    break  # non-rate-limit exception — try next provider
            else:
                # Rate limit retries exhausted for this provider — try next
                from repo_hunter.core.logger import log
                log("llm_provider", "provider_exhausted",
                    message=f"{provider_label} rate-limited after {RATE_LIMIT_MAX_RETRIES} retries; trying next",
                    status="warn")
                continue

        truncated = last_error_msg[:200] + "..." if len(last_error_msg) > 200 else last_error_msg
        from repo_hunter.core.logger import get_logger
        logger = get_logger()
        if logger:
            logger.log_llm_call(
                caller=caller, purpose=purpose, model=self.model,
                error=f"all providers exhausted",
            )
        return {"error": f"all providers exhausted: {truncated}"}


STEP3_PROMPT = """You are the Analyzer. You receive a structured briefing about a repository and produce a crisp assessment.

Respond with JSON containing exactly these fields:

{
  "summary": "1 sentence. What this repo does and who uses it. No fluff.",
  "docker_strategy": "1 sentence. Base image + install command + the one gotcha that matters.",
  "testable_areas": ["3-5 specific areas", "use function/module names when possible", "not generic categories"],
  "gotchas": ["1-2 specific things that WILL trip you up when dockerizing or testing", "not generic warnings"],
  "whats_next": "1 sentence. What Repo Hunter will do next with this analysis — finding bugs/features to containerize, generating Dockerfiles, creating test scaffolds."
}

Rules:
- Be specific to THIS repo. Reference actual files, modules, commands.
- No generic advice like "read the docs" or "explore the codebase."
- Every bullet should contain something you can only know by reading THIS repo.
- "whats_next" is about Repo Hunter's next actions, NOT instructions for the user.
- Max 15 words per bullet point. Shorter is better."""
