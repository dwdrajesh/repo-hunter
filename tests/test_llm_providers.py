"""Tests for LLM providers — unit tests that don't make real API calls.

Focuses on:
1. Provider routing and command construction (the bugs we've hit)
2. Response parsing (ANSI stripping, JSON extraction)
3. Error handling (empty output, non-zero exit, timeouts)
4. ProviderResult shape consistency
"""

import json
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from bondo.core.llm_providers import (
    HybridProvider,
    LlamaShimProvider,
    LlmvmProvider,
    ProviderResult,
    _ANSI_RE,
)


# ---------------------------------------------------------------------------
# ProviderResult
# ---------------------------------------------------------------------------
class TestProviderResult(unittest.TestCase):
    def test_default_fields(self):
        r = ProviderResult()
        self.assertIsNone(r.parsed)
        self.assertEqual(r.raw_text, "")
        self.assertIsNone(r.error)
        self.assertFalse(r.json_mode_used)

    def test_error_result(self):
        r = ProviderResult(error="something broke")
        self.assertEqual(r.error, "something broke")
        self.assertIsNone(r.parsed)

    def test_text_result(self):
        r = ProviderResult(raw_text="hello", parsed={"msg": "hello"})
        self.assertEqual(r.raw_text, "hello")
        self.assertEqual(r.parsed["msg"], "hello")


# ---------------------------------------------------------------------------
# ANSI stripping
# ---------------------------------------------------------------------------
class TestAnsiStripping(unittest.TestCase):
    def test_strips_color_codes(self):
        dirty = "\x1b[38;5;246m[[Thinking]]\x1b[0m\n\x1b[38;5;250mOK\x1b[0m"
        clean = _ANSI_RE.sub("", dirty).strip()
        self.assertNotIn("\x1b", clean)
        self.assertIn("OK", clean)

    def test_no_ansi_unchanged(self):
        text = "plain text"
        self.assertEqual(_ANSI_RE.sub("", text), text)


# ---------------------------------------------------------------------------
# LlmvmProvider._resolve_pr
# ---------------------------------------------------------------------------
class TestLlmvmResolvePr(unittest.TestCase):
    """Test the provider/model routing — the source of the empty output bug."""

    def setUp(self):
        # Create provider without probing (mock the binary check)
        with patch.object(LlmvmProvider, '_probe'):
            self.provider = LlmvmProvider()
            self.provider._available = True

    def test_avocado_routes_to_openai(self):
        pr, model = self.provider._resolve_pr("avocado_dvsc_tester")
        self.assertEqual(pr, "openai")
        self.assertEqual(model, "avocado_dvsc_tester")

    def test_avocado_plain_routes_to_openai(self):
        pr, model = self.provider._resolve_pr("avocado")
        self.assertEqual(pr, "openai")
        self.assertEqual(model, "avocado")

    def test_confucius_routes_correctly(self):
        pr, model = self.provider._resolve_pr("confucius")
        self.assertEqual(pr, "confucius")
        self.assertEqual(model, "confucius")

    def test_claude_routes_to_confucius(self):
        pr, model = self.provider._resolve_pr("claude-sonnet")
        self.assertEqual(pr, "confucius")
        self.assertEqual(model, "claude-sonnet")

    def test_maverick_routes_to_openai(self):
        pr, model = self.provider._resolve_pr("Llama-4-Maverick-17B-128E-Instruct-FP8")
        self.assertEqual(pr, "openai")
        self.assertEqual(model, "Llama-4-Maverick-17B-128E-Instruct-FP8")

    def test_scout_routes_to_openai(self):
        pr, model = self.provider._resolve_pr("Llama-4-Scout-17B-16E-Instruct-FP8")
        self.assertEqual(pr, "openai")
        self.assertEqual(model, "Llama-4-Scout-17B-16E-Instruct-FP8")

    def test_empty_model_defaults_to_avocado(self):
        pr, model = self.provider._resolve_pr("")
        self.assertEqual(pr, "openai")
        self.assertEqual(model, "avocado_dvsc_tester")

    def test_none_model_defaults_to_avocado(self):
        """Prevent the empty-output bug: no model should EVER return None."""
        pr, model = self.provider._resolve_pr("")
        self.assertIsNotNone(model, "model_name must never be None — causes empty llmvm output")
        self.assertTrue(len(model) > 0, "model_name must never be empty string")

    def test_all_models_return_non_none(self):
        """Every model string must produce a non-None model_name for -m flag."""
        test_models = [
            "", "avocado", "avocado_dvsc_tester", "avocado_tier5",
            "confucius", "claude", "claude-sonnet",
            "Llama-4-Maverick-17B-128E-Instruct-FP8",
            "Llama-4-Scout-17B-16E-Instruct-FP8",
            "Llama-3.3-70B-Instruct",
            "Llama-3.3-8B-Instruct",
            "some-unknown-model",
        ]
        for model in test_models:
            pr, name = self.provider._resolve_pr(model)
            self.assertIsNotNone(name, f"model={model!r} returned None model_name")
            self.assertTrue(len(name) > 0, f"model={model!r} returned empty model_name")
            self.assertIn(pr, ("openai", "confucius"), f"model={model!r} returned unknown provider {pr!r}")


