"""Repo Hunter Logger — structured logging for debugging and troubleshooting.

Three layers of detail:
  1. Op pairs    — `with logger.op("dockerize", "smoke_test", attempt=1) as op:`
                   emits `_start` and `_end` lines with duration + status + context
  2. LLM calls   — every call must declare `caller` and `purpose` for traceability
  3. Subprocess  — every shell-out logs cmd + exit + duration + (on failure) stderr/stdout dump

Multi-line dumps (stderr, stdout, JSON payloads) are wrapped in
`=== begin: <component>.<label> ===` / `=== end ===` markers so they're greppable
without polluting the columnar event stream.
"""

import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Union, Optional, Any, Dict


class RepoHunterLogger:
    """Structured logger for Repo Hunter operations."""

    _write_lock = threading.Lock()
    MAX_LOG_SIZE = 10 * 1024 * 1024  # 10MB rotation

    # Column widths (action widened from 11 → 18 to fit "<name>_start"/"<name>_end")
    TIME_WIDTH = 8
    COMPONENT_WIDTH = 11
    ACTION_WIDTH = 18
    TOKENS_WIDTH = 9
    LATENCY_WIDTH = 9
    STATUS_WIDTH = 6

    def __init__(self, log_path: Path):
        self.log_path = log_path
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.start_time = time.time()
        try:
            self._write_raw("# Bondo execution log\n")
            self._write_raw("# Columns: time component action tokens latency status message\n")
            self._write_raw("# Multi-line dumps wrapped in '=== begin: <label> ===' / '=== end ==='\n")
            self._write_raw(f"# Started: {datetime.now().isoformat()} PID={os.getpid()}\n")
        except Exception:
            pass

    # -----------------------------------------------------------------------
    # Public API
    # -----------------------------------------------------------------------

    def op(self, component: str, action: str, **context) -> "Op":
        """Context manager for an operation. Emits start/end pairs with duration.

        Usage:
            with logger.op("dockerize", "build", attempt=1, image="foo") as op:
                result = subprocess.run(...)
                op.set(exit_code=result.returncode)
                if result.returncode != 0:
                    op.fail()
                    op.dump("stderr", result.stderr[-2000:])
        """
        return Op(self, component, action, context)

    def log(self, component: str, action: str, message: str = "", **kwargs):
        """Log a single event (no start/end pairing).

        Standard fields extracted to columns: tokens, latency_ms, status.
        Everything else folded into the message as `key=value`.
        """
        tokens = kwargs.pop("tokens", "-")
        if "prompt_tokens" in kwargs and "completion_tokens" in kwargs:
            tokens = f"{kwargs.pop('prompt_tokens')}/{kwargs.pop('completion_tokens')}"

        latency = kwargs.pop("latency", "-")
        if "latency_ms" in kwargs:
            latency = f"{kwargs.pop('latency_ms')}ms"

        status = kwargs.pop("status", "-")

        # Fold remaining kwargs into message
        if kwargs:
            extra = " ".join(f"{k}={_safe_kv(v)}" for k, v in kwargs.items() if v is not None)
            message = f"{message} {extra}".strip()

        line = self._format_line(component, action, str(tokens), str(latency), str(status), message)
        self._write_raw(line)

    def log_llm_call(
        self,
        caller: str,
        purpose: str,
        model: str,
        prompt_tokens: Optional[int] = None,
        completion_tokens: Optional[int] = None,
        latency_ms: Optional[int] = None,
        error: Optional[str] = None,
    ):
        """Log an LLM API call. caller + purpose are REQUIRED for traceability."""
        status = "FAIL" if error else "ok"
        tokens = f"{prompt_tokens}/{completion_tokens}" if prompt_tokens else "-"
        msg = f"purpose={purpose} model={model}"
        if error:
            msg += f" error={_safe_kv(error[:120])}"
        self.log(caller, "llm_call",
                 message=msg, tokens=tokens, latency_ms=latency_ms, status=status)

    def log_subprocess(
        self,
        component: str,
        action: str,
        cmd: Union[list, tuple, str],
        exit_code: int,
        duration_ms: Optional[int] = None,
        stdout_tail: str = "",
        stderr_tail: str = "",
        **context,
    ):
        """Log a subprocess invocation. On failure, dumps stderr (or stdout) below."""
        cmd_str = " ".join(str(c) for c in cmd) if isinstance(cmd, (list, tuple)) else str(cmd)
        status = "ok" if exit_code == 0 else "FAIL"

        ctx_str = " ".join(f"{k}={_safe_kv(v)}" for k, v in context.items() if v is not None)
        msg = f'cmd="{cmd_str[:160]}" exit={exit_code}'
        if ctx_str:
            msg = f"{ctx_str} {msg}"

        self.log(component, action, message=msg, latency_ms=duration_ms, status=status)

        if exit_code != 0:
            if stderr_tail.strip():
                self.dump(component, f"{action}_stderr", stderr_tail)
            elif stdout_tail.strip():
                self.dump(component, f"{action}_stdout", stdout_tail)

    def dump(self, component: str, label: str, content: str):
        """Write multi-line content with begin/end markers. Greppable, scannable."""
        if not content:
            return
        try:
            text = (
                f"=== begin: {component}.{label} ===\n"
                f"{content.rstrip()}\n"
                f"=== end:   {component}.{label} ===\n"
            )
            self._write_raw(text)
        except Exception:
            pass

    def close(self):
        """Write final log entry."""
        elapsed = round(time.time() - self.start_time, 3)
        self.log("cli", "end", message=f"total_elapsed={elapsed}s")

    # -----------------------------------------------------------------------
    # Internals
    # -----------------------------------------------------------------------

    def _write_raw(self, text: str):
        try:
            with self._write_lock:
                if self.log_path.exists() and self.log_path.stat().st_size > self.MAX_LOG_SIZE:
                    self.log_path.write_text("")
                with open(self.log_path, "a") as f:
                    f.write(text)
        except Exception:
            pass

    def _format_line(
        self,
        component: str,
        action: str,
        tokens: str = "-",
        latency: str = "-",
        status: str = "-",
        message: str = "",
    ) -> str:
        """Format a log line. Fixed column widths, but values that exceed are NOT truncated
        — they push the rest of the line to the right (still readable, never silently lost)."""
        elapsed = time.time() - self.start_time
        time_str = f"+{elapsed:.1f}s"

        line = (
            f"{time_str:<{self.TIME_WIDTH}} "
            f"{component:<{self.COMPONENT_WIDTH}} "
            f"{action:<{self.ACTION_WIDTH}} "
            f"{tokens:<{self.TOKENS_WIDTH}} "
            f"{latency:<{self.LATENCY_WIDTH}} "
            f"{status:<{self.STATUS_WIDTH}} "
            f"{message}\n"
        )
        return line


