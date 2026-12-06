"""Unit tests for the in-process load gauges (``_load_metrics``).

Pins the contracts the periodic ``[load-snapshot]`` sampler and its埋点 sites
(middleware / pool / inflight / the two MCP servers / runner) depend on:

1. Mutators never raise and pair up — a leaked ``enter_*`` without ``exit_*``
   would permanently inflate the concurrency gauge.
2. Peaks track the high-watermark within a window and reseed (not zero) to the
   current instantaneous value on reset, so sustained load isn't under-reported.
3. The snapshot renders one global line + one line per *active* skill, and the
   per-skill breakdown attributes pool/turn ``session_id``s through the
   session→skill map.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import _load_metrics


class _CapturingLogger:
    """Mimics the ``logger.info(fmt, *args)`` call shape, rendering eagerly so
    tests assert on the exact line a grep would see."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def info(self, msg, *args) -> None:
        self.lines.append(msg % args if args else msg)

    def _grep(self, needle: str) -> list[str]:
        return [ln for ln in self.lines if needle in ln]


@pytest.fixture(autouse=True)
def _clean_state():
    _load_metrics.reset_for_tests()
    yield
    _load_metrics.reset_for_tests()


def _snapshot(
    log,
    *,
    window_s: int = 60,
    http_current: int = 0,
    http_cap: int = 32,
    pool_size: int = 0,
    pool_in_use: int = 0,
    pool_sessions: list[str] | None = None,
    turn_sessions: list[str] | None = None,
    stream_sessions: list[str] | None = None,
):
    """Call build_and_log_snapshot with sane defaults, overridable per test."""
    _load_metrics.build_and_log_snapshot(
        log,
        window_s=window_s,
        http_current=http_current,
        http_cap=http_cap,
        pool_size=pool_size,
        pool_in_use=pool_in_use,
        pool_sessions=pool_sessions or [],
        turn_sessions=turn_sessions or [],
        stream_sessions=stream_sessions or [],
    )


# ---------------------------------------------------------------------------
# session → skill map
# ---------------------------------------------------------------------------


def test_skill_for_unbound_returns_unknown():
    assert _load_metrics.skill_for("nope") == _load_metrics.UNKNOWN_SKILL


def test_bind_and_unbind_session():
    _load_metrics.bind_session("s1", "datavibe")
    assert _load_metrics.skill_for("s1") == "datavibe"
    _load_metrics.unbind_session("s1")
    assert _load_metrics.skill_for("s1") == _load_metrics.UNKNOWN_SKILL


def test_bind_empty_skill_falls_back_to_unknown():
    _load_metrics.bind_session("s1", "")
    assert _load_metrics.skill_for("s1") == _load_metrics.UNKNOWN_SKILL


# ---------------------------------------------------------------------------
# concurrency gauges + peak
# ---------------------------------------------------------------------------


def test_kb_gauge_enter_exit_balances():
    _load_metrics.enter_kb("a")
    _load_metrics.enter_kb("a")
    _load_metrics.exit_kb("a")
    log = _CapturingLogger()
    _snapshot(log)
    # current kb back to 1, peak hit 2 within the window
    assert "kb=1 kb_peak=2" in log._grep("[load-snapshot] ")[0]


def test_search_gauge_per_skill_isolated():
    _load_metrics.enter_search("a")
    _load_metrics.enter_search("b")
    log = _CapturingLogger()
    _snapshot(log)
    line = log._grep("[load-snapshot] ")[0]
    assert "search=2 search_peak=2" in line


def test_exit_below_zero_is_clamped():
    # A stray exit (e.g. double-fire) must not drive the gauge negative.
    _load_metrics.exit_kb("a")
    log = _CapturingLogger()
    _snapshot(log)
    assert "kb=0 kb_peak=0" in log._grep("[load-snapshot] ")[0]


def test_http_and_cli_peak_observed():
    _load_metrics.observe_http(11)
    _load_metrics.observe_http(7)  # lower — must not lower the peak
    _load_metrics.observe_cli(5)
    log = _CapturingLogger()
    _snapshot(log, http_current=3, pool_size=2)
    line = log._grep("[load-snapshot] ")[0]
    assert "http=3/32 http_peak=11" in line
    assert "cli_pool=2 cli_busy=0 cli_peak=5" in line


