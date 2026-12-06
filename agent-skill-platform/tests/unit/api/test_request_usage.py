"""Unit tests for the per-request token accumulator.

Pins three contracts that downstream code (runner.batch, runner.stream, the
``[*-usage]`` log producers) all depend on:

1. ``record_*`` is a no-op outside ``start_request_usage`` — never raises,
   never resurrects a torn-down accumulator.
2. ``RequestUsage.to_dict()`` mirrors the Pydantic ``RequestUsageInfo`` field
   set exactly; drift would break sync/async/SSE response serialisation.
3. ``request_usage_scope`` always finalises (logs + clears) even when the
   wrapped code raises — needed for batch.py's outer-try sees a clean state
   between concurrent requests.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from _request_usage import (
    RequestUsage,
    _session_usage,
    accumulate_to_session,
    finalize_request_usage,
    finalize_session_usage,
    record_knowledge_qa,
    record_llm_turn,
    record_online_search,
    record_summary,
    request_usage_scope,
    start_request_usage,
)

# ---------------------------------------------------------------------------
# RequestUsage.to_dict ↔ RequestUsageInfo schema parity
# ---------------------------------------------------------------------------


def test_to_dict_keys_match_pydantic_model():
    """The dict shape returned by ``to_dict`` must coerce cleanly into the
    Pydantic ``RequestUsageInfo`` model exposed in API responses. If a field
    is added/renamed on either side without the other, callers see a 500 at
    serialisation time."""
    from api.models import RequestUsageInfo

    acc = RequestUsage()
    info = RequestUsageInfo(**acc.to_dict())
    # Round-trip ok and matches accumulator
    assert info.total == acc.grand_total == 0
    assert info.llm_tokens == 0


def test_to_dict_grand_total_is_sum_of_buckets():
    acc = RequestUsage(
        llm_tokens=100,
        online_search_tokens=50,
        knowledge_qa_tokens=200,
        summary_tokens=30,
    )
    out = acc.to_dict()
    assert out["total"] == 380
    assert out["llm_tokens"] == 100
    assert out["online_search_tokens"] == 50
    assert out["knowledge_qa_tokens"] == 200
    assert out["summary_tokens"] == 30


# ---------------------------------------------------------------------------
# record_* outside a scope = no-op (never raises)
# ---------------------------------------------------------------------------


def test_record_functions_are_noops_when_no_scope_active():
    """Ad-hoc scripts / unit tests that import the modules without setting up
    a request boundary must not crash. Every ``record_*`` returns silently."""
    record_llm_turn(100)
    record_online_search(50)
    record_knowledge_qa(200)
    record_summary(30)
    # finalize is also a no-op without scope
    finalize_request_usage(logging.getLogger("test"))


# ---------------------------------------------------------------------------
# start → record → finalize lifecycle
# ---------------------------------------------------------------------------


def test_full_request_lifecycle_aggregates_across_sources(caplog):
    """Mirrors the runner-side flow: start, multiple turns + tool calls,
    finalize. The ``[request-usage]`` log line is the integration-side proof
    that the accumulator picked up every record."""
    acc = start_request_usage()
    try:
        record_llm_turn(30000)  # turn 1
        record_online_search(25000)
        record_online_search(20000)  # two parallel search calls
        record_llm_turn(5000)  # turn 2 (after tool results)
        record_knowledge_qa(80000)
        record_summary(500)
    finally:
        with caplog.at_level(logging.INFO, logger="test.req_usage"):
            finalize_request_usage(logging.getLogger("test.req_usage"))

    assert acc.grand_total == 30000 + 25000 + 20000 + 5000 + 80000 + 500
    assert acc.llm_turns == 2
    assert acc.online_search_calls == 2
    assert acc.knowledge_qa_calls == 1
    # Summary uses ``=`` not ``+=`` semantically (at most one per request),
    # so calling twice would overwrite, not accumulate.
    record_summary_emit = "[request-usage] grand_total=160500"
    assert any(record_summary_emit in r.message for r in caplog.records), (
        f"finalize_request_usage didn't log expected line; got: "
        f"{[r.message for r in caplog.records]}"
    )


def test_summary_replaces_does_not_accumulate():
    """Unlike turn/tool counters, ``record_summary`` is *set* not added —
    a request only has one summary, and double-record means runtime bug."""
    start_request_usage()
    try:
        record_summary(500)
        record_summary(700)
        # The contextvar accumulator should hold 700, not 1200.
        from _request_usage import _current

        acc = _current.get()
        assert acc is not None
        assert acc.summary_tokens == 700
    finally:
        finalize_request_usage(logging.getLogger("t"))


# ---------------------------------------------------------------------------
# request_usage_scope contextmanager
# ---------------------------------------------------------------------------


def test_scope_yields_accumulator_and_logs_on_exit(caplog):
    log = logging.getLogger("test.scope")
    with caplog.at_level(logging.INFO, logger="test.scope"):
        with request_usage_scope(log) as acc:
            record_llm_turn(1234)
            assert acc.llm_tokens == 1234
    # After scope exits, the [request-usage] line is logged.
    msgs = [r.message for r in caplog.records]
    assert any("[request-usage]" in m and "grand_total=1234" in m for m in msgs)


def test_scope_finalises_even_on_exception(caplog):
    """Critical for ``runner.batch``: any exception inside ``run_skill`` /
    ``chat`` (timeouts, prompt injection, network) must still drain the
    accumulator so the next request starts clean."""

    def _record_then_raise() -> None:
        record_llm_turn(999)
        raise RuntimeError("boom")

    log = logging.getLogger("test.scope.exc")
    with caplog.at_level(logging.INFO, logger="test.scope.exc"):
        with pytest.raises(RuntimeError, match="boom"):
            with request_usage_scope(log):
                _record_then_raise()
    # Despite the exception, finalize emitted the line with the partial usage.
    assert any(
        "[request-usage]" in r.message and "grand_total=999" in r.message
        for r in caplog.records
    )

    # And the ContextVar is now clear — a fresh start sees zero.
    from _request_usage import _current

    assert _current.get() is None


# ---------------------------------------------------------------------------
# Isolation between requests (no leakage via module-level ContextVar)
# ---------------------------------------------------------------------------


def test_two_consecutive_requests_dont_share_accumulator(caplog):
    log = logging.getLogger("test.iso")
    with caplog.at_level(logging.INFO, logger="test.iso"):
        with request_usage_scope(log):
            record_llm_turn(100)
        with request_usage_scope(log):
            record_llm_turn(50)
    grand_totals = [
        m for m in (r.message for r in caplog.records) if "[request-usage]" in m
    ]
    assert len(grand_totals) == 2
    assert "grand_total=100" in grand_totals[0]
    assert "grand_total=50" in grand_totals[1]


# ---------------------------------------------------------------------------
# Null / zero edge cases
# ---------------------------------------------------------------------------


def test_record_with_zero_total_still_increments_calls():
    """Even a zero-token tool call counts as a call. Useful for tracking
    cache hits (knowledge_qa returns usage=null when cache hits but we still
    care that the tool ran)."""
    with request_usage_scope(logging.getLogger("t")) as acc:
        record_knowledge_qa(0)
        assert acc.knowledge_qa_calls == 1
        assert acc.knowledge_qa_tokens == 0


def test_record_tolerates_none_total():
    """``usage.get('total_tokens')`` may legitimately be None (when the
    upstream API didn't include the field). The recorder coerces to 0."""
    with request_usage_scope(logging.getLogger("t")) as acc:
        record_online_search(None)  # type: ignore[arg-type]
        assert acc.online_search_calls == 1
        assert acc.online_search_tokens == 0


# ---------------------------------------------------------------------------
# SessionUsage — cumulative across all requests of one session
# ---------------------------------------------------------------------------


def test_session_usage_aggregates_across_requests(caplog):
    """A multi-turn workflow (e.g. datavibe Stage 1→6) drives several /chat
    requests against the same session; the session-level log must reflect the
    sum, not the last request only."""
    sid = "sess-cum-1"
    # Sanity: not present at start
    _session_usage.pop(sid, None)

    # Simulate 3 requests landing on the same session.
    for tokens in (1000, 2000, 500):
        ru = RequestUsage(
            llm_tokens=tokens,
            llm_turns=1,
            online_search_tokens=100,
            online_search_calls=1,
        )
        accumulate_to_session(sid, ru)

    # In-memory state mid-flight
    assert _session_usage[sid].llm_tokens == 3500
    assert _session_usage[sid].llm_turns == 3
    assert _session_usage[sid].online_search_calls == 3
    assert _session_usage[sid].online_search_tokens == 300
    assert _session_usage[sid].requests == 3

    with caplog.at_level(logging.INFO, logger="test.sess"):
        finalize_session_usage(sid, logging.getLogger("test.sess"))

    # Log fired with the full cumulative total
    assert any(
        "[session-usage]" in r.message
        and "requests=3" in r.message
        and "grand_total=3800" in r.message  # 3500 llm + 300 online
        for r in caplog.records
    )
    # And the entry is dropped (no leak)
    assert sid not in _session_usage


def test_session_usage_finalize_noop_when_absent():
    """Idempotent — calling finalize twice (or before any request) doesn't
    crash. Important for error paths in batch.run_skill / chat where the
    accumulator may have already been popped."""
    finalize_session_usage("never-existed", logging.getLogger("t"))


def test_session_usage_isolation_between_sessions():
    """Two concurrent sessions must not bleed totals into each other."""
    _session_usage.pop("a", None)
    _session_usage.pop("b", None)

    accumulate_to_session("a", RequestUsage(llm_tokens=100))
    accumulate_to_session("b", RequestUsage(llm_tokens=999))
    accumulate_to_session("a", RequestUsage(llm_tokens=50))

    assert _session_usage["a"].llm_tokens == 150
    assert _session_usage["b"].llm_tokens == 999

    # Finalising one doesn't drop the other.
    finalize_session_usage("a", logging.getLogger("t"))
    assert "a" not in _session_usage
    assert _session_usage["b"].llm_tokens == 999
    finalize_session_usage("b", logging.getLogger("t"))


def test_session_summary_counter_only_increments_when_summary_runs():
    """``record_summary`` only fires on ``done=true`` of a request (and even
    then only when SDK actually summarised). A 0-token summary slot stays at 0
    so the session counter reflects real summary calls, not request count."""
    sid = "sess-sum"
    _session_usage.pop(sid, None)
    accumulate_to_session(sid, RequestUsage(llm_tokens=100))  # no summary
    accumulate_to_session(sid, RequestUsage(llm_tokens=200, summary_tokens=50))
    accumulate_to_session(sid, RequestUsage(llm_tokens=300))  # no summary
    acc = _session_usage[sid]
    assert acc.summary_calls == 1
    assert acc.summary_tokens == 50
    finalize_session_usage(sid, logging.getLogger("t"))
