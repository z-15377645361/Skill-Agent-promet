"""Skill orchestration façade.

Public API split across sibling modules in this package for clarity:

- ``runner.pool`` — SDK client cache + idle eviction + shutdown
- ``runner.workspace`` — per-session workspace provisioning
- ``runner.batch`` — ``run_skill`` / ``chat`` / ``_run_turn`` / outputs retry
- ``runner.stream`` — ``_stream_producer`` / ``_run_skill_stream_producer``
  + heartbeat + no-subscriber watchdog

This package init hosts the cross-cutting glue that doesn't fit cleanly
into any one of those: the async-task wrappers used by ``/execute`` /
``/continue``, and ``interrupt_turn`` (which spans pool + inflight).

Tests and other modules should import from ``api.runner`` for the
historical public surface; the underlying split is an implementation
detail of this package.
"""

from __future__ import annotations

import asyncio
import os
import time

from _logging import get_logger, set_session
from config import ProjectNotFoundError, UpstreamOptionError
from security import PromptInjectionError

from .. import inflight, sessions
from ..csip import SkillNotInstalledError
from . import batch as _batch
from . import pool as _pool_mod
from . import stream as _stream
from . import workspace as _ws

logger = get_logger(__name__)

__all__ = [
    "_ASYNC_RESUME_MAX_ATTEMPTS",
    "_RESUME_CONCURRENCY",
    "_RESUME_MAX_TOTAL",
    "_build_resume_nudge",
    "_classify_async_error",
    "_in_use",
    "_pool",
    "_pool_last_use",
    "_pool_stats",
    "_provision_workspace",
    "_run_skill_stream_producer",
    "_stream_producer",
    "_workspace_for",
    "chat",
    "continue_async",
    "evict_idle_clients",
    "inflight",
    "interrupt_turn",
    "resume_orphaned_turns",
    "run_skill",
    "shutdown_pool",
    "start_async",
]


# ---------------------------------------------------------------------------
# Re-exports — historical public surface, used by routes + tests.
# ---------------------------------------------------------------------------

# Public functions
run_skill = _batch.run_skill
chat = _batch.chat
evict_idle_clients = _pool_mod.evict_idle_clients
shutdown_pool = _pool_mod.shutdown_pool
_pool_stats = _pool_mod.pool_stats

# Streaming entry points (underscore-prefixed = "internal" by convention,
# but routes need them to spawn producers — keep the underscore for
# back-compat with existing route + test imports).
_stream_producer = _stream._stream_producer
_run_skill_stream_producer = _stream._run_skill_stream_producer

# Pool state — tests directly mutate these (e.g. ``runner._pool.clear()``)
# in their setup/teardown fixtures. Re-exporting the same dict object
# means a clear on either name affects both.
_pool = _pool_mod._pool
_pool_last_use = _pool_mod._pool_last_use
_in_use = _pool_mod._in_use

# Workspace helpers used by route layer + tests.
_workspace_for = _ws.workspace_for
_provision_workspace = _ws.provision_workspace


# ---------------------------------------------------------------------------
# interrupt_turn — spans pool (active client) + inflight (active task)
# ---------------------------------------------------------------------------

_INTERRUPT_UNWIND_TIMEOUT_SECONDS = 0.5