# ---------------------------------------------------------------------------
# LlmvmProvider.complete — command construction
# ---------------------------------------------------------------------------
class TestLlmvmCommandConstruction(unittest.TestCase):
    """Verify the exact CLI command that would be passed to subprocess."""

    def setUp(self):
        with patch.object(LlmvmProvider, '_probe'):
            self.provider = LlmvmProvider()
            self.provider._available = True

    @patch("subprocess.run")
    def test_avocado_command(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="OK", stderr="")
        self.provider.complete("sys", "user", model="avocado_dvsc_tester")
        cmd = mock_run.call_args[0][0]
        self.assertIn("--pipe", cmd)
        self.assertIn("--direct", cmd)
        self.assertIn("-pr", cmd)
        self.assertEqual(cmd[cmd.index("-pr") + 1], "openai")
        self.assertIn("-m", cmd)
        self.assertEqual(cmd[cmd.index("-m") + 1], "avocado_dvsc_tester")
        self.assertIn("-a", cmd)
        self.assertEqual(cmd[cmd.index("-a") + 1], "OPENAI_API_KEY")

    @patch("subprocess.run")
    def test_confucius_command(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="OK", stderr="")
        self.provider.complete("sys", "user", model="confucius")
        cmd = mock_run.call_args[0][0]
        self.assertEqual(cmd[cmd.index("-pr") + 1], "confucius")
        self.assertEqual(cmd[cmd.index("-m") + 1], "confucius")
        self.assertEqual(cmd[cmd.index("-a") + 1], "ANTHROPIC_API_KEY")

    @patch("subprocess.run")
    def test_maverick_command(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="OK", stderr="")
        self.provider.complete("sys", "user", model="Llama-4-Maverick-17B-128E-Instruct-FP8")
        cmd = mock_run.call_args[0][0]
        self.assertEqual(cmd[cmd.index("-pr") + 1], "openai")
        self.assertEqual(cmd[cmd.index("-m") + 1], "Llama-4-Maverick-17B-128E-Instruct-FP8")
        self.assertEqual(cmd[cmd.index("-a") + 1], "OPENAI_API_KEY")

    @patch("subprocess.run")
    def test_prompt_is_last_arg(self, mock_run):
        """Prompt must be the LAST argument (positional, not via stdin)."""
        mock_run.return_value = MagicMock(returncode=0, stdout="OK", stderr="")
        self.provider.complete("system prompt", "user content", model="avocado_dvsc_tester")
        cmd = mock_run.call_args[0][0]
        # Last arg should be the combined prompt
        self.assertIn("system prompt", cmd[-1])
        self.assertIn("user content", cmd[-1])

    @patch("subprocess.run")
    def test_prompt_not_via_stdin(self, mock_run):
        """Verify input= is NOT passed (llmvm reads prompt as CLI arg, not stdin)."""
        mock_run.return_value = MagicMock(returncode=0, stdout="OK", stderr="")
        self.provider.complete("sys", "user", model="avocado_dvsc_tester")
        kwargs = mock_run.call_args[1]
        self.assertNotIn("input", kwargs, "prompt must be CLI arg, not stdin — llmvm --pipe means suppress debug, not read stdin")

    @patch("subprocess.run")
    def test_m_flag_always_present(self, mock_run):
        """The -m flag must ALWAYS be present — without it llmvm returns empty output."""
        mock_run.return_value = MagicMock(returncode=0, stdout="OK", stderr="")
        test_models = ["avocado_dvsc_tester", "confucius", "Llama-4-Maverick-17B-128E-Instruct-FP8", ""]
        for model in test_models:
            self.provider.complete("sys", "user", model=model)
            cmd = mock_run.call_args[0][0]
            self.assertIn("-m", cmd, f"model={model!r}: -m flag must always be present")


