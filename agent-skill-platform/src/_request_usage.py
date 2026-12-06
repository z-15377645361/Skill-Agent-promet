"""Per-request token accumulator across all LLM / tool sources.

A single ``/chat`` or ``/start`` call can fan out into:
    - one or many main-LLM turns (CSIP retry, outputs retry)
    - zero or many ``mcp__online__search`` calls
    - zero or many ``mcp__knowledge_qa__ask`` calls
    - zero or one post-run summary call (only when ``done=true``)

Each source already logs its own per-event ``[*-usage]`` line. This module
aggregates those into a single ``[request-usage]`` line per HTTP request so
operators can answer "how many tokens did THIS user message cost" with one
grep instead of summing per-event lines manually.

Scoping is via :class:`contextvars.ContextVar`, which is automatically
inherited by asyncio tasks spawned within the same logical request. Callers
at the request boundary (``runner.batch.run_skill`` / ``runner.batch.chat``)
own the lifecycle:

    >>> start_request_usage()
    >>> try:
    ...     # ... drive turns, tools, summary; each calls record_* ...
    ... finally:
    ...     finalize_request_usage(logger)

Outside an explicit ``start_request_usage()`` (e.g. ad-hoc scripts, unit
tests) every ``record_*`` is a silent no-op — never raises.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any


@dataclass
class RequestUsage:
    """Mutable accumulator. Fields track per-source totals across one request."""

    llm_turns: int = 0
    llm_tokens: int = 0
    online_search_calls: int = 0
    online_search_tokens: int = 0
    knowledge_qa_calls: int = 0
    knowledge_qa_tokens: int = 0
    summary_tokens: int = 0  # at most one per request

    @property
    def grand_total(self) -> int:
        return (
            self.llm_tokens
            + self.online_search_tokens
            + self.knowledge_qa_tokens
            + self.summary_tokens
        )

    def to_dict(self) -> dict[str, int]:
        """Snapshot for API responses (``SkillRunResponse.total_tokens`` etc).

        ``total`` is the grand sum across sources; the rest are per-source
        breakdowns so clients can show "X tokens spent on KB, Y on search"
        without summing themselves. Field names mirror the dataclass.
        """
        return {
            "total": self.grand_total,
            "llm_tokens": self.llm_tokens,
            "llm_turns": self.llm_turns,
            "online_search_tokens": self.online_search_tokens,
            "online_search_calls": self.online_search_calls,
            "knowledge_qa_tokens": self.knowledge_qa_tokens,
            "knowledge_qa_calls": self.knowledge_qa_calls,
            "summary_tokens": self.summary_tokens,
        }


_current: ContextVar[RequestUsage | None] = ContextVar("request_usage", default=None)


def start_request_usage() -> RequestUsage:
    """Initialise the accumulator for this request and return it."""
    acc = RequestUsage()
    _current.set(acc)
    return acc


def _get() -> RequestUsage | None:
    return _current.get()


def record_llm_turn(total: int) -> None:
    """Record one main-LLM turn (batch or SSE path)."""
    acc = _get()
    if acc is None:
        return
    acc.llm_turns += 1
    acc.llm_tokens += int(total or 0)


def record_online_search(total: int) -> None:
    """Record one ``mcp__online__search`` call (DashScope qwen3.6-plus)."""
    acc = _get()
    if acc is None:
        return
    acc.online_search_calls += 1
    acc.online_search_tokens += int(total or 0)


def record_knowledge_qa(total: int) -> None:
    """Record one ``mcp__knowledge_qa__ask`` call (knowledge-engine UsageInfo)."""
    acc = _get()
    if acc is None:
        return
    acc.knowledge_qa_calls += 1
    acc.knowledge_qa_tokens += int(total or 0)


def record_summary(total: int) -> None:
    """Record the post-run summary LLM call (at most one per request)."""
    acc = _get()
    if acc is None:
        return
    acc.summary_tokens = int(total or 0)


def finalize_request_usage(logger: Any) -> None:
    """Emit ``[request-usage]`` line and clear the accumulator.

    No-op if ``start_request_usage`` was never called. Always emits even when
    grand_total is 0 — a missing line would hide "request started but
    produced no usage events", which is itself a bug signal.
    """
    acc = _get()
    if acc is None:
        return
    logger.info(
        "[request-usage] grand_total=%d llm=%d(turns=%d) online_search=%d(calls=%d) knowledge_qa=%d(calls=%d) summary=%d",
        acc.grand_total,
        acc.llm_tokens,
        acc.llm_turns,
        acc.online_search_tokens,
        acc.online_search_calls,
        acc.knowledge_qa_tokens,
        acc.knowledge_qa_calls,
        acc.summary_tokens,
    )
    _current.set(None)


@dataclass
class SessionUsage:
    """Session-level accumulator — cumulative across all requests reaching one
    ``session_id``. Emitted as ``[session-usage]`` when the workflow reaches
    ``done=true`` (e.g. datavibe Stage 6 final report).

    Counters here aggregate ``RequestUsage`` snapshots one request at a time;
    nothing here observes per-tool events directly.
    """

    requests: int = 0
    llm_turns: int = 0
    llm_tokens: int = 0
    online_search_calls: int = 0
    online_search_tokens: int = 0
    knowledge_qa_calls: int = 0
    knowledge_qa_tokens: int = 0
    summary_calls: int = 0
    summary_tokens: int = 0

    @property
    def grand_total(self) -> int:
        return (
            self.llm_tokens
            + self.online_search_tokens
            + self.knowledge_qa_tokens
            + self.summary_tokens
        )

    def absorb(self, ru: RequestUsage) -> None:
        self.requests += 1
        self.llm_turns += ru.llm_turns
        self.llm_tokens += ru.llm_tokens
        self.online_search_calls += ru.online_search_calls
        self.online_search_tokens += ru.online_search_tokens
        self.knowledge_qa_calls += ru.knowledge_qa_calls
        self.knowledge_qa_tokens += ru.knowledge_qa_tokens
        if ru.summary_tokens > 0:
            self.summary_calls += 1
            self.summary_tokens += ru.summary_tokens


# In-memory; tied to session_id lifecycle. A session that never reaches
# done=true (abandoned / errored / interrupted) leaks its entry until process
# restart — bounded in practice (one SessionUsage ≈ 80 bytes) and explicitly
# cleared by ``finalize_session_usage`` on the happy path.
_session_usage: dict[str, SessionUsage] = {}


def accumulate_to_session(session_id: str, ru: RequestUsage) -> None:
    """Roll one finished request's totals into the session-level accumulator.

    Called from request boundaries (``runner.batch.run_skill`` / ``chat``,
    SSE producers) right after ``finalize_request_usage`` — i.e. once
    ``ru`` is frozen and won't pick up more records.
    """
    if not session_id:
        return
    acc = _session_usage.get(session_id)
    if acc is None:
        acc = SessionUsage()
        _session_usage[session_id] = acc
    acc.absorb(ru)


def finalize_session_usage(session_id: str, logger: Any) -> None:
    """Emit ``[session-usage]`` and drop the entry. No-op if absent.

    Fires when the workflow reaches ``done=true`` (final report delivered) so
    operators see the *full* token cost of producing one finished deliverable,
    not just the final turn's worth.
    """
    acc = _session_usage.pop(session_id, None)
    if acc is None:
        return
    logger.info(
        "[session-usage] requests=%d grand_total=%d llm=%d(turns=%d) online_search=%d(calls=%d) knowledge_qa=%d(calls=%d) summary=%d(calls=%d)",
        acc.requests,
        acc.grand_total,
        acc.llm_tokens,
        acc.llm_turns,
        acc.online_search_tokens,
        acc.online_search_calls,
        acc.knowledge_qa_tokens,
        acc.knowledge_qa_calls,
        acc.summary_tokens,
        acc.summary_calls,
    )


@contextmanager
def request_usage_scope(logger: Any) -> Iterator[RequestUsage]:
    """Scope start/finalize as one ``with`` block — replaces the manual pair.

    Use in request-boundary code (``runner.batch.run_skill`` / ``chat``) so
    the accumulator is always finalized even on exception. ``async with`` is
    not needed: every operation inside is sync (ContextVar.set + dict mutate),
    and asyncio tasks spawned within inherit the same ContextVar binding.
    """
    acc = start_request_usage()
    try:
        yield acc
    finally:
        finalize_request_usage(logger)
