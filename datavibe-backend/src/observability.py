"""Request-scoped correlation ids + structured logging + timing helpers.

Modeled after ``agent-skill-platform/src/_logging.py`` so operators jumping
between services see the same prefixes, env knobs, and timing primitives.
The pieces, in order of dependency:

1. Two ``ContextVar`` slots — ``request_id_var`` (set by the ASGI
   middleware on every HTTP request) and ``session_id_var`` (set by
   route handlers / streaming producers when they know which datavibe
   session they're working on). Both auto-propagate across ``await``
   and ``asyncio.create_task`` boundaries, so a streamer task started
   from POST /messages keeps the original request's correlation ids
   for its full multi-minute lifetime.

2. ``RequestIDMiddleware`` — pure ASGI (NOT BaseHTTPMiddleware, which
   buffers streaming responses on some Starlette versions). Reads or
   generates the ``X-Request-ID`` header, binds it to the contextvar,
   echoes it back on the response so the client / nginx access log can
   correlate end-to-end.

3. ``setup_logging`` — installs root handlers:
   - stdout always (container logs / dev console)
   - ``TimedRotatingFileHandler`` when ``log_dir`` is set, midnight UTC
     rotation, 14-day retention by default
   - 3rd-party noise (httpx/httpcore/anyio/urllib3) bumped to WARNING
   Two formatters available via ``DATAVIBE_LOG_FORMAT``: ``text`` for
   humans, ``json`` for log aggregators (Loki / CloudWatch / Datadog).
   Both surface ``session_id`` and ``request_id`` as first-class fields.

4. ``timed`` decorator + ``timing`` context manager — log start +
   duration_ms for an operation. Drop-in for both async and sync code
   paths so SSE producers and DB writes can be wall-clock-instrumented
   without each call site re-implementing the start/end pattern.

The module is import-safe: nothing here does I/O at import time. Callers
must invoke ``setup_logging`` once during app startup (we do this from
``main.py``).
"""

from __future__ import annotations

import inspect
import json
import logging
import logging.handlers
import os
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

from starlette.types import Message, Receive, Scope, Send

# ---------------------------------------------------------------------------
# Context variables (auto-propagate through asyncio Task creation)
# ---------------------------------------------------------------------------
#
# Defaults to ``-`` so a record emitted outside any request lifecycle
# (boot logs, background timers) doesn't print empty bracket pairs like
# ``[]``. ``-`` is the conventional "no value" placeholder in nginx-style
# access logs, which keeps grep / pattern-matching uniform across systems.

request_id_var: ContextVar[str] = ContextVar("datavibe_request_id", default="-")
session_id_var: ContextVar[str] = ContextVar("datavibe_session_id", default="-")

# CST (China Standard Time, UTC+8) — used for all log timestamps
CST = timezone(timedelta(hours=8))


def set_request(request_id: str) -> None:
    """Bind ``request_id`` for the current asyncio Task."""
    request_id_var.set(request_id)


def set_session(session_id: str) -> None:
    """Bind ``session_id`` for the current asyncio Task.

    Call this at the entry of route handlers and streaming producers so
    every downstream log line carries it. Streaming producers should
    set it BEFORE creating sub-tasks; ``asyncio.create_task`` snapshots
    the contextvars at task-creation time, so the value rides along.
    """
    session_id_var.set(session_id)


def current_request() -> str:
    return request_id_var.get()


def current_session() -> str:
    return session_id_var.get()


@contextmanager
def session_context(session_id: str) -> Generator[None]:
    """Bind ``session_id`` for the duration of the block, then restore.

    Useful for narrow scopes (a one-off cleanup that wants to log under
    a specific session id without leaking the binding back to the
    caller). For long-lived producers prefer ``set_session`` at entry —
    contextvars are per-Task isolated so the binding doesn't leak
    across producers running concurrently.
    """
    token = session_id_var.set(session_id)
    try:
        yield
    finally:
        session_id_var.reset(token)


# ---------------------------------------------------------------------------
# Pure ASGI middleware — RequestID
# ---------------------------------------------------------------------------

_HEADER_BYTES = b"x-request-id"


