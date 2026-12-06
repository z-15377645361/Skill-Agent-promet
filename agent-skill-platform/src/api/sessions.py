"""Unified session store backed by SQLite.

Persistence layer for everything the platform needs to remember across uvicorn
restarts:

- Session metadata (skill_name / project_name / model / workspace_dir / status /
  CSIP session_state / timestamps)
- platform_session_id ↔ sdk_session_id mapping (so ``/chat`` can resume after a
  restart)
- Async task lifecycle (``turn_status`` / ``turn_error`` / ``turn_error_code`` columns) so a poll
  after a restart still returns a definitive terminal state.

In-memory state and what happens to it across a restart:

- ``_turn_status``: the live, *full* async snapshot incl. the result dict
  (``message`` / ``resources`` / ``session_state``). The durable subset
  (status enum + error) is mirrored to the ``sessions`` row on every write, so
  ``get_turn_status`` falls back to SQLite when the in-memory entry is gone.
  The rich result dict is not persisted (its parts already live on the session
  row + ``resources`` table); after a restart callers reconstruct deliverables
  via ``GET /sessions/{id}/resources``.
- ``_tasks``: ``asyncio.Task`` references used to cancel running tasks — purely
  ephemeral (a restart kills the tasks). On boot, ``reconcile_orphaned_turns``
  flips any persisted ``queued`` / ``running`` (whose task is now dead) to
  ``error`` so a poll never hangs on a ghost task.

All DB writes hop to a worker thread via ``asyncio.to_thread`` so the event
loop never blocks on disk I/O. SQLite uses WAL mode for concurrent reads.
"""

from __future__ import annotations

import asyncio
import os
import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Any

import _load_metrics
from _logging import get_logger, session_context

from . import _db, session_store

logger = get_logger(__name__)


SESSION_TTL_HOURS = int(os.getenv("SESSION_TTL_HOURS", "24"))
# In-memory ``_turn_status`` entries hold the full result dict (message +
# resources + session_state) for as long as a caller might poll. The durable
# subset (status + error) is mirrored to the ``sessions`` SQLite row, so
# dropping the in-memory entry after this TTL is non-destructive — a late
# poller still gets the lifecycle enum from SQLite, and rebuilds deliverables
# via ``GET /sessions/{id}/resources``. Keep this much shorter than
# ``SESSION_TTL_HOURS`` so completed async results don't pile up in RAM for
# the whole session TTL window (24h default → thousands of stale dicts).
ASYNC_RESULT_TTL_HOURS = int(os.getenv("ASYNC_RESULT_TTL_HOURS", "1"))


class TurnStatus(str, Enum):  # noqa: UP042 — 保持 str+Enum，不改 StrEnum 以免影响序列化
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    ERROR = "error"
    CANCELLED = "cancelled"
    # Phase 2: set by the graceful-shutdown drain on every in-flight turn
    # BEFORE clients are disconnected. Distinguishes "platform interrupted me
    # for a restart, resume me" from a user ``cancelled`` (don't resume) and
    # from a bare ``running`` left by a hard crash. Treated exactly like
    # ``running`` by ``reconcile_orphaned_turns`` (resume if sdk_session_id).
    INTERRUPTED_RESUMABLE = "interrupted_resumable"


def _connect() -> sqlite3.Connection:
    """Thin wrapper retained for tests that monkeypatch this name."""
    return session_store.connect()


def init() -> None:
    """Create the DB schema and run any one-time migrations.

    Safe to call multiple times; idempotent. Lifespan invokes this on startup.
    """
    # A fresh init means we're starting (or re-starting in tests), not shutting
    # down — clear the Phase 2 latch so the shutdown guard doesn't leak across
    # test cases that exercised the real lifespan teardown.
    global _shutting_down
    _shutting_down = False
    _db.init()
    session_store.migrate_legacy_session_map()


# ---------------------------------------------------------------------------
# In-memory async-task state (intentionally non-persistent)
# ---------------------------------------------------------------------------

_turn_status: dict[str, dict] = {}
_tasks: dict[str, asyncio.Task] = {}
_turn_lock = asyncio.Lock()

