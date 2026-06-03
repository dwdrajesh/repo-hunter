from typing import Optional, Union, Tuple, List
"""LLM provider abstraction — swap between Llama API (openai-shim) and MetaGen direct SDK."""

import json
import os
import re
import subprocess
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field


PROVIDER_LLAMA_SHIM = "llama-shim"
PROVIDER_LLAMA_NATIVE = "llama-native"
PROVIDER_METAGEN = "metagen"
PROVIDER_LLMVM = "llmvm"
PROVIDER_HYBRID = "hybrid"
PROVIDER_METACODE = "metacode"

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

DEFAULT_LLAMA_NATIVE_BASE_URL = "https://api.llama.com/v1"

AVOCADO_MODEL = "avocado"
DEFAULT_PREFER_MODEL = "avocado"


def _extract_json_from_text(raw: str) -> Optional[Union[dict, list]]:
    """Best-effort JSON extraction from a free-form text response."""
    if not raw or not raw.strip():
        return None

    stripped = raw.strip()

    # If the response is already raw JSON (the common case under strict json_schema),
    # parse it directly. We must NOT run markdown-fence stripping here, because the
    # JSON content itself may contain literal "```json" or "```" substrings inside
    # string fields (e.g., a `reasoning` or `hardened_body` discussing code fencing),
    # which would corrupt a perfectly valid payload.
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            return json.loads(stripped)
        except json.JSONDecodeError as e:
            if "Extra data" in str(e):
                decoder = json.JSONDecoder()
                result, _ = decoder.raw_decode(stripped)
                return result
            # Fall through to fence-strip recovery only if direct parse failed.

    raw = stripped
    if "```json" in raw:
        raw = raw.split("```json")[1].split("```")[0]
    elif "```" in raw:
        raw = raw.split("```")[1].split("```")[0]

    raw = raw.strip()
    if not raw.startswith("{") and not raw.startswith("["):
        for start_char, end_char in [("{", "}"), ("[", "]")]:
            start = raw.find(start_char)
            if start >= 0:
                end = raw.rfind(end_char)
                if end > start:
                    raw = raw[start:end + 1]
                    break

    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        if "Extra data" in str(e):
            decoder = json.JSONDecoder()
            result, _ = decoder.raw_decode(raw)
            return result
        raise


@dataclass
class ProviderResult:
    """Uniform return shape across providers so LLMConfig stays provider-agnostic."""
    parsed: Optional[Union[dict, list]] = None
    raw_text: str = ""
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    json_mode_used: bool = False
    error: Optional[str] = None


class LLMProvider(ABC):
    name: str = "base"

    @abstractmethod
    def complete(
        self,
        system_prompt: str,
        user_content: str,
        model: str,
        max_tokens: Optional[int] = None,
        json_mode: bool = False,
        json_schema: Optional[dict] = None,
        temperature: float = 0.3,
    ) -> ProviderResult:
        ...


