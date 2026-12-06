"""Per-request stage-timing accumulator — companion to ``_request_usage``.

A single HTTP request fans into multiple async stages: workspace
provisioning, the SDK turn, the CSIP-marker retry, the manifest-driven
outputs retry, the post-run summary, etc. Each stage already emits its
own ``[<label>] end duration_ms=N`` line via :func:`_logging.timed` /
:func:`_logging.timing`.

This module aggregates those into one ``[request-summary]`` line per
request so ``grep "sid=<id>" agent.log | grep request-summary`` lands a
single line that answers "how long did each part of this request take?"
without having to sum per-stage lines by eye.

Scoping is via :class:`contextvars.ContextVar`, automatically inherited
by asyncio tasks within the same logical request. Callers at the request
boundary own the lifecycle::

    >>> with request_timing_scope("run_skill", logger) as rt:
    ...     # ... drive stages; each @timed call records into rt ...
    ...     rt.set_extras(done=True, status="completed")
    # logger.info("[request-summary] entrypoint=run_skill total_ms=12345 ...")

Outside an explicit scope (ad-hoc scripts, unit tests) every
:func:`record_stage` is a silent no-op — never raises.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any


@dataclass
class RequestTiming:
    """Mutable accumulator for one request's stage durations + extras.

    ``stages`` is additive on the same key (a stage may run twice — e.g.
    ``turn`` for the initial pass and the CSIP-retry pass) so the summary
    line shows the *cumulative* time spent in that stage, not just the
    last call. ``extras`` is for end-of-request facts (done, status,
    llm_turns) that callers attach right before finalize.
    """

    entrypoint: str
    _started_at: float = field(default_factory=time.monotonic)
    stages: dict[str, int] = field(default_factory=dict)
    extras: dict[str, Any] = field(default_factory=dict)

    def record(self, name: str, duration_ms: int) -> None:
        self.stages[name] = self.stages.get(name, 0) + int(duration_ms)

    def set_extras(self, **kwargs: Any) -> None:
        """Attach end-of-request key/values surfaced in the summary line."""
        for k, v in kwargs.items():
            if v is None:
                continue
            self.extras[k] = v

    def total_ms(self) -> int:
        return int((time.monotonic() - self._started_at) * 1000)

    def render(self) -> str:
        parts = [f"entrypoint={self.entrypoint}", f"total_ms={self.total_ms()}"]
        for name in sorted(self.stages):
            parts.append(f"{name}_ms={self.stages[name]}")
        for k in sorted(self.extras):
            parts.append(f"{k}={_fmt_extra(self.extras[k])}")
        return " ".join(parts)


def _fmt_extra(v: Any) -> str:
    """Render an extras value for the kv pair in [request-summary].

    Python's ``str(bool)`` returns ``"True"`` / ``"False"``; the rest of the
    log-spec docs (docs/93.logging.md, docs/05.api-runtime-protocol.md) and
    every grep recipe in docs/95.test-prompts.md / .claude/commands use the
    JSON-shaped ``true`` / ``false``. Lowercase here so the line readers can
    grep with lowercase booleans without having to know which side of the
    Python-vs-JSON convention any given field happens to land on.
    """
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


_current: ContextVar[RequestTiming | None] = ContextVar(
    "request_timing",
    default=None,
)


def start(entrypoint: str) -> RequestTiming:
    """Initialise the accumulator for this request and return it."""
    rt = RequestTiming(entrypoint=entrypoint)
    _current.set(rt)
    return rt


def current() -> RequestTiming | None:
    return _current.get()


def record_stage(name: str, duration_ms: int | float) -> None:
    """Add ``duration_ms`` to the stage named ``name``.

    Silently ignored when no ``request_timing_scope`` is active — callers
    don't need to feature-flag this around unit tests.
    """
    rt = _current.get()
    if rt is None:
        return
    rt.record(name, int(duration_ms))


def set_extras(**kwargs: Any) -> None:
    """Attach end-of-request facts to the current accumulator (no-op outside)."""
    rt = _current.get()
    if rt is None:
        return
    rt.set_extras(**kwargs)


def finalize(logger: Any) -> None:
    """Emit ``[request-summary]`` and clear the accumulator. No-op if absent."""
    rt = _current.get()
    if rt is None:
        return
    logger.info("[request-summary] %s", rt.render())
    # Single chokepoint for every request (batch via ``request_timing_scope``,
    # stream via direct ``finalize`` in ``stream_lifecycle``) → also feed the
    # Prometheus request/latency metrics here. Lazy import keeps this module
    # prometheus-free at load time; ``observe_request`` is itself no-op-safe.
    #
    # ``outcome`` is the request *terminal* result (ok/error) for RED — set by
    # the scope's except clause (batch) or ``close_reason`` (stream). Defaults
    # to ``ok`` (reached finalize without an error signal). Deliberately NOT
    # ``extras["status"]`` (that is the *workflow* state, kept in the log line).
    try:
        from _metrics import observe_request

        observe_request(
            rt.entrypoint,
            str(rt.extras.get("outcome", "ok")),
            rt.total_ms(),
        )
    except Exception:
        # Metrics are observational; request finalization must remain fail-soft.
        pass
    _current.set(None)


@contextmanager
def request_timing_scope(
    entrypoint: str,
    logger: Any,
) -> Iterator[RequestTiming]:
    """Scope start/finalize as one ``with`` block.

    Use at the request boundary (``runner.batch.run_skill`` / ``chat`` /
    SSE producers) so the accumulator is always finalized even on
    exception. ``async with`` is not needed: every operation inside is
    sync (ContextVar.set + dict mutate), and asyncio tasks spawned within
    inherit the same ContextVar binding.
    """
    rt = start(entrypoint)
    try:
        yield rt
    except Exception:
        # Request raised → terminal outcome is error (for RED). CancelledError
        # / KeyboardInterrupt are BaseException (not Exception) → not caught
        # here, so a client-cancel isn't miscounted as a server error.
        rt.set_extras(outcome="error")
        raise
    finally:
        finalize(logger)