async def interrupt_turn(session_id: str) -> dict:
    """Interrupt the in-flight turn for ``session_id`` without closing the session.

    Two-step recovery:

    1. ``client.interrupt()`` on the pooled SDK client — graceful, lets the
       SDK stop streaming and unwinds tool calls cleanly. No-op if the cold
       path is running (no pooled client) or the session is idle.
    2. ``Task.cancel()`` on the registered inflight task — backstop, raises
       ``CancelledError`` into ``_run_turn`` so ``_async_chat_task``'s
       handler writes ``turn_status=cancelled``.

    The session itself stays alive (sdk_session_id, session_state, workspace
    all preserved). Callers can immediately ``/chat`` or ``/continue`` with
    a new message; the SDK ``resume=`` will pick up the conversation from
    the last persisted turn (the cancelled turn is dropped, not committed).

    Logs emitted (grep ``[interrupt-`` to reconstruct the full timeline):

    - ``[interrupt-state]`` — snapshot at entry: pool / inflight / stream
      / subscriber count + how old the in-flight turn is. This is the one
      line that answers "was there even anything to interrupt?".
    - ``[interrupt-sdk]`` — ``client.interrupt()`` outcome + duration.
    - ``[interrupt-task]`` — ``task.cancel()`` issued (no time data — the
      cancel itself is sync).
    - ``[interrupt-unwind]`` — outcome of the short wait: ``unwound`` /
      ``timeout`` / ``raised`` + duration.
    - ``[interrupt-done]`` — final summary with total wall-clock so the
      backend's ``[interrupt-call]`` round-trip can be compared.
    """
    t_start = time.monotonic()
    interrupted_client = False
    cancelled_task = False
    sdk_ms: int | None = None
    unwind_ms: int | None = None
    unwind_outcome: str | None = None  # unwound / timeout / raised / not_applicable
    unwind_raised_exc: str = ""

    entry = inflight.get(session_id)
    stream_entry = inflight.get_stream(session_id)
    pooled = _pool_mod.get_cached(session_id)
    active_client = (
        entry.client if entry is not None and entry.client is not None else None
    )
    if active_client is None and stream_entry is not None:
        active_client = stream_entry.client
    interrupt_client = pooled or active_client
    sub_count = (
        getattr(stream_entry.channel, "subscriber_count", None)
        if stream_entry is not None
        else None
    )
    task = entry.task if entry is not None else None
    started_at = entry.started_at if entry is not None else None
    if task is None and stream_entry is not None:
        task = stream_entry.task
        started_at = stream_entry.started_at
    task_age_ms = (
        # monotonic matches the clock used at registration in inflight.py;
        # mixing time.time + monotonic deltas would mis-report on NTP jumps.
        int((time.monotonic() - started_at) * 1000) if started_at is not None else None
    )
    logger.info(
        "[interrupt-state] session=%s pool=%s inflight=%s task_age_ms=%s "
        "task_done=%s stream=%s subs=%s",
        session_id,
        interrupt_client is not None,
        entry is not None,
        task_age_ms,
        (task.done() if task is not None else None),
        stream_entry is not None,
        sub_count,
    )

    if interrupt_client is not None:
        sdk_t0 = time.monotonic()
        try:
            await interrupt_client.interrupt()
            interrupted_client = True
            sdk_ms = int((time.monotonic() - sdk_t0) * 1000)
            logger.info(
                "[interrupt-sdk] session=%s outcome=sent duration_ms=%d",
                session_id,
                sdk_ms,
            )
        except Exception as exc:
            sdk_ms = int((time.monotonic() - sdk_t0) * 1000)
            # Surfaces if the client's stream has already closed or the
            # subprocess died. We still try the task-level cancel below.
            logger.warning(
                "[interrupt-sdk] session=%s outcome=failed duration_ms=%d exc=%r",
                session_id,
                sdk_ms,
                exc,
            )
        evicted = _pool_mod.evict(session_id) or interrupt_client
        try:
            await evicted.disconnect()
            logger.info("[interrupt-sdk] session=%s outcome=disconnected", session_id)
        except Exception as exc:
            logger.warning(
                "[interrupt-sdk] session=%s outcome=disconnect_failed exc=%r",
                session_id,
                exc,
            )
        _pool_mod.unmark_in_use(session_id)

    if task is not None and not task.done():
        task.cancel()
        cancelled_task = True
        logger.info("[interrupt-task] session=%s outcome=cancel_issued", session_id)
        # Synchronous semantics: wait for the task to actually unwind so
        # ``turn_status=cancelled`` is persisted before we return when the
        # task cooperates immediately. Keep the budget short: the user has
        # already asked to stop, and a hung SDK/tool stack must not leave the
        # stop button spinning for seconds. If the timeout fires the task is
        # still cancelled; the caller just won't get the post-cancel state in
        # the response.
        unwind_t0 = time.monotonic()
        try:
            await asyncio.wait_for(
                task,
                timeout=_INTERRUPT_UNWIND_TIMEOUT_SECONDS,
            )
            unwind_outcome = "unwound"
        except asyncio.CancelledError:
            unwind_outcome = "unwound"  # expected — that's what we just asked for
        except TimeoutError:
            unwind_outcome = "timeout"
        except Exception as exc:
            unwind_outcome = "raised"
            unwind_raised_exc = repr(exc)
        unwind_ms = int((time.monotonic() - unwind_t0) * 1000)
        if unwind_outcome == "timeout":
            logger.warning(
                "[interrupt-unwind] session=%s outcome=timeout duration_ms=%d",
                session_id,
                unwind_ms,
            )
        elif unwind_outcome == "raised":
            logger.warning(
                "[interrupt-unwind] session=%s outcome=raised duration_ms=%d exc=%s",
                session_id,
                unwind_ms,
                unwind_raised_exc,
            )
        else:
            logger.info(
                "[interrupt-unwind] session=%s outcome=%s duration_ms=%d",
                session_id,
                unwind_outcome,
                unwind_ms,
            )
    elif task is not None:
        # task.done() — racy: it finished naturally between the snapshot and
        # this branch. Don't log a warning, just note that no cancel was needed.
        unwind_outcome = "not_applicable"
        logger.info(
            "[interrupt-task] session=%s outcome=already_done",
            session_id,
        )

    total_ms = int((time.monotonic() - t_start) * 1000)
    logger.info(
        "[interrupt-done] session=%s client_interrupted=%s task_cancelled=%s "
        "sdk_ms=%s unwind_ms=%s unwind_outcome=%s total_ms=%d",
        session_id,
        interrupted_client,
        cancelled_task,
        sdk_ms,
        unwind_ms,
        unwind_outcome,
        total_ms,
    )
    return {"client_interrupted": interrupted_client, "task_cancelled": cancelled_task}