class LlamaShimProvider(LLMProvider):
    """OpenAI-compatible shim — current default path. Uses OPENAI_API_BASE / OPENAI_API_KEY."""
    name = PROVIDER_LLAMA_SHIM

    def __init__(self, base_url: Optional[str] = None, api_key: Optional[str] = None) -> None:
        self.base_url = (base_url or os.environ.get("OPENAI_API_BASE", "")).rstrip("/")
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")

    @property
    def available(self) -> bool:
        return bool(self.base_url and self.api_key)

    def complete(
        self,
        system_prompt: str,
        user_content: str,
        model: str,
        max_tokens: Optional[int] = None,
        json_mode: bool = False,
        json_schema: Optional[dict] = None,
        temperature: float = 0.3,
    ) -> ProviderResult:
        if not self.available:
            return ProviderResult(error="LlamaShimProvider not configured (OPENAI_API_BASE/OPENAI_API_KEY missing)")

        from openai import OpenAI

        client = OpenAI(base_url=self.base_url, api_key=self.api_key)
        create_kwargs: dict = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": temperature,
        }
        if max_tokens:
            create_kwargs["max_tokens"] = max_tokens

        json_mode_used = False
        strict_schema_used = False
        if json_mode:
            if json_schema:
                create_kwargs["response_format"] = {
                    "type": "json_schema",
                    "strict": True,
                    "json_schema": {
                        "name": json_schema.get("title", "structured_output") if isinstance(json_schema, dict) else "structured_output",
                        "schema": json_schema,
                    },
                }
                strict_schema_used = True
            else:
                create_kwargs["response_format"] = {"type": "json_object"}
            json_mode_used = True

        try:
            response = client.chat.completions.create(**create_kwargs)
        except Exception as rf_exc:
            rf_msg = str(rf_exc).lower()
            if strict_schema_used and (
                "json_schema" in rf_msg
                or "response_format" in rf_msg
                or "strict" in rf_msg
                or "unsupported" in rf_msg
                or "not supported" in rf_msg
                or "invalid" in rf_msg
            ):
                from repo_hunter.core.logger import log
                log("llm_provider", "json_schema_unsupported",
                    message=f"model {model} rejected strict json_schema; retrying with json_object",
                    status="warn")
                create_kwargs["response_format"] = {"type": "json_object"}
                strict_schema_used = False
                try:
                    response = client.chat.completions.create(**create_kwargs)
                except Exception as rf_exc2:
                    rf_msg2 = str(rf_exc2).lower()
                    if (
                        "response_format" in rf_msg2
                        or "json_object" in rf_msg2
                        or "unsupported" in rf_msg2
                        or "not supported" in rf_msg2
                        or "invalid" in rf_msg2
                    ):
                        log("llm_provider", "json_mode_unsupported",
                            message=f"model {model} rejected response_format; retrying without",
                            status="warn")
                        create_kwargs.pop("response_format", None)
                        json_mode_used = False
                        response = client.chat.completions.create(**create_kwargs)
                    else:
                        raise
            elif json_mode_used and (
                "response_format" in rf_msg
                or "json_object" in rf_msg
                or "unsupported" in rf_msg
                or "not supported" in rf_msg
                or "invalid" in rf_msg
            ):
                from repo_hunter.core.logger import log
                log("llm_provider", "json_mode_unsupported",
                    message=f"model {model} rejected response_format; retrying without",
                    status="warn")
                create_kwargs.pop("response_format", None)
                json_mode_used = False
                response = client.chat.completions.create(**create_kwargs)
            else:
                raise

        usage = response.usage
        msg = response.choices[0].message
        raw = msg.content or ""

        if not raw.strip() and hasattr(msg, "reasoning") and msg.reasoning:
            raw = msg.reasoning

        if not raw.strip():
            try:
                msg_dict = msg.model_dump() if hasattr(msg, "model_dump") else {}
                raw = msg_dict.get("reasoning", "") or msg_dict.get("refusal", "")
            except Exception:
                pass

        result = ProviderResult(
            raw_text=raw,
            prompt_tokens=usage.prompt_tokens if usage else None,
            completion_tokens=usage.completion_tokens if usage else None,
            total_tokens=usage.total_tokens if usage else None,
            json_mode_used=json_mode_used,
        )

        if not raw.strip():
            result.error = "Model returned empty response"
            return result

        if json_mode:
            try:
                result.parsed = _extract_json_from_text(raw)
            except Exception as parse_exc:
                result.error = f"json parse failed: {parse_exc}"
        return result