# ---------------------------------------------------------------------------
# Op — context manager for operations with start/end pairs
# ---------------------------------------------------------------------------


class Op:
    """An in-flight operation. Emits `<action>_start` on enter, `<action>_end` on exit.

    Use `op.set(**fields)` to add fields to the end event.
    Use `op.fail(**fields)` to mark the op as failed (status=FAIL on end).
    Use `op.dump(label, content)` to attach a multi-line content blob.
    Exceptions auto-mark the op as FAIL; the original exception still propagates.
    """

    def __init__(self, logger: RepoHunterLogger, component: str, action: str, context: dict):
        self.logger = logger
        self.component = component
        self.action = action
        self.context = dict(context)
        self.fields: Dict[str, Any] = {}
        self.status = "ok"
        self._start: float = 0.0

    def __enter__(self) -> "Op":
        self._start = time.time()
        msg = " ".join(f"{k}={_safe_kv(v)}" for k, v in self.context.items() if v is not None)
        self.logger.log(self.component, f"{self.action}_start", message=msg)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> bool:
        duration_ms = int((time.time() - self._start) * 1000)
        if exc_type is not None:
            self.status = "FAIL"
            self.fields["exc"] = f"{exc_type.__name__}: {str(exc_val)[:120]}"

        merged = {**self.context, **self.fields}
        msg = " ".join(f"{k}={_safe_kv(v)}" for k, v in merged.items() if v is not None)
        self.logger.log(
            self.component, f"{self.action}_end",
            message=msg, latency_ms=duration_ms, status=self.status,
        )
        return False  # never swallow exceptions

    def set(self, **fields) -> "Op":
        """Add fields to the end event (also kept in context for diagnostics)."""
        self.fields.update(fields)
        return self

    def fail(self, **fields) -> "Op":
        """Mark op as failed; fields added to the end event."""
        self.status = "FAIL"
        self.fields.update(fields)
        return self

    def dump(self, label: str, content: str) -> "Op":
        """Attach a multi-line content blob (stderr, stdout, JSON, etc.)."""
        self.logger.dump(self.component, f"{self.action}_{label}", content)
        return self


# ---------------------------------------------------------------------------
# Module-level convenience
# ---------------------------------------------------------------------------


_logger: Optional[RepoHunterLogger] = None


def init_logger(log_path: Path) -> RepoHunterLogger:
    global _logger
    _logger = RepoHunterLogger(log_path)
    return _logger


def get_logger() -> Optional[RepoHunterLogger]:
    return _logger


def log(component: str, action: str, **kwargs):
    """Convenience: log an event if the logger is initialized."""
    if _logger:
        _logger.log(component, action, **kwargs)


def op(component: str, action: str, **context):
    """Convenience: open an op if the logger is initialized.

    Returns a no-op context manager when no logger is set, so callers don't need
    to guard `if _logger` everywhere.
    """
    if _logger:
        return _logger.op(component, action, **context)
    return _NoopOp()


class _NoopOp:
    """Drop-in replacement for Op when no logger is initialized."""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def set(self, **kwargs):
        return self

    def fail(self, **kwargs):
        return self

    def dump(self, *args, **kwargs):
        return self


def _safe_kv(v) -> str:
    """Render a value safely for log output. Quotes if it has spaces, truncates long values."""
    if v is None:
        return "-"
    s = str(v)
    if len(s) > 160:
        s = s[:157] + "..."
    if " " in s or "\t" in s or "\n" in s:
        # Strip newlines (multi-line should use dump()) and quote
        s = s.replace("\n", " ").replace("\t", " ")
        return f'"{s}"'
    return s