# Phase 2 graceful-shutdown latch. Set by ``begin_shutdown()`` from the lifespan
# teardown right before the drain. While true, ``set_turn_status`` suppresses
# ERROR / CANCELLED writes so a turn that the drain already marked
# ``interrupted_resumable`` isn't downgraded by its own task tearing down (the
# task gets CancelledError / a disconnect exception as ``shutdown_pool`` closes
# its client). DONE is still allowed through — a turn that genuinely finished
# in the drain window should commit. Module-level (single-process) flag; never
# reset in production (the process is exiting), reset only in tests.
_shutting_down: bool = False


def begin_shutdown() -> None:
    """Latch shutdown mode so in-flight turns can't downgrade themselves out of
    ``interrupted_resumable`` as they tear down. Called once from lifespan."""
    global _shutting_down
    _shutting_down = True


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def new_session_id() -> str:
    """Opaque session ID (16 hex chars) used in URLs and workspace names."""
    return secrets.token_hex(8)


# ---------------------------------------------------------------------------
# Public sync read API
# ---------------------------------------------------------------------------


def get(session_id: str) -> dict | None:
    """Look up a session's metadata by id; returns None if absent."""
    return session_store.get(session_id)


def list_all() -> list[dict]:
    """All sessions, most-recently-active first."""
    return session_store.list_all()


def get_sdk_session(session_id: str) -> str | None:
    return session_store.get_sdk_session(session_id)


def get_turn_status(session_id: str) -> dict | None:
    # Live in-memory entry wins — it carries the full result dict. After a
    # restart it's gone, so fall back to the persisted lifecycle (status +
    # error) on the session row; the result dict is None and callers fetch
    # deliverables via the resources endpoint.
    entry = _turn_status.get(session_id)
    if entry is not None:
        return dict(entry)
    row = session_store.select_async(session_id)
    if row and row["turn_status"]:
        return {
            "status": row["turn_status"],
            "result": None,
            "error": row["turn_error"],
            "error_code": row["turn_error_code"],
            "updated_at": None,
        }
    return None


async def reconcile_orphaned_turns(
    max_resume_attempts: int,
    max_total: int = 0,
) -> list[str]:
    """Boot-time triage of async sessions left mid-flight (``queued`` /
    ``running``) — no live task survives a restart, so every such row is an
    orphan. Split into two fates:

    - **Resumable** — has a bound ``sdk_session_id`` (≥1 turn committed, so the
      CLI transcript jsonl can be cold-replayed) AND hasn't exhausted the
      retry cap. **Left as-is** (still ``running``: it's about to be
      re-enqueued by ``runner.resume_orphaned_turns``) and **returned** so the
      caller can resume it.
    - **Unresumable** — no ``sdk_session_id`` (died in its very first turn,
      nothing to resume) OR ``turn_resume_attempts`` already hit the cap
      (crash-loop guard). Flipped to ``error`` (``interrupted_by_restart``) so
      a poll gets a definitive terminal state instead of a ghost.

    ``max_total`` (>0) is a per-boot ceiling on how many sessions auto-resume.
    The ``RESUME_CONCURRENCY`` semaphore already *queues* the cohort (bounded
    fan-out), but a mass crash with hundreds of orphans would still re-bill
    that many LLM turns over the boot. When the resumable set exceeds the cap,
    the most-recently-active ``max_total`` are kept (those clients are likeliest
    still polling) and the overflow is flipped to ``error``
    (``interrupted_by_restart``) — same terminal state as an unresumable orphan,
    so a poll resolves and the client can re-send rather than hang on a ghost.
    ``0`` (default) disables the ceiling.

    Returns the resumable ``session_id`` list (possibly empty)."""
    return await asyncio.to_thread(
        session_store.reconcile_orphaned_turns,
        max_resume_attempts,
        max_total,
    )


async def mark_inflight_interrupted_resumable() -> int:
    """Graceful-shutdown drain: reclassify every in-flight (``queued`` /
    ``running``) turn to ``interrupted_resumable`` in one atomic UPDATE, BEFORE
    ``shutdown_pool`` disconnects clients. Returns the row count.

    Why a single SQL UPDATE instead of enumerating tasks: both async and
    streaming turns now write ``running`` to the row, so the predicate catches
    every live turn regardless of how it was started — no need to reach the
    (differently-registered) task objects. Pairs with the ``_shutting_down``
    guard in ``set_turn_status`` which stops the dying tasks from overwriting
    this. ``reconcile_orphaned_turns`` on next boot treats the marked rows like
    ``running`` (resume if there's an sdk_session_id)."""
    return await asyncio.to_thread(session_store.mark_inflight_interrupted_resumable)