class LlamaNativeProvider(LLMProvider):
    """Llama API NATIVE endpoint (https://api.llama.com/v1/chat/completions).

    The native endpoint returns a different shape than the openai-compat shim
    (`completion_message.content.text` instead of `choices[0].message.content`)
    and only accepts strict json_schema response_formats — no `json_object` and
    no permissive `additionalProperties:true` schemas. We inject a single-field
    string-wrapper schema for json_mode and unwrap on the way out, since bondo
    callers don't supply explicit schemas.
    """
    name = PROVIDER_LLAMA_NATIVE

    JSON_WRAPPER_FIELD = "result_json"
    JSON_WRAPPER_SCHEMA = {
        "type": "object",
        "properties": {JSON_WRAPPER_FIELD: {"type": "string"}},
        "required": [JSON_WRAPPER_FIELD],
        "additionalProperties": False,
    }

    def __init__(self, base_url: Optional[str] = None, api_key: Optional[str] = None) -> None:
        self.base_url = (
            base_url
            or os.environ.get("BONDO_LLAMA_NATIVE_BASE_URL")
            or DEFAULT_LLAMA_NATIVE_BASE_URL
        ).rstrip("/")
        self.api_key = (
            api_key
            or os.environ.get("BONDO_LLAMA_NATIVE_API_KEY")
            or os.environ.get("OPENAI_API_KEY", "")
        )

    @property
    def available(self) -> bool:
        return bool(self.base_url and self.api_key)

    def _extract_text(self, completion_message: dict) -> str:
        content = completion_message.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, dict):
            return content.get("text", "") or ""
        if isinstance(content, list) and content:
            first = content[0]
            if isinstance(first, dict):
                return first.get("text", "") or ""
        return ""

    def _extract_usage(self, body: dict) -> Tuple[Optional[int], Optional[int], Optional[int]]:
        prompt = completion = total = None
        for entry in body.get("metrics", []) or []:
            if not isinstance(entry, dict):
                continue
            metric = entry.get("metric", "")
            value = entry.get("value")
            if metric == "num_prompt_tokens":
                prompt = value
            elif metric == "num_completion_tokens":
                completion = value
            elif metric == "num_total_tokens":
                total = value
        return prompt, completion, total

    def complete(
        self,
        system_prompt: str,
        user_content: str,
        model: str,
        max_tokens: Optional[int] = None,
        json_mode: bool = False,
        json_schema: Optional[dict] = None,
        temperature: float = 0.3,
    ) -> ProviderResult:
        if not self.available:
            return ProviderResult(error="LlamaNativeProvider not configured (OPENAI_API_KEY/BONDO_LLAMA_NATIVE_BASE_URL missing)")

        import requests

        payload: dict = {
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": temperature,
        }
        if max_tokens:
            payload["max_completion_tokens"] = max_tokens

        json_mode_used = False
        wrapper_used = False
        if json_mode:
            if json_schema:
                schema_to_use = json_schema
                schema_name = json_schema.get("title", "out") if isinstance(json_schema, dict) else "out"
            else:
                schema_to_use = self.JSON_WRAPPER_SCHEMA
                schema_name = "result_wrapper"
                wrapper_used = True
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "schema": schema_to_use},
            }
            json_mode_used = True

        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        try:
            resp = requests.post(url, json=payload, headers=headers, timeout=60)
        except Exception as e:
            return ProviderResult(error=f"llama-native request failed: {type(e).__name__}: {e}")

        if resp.status_code != 200:
            snippet = resp.text[:300] if resp.text else ""
            return ProviderResult(error=f"llama-native HTTP {resp.status_code}: {snippet}")

        try:
            body = resp.json()
        except Exception as e:
            return ProviderResult(error=f"llama-native non-json response: {e}: {resp.text[:200]}")

        completion_message = body.get("completion_message") or {}
        raw = self._extract_text(completion_message)
        prompt_tokens, completion_tokens, total_tokens = self._extract_usage(body)

        if not raw.strip():
            reasoning = completion_message.get("reasoning") or ""
            if reasoning:
                raw = reasoning

        result = ProviderResult(
            raw_text=raw,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            json_mode_used=json_mode_used,
        )

        if not raw.strip():
            result.error = "Llama native returned empty content"
            return result

        if json_mode:
            try:
                parsed = _extract_json_from_text(raw)
                if wrapper_used and isinstance(parsed, dict) and self.JSON_WRAPPER_FIELD in parsed:
                    inner = parsed[self.JSON_WRAPPER_FIELD]
                    try:
                        result.parsed = _extract_json_from_text(inner) if isinstance(inner, str) else inner
                    except Exception:
                        result.parsed = {"text": inner}
                    if result.parsed is None and isinstance(inner, str):
                        result.parsed = {"text": inner}
                    result.raw_text = inner if isinstance(inner, str) else json.dumps(inner)
                else:
                    result.parsed = parsed
            except Exception as parse_exc:
                result.error = f"json parse failed: {parse_exc}"
        return result