# ---------------------------------------------------------------------------
# Async task wrappers (used by /execute and /continue endpoints)
# ---------------------------------------------------------------------------


async def _async_run_task(
    session_id: str,
    skill_name: str,
    topic: str,
    project_name: str,
    upstream: str | None = None,
    attachments: list | None = None,
) -> None:
    try:
        await sessions.set_turn_status(session_id, sessions.TurnStatus.RUNNING)
        result = await run_skill(
            session_id=session_id,
            skill_name=skill_name,
            topic=topic,
            project_name=project_name,
            upstream=upstream,
            attachments=attachments,
        )
        await sessions.set_turn_status(
            session_id, sessions.TurnStatus.DONE, result=result
        )
    except asyncio.CancelledError:
        await sessions.set_turn_status(
            session_id,
            sessions.TurnStatus.CANCELLED,
            error="Task cancelled",
        )
        raise
    except Exception as exc:
        logger.exception("[async-task-failed] kind=run")
        code, msg = _classify_async_error(exc)
        await sessions.set_turn_status(
            session_id, sessions.TurnStatus.ERROR, error=msg, error_code=code
        )


def _classify_async_error(exc: Exception) -> tuple[int | None, str]:
    """Map an async-task exception to ``(turn_error_code, user-visible message)``.

    Known client-input errors surface their own message (a validation /
    rejection string that's safe to show). Anything else is an unexpected
    server-side failure whose raw ``str(exc)`` may carry internal detail (SDK
    ProcessError, upstream quota/billing text, fs paths, module names) — return
    a generic message instead, mirroring the sync path in routes/skills.py. The
    real cause is already logged by the caller via ``logger.exception`` before
    this runs, so nothing is lost server-side.
    """
    if isinstance(
        exc,
        (
            ValueError,
            PromptInjectionError,
            ProjectNotFoundError,
            SkillNotInstalledError,
            UpstreamOptionError,
        ),
    ):
        return 400, str(exc)
    return None, "Service temporarily unavailable. Please retry."


async def _async_chat_task(session_id: str, feedback: str) -> None:
    try:
        await sessions.set_turn_status(session_id, sessions.TurnStatus.RUNNING)
        result = await chat(session_id=session_id, feedback=feedback)
        await sessions.set_turn_status(
            session_id, sessions.TurnStatus.DONE, result=result
        )
    except asyncio.CancelledError:
        await sessions.set_turn_status(
            session_id,
            sessions.TurnStatus.CANCELLED,
            error="Task cancelled",
        )
        raise
    except Exception as exc:
        logger.exception("[async-task-failed] kind=chat")
        code, msg = _classify_async_error(exc)
        await sessions.set_turn_status(
            session_id, sessions.TurnStatus.ERROR, error=msg, error_code=code
        )


# Auto-resume nudge sent to a restart-interrupted async session. NOT a bare
# "continue" — the interrupted turn may have already done partial work (tool
# calls, written output files), and ``resume=sdk_session_id`` replays that
# transcript back into the model's context. The nudge is built per session so
# it can carry the last *committed* CSIP state as an anchor. Wording rationale,
# line by line (mirrors the marker ``RETRY_NUDGE`` per-line-comment discipline):
#
# - "interrupted by a platform restart, not by you" — stated as FACT, never a
#   conditional ("if you were interrupted"): we KNOW it was, and a hedge just
#   makes the model waste a turn re-deciding whether to trust its context.
# - "restored into your context" — tells the model its own prior tool calls +
#   prose are replayed, so it should read them rather than start fresh.
# - state anchor (optional) — "last COMMITTED state was X; you may have gotten
#   further, context is authoritative": gives a localisation hint WITHOUT
#   pulling the model back to redo the checkpoint, because the interrupted turn
#   committed no marker so the persisted state lags the real partial progress.
# - "inspect what already exists … determine your true current position" —
#   forces an idempotency check (output files / tool results) before acting, so
#   completed side effects aren't repeated.
# - "do NOT start over … do NOT repeat" — the explicit anti-duplication guard.
# - "end … with the [STATE: ...] marker" — keeps CSIP state-reporting intact on
#   the resumed turn so the workflow can advance normally.