class RequestIDMiddleware:
    """Generate / propagate ``X-Request-ID`` and bind it to the contextvar.

    Pure ASGI: does not subclass ``BaseHTTPMiddleware``. That's
    deliberate — ``BaseHTTPMiddleware`` historically interferes with
    streaming responses (SSE), and SSE is what this service exists for.
    """

    def __init__(self, app: Callable[..., Awaitable[None]]) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        rid: str | None = None
        for name, value in scope.get("headers", []):
            if name == _HEADER_BYTES:
                try:
                    candidate = value.decode("ascii").strip()
                except UnicodeDecodeError:
                    candidate = ""
                # Cap length defensively so a bad client can't blow up
                # downstream log lines / dashboards with a 1 MB id.
                if 0 < len(candidate) <= 128:
                    rid = candidate
                break
        if rid is None:
            rid = uuid.uuid4().hex

        token = request_id_var.set(rid)
        rid_bytes = rid.encode("ascii")

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((_HEADER_BYTES, rid_bytes))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            request_id_var.reset(token)


# ---------------------------------------------------------------------------
# Logging — filter + formatters
# ---------------------------------------------------------------------------


class _ContextFilter(logging.Filter):
    """Inject ``request_id`` + ``session_id`` from the contextvars onto
    every record so formatters (text or JSON) can reference them without
    each call site passing ``extra={...}``."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get()
        record.session_id = session_id_var.get()
        return True


class _JSONFormatter(logging.Formatter):
    """One JSON object per line, ASCII-safe field names.

    Field layout matches common log-aggregator expectations:
    ``ts`` (ISO8601 UTC), ``level``, ``logger``, ``msg``, ``request_id``,
    ``session_id``. Exception info goes into ``exc`` as a single string
    (Loki / CloudWatch handle multi-line strings fine).
    """

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, tz=CST).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "request_id": getattr(record, "request_id", "-"),
            "session_id": getattr(record, "session_id", "-"),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        # ensure_ascii=False keeps Chinese log lines readable in dashboards.
        return json.dumps(payload, ensure_ascii=False)


# Width chosen so dotted module paths like ``src.api.messages`` fit
# without truncation. Mirrors the platform's ``-22s`` choice.
_TEXT_FORMAT = (
    "%(asctime)s [sid=%(session_id)s req=%(request_id)s] %(name)-22s %(levelname)-5s %(message)s"
)
_DATE_FORMAT = "%Y-%m-%dT%H:%M:%S"

_NOISY_THIRD_PARTY = ("httpx", "httpcore", "anyio", "asyncio", "urllib3")
_DEFAULT_BACKUP_COUNT = 14
_OWN_LOGGERS = ("datavibe", "uvicorn", "uvicorn.access", "uvicorn.error")


def setup_logging(
    *,
    format_kind: str = "text",
    level: int | str = logging.INFO,
    log_dir: Path | None = None,
    log_filename: str = "datavibe.log",
    backup_count: int = _DEFAULT_BACKUP_COUNT,
    rotate_when: str = "midnight",
    rotate_utc: bool = True,
    suppress_noisy: bool = True,
) -> None:
    """Install the canonical handlers on the root logger.

    Idempotent: existing handlers are removed before new ones are added
    so repeated calls (tests, reloads) don't accumulate sinks.

    Args:
        format_kind: ``"text"`` for human-readable single-line output,
            ``"json"`` for structured one-object-per-line aggregator
            input. JSON is the prod default.
        level: Application log level (``"DEBUG"`` / ``"INFO"`` /
            ``"WARNING"`` …) or a numeric ``logging.*`` constant.
        log_dir: When set, also write to a ``TimedRotatingFileHandler``
            in this directory. ``None`` → stdout only (the right choice
            for containerised deploys whose orchestrator collects
            stdout).
        log_filename: File name within ``log_dir``. Rotated copies get
            a ``.YYYY-MM-DD`` suffix.
        backup_count: How many rotated files to keep. Default 14 (two
            weeks); operators with stricter retention budgets can lower it.
        rotate_when: ``midnight`` / ``H`` (hourly) / ``D`` (daily). See
            stdlib docs.
        rotate_utc: Rotate at UTC midnight (default) — deterministic
            across regions; flip to ``False`` if local-time alignment
            matters for downstream tooling.
        suppress_noisy: Pin httpx / httpcore / anyio / asyncio / urllib3
            to WARNING so they don't drown out our INFO lines.
    """
    if isinstance(level, str):
        # Avoid logging.getLevelName(str) — deprecated for str→int. The
        # public API for that direction is ``getattr(logging, NAME)``.
        level = getattr(logging, level.upper(), logging.INFO)

    handlers: list[logging.Handler] = []

    formatter: logging.Formatter
    if format_kind == "json":
        formatter = _JSONFormatter()
    else:
        formatter = logging.Formatter(_TEXT_FORMAT, datefmt=_DATE_FORMAT)

    context_filter = _ContextFilter()

    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.addFilter(context_filter)
    stdout_handler.setFormatter(formatter)
    handlers.append(stdout_handler)

    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = logging.handlers.TimedRotatingFileHandler(
            log_dir / log_filename,
            when=rotate_when,
            interval=1,
            backupCount=backup_count,
            encoding="utf-8",
            utc=rotate_utc,
        )
        # Add date suffix so old rolls are obviously dated, not opaque
        # numeric strings.
        file_handler.suffix = "%Y-%m-%d"
        file_handler.addFilter(context_filter)
        file_handler.setFormatter(formatter)
        handlers.append(file_handler)

    root = logging.getLogger()
    # Wipe prior handlers — keep this idempotent across reloads / re-init.
    for h in list(root.handlers):
        root.removeHandler(h)
        h.close()
    for h in handlers:
        root.addHandler(h)
    root.setLevel(level)

    # Pin our own loggers + uvicorn's so a future ``DEBUG`` root level
    # for one team doesn't suddenly flood logs with httpx wire frames.
    for name in _OWN_LOGGERS:
        logging.getLogger(name).setLevel(level)

    if suppress_noisy:
        for name in _NOISY_THIRD_PARTY:
            logging.getLogger(name).setLevel(logging.WARNING)


_DEFAULT_LOG_DIR = "logs"


def setup_logging_from_env() -> None:
    """Convenience: read env and call ``setup_logging``.

    Honored env vars (all optional):
    - ``DATAVIBE_LOG_FORMAT``: ``text`` (default) | ``json``
    - ``DATAVIBE_LOG_LEVEL``: ``INFO`` (default) | ``DEBUG`` | ``WARNING`` …
    - ``DATAVIBE_LOG_DIR``: directory path.
        - **unset** → defaults to ``./logs`` (matches agent-skill-platform
          convention; daily-rotated ``datavibe.log`` + ``.YYYY-MM-DD``
          suffixed archives, 14-day retention).
        - **empty string** (``DATAVIBE_LOG_DIR=``) → stdout only. Pick
          this for containerised deploys whose orchestrator already
          collects stdout to a log shipper / object store.
        - **path** → write rotated files into that directory.

    Default flipped from ``None`` → ``./logs`` on 2026-05-10 — the prior
    default left bare-metal operators with surprising silence after a
    restart unless they remembered to set the env. The platform defaults
    the same way; this aligns the two services.
    """
    format_kind = os.environ.get("DATAVIBE_LOG_FORMAT", "text")
    level = os.environ.get("DATAVIBE_LOG_LEVEL", "INFO")
    raw = os.environ.get("DATAVIBE_LOG_DIR")
    if raw is None:
        log_dir: Path | None = Path(_DEFAULT_LOG_DIR)
    else:
        stripped = raw.strip()
        # Explicit empty string opts out — stdout only.
        log_dir = Path(stripped) if stripped else None
    setup_logging(format_kind=format_kind, level=level, log_dir=log_dir)


# ---------------------------------------------------------------------------
# Timing helpers
# ---------------------------------------------------------------------------


def timed(label: str) -> Callable:
    """Decorator: log start + duration_ms of a function (sync or async).

    Pulls the logger from the wrapped function's module, so timing
    lines appear next to the rest of that module's output. Logging
    happens at INFO; demote to DEBUG manually if a hot path generates
    too much noise.
    """

    def decorator(fn: Callable) -> Callable:
        log = logging.getLogger(fn.__module__)

        if inspect.iscoroutinefunction(fn):

            @wraps(fn)
            async def async_wrapper(*args: object, **kwargs: object):
                start = time.monotonic()
                log.info("[%s] start", label)
                try:
                    return await fn(*args, **kwargs)
                finally:
                    dur_ms = (time.monotonic() - start) * 1000
                    log.info("[%s] end duration_ms=%.0f", label, dur_ms)

            return async_wrapper

        @wraps(fn)
        def sync_wrapper(*args: object, **kwargs: object):
            start = time.monotonic()
            log.info("[%s] start", label)
            try:
                return fn(*args, **kwargs)
            finally:
                dur_ms = (time.monotonic() - start) * 1000
                log.info("[%s] end duration_ms=%.0f", label, dur_ms)

        return sync_wrapper

    return decorator


@contextmanager
def timing(label: str, *, logger_name: str | None = None) -> Generator[None]:
    """Inline timing for blocks that aren't naturally a function.

    Picks a sensible logger name when not given (``__name__`` of this
    module — clearly identifies the line as observability instrumentation
    rather than business logic).
    """
    log = logging.getLogger(logger_name or __name__)
    start = time.monotonic()
    log.info("[%s] start", label)
    try:
        yield
    finally:
        dur_ms = (time.monotonic() - start) * 1000
        log.info("[%s] end duration_ms=%.0f", label, dur_ms)