# ---------------------------------------------------------------------------
# window counters + reset
# ---------------------------------------------------------------------------


def test_rejections_and_throughput_counted_then_reset():
    _load_metrics.note_rej429()
    _load_metrics.note_rej429()
    _load_metrics.note_rej409()
    _load_metrics.record_request_done("a")
    log = _CapturingLogger()
    _snapshot(log)
    line = log._grep("[load-snapshot] ")[0]
    assert "rej429=2 rej409=1" in line
    assert "req_done=1" in line

    # Second snapshot: window counters cleared.
    log2 = _CapturingLogger()
    _snapshot(log2)
    line2 = log2._grep("[load-snapshot] ")[0]
    assert "rej429=0 rej409=0" in line2
    assert "req_done=0" in line2


def test_peak_reseeds_to_current_not_zero():
    # Sustained KB load with no new enter across the window boundary should
    # still report a peak >= current next window.
    _load_metrics.enter_kb("a")
    _load_metrics.enter_kb("a")  # current=2, peak=2
    log = _CapturingLogger()
    _snapshot(log)  # resets; peak reseeds to current sum (2)
    log2 = _CapturingLogger()
    _snapshot(log2)
    assert "kb=2 kb_peak=2" in log2._grep("[load-snapshot] ")[0]


def test_kb_done_counted_on_exit():
    _load_metrics.enter_kb("a")
    _load_metrics.exit_kb("a")
    log = _CapturingLogger()
    _snapshot(log)
    assert "kb_done=1" in log._grep("[load-snapshot] ")[0]


# ---------------------------------------------------------------------------
# scopes pair enter/exit even on exception
# ---------------------------------------------------------------------------


def test_kb_scope_decrements_on_exception():
    def _raise_boom() -> None:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError), _load_metrics.kb_scope("a"):
        _raise_boom()
    log = _CapturingLogger()
    _snapshot(log)
    line = log._grep("[load-snapshot] ")[0]
    assert "kb=0" in line  # gauge released
    assert "kb_done=1" in line  # still counted as a completion


# ---------------------------------------------------------------------------
# per-skill breakdown
# ---------------------------------------------------------------------------


def test_per_skill_lines_attribute_sessions():
    _load_metrics.bind_session("s1", "datavibe")
    _load_metrics.bind_session("s2", "datavibe")
    _load_metrics.bind_session("s3", "ysinsight")
    _load_metrics.enter_kb("datavibe")
    _load_metrics.record_request_done("ysinsight")

    log = _CapturingLogger()
    _snapshot(
        log,
        pool_sessions=["s1", "s2", "s3"],
        turn_sessions=["s1"],
        stream_sessions=["s3"],
    )

    dv = log._grep("skill=datavibe ")
    ys = log._grep("skill=ysinsight ")
    assert len(dv) == 1 and len(ys) == 1
    assert "turns=1 streams=0 cli=2 kb=1 search=0" in dv[0]
    assert "turns=0 streams=1 cli=1 kb=0 search=0 req_done=1" in ys[0]


def test_no_per_skill_line_when_idle():
    log = _CapturingLogger()
    _snapshot(log)
    assert log._grep("[load-snapshot-skill]") == []
    assert len(log._grep("[load-snapshot] ")) == 1


def test_unbound_session_tallies_as_unknown():
    log = _CapturingLogger()
    _snapshot(log, pool_sessions=["ghost"], turn_sessions=["ghost"])
    line = log._grep(f"skill={_load_metrics.UNKNOWN_SKILL} ")
    assert len(line) == 1
    assert "turns=1 streams=0 cli=1" in line[0]


def test_no_per_skill_line_when_only_idle_pool():
    # 一个只在 warm pool 里挂着、零流量的 skill 不该刷屏(cli>0 不算流量)。
    log = _CapturingLogger()
    _snapshot(log, pool_sessions=["ghost"])
    assert log._grep("[load-snapshot-skill]") == []
    assert len(log._grep("[load-snapshot] ")) == 1
