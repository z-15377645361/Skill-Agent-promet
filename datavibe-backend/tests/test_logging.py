"""Logging contract tests — session_id propagation, formatter shapes,
file rotation hookup, timing helpers, and noisy-3rd-party suppression.

Goals:
- session_id and request_id surface as first-class fields on every
  record, regardless of which formatter is in use.
- Async tasks created from a parent that bound a session_id inherit
  that binding (asyncio contextvar snapshot).
- ``setup_logging(log_dir=...)`` actually attaches a file handler.
- ``timed`` and ``timing`` log start + duration_ms.
- Noisy 3rd-party loggers (httpx etc.) get pinned to WARNING.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import tempfile
from pathlib import Path

from src import observability
from src.observability import (
    _ContextFilter,
    _JSONFormatter,
    request_id_var,
    session_context,
    session_id_var,
    set_session,
    setup_logging,
    timed,
    timing,
)

# ---------------------------------------------------------------------------
# Helpers — fresh-handler harness so tests don't fight setup_logging's
# global state. Each test installs its own StreamHandler against a buffer.
# ---------------------------------------------------------------------------


def _capture_record(level: int = logging.INFO):
    """Return ``(buf, install)`` — install hooks into the named logger
    with the standard context filter + JSON formatter, write into ``buf``.
    Caller must invoke the returned restore callable to detach."""
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.addFilter(_ContextFilter())
    handler.setFormatter(_JSONFormatter())
    handler.setLevel(level)
    logger = logging.getLogger("datavibe.test")
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(level)

    def restore() -> None:
        logger.handlers = []
        logger.propagate = True

    return buf, logger, restore


# ---------------------------------------------------------------------------
# Context propagation
# ---------------------------------------------------------------------------


async def test_session_id_appears_on_log_records():
    buf, log, restore = _capture_record()
    try:
        set_session("sess-abc")
        log.info("hello")
        # Decode the JSON line and check the field landed.
        line = buf.getvalue().strip().splitlines()[-1]
        payload = json.loads(line)
        assert payload["session_id"] == "sess-abc"
        assert payload["msg"] == "hello"
    finally:
        # Reset contextvar to default so subsequent tests see "-".
        session_id_var.set("-")
        restore()


async def test_session_id_propagates_into_create_task():
    """asyncio.create_task snapshots contextvars at task-creation time —
    the streamer relies on that so a producer started from POST /messages
    inherits the request's session_id without explicit threading."""
    buf, log, restore = _capture_record()
    try:
        set_session("sess-parent")

        async def child() -> None:
            log.info("from child")

        await asyncio.create_task(child())

        line = buf.getvalue().strip().splitlines()[-1]
        payload = json.loads(line)
        assert payload["session_id"] == "sess-parent"
    finally:
        session_id_var.set("-")
        restore()


async def test_session_context_restores_on_exit():
    """The context manager binds for the block then restores — so a one-
    off call inside a parent scope doesn't leak its session_id back to
    the caller."""
    buf, log, restore = _capture_record()
    try:
        set_session("outer")
        with session_context("inner"):
            log.info("scoped")
        log.info("after")

        lines = [json.loads(l) for l in buf.getvalue().strip().splitlines()]
        assert lines[-2]["session_id"] == "inner"
        assert lines[-1]["session_id"] == "outer"
    finally:
        session_id_var.set("-")
        restore()


async def test_request_id_default_when_unset():
    """Records emitted outside any request lifecycle (boot logs,
    background timers) should carry the ``-`` placeholder rather than
    an empty string — keeps grep / pattern-matching uniform."""
    buf, log, restore = _capture_record()
    try:
        # Don't set anything; defaults apply.
        request_id_var.set("-")
        session_id_var.set("-")
        log.info("boot")
        line = buf.getvalue().strip().splitlines()[-1]
        payload = json.loads(line)
        assert payload["request_id"] == "-"
        assert payload["session_id"] == "-"
    finally:
        restore()


# ---------------------------------------------------------------------------
# setup_logging — file handler hookup + noisy 3rd-party suppression
# ---------------------------------------------------------------------------