class MetaGenProvider(LLMProvider):
    """MetaGen direct SDK path — uses thrift_platform_factory and chat_completion()."""
    name = PROVIDER_METAGEN

    def __init__(self, api_key: Optional[str] = None, eager: bool = True) -> None:
        # MetaGen direct typically auths via the calling user's unix identity on devservers,
        # but an explicit METAGEN_API_KEY (or fallback OPENAI_API_KEY) can be threaded in.
        self.api_key = api_key or os.environ.get("METAGEN_API_KEY") or os.environ.get("OPENAI_API_KEY", "")
        self._platform = None
        self._import_error: Optional[str] = None
        self._import_status: str = "pending"
        self._available_models: Optional[List[str]] = None
        self._avocado_supported: Optional[bool] = None
        prefer = (os.environ.get("BONDO_METAGEN_PREFER_MODEL") or DEFAULT_PREFER_MODEL).strip().lower()
        self.prefer_model: Optional[str] = prefer if prefer and prefer != "none" else None
        self.last_model_used: Optional[str] = None
        if eager:
            self._eager_import()

    def _eager_import(self) -> None:
        from repo_hunter.core.logger import log
        try:
            from metagen.platform_factories import thrift_platform_factory
            self._platform = thrift_platform_factory.create_for_current_unix_user_for_devserver_only()
            self._import_status = "ok"
            log("llm_provider", "metagen_import",
                message="MetaGen import succeeded", status="ok")
            self._probe_available_models()
        except Exception as e:
            self._import_error = f"{type(e).__name__}: {e}"
            self._import_status = "fail"
            log("llm_provider", "metagen_import",
                message=f"MetaGen import failed: {self._import_error}", status="warn")

    def _probe_available_models(self) -> None:
        if self._platform is None:
            return
        for attr in ("list_models", "available_models", "models"):
            fn = getattr(self._platform, attr, None)
            if callable(fn):
                try:
                    raw = fn()
                    models: List[str] = []
                    for m in raw or []:
                        if isinstance(m, str):
                            models.append(m)
                        else:
                            mid = getattr(m, "id", None) or getattr(m, "name", None)
                            if mid:
                                models.append(mid)
                    self._available_models = models
                    self._avocado_supported = any(AVOCADO_MODEL in m.lower() for m in models)
                    from repo_hunter.core.logger import log
                    log("llm_provider", "metagen_models",
                        message=f"discovered {len(models)} models; avocado={self._avocado_supported}",
                        status="ok")
                    return
                except Exception:
                    continue

    def _platform_or_none(self):
        if self._platform is not None:
            return self._platform
        if self._import_status == "pending":
            self._eager_import()
        return self._platform

    @property
    def available(self) -> bool:
        return self._platform_or_none() is not None

    @property
    def import_status(self) -> str:
        return self._import_status

    @property
    def import_error(self) -> Optional[str]:
        return self._import_error

    @property
    def available_models(self) -> Optional[List[str]]:
        return self._available_models

    def _resolve_model(self, requested: str) -> Tuple[str, Optional[str]]:
        """Return (model_to_try_first, fallback_or_None) honoring Avocado preference."""
        if not self.prefer_model or self.prefer_model == requested.lower():
            return requested, None
        if self.prefer_model == AVOCADO_MODEL:
            if self._avocado_supported is False:
                return requested, None
            return AVOCADO_MODEL, requested
        return requested, None

    def _is_model_not_found(self, exc: Exception) -> bool:
        msg = str(exc).lower()
        return ("model" in msg and ("not found" in msg or "unknown" in msg or "unsupported" in msg or "invalid" in msg))

    def complete(
        self,
        system_prompt: str,
        user_content: str,
        model: str,
        max_tokens: Optional[int] = None,
        json_mode: bool = False,
        json_schema: Optional[dict] = None,
        temperature: float = 0.3,
    ) -> ProviderResult:
        platform = self._platform_or_none()
        if platform is None:
            return ProviderResult(error=self._import_error or "metagen unavailable")

        primary_model, fallback_model = self._resolve_model(model)

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]

        def _build_kwargs(m: str) -> dict:
            kw: dict = {"model": m, "messages": messages, "temperature": temperature}
            if max_tokens:
                kw["max_tokens"] = max_tokens
            if json_mode:
                kw["guided_decode_json_schema_strict"] = True
                if json_schema:
                    kw["guided_decode_json_schema"] = json_schema
            return kw

        try:
            response = platform.chat_completion(**_build_kwargs(primary_model))
            self.last_model_used = primary_model
        except Exception as e:
            if fallback_model and self._is_model_not_found(e):
                self._avocado_supported = False
                from repo_hunter.core.logger import log
                log("llm_provider", "metagen_model_fallback",
                    message=f"{primary_model} unavailable ({type(e).__name__}); using {fallback_model}",
                    status="warn")
                response = platform.chat_completion(**_build_kwargs(fallback_model))
                self.last_model_used = fallback_model
            else:
                raise

        if self.last_model_used == AVOCADO_MODEL and self._avocado_supported is None:
            self._avocado_supported = True

        raw = ""
        prompt_tokens = completion_tokens = total_tokens = None

        try:
            choices = getattr(response, "choices", None) or response.get("choices", [])
            if choices:
                first = choices[0]
                msg = getattr(first, "message", None) or first.get("message", {})
                raw = getattr(msg, "content", None) or (msg.get("content") if isinstance(msg, dict) else "") or ""
            usage = getattr(response, "usage", None) or (response.get("usage") if isinstance(response, dict) else None)
            if usage:
                prompt_tokens = getattr(usage, "prompt_tokens", None) or (usage.get("prompt_tokens") if isinstance(usage, dict) else None)
                completion_tokens = getattr(usage, "completion_tokens", None) or (usage.get("completion_tokens") if isinstance(usage, dict) else None)
                total_tokens = getattr(usage, "total_tokens", None) or (usage.get("total_tokens") if isinstance(usage, dict) else None)
        except Exception as e:
            return ProviderResult(error=f"metagen response shape unexpected: {e}")

        result = ProviderResult(
            raw_text=raw,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            json_mode_used=json_mode,
        )

        if not raw.strip():
            result.error = "MetaGen returned empty response"
            return result

        if json_mode:
            try:
                # With guided_decode_json_schema_strict the output should already be valid JSON,
                # but defensively re-extract in case the model wraps it in fencing.
                result.parsed = _extract_json_from_text(raw)
            except Exception as parse_exc:
                result.error = f"json parse failed: {parse_exc}"
        return result


