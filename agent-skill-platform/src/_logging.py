"""Structured application logging — single source of truth for the platform.

Every log line carries ``[sid=<session_id> req=<request_id>]`` automatically:
both flow as ``ContextVar`` and propagate across ``await`` / ``asyncio.to_thread``
boundaries without explicit threading. Set them at request entry; downstream
modules inherit them.

Usage::

    from _logging import get_logger, set_session, set_request, timed, timing

    log = get_logger(__name__)
    log.info("starting work")
    # → "2026-05-08T10:00:00 INFO  api.runner [sid=abcd1234 req=550e8400] starting work"

    @timed("run_skill")
    async def run_skill(...): ...

    with timing("db_write", logger_name=__name__):
        ...

Configuration (call once at startup, e.g. from app factory)::

    from _logging import configure_logging
    configure_logging(level="INFO", log_dir=Path("logs"))

This wires:
- stdout handler (always; container logs / dev)
- :class:`TimedSizeRotatingFileHandler` (subclass of
  ``TimedRotatingFileHandler``) rotating at midnight UTC, retains 14 days;
  an optional ``AGENT_LOG_MAX_BYTES`` env caps intraday file size as a
  fallback for runaway log volume.
- 3rd-party noise suppression (httpx / httpcore / anyio → WARNING)

The audit logger (``security.audit``) is intentionally NOT routed through here.
It owns its own handler (re-using :class:`TimedSizeRotatingFileHandler`) and
sets ``propagate=False`` so security events stay isolated for tamper-evident
review.
"""

from __future__ import annotations

import inspect
import logging
import logging.handlers
import os
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from pathlib import Path

# ---------------------------------------------------------------------------
# Context variables (auto-propagate through asyncio)
# ---------------------------------------------------------------------------

_session_id: ContextVar[str] = ContextVar("session_id", default="-")
_request_id: ContextVar[str] = ContextVar("request_id", default="-")
# Real client IP after uvicorn's --proxy-headers rewrite. Set by
# RequestIDMiddleware; "-" outside any request scope (CLI, background tasks).
# Audit emissions inside a request boundary (e.g. INFLIGHT_CONFLICT) read this
# for attack-trace correlation; auth.py reads ASGI scope directly because it
# runs outside the FastAPI middleware stack where this var gets set.
_client_ip: ContextVar[str] = ContextVar("client_ip", default="-")


def set_session(session_id: str) -> None:
    _session_id.set(session_id)


def set_request(request_id: str) -> None:
    _request_id.set(request_id)


def current_session() -> str:
    return _session_id.get()


def current_request() -> str:
    return _request_id.get()


def current_client_ip() -> str:
    return _client_ip.get()


# Phase 1 analytics — projection of the active session's identity into the
# audit row. Skill / project / model fields make production log scanning
# answer "tool_use hit rate per skill" / "behavior by project" / "model
# version effect" without re-deriving from the sessions DB. Set at runner
# entry (batch + stream paths) so any downstream emission picks them up.
_project_name: ContextVar[str] = ContextVar("project_name", default="-")
_skill_name: ContextVar[str] = ContextVar("skill_name", default="-")
_model_name: ContextVar[str] = ContextVar("model_name", default="-")
# Resolved per-project upstream profile label (metadata.toml ``upstream`` /
# per-request override). Stamped into STATE_SOURCE so marker-health can be
# sliced by upstream — the ``model=`` field is unreliable for this because a
# LiteLLM proxy pins the declared (Anthropic) model name even when a third
# party (qwen) actually served the turn. ``-`` = global default upstream.
_upstream_label: ContextVar[str] = ContextVar("upstream_label", default="-")


def set_project(name: str) -> None:
    _project_name.set(name or "-")


def set_skill(name: str) -> None:
    _skill_name.set(name or "-")


def set_model(name: str) -> None:
    _model_name.set(name or "-")


def set_upstream(label: str) -> None:
    _upstream_label.set(label or "-")


def current_project() -> str:
    return _project_name.get()


def current_skill() -> str:
    return _skill_name.get()


def current_model() -> str:
    return _model_name.get()


def current_upstream() -> str:
    return _upstream_label.get()


@contextmanager
def session_context(session_id: str) -> Iterator[None]:
    """Bind ``session_id`` for the duration of the block; restore on exit."""
    token = _session_id.set(session_id)
    try:
        yield
    finally:
        _session_id.reset(token)


# ---------------------------------------------------------------------------
# Context-aware logger adapter
# ---------------------------------------------------------------------------


class _ContextAdapter(logging.LoggerAdapter):
    def process(self, msg, kwargs):  # type: ignore[override]
        sid = _session_id.get()
        rid = _request_id.get()
        return f"[sid={sid} req={rid[:8]}] {msg}", kwargs