def test_setup_logging_with_log_dir_attaches_file_handler():
    """When ``log_dir`` is provided, setup_logging adds a
    ``TimedRotatingFileHandler`` alongside stdout. Use a tempdir so we
    don't leave clutter."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)
        setup_logging(format_kind="text", log_dir=path, log_filename="t.log")

        root = logging.getLogger()
        sinks = [type(h).__name__ for h in root.handlers]
        assert "StreamHandler" in sinks
        assert "TimedRotatingFileHandler" in sinks

        # Emitting a record should land in the file.
        logging.getLogger("datavibe.fixture").info("a line")
        for h in root.handlers:
            h.flush()
        assert (path / "t.log").exists()
        assert "a line" in (path / "t.log").read_text(encoding="utf-8")

        # Cleanup so subsequent tests don't keep a file handle on the
        # tmpdir we're about to delete.
        for h in list(root.handlers):
            root.removeHandler(h)
            h.close()


def test_setup_logging_without_log_dir_is_stdout_only():
    """No log_dir → stdout only. The right default for containerised
    deploys (orchestrator captures stdout)."""
    setup_logging(format_kind="text", log_dir=None)
    root = logging.getLogger()
    sinks = [type(h).__name__ for h in root.handlers]
    assert sinks == ["StreamHandler"]
    # Cleanup.
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()


# ---------------------------------------------------------------------------
# setup_logging_from_env — env-driven default flip
# ---------------------------------------------------------------------------
#
# Pinned 2026-05-10. Default flipped from ``None`` (stdout only) to
# ``Path("logs")`` to match the agent-skill-platform convention. An
# explicit empty string still opts back into stdout-only for
# containerised deploys whose orchestrator collects stdout.


def test_setup_logging_from_env_defaults_to_logs_dir(monkeypatch):
    """No DATAVIBE_LOG_DIR in env → default to ./logs (matches platform).
    Regression guard: a refactor that flips this back to ``None`` would
    silently leave bare-metal operators with no on-disk archive."""
    from src.observability import setup_logging_from_env

    monkeypatch.delenv("DATAVIBE_LOG_DIR", raising=False)
    with tempfile.TemporaryDirectory() as tmp:
        # Run in a tempdir so the test doesn't create ./logs in the repo.
        monkeypatch.chdir(tmp)
        setup_logging_from_env()
        root = logging.getLogger()
        sinks = [type(h).__name__ for h in root.handlers]
        assert "TimedRotatingFileHandler" in sinks, (
            f"expected default ./logs file handler, got sinks={sinks}"
        )
        assert (Path(tmp) / "logs" / "datavibe.log").exists()
        # Cleanup.
        for h in list(root.handlers):
            root.removeHandler(h)
            h.close()


def test_setup_logging_from_env_empty_string_opts_into_stdout_only(monkeypatch):
    """Explicit ``DATAVIBE_LOG_DIR=`` (empty) → stdout only. The escape
    hatch for container deploys after we flipped the default."""
    from src.observability import setup_logging_from_env

    monkeypatch.setenv("DATAVIBE_LOG_DIR", "")
    setup_logging_from_env()
    root = logging.getLogger()
    sinks = [type(h).__name__ for h in root.handlers]
    assert sinks == ["StreamHandler"], (
        f"empty DATAVIBE_LOG_DIR should disable file handler, got sinks={sinks}"
    )
    # Cleanup.
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()


def test_setup_logging_from_env_explicit_path_used_verbatim(monkeypatch):
    from src.observability import setup_logging_from_env

    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "custom-logs"
        monkeypatch.setenv("DATAVIBE_LOG_DIR", str(target))
        setup_logging_from_env()
        assert (target / "datavibe.log").exists()
        # Cleanup.
        for h in list(logging.getLogger().handlers):
            logging.getLogger().removeHandler(h)
            h.close()


def test_setup_logging_pins_noisy_third_parties_to_warning():
    """A future ``DEBUG`` root level for one debugging session must NOT
    suddenly flood logs with httpx wire frames. Verify the
    ``suppress_noisy=True`` (default) branch actually pins the levels."""
    setup_logging(format_kind="text", level=logging.DEBUG, log_dir=None)
    for name in ("httpx", "httpcore", "anyio", "urllib3"):
        assert logging.getLogger(name).level == logging.WARNING, (
            f"{name} should be pinned to WARNING even when root is DEBUG"
        )
    # Cleanup so we don't leave a DEBUG-level root for later tests.
    setup_logging(format_kind="text", level=logging.INFO, log_dir=None)
    for h in list(logging.getLogger().handlers):
        logging.getLogger().removeHandler(h)
        h.close()


# ---------------------------------------------------------------------------
# Timing helpers
# ---------------------------------------------------------------------------


async def test_timed_decorator_logs_start_and_duration_async():
    """The async branch of @timed wraps the awaited function and emits
    two records: ``[label] start`` and ``[label] end duration_ms=...``.

    ``@timed`` deliberately picks the logger from the WRAPPED function's
    module (``fn.__module__``) — so timing lines appear next to the rest
    of that module's output instead of in a generic ``observability``
    bucket. Capture against the test module's own logger to verify.
    """
    captured: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(record.getMessage())

    target_logger = logging.getLogger(__name__)  # tests.test_logging
    handler = Capture(level=logging.INFO)
    target_logger.addHandler(handler)
    try:

        @timed("unit-async")
        async def work() -> int:
            await asyncio.sleep(0.01)
            return 42

        result = await work()
        assert result == 42
        joined = "\n".join(captured)
        assert "[unit-async] start" in joined
        assert "[unit-async] end duration_ms=" in joined
    finally:
        target_logger.removeHandler(handler)


def test_timing_context_manager_logs_start_and_duration():
    """``timing`` defaults to the observability module's own logger
    (the helper isn't tied to any business module). Caller can override
    via ``logger_name`` when needed."""
    captured: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append(record.getMessage())

    target_logger = logging.getLogger(observability.__name__)
    handler = Capture(level=logging.INFO)
    target_logger.addHandler(handler)
    try:
        with timing("unit-block"):
            pass
        joined = "\n".join(captured)
        assert "[unit-block] start" in joined
        assert "[unit-block] end duration_ms=" in joined
    finally:
        target_logger.removeHandler(handler)