class LlmvmProvider(LLMProvider):
    """Subprocess provider that shells out to the `llmvm` CLI.

    `-pr avocado` routes to Avocado; omitting `-pr` routes to the default (Claude via confucius).
    `--pipe` suppresses streaming/debug noise; `--direct` skips llmvm's master prompt so we
    own the full system+user prompt composition. Output is plain text on stdout (with ANSI
    color codes that we strip).
    """
    name = PROVIDER_LLMVM

    def __init__(self, binary: str = "llmvm", timeout_sec: int = 120) -> None:
        self.binary = binary
        self.timeout_sec = timeout_sec
        self.last_model_used: Optional[str] = None
        self._available: Optional[bool] = None
        self._probe_error: Optional[str] = None
        self._probe()

    def _probe(self) -> None:
        try:
            proc = subprocess.run(
                [self.binary, "--help"],
                capture_output=True, text=True, timeout=10,
            )
            self._available = proc.returncode == 0 or "usage:" in (proc.stderr + proc.stdout).lower()
            if not self._available:
                self._probe_error = (proc.stderr or proc.stdout)[:200]
        except FileNotFoundError as e:
            self._available = False
            self._probe_error = f"binary not found: {e}"
        except Exception as e:
            self._available = False
            self._probe_error = f"{type(e).__name__}: {e}"

    @property
    def available(self) -> bool:
        return bool(self._available)

    @property
    def probe_error(self) -> Optional[str]:
        return self._probe_error

    def _resolve_pr(self, model: str) -> Tuple[str, str]:
        """Returns (provider, model_name). Model_name is always passed via -m flag."""
        if not model:
            return ("openai", "avocado_dvsc_tester")
        m = model.lower()
        if m.startswith("confucius") or m.startswith("claude"):
            return ("confucius", model)
        if m.startswith("avocado"):
            return ("openai", model)
        # For non-llmvm models (e.g., Maverick), pass through as-is
        return ("openai", model)

    def complete(
        self,
        system_prompt: str,
        user_content: str,
        model: str,
        max_tokens: Optional[int] = None,
        json_mode: bool = False,
        json_schema: Optional[dict] = None,
        temperature: float = 0.3,
    ) -> ProviderResult:
        if not self.available:
            return ProviderResult(error=f"llmvm CLI unavailable: {self._probe_error or 'not found'}")

        prompt = f"{system_prompt}\n\n---\n\n{user_content}"
        cmd: List[str] = [self.binary, "--pipe", "--direct"]
        pr_value, model_name = self._resolve_pr(model)
        cmd.extend(["-pr", pr_value])
        cmd.extend(["-m", model_name])
        # Each provider may need a different API key env var
        api_key_env = "ANTHROPIC_API_KEY" if pr_value == "confucius" else "OPENAI_API_KEY"
        cmd.extend(["-a", api_key_env])
        cmd.append(prompt)

        env = {**os.environ}

        self.last_model_used = model

        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=self.timeout_sec, env=env,
            )
        except subprocess.TimeoutExpired:
            return ProviderResult(error=f"llmvm timed out after {self.timeout_sec}s")
        except Exception as e:
            return ProviderResult(error=f"llmvm subprocess failed: {type(e).__name__}: {e}")

        if proc.returncode != 0:
            return ProviderResult(error=(proc.stderr or proc.stdout or "non-zero exit")[:500])

        clean = _ANSI_RE.sub("", proc.stdout or "").strip()

        result = ProviderResult(
            raw_text=clean,
            json_mode_used=json_mode,
        )

        if not clean:
            result.error = "llmvm returned empty output"
            return result

        if json_mode:
            match = re.search(r"\{.*\}", clean, re.DOTALL)
            if not match:
                result.parsed = None
                result.error = "failed to parse JSON"
                return result
            try:
                result.parsed = json.loads(match.group(0))
            except json.JSONDecodeError:
                result.parsed = None
                result.error = "failed to parse JSON"
        return result