async def bump_resume_attempt(session_id: str) -> None:
    """Increment the auto-resume counter (crash-loop cap; see reconcile)."""
    await asyncio.to_thread(session_store.bump_resume_attempt, session_id)


# ---------------------------------------------------------------------------
# Public async write API (run blocking SQLite I/O on a worker thread)
# ---------------------------------------------------------------------------


async def upsert(session_id: str, updates: dict) -> None:
    await asyncio.to_thread(session_store.upsert, session_id, updates)


async def update(session_id: str, updates: dict) -> bool:
    return await asyncio.to_thread(session_store.update, session_id, updates)


async def bind_sdk_session(session_id: str, sdk_session_id: str) -> None:
    await asyncio.to_thread(session_store.bind_sdk_session, session_id, sdk_session_id)


async def close(session_id: str) -> bool:
    """Delete session metadata; clear in-memory async-task state too."""
    deleted = await asyncio.to_thread(session_store.delete, session_id)
    async with _turn_lock:
        _turn_status.pop(session_id, None)
        _tasks.pop(session_id, None)
    # ``_load_metrics._session_skill`` binding is paired with the request
    # entry's ``bind_session(session_id, skill_name)`` call. Without this
    # unbind, sessions that close without ever entering the pool (e.g. the
    # pool was at cap + all in_use so ``cache_client`` declined) leave a
    # session→skill row in RAM until process exit. The leak is small
    # (~100 B per row) but the asymmetry is real and the fix is one line.
    # Lock-free pop matches ``_load_metrics``' single-threaded-asyncio
    # contract; see the module's top docstring.
    _load_metrics.unbind_session(session_id)
    return deleted


async def cleanup_expired() -> int:
    """Evict completed/closed sessions whose last_active_at is older than TTL.

    Two-step sweep — both run on the same hourly schedule from
    ``app.lifespan._periodic_cleanup``:

    1. SQLite rows for completed/closed sessions past ``SESSION_TTL_HOURS``
       are deleted; the matching ``_turn_status`` and ``_tasks`` in-memory
       entries are dropped in lockstep so the dicts can't outlive their
       persisted rows.
    2. Any ``_turn_status`` entry whose ``updated_at`` is older than
       ``ASYNC_RESULT_TTL_HOURS`` **and whose status is terminal**
       (DONE / ERROR / CANCELLED) is dropped independently, along with
       its paired ``_tasks`` entry. This catches the case where the
       SQLite row is still active (e.g. session is in a long pause
       between turns) but the result dict from a finished async turn
       has been sitting in RAM unread. The terminal-status guard is
       critical — without it, a long-running task whose ``updated_at``
       reflects the QUEUED → RUNNING transition (datavibe / pptx single
       turns legitimately run > 1 h with no further state writes) would
       be falsely classified as stale and its cancel handle dropped
       mid-flight.

    Emits a `[session-close] reason=ttl` line for EACH SQLite-evicted
    session (under that session's adapter prefix) before the aggregated
    `[session-cleanup]` summary line. The per-session lines let an
    operator grep `[session-close] sid=<id>` and trace why session X
    disappeared — without them the cleanup path was the only
    session-end channel that didn't say which sessions ended. The
    in-memory-only sweep gets its own ``[async-status-cleanup]`` summary
    line for greppability without per-sid noise.
    """
    cutoff = (datetime.now(UTC) - timedelta(hours=SESSION_TTL_HOURS)).isoformat()
    evicted_ids = await asyncio.to_thread(session_store.cleanup_expired, cutoff)
    async with _turn_lock:
        # Mirror the SQLite delete on both in-memory dicts so neither
        # the result dict nor the asyncio.Task reference outlives the
        # persisted row. ``_tasks`` is paired with ``_turn_status``
        # at the lifecycle level (same data path: register at start,
        # update on every status transition, drop at session close).
        for sid in evicted_ids:
            _turn_status.pop(sid, None)
            _tasks.pop(sid, None)
        # Sweep stale async result entries whose SQLite row is still
        # live. Terminal-status requirement guards against dropping
        # the cancel handle for a long-running task (see docstring).
        async_cutoff = datetime.now(UTC) - timedelta(hours=ASYNC_RESULT_TTL_HOURS)
        stale_async = [
            sid
            for sid, entry in _turn_status.items()
            if _turn_entry_is_stale(entry, async_cutoff)
        ]
        for sid in stale_async:
            _turn_status.pop(sid, None)
            _tasks.pop(sid, None)
    # Unbind the session→skill row from ``_load_metrics._session_skill`` for
    # everything we just dropped. The binding is set at request entry by
    # ``bind_session``; without this it leaks for any session that closes
    # without ever entering the pool (pool eviction is the only other
    # unbind site). Outside ``_turn_lock`` because ``_load_metrics``
    # owns its own single-threaded-asyncio atomicity contract — no shared
    # critical section with the dicts above.
    for sid in (*evicted_ids, *stale_async):
        _load_metrics.unbind_session(sid)
    for sid in evicted_ids:
        # session_context binds the sid for the duration of the log call so
        # the adapter's [sid=...] prefix points at the session that actually
        # ended, not at whatever the periodic cleanup task happens to inherit.
        with session_context(sid):
            log_close(logger, reason="ttl")
    if evicted_ids:
        logger.info("[session-cleanup] evicted %d expired sessions", len(evicted_ids))
    if stale_async:
        logger.info(
            "[async-status-cleanup] dropped %d stale in-memory result(s) "
            "older than %dh",
            len(stale_async),
            ASYNC_RESULT_TTL_HOURS,
        )
    return len(evicted_ids)