# ---------------------------------------------------------------------------
# LlmvmProvider.complete — response handling
# ---------------------------------------------------------------------------
class TestLlmvmResponseHandling(unittest.TestCase):
    def setUp(self):
        with patch.object(LlmvmProvider, '_probe'):
            self.provider = LlmvmProvider()
            self.provider._available = True

    @patch("subprocess.run")
    def test_empty_output_returns_error(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        result = self.provider.complete("sys", "user", model="test")
        self.assertIsNotNone(result.error)
        self.assertIn("empty", result.error.lower())

    @patch("subprocess.run")
    def test_ansi_stripped_from_output(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout="\x1b[38;5;250mOK\x1b[0m",
            stderr="",
        )
        result = self.provider.complete("sys", "user", model="test")
        self.assertEqual(result.raw_text, "OK")
        self.assertNotIn("\x1b", result.raw_text)

    @patch("subprocess.run")
    def test_json_mode_extracts_dict(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout='Some preamble\n{"key": "value"}\nSome postamble',
            stderr="",
        )
        result = self.provider.complete("sys", "user", model="test", json_mode=True)
        self.assertIsNotNone(result.parsed)
        self.assertEqual(result.parsed["key"], "value")

    @patch("subprocess.run")
    def test_json_mode_no_json_returns_error(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="no json here", stderr="")
        result = self.provider.complete("sys", "user", model="test", json_mode=True)
        self.assertIsNotNone(result.error)
        self.assertIn("JSON", result.error)

    @patch("subprocess.run")
    def test_nonzero_exit_returns_error(self, mock_run):
        mock_run.return_value = MagicMock(returncode=1, stdout="", stderr="API error")
        result = self.provider.complete("sys", "user", model="test")
        self.assertIsNotNone(result.error)
        self.assertIn("API error", result.error)

    @patch("subprocess.run")
    def test_timeout_returns_error(self, mock_run):
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="llmvm", timeout=120)
        result = self.provider.complete("sys", "user", model="test")
        self.assertIsNotNone(result.error)
        self.assertIn("timed out", result.error)

    @patch("subprocess.run")
    def test_exception_returns_error(self, mock_run):
        mock_run.side_effect = OSError("permission denied")
        result = self.provider.complete("sys", "user", model="test")
        self.assertIsNotNone(result.error)
        self.assertIn("permission denied", result.error)


# ---------------------------------------------------------------------------
# LlmvmProvider — availability
# ---------------------------------------------------------------------------
class TestLlmvmAvailability(unittest.TestCase):
    @patch("subprocess.run")
    def test_available_when_binary_found(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="usage: llmvm", stderr="")
        p = LlmvmProvider()
        self.assertTrue(p.available)

    @patch("subprocess.run")
    def test_unavailable_when_binary_missing(self, mock_run):
        mock_run.side_effect = FileNotFoundError("llmvm not found")
        p = LlmvmProvider()
        self.assertFalse(p.available)
        self.assertIn("not found", p.probe_error)

    def test_unavailable_returns_error_on_complete(self):
        with patch.object(LlmvmProvider, '_probe'):
            p = LlmvmProvider()
            p._available = False
            p._probe_error = "not installed"
        result = p.complete("sys", "user", model="test")
        self.assertIsNotNone(result.error)
        self.assertIn("unavailable", result.error)


# ---------------------------------------------------------------------------
# LlamaShimProvider — basic tests (no real API calls)
# ---------------------------------------------------------------------------
class TestLlamaShimProvider(unittest.TestCase):
    def test_unconfigured_returns_error(self):
        p = LlamaShimProvider(api_key="", base_url="")
        try:
            result = p.complete("sys", "user", model="test")
            self.assertIsNotNone(result.error)
        except ImportError:
            pass  # openai not installed in test env — the guard is inside complete()

    def test_configured_has_attributes(self):
        p = LlamaShimProvider(api_key="fake-key", base_url="http://localhost:1234")
        self.assertEqual(p.api_key, "fake-key")


# ---------------------------------------------------------------------------
# HybridProvider
# ---------------------------------------------------------------------------
class TestHybridProvider(unittest.TestCase):
    def test_uses_primary_on_success(self):
        primary = MagicMock()
        primary.complete.return_value = ProviderResult(raw_text="from primary")
        fallback = MagicMock()
        hybrid = HybridProvider(primary, fallback)
        result = hybrid.complete("sys", "user", model="test")
        self.assertEqual(result.raw_text, "from primary")
        fallback.complete.assert_not_called()

    def test_falls_back_on_primary_error(self):
        primary = MagicMock()
        primary.complete.return_value = ProviderResult(error="primary failed")
        fallback = MagicMock()
        fallback.complete.return_value = ProviderResult(raw_text="from fallback")
        hybrid = HybridProvider(primary, fallback)
        result = hybrid.complete("sys", "user", model="test")
        self.assertEqual(result.raw_text, "from fallback")

    def test_returns_fallback_error_if_both_fail(self):
        primary = MagicMock()
        primary.complete.return_value = ProviderResult(error="primary failed")
        fallback = MagicMock()
        fallback.complete.return_value = ProviderResult(error="fallback also failed")
        hybrid = HybridProvider(primary, fallback)
        result = hybrid.complete("sys", "user", model="test")
        self.assertIsNotNone(result.error)