class MetaCodeProvider(LLMProvider):
    """Subprocess provider that shells out to `metacode run` (Avocado).

    Uses `metacode run "prompt"` for non-interactive calls via the Meta launcher,
    which routes to Avocado (avocado-tester). This is different from `meta-code -p`
    which uses Claude. The `metacode` binary goes through the Meta Plugboard
    launcher which connects to Meta's internal Avocado model.

    Provides a separate rate limit pool from the Llama gateway and llmvm.
    """
    name = PROVIDER_METACODE

    def __init__(self, binary: str = "metacode", timeout_sec: int = 120) -> None:
        self.binary = binary
        self.timeout_sec = timeout_sec
        self.last_model_used: Optional[str] = None
        self._available: Optional[bool] = None
        self._probe_error: Optional[str] = None
        self._detected_model: Optional[str] = None
        self._probe()

    def _probe(self) -> None:
        try:
            proc = subprocess.run(
                [self.binary, "--help"],
                capture_output=True, text=True, timeout=10,
            )
            # metacode launcher prints help text even on sandbox errors
            output = proc.stdout + proc.stderr
            self._available = "metacode" in output.lower() or "meta code" in output.lower() or proc.returncode == 0
            if not self._available:
                self._probe_error = output[:200]
        except FileNotFoundError as e:
            self._available = False
            self._probe_error = f"binary not found: {e}"
        except Exception as e:
            self._available = False
            self._probe_error = f"{type(e).__name__}: {e}"

    @property
    def available(self) -> bool:
        return bool(self._available)

    @property
    def probe_error(self) -> Optional[str]:
        return self._probe_error

    def complete(
        self,
        system_prompt: str,
        user_content: str,
        model: str,
        max_tokens: Optional[int] = None,
        json_mode: bool = False,
        json_schema: Optional[dict] = None,
        temperature: float = 0.3,
    ) -> ProviderResult:
        if not self.available:
            return ProviderResult(error=f"metacode CLI unavailable: {self._probe_error or 'not found'}")

        prompt = f"{system_prompt}\n\n---\n\n{user_content}"
        cmd = [self.binary, "run", prompt]

        self.last_model_used = "avocado (metacode)"

        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=self.timeout_sec,
            )
        except subprocess.TimeoutExpired:
            return ProviderResult(error=f"meta-code timed out after {self.timeout_sec}s")
        except Exception as e:
            return ProviderResult(error=f"meta-code subprocess failed: {type(e).__name__}: {e}")

        if proc.returncode != 0:
            return ProviderResult(error=(proc.stderr or proc.stdout or "non-zero exit")[:500])

        clean = _ANSI_RE.sub("", proc.stdout or "").strip()

        result = ProviderResult(
            raw_text=clean,
            json_mode_used=json_mode,
        )

        if not clean:
            result.error = "meta-code returned empty output"
            return result

        if json_mode:
            # meta-code wraps JSON in markdown fences — strip them
            stripped = clean
            if "```" in stripped:
                # Extract content between fences
                import re as _re
                fence_match = _re.search(r"```(?:json)?\s*\n?(.*?)```", stripped, _re.DOTALL)
                if fence_match:
                    stripped = fence_match.group(1).strip()
            match = re.search(r"\{.*\}", stripped, re.DOTALL)
            if not match:
                result.parsed = None
                result.error = "failed to parse JSON from meta-code output"
                return result
            try:
                result.parsed = json.loads(match.group(0))
            except json.JSONDecodeError:
                result.parsed = None
                result.error = "failed to parse JSON from meta-code output"
        return result