_RESUME_NUDGE_BASE = (
    "[system] Your previous turn on this task was interrupted by a platform "
    "restart, not by you. Your conversation and tool-call history up to the "
    "interruption has been restored into your context. {anchor}Before doing "
    "anything, inspect what already exists — output files you wrote, tool "
    "results you already received — and determine your true current position "
    "from that context. Then continue the task from where it actually stopped. "
    "Do NOT start over and do NOT repeat any step that already completed. End "
    "the turn with the [STATE: ...] marker as usual."
)


def _build_resume_nudge(session_state: dict | None) -> str:
    """Render the resume nudge, optionally anchored to the last committed CSIP
    state. Degrades cleanly: when there's no structured prior state (None /
    ``unstructured`` / no stage+gate) the anchor clause is omitted entirely
    rather than injecting noise like ``stage=None status=unstructured``."""
    anchor = ""
    if session_state:
        status = session_state.get("status")
        stage = session_state.get("stage_id")
        gate = session_state.get("gate_id")
        if status and status != "unstructured" and (stage or gate):
            parts = []
            if stage:
                parts.append(f"stage={stage}")
            parts.append(f"status={status}")
            if gate:
                parts.append(f"gate={gate}")
            anchor = (
                "Your last committed workflow state was: " + " ".join(parts) + ". "
                "You were working to advance from that checkpoint; your restored "
                "context may show you got further, so treat the context as "
                "authoritative. "
            )
    return _RESUME_NUDGE_BASE.format(anchor=anchor)


# Crash-loop guard: max times an async session may be auto-resumed across
# restarts before it's given up as ``error``. Each resume re-runs (and re-bills)
# an LLM turn, so an unbounded loop on a job that always outlives the deploy
# cadence would burn tokens forever. Read once at import; override via env.
_ASYNC_RESUME_MAX_ATTEMPTS = int(os.getenv("ASYNC_RESUME_MAX_ATTEMPTS", "3"))

# Boot-time resume fan-out cap. Each resumed turn spawns a ``claude`` CLI child
# (~50-100 MB) and a fresh LLM stream; firing N at once would spike memory / FDs
# / upstream rate exactly when the platform is trying to come up cleanly for
# reconnecting clients. A semaphore caps how many resume turns run
# *concurrently* — the rest are scheduled but block on the gate, so the cohort
# rolls forward in batches of this size. Sessions are still all registered up
# front (poll / cancel see them immediately); only the heavy work is gated.
# Default 4; override via env. (HTTP requests have ``GlobalConcurrencyMiddleware``
# but boot resume doesn't go through HTTP, so it needs its own cap.)
_RESUME_CONCURRENCY = max(1, int(os.getenv("RESUME_CONCURRENCY", "4")))

# Per-boot ceiling on how many restart-orphaned sessions auto-resume.
# ``_RESUME_CONCURRENCY`` bounds how many run *at once*; this bounds the *total*
# so a mass crash (hundreds of orphans) can't re-bill that many LLM turns over a
# single boot. Overflow (most-stale first) is terminally-errored by
# ``reconcile_orphaned_turns`` so a poll resolves instead of ghosting — the
# client re-sends. ``0`` (default) = unlimited (preserve prior behavior; the
# semaphore queue still throttles). Size it above realistic in-flight
# (``API_GLOBAL_CONCURRENCY`` default 64) if you turn it on as a cost valve.
_RESUME_MAX_TOTAL = max(0, int(os.getenv("RESUME_MAX_TOTAL", "0")))


async def _gated_resume(
    sem: asyncio.Semaphore,
    session_id: str,
    nudge: str,
) -> None:
    """Run one orphaned-session resume behind the boot fan-out semaphore.

    Holding the gate for the whole turn (not just the spawn) is deliberate:
    the resource we're protecting is the live ``claude`` subprocess + LLM
    stream, which lives for the turn's duration, not just its first tick.
    ``_async_chat_task`` owns its own status/error handling, so this wrapper
    only needs the ``async with`` to release the slot when the turn ends.
    """
    async with sem:
        await _async_chat_task(session_id, nudge)