# Entries in these terminal states are eligible for the stale sweep.
# Non-terminal states (QUEUED / RUNNING) MUST NOT be swept — a stale
# ``updated_at`` on a RUNNING entry just means the task is mid-flight
# without status transitions (e.g. a 1+ h pptx generation turn). Dropping
# the entry would orphan its ``_tasks`` cancel handle while the task
# keeps running and eventually re-creates ``_turn_status[sid]`` via its
# DONE write — leaving us with a fresh status entry but no task handle.
_TERMINAL_TURN_STATUSES = frozenset(
    {
        TurnStatus.DONE.value,
        TurnStatus.ERROR.value,
        TurnStatus.CANCELLED.value,
    }
)


def _turn_entry_is_stale(entry: dict, cutoff: datetime) -> bool:
    """True when ``entry`` is in a terminal status AND ``updated_at`` is
    older than ``cutoff``.

    Missing / unparseable ``updated_at`` returns False — we keep the
    entry rather than risk dropping a freshly-written one whose timestamp
    field is malformed. ``set_turn_status`` always writes a valid ISO
    timestamp, so this guard only fires on synthetic test data.

    Non-terminal status (QUEUED / RUNNING) returns False unconditionally
    — see ``_TERMINAL_TURN_STATUSES`` comment.
    """
    if entry.get("status") not in _TERMINAL_TURN_STATUSES:
        return False
    raw = entry.get("updated_at")
    if not isinstance(raw, str):
        return False
    try:
        return datetime.fromisoformat(raw) < cutoff
    except ValueError:
        return False