class HybridProvider(LLMProvider):
    """Try primary; on non-recoverable error, fall back to secondary."""
    name = PROVIDER_HYBRID

    def __init__(self, primary: LLMProvider, fallback: LLMProvider) -> None:
        self.primary = primary
        self.fallback = fallback

    def complete(
        self,
        system_prompt: str,
        user_content: str,
        model: str,
        max_tokens: Optional[int] = None,
        json_mode: bool = False,
        json_schema: Optional[dict] = None,
        temperature: float = 0.3,
    ) -> ProviderResult:
        try:
            result = self.primary.complete(
                system_prompt=system_prompt,
                user_content=user_content,
                model=model,
                max_tokens=max_tokens,
                json_mode=json_mode,
                json_schema=json_schema,
                temperature=temperature,
            )
            if result.error is None:
                return result
            from repo_hunter.core.logger import log
            log("llm_provider", "hybrid_fallback",
                message=f"primary {self.primary.name} errored ({result.error}); falling back to {self.fallback.name}",
                status="warn")
        except Exception as e:
            from repo_hunter.core.logger import log
            log("llm_provider", "hybrid_fallback",
                message=f"primary {self.primary.name} raised ({e}); falling back to {self.fallback.name}",
                status="warn")

        return self.fallback.complete(
            system_prompt=system_prompt,
            user_content=user_content,
            model=model,
            max_tokens=max_tokens,
            json_mode=json_mode,
            json_schema=json_schema,
            temperature=temperature,
        )


_PROVIDER_CACHE: Optional[LLMProvider] = None