def get_logger(name: str) -> _ContextAdapter:
    """Return a context-aware logger.

    Every call returns a fresh adapter wrapping the named stdlib logger;
    safe to call at module load time (no I/O, no side effects).
    """
    return _ContextAdapter(logging.getLogger(name), {})


# ---------------------------------------------------------------------------
# Timing helpers
# ---------------------------------------------------------------------------


def timed(label: str) -> Callable:
    """Decorator: log start + duration of a function (sync or async).

    Also records the duration into the active
    :mod:`_request_timing` accumulator (silent no-op outside a request
    scope), so the boundary's ``[request-summary]`` line auto-aggregates
    every ``@timed`` stage without explicit per-call wiring.
    """

    def decorator(fn: Callable) -> Callable:
        log = get_logger(fn.__module__)

        if inspect.iscoroutinefunction(fn):

            @wraps(fn)
            async def async_wrapper(*args, **kwargs):
                start = time.monotonic()
                log.info("[%s] start", label)
                try:
                    return await fn(*args, **kwargs)
                finally:
                    dur_ms = (time.monotonic() - start) * 1000
                    log.info("[%s] end duration_ms=%.0f", label, dur_ms)
                    _record_stage_safe(label, dur_ms)

            return async_wrapper

        @wraps(fn)
        def sync_wrapper(*args, **kwargs):
            start = time.monotonic()
            log.info("[%s] start", label)
            try:
                return fn(*args, **kwargs)
            finally:
                dur_ms = (time.monotonic() - start) * 1000
                log.info("[%s] end duration_ms=%.0f", label, dur_ms)
                _record_stage_safe(label, dur_ms)

        return sync_wrapper

    return decorator


@contextmanager
def timing(label: str, *, logger_name: str | None = None) -> Iterator[None]:
    """Inline timing for blocks that aren't naturally a function.

    Also feeds the active :mod:`_request_timing` accumulator so the
    ``[request-summary]`` line picks up the stage automatically.
    """
    log = get_logger(logger_name or __name__)
    start = time.monotonic()
    log.info("[%s] start", label)
    try:
        yield
    finally:
        dur_ms = (time.monotonic() - start) * 1000
        log.info("[%s] end duration_ms=%.0f", label, dur_ms)
        _record_stage_safe(label, dur_ms)


def _record_stage_safe(label: str, duration_ms: float) -> None:
    """Forward to :func:`_request_timing.record_stage`, swallowing import
    races (e.g. during interpreter teardown) so logging never raises."""
    try:
        from _request_timing import record_stage

        record_stage(label, duration_ms)
    except Exception:
        # Logging must remain fail-soft even during import teardown.
        pass


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# %(name)-22s gives enough room for "api.routes.sessions" without truncating.
_LOG_FORMAT = "%(asctime)s %(levelname)-5s %(name)-22s %(message)s"
_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S"

_DEFAULT_BACKUP_COUNT = 14
_NOISY_THIRD_PARTY = ("httpx", "httpcore", "anyio", "asyncio", "urllib3")


class TimedSizeRotatingFileHandler(logging.handlers.TimedRotatingFileHandler):
    """:class:`TimedRotatingFileHandler` that also rotates when the current
    file exceeds ``max_bytes`` — daily naming stays, but a single-day
    blowout (red-team / load test injecting thousands of rows in
    minutes) can't grow one file unboundedly.

    Size-triggered rollovers fire between time boundaries and need a
    distinct suffix so they don't clobber the previously-rolled file of
    the same day. The intraday case uses ``YYYY-MM-DD-HHMMSS``; the
    daily case keeps the standard ``YYYY-MM-DD`` shape that ops
    cookbooks already grep. Same-second collisions append ``.<counter>``.

    When ``max_bytes <= 0`` this handler behaves exactly like the parent
    (size check short-circuits), so adopting it is zero behaviour change
    for deploys that don't opt in.

    Used by both the application logger (``configure_logging``) and the
    security audit logger (``security.audit.init_audit_logging``) — the
    intraday cap protects the disk regardless of which sink overflows.
    """

    def __init__(self, *args, max_bytes: int = 0, **kwargs):
        super().__init__(*args, **kwargs)
        self.max_bytes = max(0, int(max_bytes))

    def shouldRollover(self, record):  # type: ignore[override]
        if super().shouldRollover(record):
            return True
        if self.max_bytes <= 0 or self.stream is None:
            return False
        try:
            self.stream.seek(0, 2)  # SEEK_END
            msg_size = len(self.format(record).encode("utf-8")) + 1
            return self.stream.tell() + msg_size >= self.max_bytes
        except (OSError, ValueError):
            return False

    def doRollover(self):  # type: ignore[override]
        if self.stream:
            self.stream.close()
            # parent TimedRotatingFileHandler.doRollover sets the same;
            # stdlib's type stub forbids None but runtime accepts it
            self.stream = None  # type: ignore[assignment]
        now = int(time.time())
        if now < self.rolloverAt:
            # Intraday: size-triggered. HHMMSS keeps the suffix sortable +
            # unique against a same-day daily rotation that follows.
            suffix = time.strftime("%Y-%m-%d-%H%M%S", time.localtime(now))
        else:
            # Daily: mirror parent's suffix-from-rolloverAt logic.
            t = self.rolloverAt - self.interval
            suffix = time.strftime(self.suffix, time.localtime(t))
        dfn = self.rotation_filename(self.baseFilename + "." + suffix)
        base_dfn = dfn
        counter = 1
        while os.path.exists(dfn):
            dfn = f"{base_dfn}.{counter}"
            counter += 1
        if os.path.exists(self.baseFilename):
            self.rotate(self.baseFilename, dfn)
        if self.backupCount > 0:
            for f in self.getFilesToDelete():
                try:
                    os.remove(f)
                except OSError:
                    # Rotation cleanup is best-effort; stale backups are harmless.
                    pass
        if not self.delay:
            self.stream = self._open()
        # Only advance the time boundary on actual time rotation. Size-
        # triggered rotations preserve ``rolloverAt`` so the next midnight
        # roll still fires on schedule.
        if now >= self.rolloverAt:
            new_rollover_at = self.computeRollover(now)
            while new_rollover_at <= now:
                new_rollover_at += self.interval
            self.rolloverAt = new_rollover_at