async def resume_orphaned_turns(session_ids: list[str]) -> int:
    """Re-enqueue restart-orphaned async tasks flagged resumable by
    ``sessions.reconcile_orphaned_turns``. Each resumes its SDK session via the
    existing ``chat`` path (which builds ``resume=sdk_session_id`` internally)
    driven by ``_build_resume_nudge``, so the model continues from its persisted
    partial progress. Bumps the per-session attempt counter first (crash-loop
    cap).

    Fan-out is bounded by ``_RESUME_CONCURRENCY`` (shared semaphore): at most
    that many resumed turns run at once, the rest queue behind the gate so the
    boot doesn't spawn one subprocess per orphan simultaneously. All sessions
    are scheduled + registered before returning, so the count reflects how many
    were enqueued (not how many have finished). Returns that enqueued count."""
    sem = asyncio.Semaphore(_RESUME_CONCURRENCY)
    resumed = 0
    for sid in session_ids:
        try:
            await sessions.bump_resume_attempt(sid)
            set_session(sid)
            # Anchor the nudge to this session's last committed CSIP state so
            # the model re-localises precisely instead of guessing.
            meta = sessions.get(sid) or {}
            nudge = _build_resume_nudge(meta.get("session_state"))
            # Register the resumed turn in the in-flight registry — the SAME
            # lock /chat and /chat/stream consult. Without this the resume is
            # invisible: a client reconnecting during the resume window gets
            # verdict 'new' and cold-connects a SECOND SDK client racing the
            # same resume jsonl. Registered here, the reconnect sees the
            # session busy → 409 → the client falls back to polling (the
            # documented recovery path). The nudge fingerprint never matches a
            # user prompt, so a reconnect resolves to 'conflict', not 'attach'.
            verdict, entry = await inflight.acquire(
                sid,
                inflight.fingerprint(nudge),
                lambda s=sid, n=nudge: asyncio.create_task(_gated_resume(sem, s, n)),
            )
            if verdict != "new" or entry is None:
                # Boot registry is empty, so 'new' is expected; anything else
                # means a turn is already in flight for this session — don't
                # double-spawn.
                logger.warning(
                    "[async-resume] session=%s already in-flight (verdict=%s) — skip",
                    sid,
                    verdict,
                )
                continue
            await sessions.register_task(sid, entry.task)
            resumed += 1
            logger.info("[async-resume] session=%s re-enqueued after restart", sid)
        except Exception as exc:
            # A single bad row must not block the rest of the boot resume sweep.
            logger.exception("[async-resume-failed] session=%s", sid)
            await sessions.set_turn_status(
                sid,
                sessions.TurnStatus.ERROR,
                error=f"resume_enqueue_failed: {exc}",
            )
    if resumed:
        logger.info(
            "[async-resume-batch] scheduled=%d max_concurrency=%d",
            resumed,
            _RESUME_CONCURRENCY,
        )
    return resumed


async def start_async(
    *,
    skill_name: str,
    topic: str,
    project_name: str,
    upstream: str | None = None,
    attachments: list | None = None,
) -> str:
    """Allocate a session_id, schedule the background run, return immediately."""
    session_id = sessions.new_session_id()
    set_session(session_id)
    await sessions.set_turn_status(session_id, sessions.TurnStatus.QUEUED)
    await sessions.upsert(
        session_id,
        {
            "skill_name": skill_name,
            "project_name": project_name,
            "status": "active",
        },
    )
    task = asyncio.create_task(
        _async_run_task(
            session_id, skill_name, topic, project_name, upstream, attachments
        )
    )
    await sessions.register_task(session_id, task)
    logger.info("[async-skill-queued] skill=%s project=%s", skill_name, project_name)
    return session_id


async def continue_async(*, session_id: str, feedback: str) -> asyncio.Task:
    """Schedule a background continuation; raise ValueError if session unknown.

    Returns the scheduled ``asyncio.Task`` so the caller can hand it to the
    in-flight registry for concurrency dedup. The task itself runs the chat
    turn and writes its result via ``sessions.set_turn_status``.
    """
    set_session(session_id)
    if sessions.get(session_id) is None:
        raise ValueError(f"Session not found: {session_id}")
    await sessions.set_turn_status(session_id, sessions.TurnStatus.QUEUED)
    task = asyncio.create_task(_async_chat_task(session_id, feedback))
    await sessions.register_task(session_id, task)
    logger.info("[async-chat-queued] feedback_len=%d", len(feedback))
    return task