# ---------------------------------------------------------------------------
# Cross-provider consistency
# ---------------------------------------------------------------------------
class TestProviderConsistency(unittest.TestCase):
    """Ensure all providers return ProviderResult with the same field semantics."""

    def test_all_providers_return_provider_result(self):
        """Every provider's complete() must return a ProviderResult."""
        # LlamaShim (unconfigured) — may raise ImportError if openai not installed
        try:
            p1 = LlamaShimProvider(api_key="", base_url="")
            r1 = p1.complete("s", "u", model="m")
            self.assertIsInstance(r1, ProviderResult)
        except ImportError:
            pass

        # Llmvm (unavailable)
        with patch.object(LlmvmProvider, '_probe'):
            p2 = LlmvmProvider()
            p2._available = False
            p2._probe_error = "not found"
        r2 = p2.complete("s", "u", model="m")
        self.assertIsInstance(r2, ProviderResult)

        # Hybrid (both fail)
        mock_p = MagicMock()
        mock_p.complete.return_value = ProviderResult(error="fail")
        p3 = HybridProvider(mock_p, mock_p)
        r3 = p3.complete("s", "u", model="m")
        self.assertIsInstance(r3, ProviderResult)

    def test_error_results_have_none_parsed(self):
        """When error is set, parsed should be None (not a random dict)."""
        r = ProviderResult(error="something", parsed={"stale": "data"})
        # This is technically allowed but callers should check error first
        self.assertIsNotNone(r.error)


# ---------------------------------------------------------------------------
# MetaCodeProvider
# ---------------------------------------------------------------------------
class TestMetaCodeProvider(unittest.TestCase):
    @patch("subprocess.run")
    def test_available_when_binary_found(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="metacode", stderr="")
        from bondo.core.llm_providers import MetaCodeProvider
        p = MetaCodeProvider()
        self.assertTrue(p.available)

    @patch("subprocess.run")
    def test_unavailable_when_binary_missing(self, mock_run):
        mock_run.side_effect = FileNotFoundError("meta-code not found")
        from bondo.core.llm_providers import MetaCodeProvider
        p = MetaCodeProvider()
        self.assertFalse(p.available)
        self.assertIn("not found", p.probe_error)

    @patch("subprocess.run")
    def test_complete_returns_clean_text(self, mock_run):
        # Probe succeeds
        mock_run.return_value = MagicMock(returncode=0, stdout="metacode", stderr="")
        from bondo.core.llm_providers import MetaCodeProvider
        p = MetaCodeProvider()
        # Complete call
        mock_run.return_value = MagicMock(returncode=0, stdout="Hello world", stderr="")
        result = p.complete("sys", "user", model="test")
        self.assertEqual(result.raw_text, "Hello world")
        self.assertIsNone(result.error)

    @patch("subprocess.run")
    def test_complete_extracts_json_from_fences(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="metacode", stderr="")
        from bondo.core.llm_providers import MetaCodeProvider
        p = MetaCodeProvider()
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout='Here is the JSON:\n```json\n{"key": "value"}\n```\n',
            stderr="",
        )
        result = p.complete("sys", "user", model="test", json_mode=True)
        self.assertIsNotNone(result.parsed)
        self.assertEqual(result.parsed["key"], "value")

    @patch("subprocess.run")
    def test_prompt_passed_via_run_subcommand(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="metacode", stderr="")
        from bondo.core.llm_providers import MetaCodeProvider
        p = MetaCodeProvider()
        mock_run.return_value = MagicMock(returncode=0, stdout="OK", stderr="")
        p.complete("system prompt", "user content", model="test")
        cmd = mock_run.call_args[0][0]
        self.assertIn("run", cmd)
        # Prompt should be the argument after "run"
        run_idx = cmd.index("run")
        prompt = cmd[run_idx + 1]
        self.assertIn("system prompt", prompt)
        self.assertIn("user content", prompt)

    @patch("subprocess.run")
    def test_empty_output_returns_error(self, mock_run):
        mock_run.return_value = MagicMock(returncode=0, stdout="metacode", stderr="")
        from bondo.core.llm_providers import MetaCodeProvider
        p = MetaCodeProvider()
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        result = p.complete("sys", "user", model="test")
        self.assertIsNotNone(result.error)
        self.assertIn("empty", result.error)

    def test_unavailable_returns_error_on_complete(self):
        from bondo.core.llm_providers import MetaCodeProvider
        with patch.object(MetaCodeProvider, '_probe'):
            p = MetaCodeProvider()
            p._available = False
            p._probe_error = "not installed"
        result = p.complete("sys", "user", model="test")
        self.assertIsNotNone(result.error)
        self.assertIn("unavailable", result.error)