def _build_named_provider(name: str) -> LLMProvider:
    name = (name or "").strip().lower()
    if name == PROVIDER_METAGEN:
        provider = MetaGenProvider()
        if not provider.available:
            from repo_hunter.core.logger import log
            log("llm_provider", "metagen_fallback_default",
                message=f"MetaGen unavailable ({provider.import_error}); falling back to LlamaShimProvider",
                status="warn")
            return LlamaShimProvider()
        return provider
    if name == PROVIDER_LLAMA_NATIVE:
        native = LlamaNativeProvider()
        if not native.available:
            from repo_hunter.core.logger import log
            log("llm_provider", "llama_native_fallback_default",
                message="LlamaNativeProvider not configured; falling back to LlamaShimProvider",
                status="warn")
            return LlamaShimProvider()
        return native
    if name == PROVIDER_LLMVM:
        llmvm = LlmvmProvider()
        if not llmvm.available:
            from repo_hunter.core.logger import log
            log("llm_provider", "llmvm_fallback_default",
                message=f"LlmvmProvider unavailable ({llmvm.probe_error}); falling back to LlamaShimProvider",
                status="warn")
            return LlamaShimProvider()
        return llmvm
    return LlamaShimProvider()


def get_provider() -> LLMProvider:
    """Resolve the active provider from REPO_HUNTER_LLM_PROVIDER env. Cached process-wide
    so MetaGen import + model-probe + Avocado-detection happen exactly once."""
    global _PROVIDER_CACHE
    if _PROVIDER_CACHE is not None:
        return _PROVIDER_CACHE

    selection = (os.environ.get("REPO_HUNTER_LLM_PROVIDER") or PROVIDER_LLAMA_SHIM).strip().lower()

    if selection == PROVIDER_HYBRID:
        primary_name = os.environ.get("REPO_HUNTER_LLM_PROVIDER_PRIMARY", PROVIDER_LLAMA_SHIM)
        fallback_name = os.environ.get("REPO_HUNTER_LLM_PROVIDER_FALLBACK", PROVIDER_METAGEN)
        primary = _build_named_provider(primary_name)
        fallback = _build_named_provider(fallback_name)
        _PROVIDER_CACHE = HybridProvider(primary=primary, fallback=fallback)
    else:
        _PROVIDER_CACHE = _build_named_provider(selection)

    return _PROVIDER_CACHE


def reset_provider_cache() -> None:
    global _PROVIDER_CACHE
    _PROVIDER_CACHE = None


def diagnose() -> dict:
    """Inspect the active provider config: which provider is selected, MetaGen
    import status, available models (if known), and Avocado support."""
    selection = (os.environ.get("REPO_HUNTER_LLM_PROVIDER") or PROVIDER_LLAMA_SHIM).strip().lower()
    prefer = (os.environ.get("BONDO_METAGEN_PREFER_MODEL") or DEFAULT_PREFER_MODEL).strip().lower()
    info: dict = {
        "selection_env": selection,
        "prefer_model_env": prefer,
        "openai_api_base": os.environ.get("OPENAI_API_BASE", "") or "(unset)",
        "openai_api_key_set": bool(os.environ.get("OPENAI_API_KEY")),
        "metagen_api_key_set": bool(os.environ.get("METAGEN_API_KEY")),
    }

    provider = get_provider()
    info["active_provider"] = provider.name

    mg = provider if isinstance(provider, MetaGenProvider) else None
    if isinstance(provider, HybridProvider):
        info["hybrid_primary"] = provider.primary.name
        info["hybrid_fallback"] = provider.fallback.name
        if isinstance(provider.primary, MetaGenProvider):
            mg = provider.primary
        elif isinstance(provider.fallback, MetaGenProvider):
            mg = provider.fallback

    if mg is not None:
        info["metagen_import_status"] = mg.import_status
        info["metagen_import_error"] = mg.import_error
        info["metagen_available_models"] = mg.available_models
        info["metagen_avocado_supported"] = mg._avocado_supported
        info["metagen_prefer_model"] = mg.prefer_model
    else:
        probe = MetaGenProvider(eager=True)
        info["metagen_import_status"] = probe.import_status
        info["metagen_import_error"] = probe.import_error
        info["metagen_available_models"] = probe.available_models

    return info