def configure_logging(
    *,
    level: str = "INFO",
    log_dir: Path | None = None,
    log_filename: str = "app.log",
    backup_count: int = _DEFAULT_BACKUP_COUNT,
    rotate_when: str = "midnight",
    rotate_utc: bool = True,
    suppress_noisy: bool = True,
    max_bytes: int = 0,
) -> None:
    """Install the canonical handlers on the root logger.

    Idempotent: existing handlers are removed before new ones are added so
    repeated calls (e.g. during tests or reload) don't accumulate sinks.

    Args:
        level: Application log level (``"DEBUG"`` / ``"INFO"`` / ``"WARNING"`` …).
        log_dir: When provided, also write to a ``TimedRotatingFileHandler``
            in this directory. ``None`` skips the file handler — useful in
            dev / tests.
        log_filename: File name within ``log_dir``.
        backup_count: How many rotated files to keep. Default ``14`` (two weeks).
        rotate_when: ``midnight`` / ``H`` (hourly) / ``D`` (daily). See stdlib docs.
        rotate_utc: Rotate at UTC midnight (default) vs local time.
        suppress_noisy: Bump 3rd-party loggers to WARNING.
    """
    root = logging.getLogger()
    root.setLevel(level.upper())

    # Wipe prior handlers — keep this idempotent across reloads / re-init.
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()

    fmt = logging.Formatter(fmt=_LOG_FORMAT, datefmt=_DATE_FORMAT)

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    root.addHandler(console)

    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = TimedSizeRotatingFileHandler(
            log_dir / log_filename,
            when=rotate_when,
            interval=1,
            backupCount=backup_count,
            encoding="utf-8",
            utc=rotate_utc,
            max_bytes=max_bytes,
        )
        file_handler.suffix = "%Y-%m-%d"
        file_handler.setFormatter(fmt)
        root.addHandler(file_handler)

    if suppress_noisy:
        for name in _NOISY_THIRD_PARTY:
            logging.getLogger(name).setLevel(logging.WARNING)


def configure_logging_from_env() -> None:
    """Convenience: read ``LOG_LEVEL`` / ``LOG_DIR`` / ``AGENT_LOG_MAX_BYTES``
    env vars and configure.

    Defaults to writing to ``./logs/agent.log`` (next to the audit log) so
    operators have a single place to inspect. Set ``LOG_DIR=`` (empty) to
    explicitly disable file logging — useful in unit tests where the
    handler would clobber pytest's capture. ``AGENT_LOG_MAX_BYTES``
    (default ``0`` = disabled) caps intraday file size as a fallback for
    runaway log volume; same handler behaviour as the audit logger's
    ``AUDIT_LOG_MAX_BYTES``.
    """
    level = os.environ.get("LOG_LEVEL", "INFO")
    log_dir_str = os.environ.get("LOG_DIR")
    if log_dir_str is None:
        log_dir: Path | None = Path("logs")
    elif log_dir_str == "":
        log_dir = None
    else:
        log_dir = Path(log_dir_str)
    max_bytes = max(0, int(os.environ.get("AGENT_LOG_MAX_BYTES", "0") or "0"))
    configure_logging(
        level=level,
        log_dir=log_dir,
        log_filename="agent.log",
        max_bytes=max_bytes,
    )