def log_close(caller_logger, reason: str = "completed") -> None:
    """Emit the terminal-lifecycle `[session-close]` marker + SESSION_SUMMARY audit.

    Pairs with the TTL-eviction `[session-cleanup]` above — both forms of
    "this session is no longer active". Centralised here so the literal
    stays consistent across batch.py / stream.py call sites (3 sites
    today; trivial drift hazard but easy to remove). Takes the CALLER's
    logger so the `[sid=... req=...]` adapter prefix reflects the request
    that ended, not this module.

    SESSION_SUMMARY drains the per-session aggregator (turns / source_*
    counts / retries / boundary_violations / prose_also) into ONE audit
    row so production scans don't need to fold per-turn STATE_SOURCE rows
    by session. Emitted on EVERY close (success / error / cancelled /
    ttl) so failure analysis isn't blind. Skill + project come from the
    bind_session map; the SQLite row is intentionally NOT consulted here
    so a deleted row mid-flight doesn't blank the summary.
    """
    caller_logger.info("[session-close] reason=%s", reason)
    # Lazy imports — keep sessions.py importable from very early bootstrap.
    # Use the unaliased ``get_audit_logger`` name so the AST-based logging
    # spec test (tests/unit/test_logging_spec.py) recognises this as an
    # audit-sink call and exempts it from the kebab-tag rule.
    from _logging import current_session
    from security import get_audit_logger

    sid = current_session() or "-"
    agg = _load_metrics.drain_session_aggregator(sid)
    get_audit_logger().info(
        "SESSION_SUMMARY session=%s skill=%s project=%s reason=%s "
        "total_turns=%d source_tool_use=%d source_prose=%d source_none=%d "
        "retry_count=%d boundary_violations=%d prose_also=%d",
        sid,
        _load_metrics.skill_for(sid),
        _load_metrics.project_for(sid),
        reason,
        agg["turns"],
        agg["source_tool_use"],
        agg["source_prose"],
        agg["source_none"],
        agg["retries"],
        agg["bvio"],
        agg["prose_also"],
    )


# ---------------------------------------------------------------------------
# Async task registry — all in-memory
# ---------------------------------------------------------------------------


async def set_turn_status(
    session_id: str,
    status: TurnStatus,
    *,
    result: Any = None,
    error: str | None = None,
    error_code: int | None = None,
) -> None:
    # Phase 2 shutdown guard: once the drain has marked in-flight turns
    # ``interrupted_resumable``, the same turns' tasks tear down (CancelledError
    # / client-disconnect exception) and would otherwise overwrite that with
    # ERROR / CANCELLED — making them non-resumable on next boot. Suppress those
    # two during shutdown; DONE still commits (a turn that actually finished).
    if _shutting_down and status in (TurnStatus.ERROR, TurnStatus.CANCELLED):
        logger.info(
            "[turn-status-suppressed] status=%s during shutdown (kept resumable)",
            status.value,
        )
        return
    async with _turn_lock:
        _turn_status[session_id] = {
            "status": status.value,
            "result": result,
            "error": error,
            "error_code": error_code,
            "updated_at": datetime.now(UTC).isoformat(),
        }
    # Mirror the durable subset (status enum + error) onto the session row so a
    # poll after a restart still resolves. Outside the lock — disk I/O must not
    # serialize concurrent status writers.
    await asyncio.to_thread(
        session_store.persist_async, session_id, status.value, error, error_code
    )


async def record_turn_result(
    session_id: str,
    message: str,
    total_tokens: dict | None = None,
) -> int:
    """Persist a completed turn's clean ``message`` and bump the monotonic
    ``turn_seq``, returning the new seq.

    Called once per successfully-completed turn (batch + streaming-final). Two
    purposes:

    - **No-loss**: ``message`` was in-memory-only (the rich result dict); now a
      poll after restart / in-memory eviction still returns it via the session
      row. ``GET /sessions/{id}`` surfaces ``last_message`` + ``turn_seq``.
    - **Idempotency**: ``turn_seq`` is the key consumers dedupe on. A turn that
      was interrupted by a restart never reaches here (it didn't complete), so
      the resumed re-run commits exactly ONE new seq — consumers won't double-
      record across a restart-resume. ``COALESCE`` guards legacy NULL rows.
    """
    return await asyncio.to_thread(
        session_store.record_turn_result, session_id, message, total_tokens
    )


async def register_task(session_id: str, task: asyncio.Task) -> None:
    async with _turn_lock:
        _tasks[session_id] = task


async def cancel(session_id: str) -> bool:
    """Cancel a registered task; flip turn_status to cancelled. False if no task."""
    async with _turn_lock:
        task = _tasks.get(session_id)
        if task is None:
            return False
        task.cancel()
        _turn_status[session_id] = {
            "status": TurnStatus.CANCELLED.value,
            "result": None,
            "error": "Cancelled by user",
            "updated_at": datetime.now(UTC).isoformat(),
        }
        return True
