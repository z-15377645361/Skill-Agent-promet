"""SSE producers + auto-continue + spawn helpers.

Two producers: ``run_streamer`` for continued turns
(``/chat/stream``), ``run_skill_streamer`` for first turns
(``/start/stream`` — the platform allocates session_id and emits it as
the first SSE frame). Both register a ``_TurnState`` in ``_inflight``
SYNCHRONOUSLY before the task starts so SSE subscribers connecting
mid-turn read it for refresh recovery.

Auto-continue (``_should_auto_continue``): when a turn ends mid-auto-
stage (``is_final=False`` + ``status=in_progress`` + no gate + no user
action), spawn the next turn automatically. Datavibe Stages 4/5 have
no gate and would stall the workflow without this. Platform's
``max_turns`` (default 150, per-project override via metadata.toml)
caps any runaway loop. Discovered by 2026-05-13 chaos run O1.

Stream functions (``start_stream`` / ``stream_chat`` /
``StreamingDisabledError``) are accessed via the ``streaming`` package
itself (not direct ``from src.agent import ...``) so test patches on
``streaming.start_stream`` / ``streaming.stream_chat`` take effect at
call time — see the package ``__init__.py`` docstring.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable, Coroutine

import httpx

from src import pubsub

# Late-bound reference to the streaming package so test patches on
# ``streaming.start_stream`` / ``streaming.stream_chat`` /
# ``streaming.StreamingDisabledError`` take effect at call time.
# ``from src import streaming`` returns the partially-loaded package
# while ``__init__.py`` is still executing; module-attribute lookups
# below resolve at call time, after ``__init__.py`` has populated them.
from src import streaming as _pkg
from src.config import DATAVIBE_RECONCILE_CONCURRENCY
from src.models import ConversationSession
from src.observability import set_session
from src.sessions import bind_platform_run, list_unfinished_runs
from src.streaming import recovery
from src.streaming._idle import _broadcast_error, _frames_with_idle_timeout
from src.streaming.state import (
    _register_inflight,
    _TurnState,
    _unregister_inflight,
    get_inflight,
)
from src.streaming.thinking import _consume_thinking
from src.streaming.translator import translate_platform_frame

logger = logging.getLogger("datavibe.streaming")


# Named constants matching the platform's SessionState contract.
# ``_should_auto_continue`` checks these; if the platform changes
# these values the function silently breaks — keep in sync.
_STATUS_IN_PROGRESS = "in_progress"
_USER_ACTION_NONE = "none"

# 启动 reconcile 的并发上限——重启后避免一拥而上把所有孤儿一起 poll，打爆平台。
_RECONCILE_CONCURRENCY = DATAVIBE_RECONCILE_CONCURRENCY


def _broadcast_turn_end(session_id: str, state: _TurnState) -> bool:
    """Broadcast the per-turn ``done`` event with the ``auto_continue`` flag.

    Returns the ``auto_continue`` decision so the caller can spawn the
    next producer when ``True``. Centralised here (rather than inlined
    in each producer's ``finally``) so the flag's truth source and the
    spawn site can never drift apart.

    Note: this is always safe to call from ``finally`` even when an
    upstream error already broadcast ``error`` — the frontend's
    ``error`` handler tears down the in-flight UI, and a subsequent
    ``done`` lands on an already-closed EventSource as a no-op.

    ``terminal_reason`` rides along when the platform's ``done`` frame
    carried it (captured in ``translator``). Frontend uses this to pick
    a terminal UI (workflow_complete / awaiting_gate / awaiting_user /
    auto_continuing / invalid_marker / ambiguous) without re-deriving
    from earlier ``session_state`` events. Older platform versions don't
    send the field; we omit it from the payload in that case so older
    frontend clients see the legacy shape.
    """
    auto = _should_auto_continue(state)
    payload: dict = {"done": True, "auto_continue": auto}
    if state.terminal_reason is not None:
        payload["terminal_reason"] = state.terminal_reason
    # Advertise this turn's persisted assistant message id (None ⇒ empty-prose
    # terminal, no message). The client cross-checks it against its transcript:
    # if the id is present but unseen, the ``message`` frame was dropped (full
    # subscriber queue) and it silently re-fetches. Omitted when None so an
    # empty-prose terminal never trips recovery.
    if state.final_message_id is not None:
        payload["final_message_id"] = state.final_message_id
    pubsub.broadcast(session_id, pubsub.sse_event("done", payload))
    return auto


def _should_auto_continue(state: _TurnState) -> bool:
    """Return True iff the just-finished turn left the workflow mid-auto-stage.

    ALL of:

    - workflow not yet final (``is_final=False``)
    - last state event was ``status=in_progress``
    - no gate (``gate_id=None``) — not waiting on user
    - no user action required (``user_action_required="none"``) —
      not a clarification turn asking the user a question
    """
    if state.workflow_done:
        return False
    fs = state.final_state
    if fs is None:
        return False
    if fs.status != _STATUS_IN_PROGRESS:
        return False
    if fs.gate_id is not None:
        return False
    return fs.user_action_required == _USER_ACTION_NONE


async def run_streamer(
    session_id: str,
    run_id: str,
    feedback: str,
    state: _TurnState,
) -> None:
    """Consume platform ``/chat/stream``, translate, broadcast, persist.

    ``state`` is registered into ``_inflight`` by
    ``_spawn_with_inflight`` SYNCHRONOUSLY before this coroutine is
    scheduled — see that helper's docstring for the race rationale.
    """
    # Bind to the contextvar so every log line below — and inside
    # ``translate_platform_frame``, ``add_message``, etc. — gets the
    # ``[sid=…]`` prefix without each call site repeating it.
    # contextvars are Task-local in asyncio, so concurrent producers
    # don't clobber each other's session id.
    set_session(session_id)
    logger.info("continued turn started session_id=%s run_id=%s", session_id, run_id)
    # Sibling task: consume the reasoning sidecar concurrently with
    # ``/chat/stream`` so any client that subscribes to /thinking later
    # gets the full buffered trace, not just events from time-of-connect.
    logger.info(
        "[thinking] spawning consumer for continued turn session_id=%s run_id=%s",
        session_id,
        run_id,
    )
    thinking_task = asyncio.create_task(
        _consume_thinking(session_id, state, run_id),
    )

    try:
        async for frame in _frames_with_idle_timeout(
            _pkg.stream_chat(run_id, feedback),
            "chat/stream",
        ):
            if (
                await translate_platform_frame(
                    frame,
                    session_id,
                    run_id,
                    state,
                )
                == "done"
            ):
                return
    except TimeoutError:
        # No frame for PRODUCER_IDLE_FRAME_TIMEOUT_S. A platform restart mid-turn
        # looks exactly like this — the platform's per-second heartbeats stop, so
        # the stream goes idle rather than raising a connect error. Try recovery
        # (poll the auto-resumed turn) before failing the turn to the user.
        if await recovery.recover_run(session_id, run_id, state) is recovery.RecoverOutcome.DONE:
            return
        _broadcast_error(
            session_id,
            "Platform stream idle too long; turn aborted.",
            "stream_idle_timeout",
        )
        return
    except _pkg.StreamingDisabledError as exc:
        logger.error("streaming disabled session_id=%s detail=%s", session_id, exc)
        _broadcast_error(
            session_id,
            "Platform streaming endpoint is disabled. Set "
            "STREAM_ENDPOINT_ENABLED=true and restart.",
            "stream_disabled",
        )
    except httpx.HTTPStatusError as exc:
        logger.error(
            "upstream http error session_id=%s status=%d",
            session_id,
            exc.response.status_code,
        )
        # 5xx during a turn usually means the platform is restarting / behind a
        # bouncing proxy → the turn is auto-resumed; try to recover it. A 4xx is
        # a real client error → fail straight to the frontend.
        if (
            exc.response.status_code >= 500
            and await recovery.recover_run(
                session_id,
                run_id,
                state,
            )
            is recovery.RecoverOutcome.DONE
        ):
            return
        _broadcast_error(
            session_id,
            f"Platform returned HTTP {exc.response.status_code}.",
            f"http_{exc.response.status_code}",
        )
    except asyncio.CancelledError:
        # Cancellation usually means a newer turn replaced this
        # streamer; do not broadcast — the new producer takes over.
        # DEBUG because it fires on every new turn (high-frequency).
        logger.debug("stream cancelled session_id=%s reason=replaced", session_id)
        raise
    except Exception as exc:
        # Transport-level break (ConnectError / ReadError / RemoteProtocolError)
        # is the typical platform-restart signature: poll for the auto-resumed
        # turn before giving up. Only fail to the frontend if recovery can't
        # land a terminal result.
        logger.warning("stream broke session_id=%s exc=%r — attempting recovery", session_id, exc)
        try:
            if (
                await recovery.recover_run(session_id, run_id, state)
                is recovery.RecoverOutcome.DONE
            ):
                return
        except Exception:
            logger.exception("recovery failed session_id=%s", session_id)
        _broadcast_error(session_id, f"Streaming failed: {exc}", "stream_failed")
    finally:
        # If the main producer ends before the thinking consumer
        # (e.g. /chat finished while reasoning was still streaming, or
        # the producer raised early), cancel the sibling so we don't
        # leak an httpx stream + asyncio task per turn.
        if not thinking_task.done():
            thinking_task.cancel()
            # Cancellation expected; anything else was already
            # logged inside _consume_thinking.
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(thinking_task, timeout=None)
        _unregister_inflight(session_id, state)
        # AFTER unregister so the next producer's register_inflight
        # has a clean slot (otherwise the two race on the dict entry).
        # Broadcast ``done`` (carrying ``auto_continue``) BEFORE the
        # spawn so the frontend gets it in order — flag tells the
        # client whether to keep the SSE open for the spawned turn.
        if _broadcast_turn_end(session_id, state):
            logger.info(
                "auto-continue session_id=%s run_id=%s stage_id=%s",
                session_id,
                run_id,
                state.final_state.stage_id,  # type: ignore[union-attr]
            )
            # 继承链首 epoch：「已思考」跨 auto-stage 边界累计，而不是每段重计。
            spawn_continued_turn(session_id, run_id, "继续", started_at_ms=state.started_at_ms)


async def run_skill_streamer(
    session_id: str,
    skill_name: str,
    topic: str,
    project_name: str,
    state: _TurnState,
) -> None:
    """Consume platform ``/start/stream`` for the FIRST turn.

    The platform allocates session_id on its side and emits it as the
    first SSE frame (``event: session_id``). We capture that and
    persist it as the backend's ``platform_session_id`` before any
    other event reaches the translator (which needs it to annotate
    resource URLs).

    ``state`` is registered synchronously by ``_spawn_with_inflight``
    — see that helper's docstring for the race rationale.
    """
    set_session(session_id)
    logger.info(
        "first turn started session_id=%s project=%s skill=%s",
        session_id,
        project_name,
        skill_name,
    )
    run_id: str | None = None
    # Spawned once the platform reveals run_id; tracked here so the
    # finally block can cancel on producer exit. ``None`` until then.
    thinking_task: asyncio.Task | None = None

    try:
        async for frame in _frames_with_idle_timeout(
            _pkg.start_stream(skill_name, topic, project_name),
            "start/stream",
        ):
            event = frame.get("event")
            data = frame.get("data") or {}

            if event == "session_id":
                if isinstance(data, dict):
                    run_id = data.get("session_id")
                if not run_id:
                    raise RuntimeError(
                        "Platform /start/stream emitted session_id event "
                        "without a session_id payload"
                    )
                await bind_platform_run(session_id, run_id=run_id)
                logger.info(
                    "platform run bound session_id=%s run_id=%s",
                    session_id,
                    run_id,
                )
                # Now that run_id exists, spawn the thinking sidecar
                # consumer. First-turn can't do this earlier because
                # the platform allocates the id; continued-turn path
                # gets it from the caller and spawns immediately.
                logger.info(
                    "[thinking] spawning consumer for first turn session_id=%s run_id=%s",
                    session_id,
                    run_id,
                )
                thinking_task = asyncio.create_task(
                    _consume_thinking(session_id, state, run_id),
                )
                continue

            # Every subsequent frame goes through the shared
            # translator. If the platform sent a content event before
            # session_id (it shouldn't per contract, but be
            # defensive), fail loudly — we need run_id to annotate
            # resource URLs.
            if run_id is None:
                raise RuntimeError(
                    f"Platform /start/stream emitted event={event!r} before "
                    "session_id; cannot proceed without run_id."
                )
            if (
                await translate_platform_frame(
                    frame,
                    session_id,
                    run_id,
                    state,
                )
                == "done"
            ):
                return
    except TimeoutError:
        # Platform restart mid-turn looks like an idle stream. If the platform
        # already revealed run_id (so it bound sdk_session_id and can auto-resume
        # the first turn as a batch run), poll for the resumed result instead of
        # failing. Before run_id is known the turn is unresumable — fail straight.
        if (
            run_id is not None
            and await recovery.recover_run(
                session_id,
                run_id,
                state,
            )
            is recovery.RecoverOutcome.DONE
        ):
            return
        _broadcast_error(
            session_id,
            "Platform stream idle too long; turn aborted.",
            "stream_idle_timeout",
        )
        return
    except _pkg.StreamingDisabledError as exc:
        logger.error(
            "first turn streaming disabled session_id=%s detail=%s",
            session_id,
            exc,
        )
        _broadcast_error(
            session_id,
            "Platform streaming endpoint is disabled. Set "
            "STREAM_ENDPOINT_ENABLED=true and restart.",
            "stream_disabled",
        )
    except httpx.HTTPStatusError as exc:
        logger.error(
            "first turn upstream http error session_id=%s status=%d",
            session_id,
            exc.response.status_code,
        )
        # 5xx mid-turn = platform restarting; if run_id is bound the first turn
        # is auto-resumed → recover it. 4xx (or pre-run_id) fails straight.
        if (
            exc.response.status_code >= 500
            and run_id is not None
            and await recovery.recover_run(session_id, run_id, state)
            is recovery.RecoverOutcome.DONE
        ):
            return
        _broadcast_error(
            session_id,
            f"Platform returned HTTP {exc.response.status_code}.",
            f"http_{exc.response.status_code}",
        )
    except asyncio.CancelledError:
        # DEBUG: a new turn started before this finished and
        # cancelled us.
        logger.debug("first turn cancelled session_id=%s reason=replaced", session_id)
        raise
    except Exception as exc:
        # Transport break is the typical restart signature. Recover when run_id
        # is bound (turn is resumable); otherwise fail to the frontend.
        logger.warning(
            "first turn stream broke session_id=%s exc=%r — attempting recovery",
            session_id,
            exc,
        )
        if run_id is not None:
            try:
                if (
                    await recovery.recover_run(session_id, run_id, state)
                    is recovery.RecoverOutcome.DONE
                ):
                    return
            except Exception:
                logger.exception("first turn recovery failed session_id=%s", session_id)
        _broadcast_error(session_id, f"Streaming failed: {exc}", "stream_failed")
    finally:
        if thinking_task is not None and not thinking_task.done():
            thinking_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(thinking_task, timeout=None)
        _unregister_inflight(session_id, state)
        # First-turn auto-continue: same predicate as run_streamer.
        # Unlikely on a normal first turn (clarification waits on
        # user) but possible if the initial topic is complete enough
        # that the model jumps past gates without input. The ``run_id
        # is None`` guard covers the rare path where ``session_id``
        # was never bound (platform never emitted its session_id
        # frame) — no run_id, no way to continue. Fold that into the
        # flag so the frontend doesn't end up waiting for a spawn
        # that will never happen.
        auto = _should_auto_continue(state) and run_id is not None
        pubsub.broadcast(
            session_id,
            pubsub.sse_event(
                "done",
                {"done": True, "auto_continue": auto},
            ),
        )
        # ``run_id is not None`` is repeated to narrow for type checkers
        # (``auto`` is opaque to them); runtime path is the same.
        if auto and run_id is not None:
            logger.info(
                "auto-continue (first turn) session_id=%s run_id=%s stage_id=%s",
                session_id,
                run_id,
                state.final_state.stage_id,  # type: ignore[union-attr]
            )
            spawn_continued_turn(session_id, run_id, "继续", started_at_ms=state.started_at_ms)


# ---------------------------------------------------------------------------
# Spawn helpers (consumed by api/messages.py)
# ---------------------------------------------------------------------------


def _spawn_with_inflight(
    session_id: str,
    producer_factory: Callable[[_TurnState], Coroutine[None, None, None]],
    *,
    started_at_ms: int | None = None,
) -> asyncio.Task:
    """Register the inflight ``_TurnState`` synchronously, THEN schedule
    the producer task with it.

    Register-before-schedule closes the microtask race that would
    otherwise let an SSE subscriber check ``get_inflight`` between
    ``asyncio.create_task`` and the producer body's first line. The
    producer's ``finally`` block does the matching unregister.

    ``started_at_ms``: when an auto-continued turn inherits the chain's
    origin epoch so ``turn_resume`` reports cumulative elapsed (see
    ``_TurnState`` docstring). ``None`` → fresh stamp for a new turn.
    """
    state = _TurnState(started_at_ms=started_at_ms)
    _register_inflight(session_id, state)
    return pubsub.spawn_producer(
        session_id,
        lambda: producer_factory(state),
    )


def spawn_continued_turn(
    session_id: str,
    run_id: str,
    feedback: str,
    *,
    started_at_ms: int | None = None,
) -> asyncio.Task:
    # ``started_at_ms``: auto-continue passes the finishing turn's origin so
    # the elapsed clock spans the whole chain; user-initiated continues
    # (api/messages) omit it → fresh timer for the new logical turn.
    return _spawn_with_inflight(
        session_id,
        lambda state: run_streamer(session_id, run_id, feedback, state),
        started_at_ms=started_at_ms,
    )


def spawn_first_turn(
    session_id: str,
    skill_name: str,
    topic: str,
    project_name: str,
) -> asyncio.Task:
    return _spawn_with_inflight(
        session_id,
        lambda state: run_skill_streamer(
            session_id,
            skill_name,
            topic,
            project_name,
            state,
        ),
    )


# ---------------------------------------------------------------------------
# 重启续跑：恢复 producer + spawn 助手
# ---------------------------------------------------------------------------


async def run_recovery_streamer(
    session_id: str,
    run_id: str,
    state: _TurnState,
) -> None:
    """「无 live 流、只 poll」的 producer——重启续跑专用。

    与 run_streamer 共用 recovery.recover_run + 同一套 finally
    （_broadcast_turn_end + auto-continue）。DONE 时 recover_run 已落
    message/resources/state；FAILED/TIMEOUT 广播 error（不同 code）让前端停
    loading，并由 recover_run 保证不写误导性 session_state——下次 lazy heal
    重连再 poll 即可再现失败 / 多半已跑完转 DONE。
    """
    from src import metrics

    set_session(session_id)
    logger.info("[recover] recovery turn started session_id=%s run_id=%s", session_id, run_id)
    try:
        outcome = await recovery.recover_run(session_id, run_id, state)
        metrics.biz_turn_recovered(outcome.value)
        if outcome is recovery.RecoverOutcome.FAILED:
            _broadcast_error(
                session_id,
                "上一轮已在平台侧中断，请重新发送。",
                "recovery_failed",
            )
        elif outcome is recovery.RecoverOutcome.TIMEOUT:
            _broadcast_error(
                session_id,
                "暂未取回上一轮结果，请稍后重试。",
                "recovery_timeout",
            )
    except asyncio.CancelledError:
        logger.debug("recovery turn cancelled session_id=%s", session_id)
        raise
    except Exception as exc:
        logger.exception("recovery turn crashed session_id=%s", session_id)
        _broadcast_error(session_id, f"Recovery failed: {exc}", "recovery_crashed")
    finally:
        _unregister_inflight(session_id, state)
        # Broadcast ``done`` (carrying ``auto_continue``) BEFORE the spawn so the
        # frontend gets it in order — mirrors run_streamer's finally exactly.
        if _broadcast_turn_end(session_id, state):
            logger.info(
                "auto-continue (recovery) session_id=%s run_id=%s stage_id=%s",
                session_id,
                run_id,
                state.final_state.stage_id,  # type: ignore[union-attr]
            )
            spawn_continued_turn(session_id, run_id, "继续", started_at_ms=state.started_at_ms)


def spawn_recovery_turn(session_id: str, run_id: str) -> asyncio.Task:
    """启动 reconcile 与 /stream lazy heal 的共用入口：同步 register inflight
    （互斥锁，挡住并发 POST /messages 起第二个 producer）+ schedule 恢复 producer。"""
    return _spawn_with_inflight(
        session_id,
        lambda state: run_recovery_streamer(session_id, run_id, state),
    )


async def reconcile_orphaned_turns() -> None:
    """启动时扫描重启遗留的孤儿 turn，逐个 poll 续跑。

    后台非阻塞跑（lifespan 用 create_task 起，不 await，不拖慢 /ready）。
    list_unfinished_runs 宽口径粗筛 → recovery.is_orphaned_inflight 精筛掉
    gate 暂停 / 等用户的会话 → 每个孤儿 spawn_recovery_turn。Semaphore 限并发，
    await 持槽到该恢复结束（真正限同时打平台的 poll 数，而非仅限瞬时 spawn）。
    """
    rows = await list_unfinished_runs()
    orphans = [s for s in rows if recovery.is_orphaned_inflight(s)]
    logger.info(
        "[reconcile] startup scan orphans_found=%d total_unfinished=%d",
        len(orphans),
        len(rows),
    )
    if not orphans:
        return
    sem = asyncio.Semaphore(_RECONCILE_CONCURRENCY)

    async def _recover_one(session: ConversationSession) -> None:
        async with sem:
            # inflight 注册即互斥锁：并发 POST /messages 抢先起了 producer 就跳过。
            # check 与 spawn 间无 await，单 tick 内原子。
            if get_inflight(session.id) is not None:
                logger.debug("[reconcile] skip live session_id=%s", session.id)
                return
            # is_orphaned_inflight 已排除 platform_session_id 为 None 的会话（pre-bind 孤儿
            # 不可 poll），到这里理论必非空。用显式守卫而非 assert 收窄类型——assert 在
            # python -O 下会被剥掉（S101），守卫则在任何模式下都防御性跳过。
            run_id = session.platform_session_id
            if run_id is None:
                logger.warning("[reconcile] skip pre-bind orphan session_id=%s", session.id)
                return
            task = spawn_recovery_turn(session.id, run_id)
            try:
                await asyncio.wait_for(task, timeout=None)  # 持槽到恢复结束，真正限并发
            except Exception:
                logger.exception("[reconcile] recover failed session_id=%s", session.id)

    await asyncio.gather(*(_recover_one(s) for s in orphans), return_exceptions=True)
    logger.info("[reconcile] startup scan done")
