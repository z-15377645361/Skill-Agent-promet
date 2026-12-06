"""In-process load gauges — companion to ``_request_usage`` / ``_request_timing``.

Those two modules answer *per-request* questions ("how long / how many tokens
did THIS request cost"). This one answers the *capacity* question instead:
"how loaded is the box right now, how close did we get to the caps, and what
is the throughput" — the numbers an operator greps to decide whether to scale.

The platform runs as a **single uvicorn process** (no ``--workers``), so the
module-level counters here are the authoritative, complete view of the whole
machine's load. Every mutator is a plain synchronous int/dict update with no
``await`` between read and write, so it is atomic under single-threaded asyncio
without an explicit lock — same reasoning as ``api.middleware._inflight``.

Three families of state:

- **session → skill map** (``bind_session`` / ``skill_for``): lets the periodic
  sampler attribute pool/inflight ``session_id``s to a skill for the per-skill
  breakdown. The sampler runs *outside* any request context, so it can't read
  the ``_session_id`` contextvar — it needs this persistent map.
- **concurrency gauges + window peaks** (``enter_kb`` / ``enter_search`` /
  ``observe_http`` / ``observe_cli``): current in-flight counts plus the high-
  watermark since the last snapshot. Peaks matter more than instantaneous
  samples for capacity planning — a 60s sample misses sub-minute spikes, the
  watermark doesn't.
- **window throughput** (``record_request_done`` + the ``*_done`` bumps folded
  into ``exit_*``): completions since the last snapshot. ``done / window_s``
  gives the rate.

Lifecycle: :func:`build_and_log_snapshot` emits the lines and then resets the
window (peaks reseeded to the current instantaneous values, throughput +
rejection counters zeroed) so each ``[load-snapshot]`` line is self-contained.

Outside the periodic sampler nothing here ever raises — every mutator is a
no-op-safe dict/int bump, callable from any module without try/except.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager

UNKNOWN_SKILL = "unknown"


# ---------------------------------------------------------------------------
# session_id → skill map
# ---------------------------------------------------------------------------

_session_skill: dict[str, str] = {}
_session_project: dict[str, str] = {}


def bind_session(session_id: str, skill_name: str, project_name: str = "-") -> None:
    """Record which skill (+ optional project) a session belongs to. Idempotent
    overwrite — called at every request entry next to ``set_session``."""
    _session_skill[session_id] = skill_name or UNKNOWN_SKILL
    if project_name:
        _session_project[session_id] = project_name


def unbind_session(session_id: str) -> None:
    """Drop a session's skill / project / aggregator binding — called from the
    pool eviction path alongside ``unregister_skill_content``. Aggregator drop
    is deferred to ``flush_session_aggregator`` so the SESSION_SUMMARY emission
    at log_close can read the final counts before this fires."""
    _session_skill.pop(session_id, None)
    _session_project.pop(session_id, None)
    _session_aggregator.pop(session_id, None)


def skill_for(session_id: str) -> str:
    """Resolve a session to its skill, ``UNKNOWN_SKILL`` if never bound."""
    return _session_skill.get(session_id, UNKNOWN_SKILL)


def project_for(session_id: str) -> str:
    """Resolve a session to its project label, ``-`` if never bound."""
    return _session_project.get(session_id, "-")


# ---------------------------------------------------------------------------
# Phase 1 analytics — per-session aggregators
# ---------------------------------------------------------------------------
#
# Counters bumped per ``STATE_SOURCE`` / ``STATE_TURN_BOUNDARY_VIOLATION``
# emission, drained at ``log_close`` to produce a ``SESSION_SUMMARY`` row.
# Lives here (same module as session→skill map) so the cleanup path
# (``unbind_session``) is shared. Plain dict + sync mutation safe under
# single-threaded asyncio (same reasoning as the rest of this module's
# state).
#
# Schema per session:
#   turns        — total collect_turn / stream_turn calls
#   source_*     — per-channel hit count (tool_use / prose / none)
#   retries      — count where retry=True
#   bvio         — STATE_TURN_BOUNDARY_VIOLATION events
#   prose_also   — turns where tool_use won AND a prose marker was also emitted

_AGGREGATOR_KEYS: tuple[str, ...] = (
    "turns",
    "source_tool_use",
    "source_prose",
    "source_none",
    "retries",
    "bvio",
    "prose_also",
)

_session_aggregator: dict[str, dict[str, int]] = {}


def _zero_aggregator() -> dict[str, int]:
    return dict.fromkeys(_AGGREGATOR_KEYS, 0)


def bump_turn(session_id: str, *, source: str, retry: bool, prose_also: bool) -> int:
    """Increment per-session turn counters; return the new ``turns`` value
    (used as ``turn_num`` in the STATE_SOURCE row so analysis can slice
    "early vs late turn behavior").
    """
    if not session_id or session_id == "-":
        return 0
    agg = _session_aggregator.setdefault(session_id, _zero_aggregator())
    agg["turns"] += 1
    key = (
        "source_" + source if source in ("tool_use", "prose", "none") else "source_none"
    )
    agg[key] += 1
    if retry:
        agg["retries"] += 1
    if prose_also:
        agg["prose_also"] += 1
    return agg["turns"]


def bump_boundary_violation(session_id: str) -> None:
    if not session_id or session_id == "-":
        return
    agg = _session_aggregator.setdefault(session_id, _zero_aggregator())
    agg["bvio"] += 1


def current_turn_num(session_id: str) -> int:
    """Lookup the most recent ``turns`` value for a session. Used by
    STATE_TOOL_INVOKED to stamp ``turn_num`` at tool-call time without
    forcing the handler through ``bump_turn`` (which is a per-turn event,
    not per-call)."""
    agg = _session_aggregator.get(session_id)
    return agg["turns"] if agg else 0


def drain_session_aggregator(session_id: str) -> dict[str, int]:
    """Return a snapshot of the session's counters, leaving the dict in place.

    Caller (typically ``log_close``) reads this to emit ``SESSION_SUMMARY``;
    the actual dict drop happens later in ``unbind_session`` once the pool
    eviction path runs. Returns the zero dict on lookup miss so callers
    don't need a none-check.
    """
    return dict(_session_aggregator.get(session_id, _zero_aggregator()))


# ---------------------------------------------------------------------------
# Concurrency gauges (current) + window peaks
# ---------------------------------------------------------------------------

# Per-skill current in-flight counts for the two slow external calls. Global
# current = sum of values; per-skill current = the value itself.
_kb_current: dict[str, int] = {}
_search_current: dict[str, int] = {}

# Window high-watermarks. http/cli are observed at their increment sites
# (middleware / pool) because this module doesn't own those counters; kb/search
# peaks are updated in-place on ``enter_*``.
_http_peak: int = 0
_cli_peak: int = 0
_kb_peak: int = 0
_search_peak: int = 0


def _bump(d: dict[str, int], key: str, delta: int) -> None:
    new = d.get(key, 0) + delta
    if new <= 0:
        d.pop(key, None)
    else:
        d[key] = new


def enter_kb(skill_name: str) -> None:
    global _kb_peak
    _bump(_kb_current, skill_name or UNKNOWN_SKILL, 1)
    total = sum(_kb_current.values())
    if total > _kb_peak:
        _kb_peak = total


def exit_kb(skill_name: str) -> None:
    _bump(_kb_current, skill_name or UNKNOWN_SKILL, -1)
    _bump(_kb_done, skill_name or UNKNOWN_SKILL, 1)


def enter_search(skill_name: str) -> None:
    global _search_peak
    _bump(_search_current, skill_name or UNKNOWN_SKILL, 1)
    total = sum(_search_current.values())
    if total > _search_peak:
        _search_peak = total


def exit_search(skill_name: str) -> None:
    _bump(_search_current, skill_name or UNKNOWN_SKILL, -1)
    _bump(_search_done, skill_name or UNKNOWN_SKILL, 1)


@contextmanager
def kb_scope(skill_name: str) -> Iterator[None]:
    """Bracket one KB ``ask`` call: bumps the concurrency gauge on enter,
    decrements + counts a completion on exit (any outcome). Sync CM around an
    async body is fine — it only brackets the block."""
    enter_kb(skill_name)
    try:
        yield
    finally:
        exit_kb(skill_name)


@contextmanager
def search_scope(skill_name: str) -> Iterator[None]:
    """Bracket one online ``search`` call — see :func:`kb_scope`."""
    enter_search(skill_name)
    try:
        yield
    finally:
        exit_search(skill_name)


def observe_http(current: int) -> None:
    """Called by the concurrency middleware right after it increments its
    in-flight counter, so the window peak captures sub-sample spikes."""
    global _http_peak
    if current > _http_peak:
        _http_peak = current


def observe_cli(current: int) -> None:
    """Called by the SDK client pool right after a client is cached, so the
    peak reflects how many ``claude`` subprocesses coexisted this window."""
    global _cli_peak
    if current > _cli_peak:
        _cli_peak = current


# ---------------------------------------------------------------------------
# Window counters (reset every snapshot)
# ---------------------------------------------------------------------------

_rej429: int = 0  # requests refused by the global concurrency cap
_rej409: int = 0  # same-session in-flight conflicts
_req_done: dict[str, int] = {}
_kb_done: dict[str, int] = {}
_search_done: dict[str, int] = {}


def note_rej429() -> None:
    global _rej429
    _rej429 += 1


def note_rej409() -> None:
    global _rej409
    _rej409 += 1


def record_request_done(skill_name: str) -> None:
    """One ``/start`` / ``/chat`` / stream request finished (any outcome)."""
    _bump(_req_done, skill_name or UNKNOWN_SKILL, 1)


# ---------------------------------------------------------------------------
# Snapshot
# ---------------------------------------------------------------------------


def _tally_by_skill(session_ids: Iterable[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for sid in session_ids:
        _bump(out, skill_for(sid), 1)
    return out


def build_and_log_snapshot(
    logger,
    *,
    window_s: int,
    http_current: int,
    http_cap: int,
    pool_size: int,
    pool_in_use: int,
    pool_sessions: list[str],
    turn_sessions: list[str],
    stream_sessions: list[str],
) -> None:
    """Emit one ``[load-snapshot]`` global line + one ``[load-snapshot-skill]``
    line per active skill, then reset the window.

    External gauges (http / pool / inflight) are passed in by the caller — it
    lives in ``api`` and can read them without this module taking a reverse
    import on the api package. Everything else is owned here.

    No ``await`` anywhere: the snapshot is built from a consistent instant
    because no other task can interleave between the reads.
    """
    kb_global = sum(_kb_current.values())
    search_global = sum(_search_current.values())

    logger.info(
        "[load-snapshot] window_s=%d http=%d/%d http_peak=%d rej429=%d rej409=%d "
        "cli_pool=%d cli_busy=%d cli_peak=%d turns=%d streams=%d "
        "kb=%d kb_peak=%d search=%d search_peak=%d "
        "req_done=%d kb_done=%d search_done=%d",
        window_s,
        http_current,
        http_cap,
        _http_peak,
        _rej429,
        _rej409,
        pool_size,
        pool_in_use,
        _cli_peak,
        len(turn_sessions),
        len(stream_sessions),
        kb_global,
        _kb_peak,
        search_global,
        _search_peak,
        sum(_req_done.values()),
        sum(_kb_done.values()),
        sum(_search_done.values()),
    )

    # Per-skill breakdown. Union every skill that shows any activity this
    # window so a skill with only completed work (no current in-flight) still
    # gets a line.
    cli_by = _tally_by_skill(pool_sessions)
    turns_by = _tally_by_skill(turn_sessions)
    streams_by = _tally_by_skill(stream_sessions)
    skills = (
        set(cli_by)
        | set(turns_by)
        | set(streams_by)
        | set(_kb_current)
        | set(_search_current)
        | set(_req_done)
        | set(_kb_done)
        | set(_search_done)
    )
    for skill in sorted(skills):
        # cli 是常驻 warm pool 的 client 计数(idle 也 >0),不算流量。
        # 真实流量全为 0 时跳过该行——一个空闲 pool 不该每窗口刷屏。
        traffic = (
            turns_by.get(skill, 0)
            + streams_by.get(skill, 0)
            + _kb_current.get(skill, 0)
            + _search_current.get(skill, 0)
            + _req_done.get(skill, 0)
            + _kb_done.get(skill, 0)
            + _search_done.get(skill, 0)
        )
        if traffic == 0:
            continue
        logger.info(
            "[load-snapshot-skill] skill=%s turns=%d streams=%d cli=%d kb=%d search=%d "
            "req_done=%d kb_done=%d search_done=%d",
            skill,
            turns_by.get(skill, 0),
            streams_by.get(skill, 0),
            cli_by.get(skill, 0),
            _kb_current.get(skill, 0),
            _search_current.get(skill, 0),
            _req_done.get(skill, 0),
            _kb_done.get(skill, 0),
            _search_done.get(skill, 0),
        )

    _reset_window(http_current=http_current, pool_size=pool_size)


def _reset_window(*, http_current: int, pool_size: int) -> None:
    """Start a fresh window. Peaks reseed to the current instantaneous values
    (not 0) so a sustained load with no new increments still reports a peak
    >= current next window; throughput + rejection counters zero out."""
    global _http_peak, _cli_peak, _kb_peak, _search_peak, _rej429, _rej409
    _http_peak = http_current
    _cli_peak = pool_size
    _kb_peak = sum(_kb_current.values())
    _search_peak = sum(_search_current.values())
    _rej429 = 0
    _rej409 = 0
    _req_done.clear()
    _kb_done.clear()
    _search_done.clear()


def reset_for_tests() -> None:
    """Test-only: wipe all state. Production code must never call this."""
    global _http_peak, _cli_peak, _kb_peak, _search_peak, _rej429, _rej409
    _session_skill.clear()
    _kb_current.clear()
    _search_current.clear()
    _req_done.clear()
    _kb_done.clear()
    _search_done.clear()
    _http_peak = _cli_peak = _kb_peak = _search_peak = 0
    _rej429 = _rej409 = 0