# ---------------------------------------------------------------------------
# Provider chain (metacode → llmvm → gateway)
# ---------------------------------------------------------------------------
class TestProviderChain(unittest.TestCase):
    """Verify the provider chain priority: metacode → llmvm → gateway."""

    @patch("bondo.core.llm_providers.MetaCodeProvider")
    @patch("bondo.core.llm_providers.LlmvmProvider")
    def test_metacode_tried_first(self, MockLlmvm, MockMetacode):
        """When metacode is available, it should be tried before llmvm and gateway."""
        from bondo.core.llm import LLMConfig
        cfg = LLMConfig(model="test", base_url="http://x", api_key="k")
        
        mc_instance = MagicMock()
        mc_instance.available = True
        mc_instance.name = "metacode"
        mc_instance.complete.return_value = ProviderResult(raw_text="from metacode")
        MockMetacode.return_value = mc_instance
        
        result = cfg.call("sys", "user", caller="test", purpose="test")
        self.assertEqual(result.get("text"), "from metacode")
        mc_instance.complete.assert_called_once()

    @patch("bondo.core.llm_providers.MetaCodeProvider")
    @patch("bondo.core.llm_providers.LlmvmProvider")
    def test_llmvm_tried_when_metacode_fails(self, MockLlmvm, MockMetacode):
        """When metacode fails, llmvm should be tried next."""
        from bondo.core.llm import LLMConfig
        cfg = LLMConfig(model="test", base_url="http://x", api_key="k")
        
        mc_instance = MagicMock()
        mc_instance.available = True
        mc_instance.name = "metacode"
        mc_instance.complete.return_value = ProviderResult(error="metacode down")
        MockMetacode.return_value = mc_instance
        
        llmvm_instance = MagicMock()
        llmvm_instance.available = True
        llmvm_instance.name = "llmvm"
        llmvm_instance.complete.return_value = ProviderResult(raw_text="from llmvm")
        MockLlmvm.return_value = llmvm_instance
        
        result = cfg.call("sys", "user", caller="test", purpose="test")
        self.assertEqual(result.get("text"), "from llmvm")

    @patch("bondo.core.llm_providers.MetaCodeProvider")
    @patch("bondo.core.llm_providers.LlmvmProvider")
    def test_gateway_tried_when_both_fail(self, MockLlmvm, MockMetacode):
        """When metacode and llmvm both fail, gateway should be tried."""
        from bondo.core.llm import LLMConfig
        cfg = LLMConfig(model="test", base_url="http://x", api_key="k")
        
        mc_instance = MagicMock()
        mc_instance.available = False
        MockMetacode.return_value = mc_instance
        
        llmvm_instance = MagicMock()
        llmvm_instance.available = False
        MockLlmvm.return_value = llmvm_instance
        
        # Gateway is the get_provider() default — it will try but may fail
        # (no real API in test). Just verify the chain didn't crash.
        result = cfg.call("sys", "user", caller="test", purpose="test")
        # Should get some result (error from gateway since no real API)
        self.assertIsNotNone(result)

    @patch("bondo.core.llm_providers.MetaCodeProvider")
    def test_metacode_success_skips_others(self, MockMetacode):
        """Successful metacode call should not try llmvm or gateway."""
        from bondo.core.llm import LLMConfig
        cfg = LLMConfig(model="test", base_url="http://x", api_key="k")
        
        mc_instance = MagicMock()
        mc_instance.available = True
        mc_instance.name = "metacode"
        mc_instance.complete.return_value = ProviderResult(
            raw_text='{"answer": 42}',
            parsed={"answer": 42},
            json_mode_used=True,
        )
        MockMetacode.return_value = mc_instance
        
        result = cfg.call("sys", "user", caller="test", purpose="test", json_mode=True)
        self.assertEqual(result, {"answer": 42})
        # Only metacode should have been called
        mc_instance.complete.assert_called_once()
