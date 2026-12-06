"""重启续跑：孤儿判定、recover_run outcome、reconcile、lazy heal。

All HTTP I/O is mocked; no network calls.
"""

from __future__ import annotations

import os

import pytest

from src import sessions
from src.models import ConversationSession, SessionState
from src.streaming.recovery import is_orphaned_inflight
from tests.conftest import TMP_DB_PATH


@pytest.fixture(autouse=True)
async def _init_db():
    """Reset the DB before each test (DB-backed tests below)."""
    if os.path.exists(TMP_DB_PATH):
        os.unlink(TMP_DB_PATH)
    await sessions.init_db()
    yield


# ---------------------------------------------------------------------------
# is_orphaned_inflight — 孤儿判定真值表
# ---------------------------------------------------------------------------


def _session(*, run_id: str | None = "run-1", state=None) -> ConversationSession:
    return ConversationSession(
        id="s1",
        user_id=1,
        title="t",
        topic="t",
        project_name="datavibe",
        skill_name="datavibe",
        platform_session_id=run_id,
        session_state=state,
    )


def test_orphan_true_when_state_none_but_run_bound():
    # bind 了 run_id 但还没处理任何 state 帧就被打断 → 正在启动 → 孤儿
    assert is_orphaned_inflight(_session(state=None)) is True


def test_orphan_false_when_no_run_id():
    # 无 run_id 不可 poll（首轮 pre-bind 孤儿）→ 排除
    assert is_orphaned_inflight(_session(run_id=None, state=None)) is False


def test_orphan_false_when_final():
    st = SessionState(status="completed", is_final=True)
    assert is_orphaned_inflight(_session(state=st)) is False


def test_orphan_false_when_paused_at_gate():
    st = SessionState(status="in_progress", gate_id="g1", is_final=False)
    assert is_orphaned_inflight(_session(state=st)) is False


def test_orphan_false_when_awaiting_user():
    st = SessionState(status="in_progress", user_action_required="clarify", is_final=False)
    assert is_orphaned_inflight(_session(state=st)) is False


def test_orphan_true_when_in_progress_no_gate_no_user():
    st = SessionState(
        status="in_progress", gate_id=None, user_action_required="none", is_final=False
    )
    assert is_orphaned_inflight(_session(state=st)) is True


# ---------------------------------------------------------------------------
# list_unfinished_runs — 宽口径粗筛
# ---------------------------------------------------------------------------


async def test_list_unfinished_runs_picks_only_bound_nonfinal():
    # A: bound + 非 final → 命中
    a = await sessions.create_session(
        user_id=1, topic="a", project_name="datavibe", skill_name="datavibe"
    )
    await sessions.update_session(a.id, platform_session_id="run-a")
    # B: bound + final → 不命中
    b = await sessions.create_session(
        user_id=1, topic="b", project_name="datavibe", skill_name="datavibe"
    )
    await sessions.update_session(
        b.id,
        platform_session_id="run-b",
        session_state=SessionState(status="completed", is_final=True),
    )
    # C: 未 bind run_id → 不命中
    await sessions.create_session(
        user_id=1, topic="c", project_name="datavibe", skill_name="datavibe"
    )

    rows = await sessions.list_unfinished_runs()
    ids = {r.id for r in rows}
    assert a.id in ids
    assert b.id not in ids


# ---------------------------------------------------------------------------
# run_recovery_streamer / spawn_recovery_turn
# ---------------------------------------------------------------------------

import asyncio  # noqa: E402
from unittest.mock import patch  # noqa: E402

from src import agent, pubsub, streaming  # noqa: E402
from src.streaming import recovery  # noqa: E402


async def _drain(queue, until_event, timeout=2.0):
    out = []
    while True:
        ev = await asyncio.wait_for(queue.get(), timeout=timeout)
        out.append(ev)
        if ev.get("event") == until_event:
            return out


async def test_recovery_streamer_persists_message_on_done():
    s = await sessions.create_session(
        user_id=1, topic="t", project_name="datavibe", skill_name="datavibe"
    )
    await sessions.update_session(s.id, platform_session_id="run-x")

    async def fake_poll_run(run_id):
        return {
            "status": "done",
            "message": "recovered answer",
            "turn_seq": 1,
            "session_state": {"status": "completed", "is_final": True},
        }

    async def fake_get_run_resources(run_id):
        return {"resources": []}

    queue = pubsub.subscribe(s.id)
    try:
        with (
            patch.object(agent, "poll_run", fake_poll_run),
            patch.object(agent, "get_run_resources", fake_get_run_resources),
            patch.object(recovery, "_RECOVERY_POLL_INTERVAL_S", 0.01),
        ):
            task = streaming.spawn_recovery_turn(s.id, "run-x")
            received = await _drain(queue, until_event="done")
            assert await task is None
    finally:
        pubsub.unsubscribe(s.id, queue)

    names = [e["event"] for e in received]
    assert "error" not in names
    assert "message" in names
    msgs = await sessions.get_messages(s.id)
    assert [m.content for m in msgs if m.role == "assistant"] == ["recovered answer"]


async def test_recovery_streamer_broadcasts_error_on_failed():
    s = await sessions.create_session(
        user_id=1, topic="t", project_name="datavibe", skill_name="datavibe"
    )
    await sessions.update_session(s.id, platform_session_id="run-y")

    async def fake_poll_run(run_id):
        return {"status": "error", "message": None, "error": "boom"}

    queue = pubsub.subscribe(s.id)
    try:
        with (
            patch.object(agent, "poll_run", fake_poll_run),
            patch.object(recovery, "_RECOVERY_POLL_INTERVAL_S", 0.01),
        ):
            task = streaming.spawn_recovery_turn(s.id, "run-y")
            received = await _drain(queue, until_event="error")
            assert await task is None
    finally:
        pubsub.unsubscribe(s.id, queue)

    assert any(e["event"] == "error" for e in received)
    # session_state 未被改成误导终态（保持原值 None）
    refreshed = await sessions.get_session(s.id)
    assert refreshed.session_state is None


# ---------------------------------------------------------------------------
# reconcile_orphaned_turns — 启动扫描
# ---------------------------------------------------------------------------

from src.streaming import producers  # noqa: E402
from src.streaming.state import (  # noqa: E402
    _register_inflight,
    _TurnState,
    _unregister_inflight,
    get_inflight,
)


def _fake_spawn(spawned):
    def _spawn(session_id, run_id):
        spawned.append(session_id)

        async def _noop():
            return

        return asyncio.create_task(_noop())

    return _spawn


async def test_reconcile_recovers_orphan_skips_final_and_gate():
    # 孤儿：bound + in_progress 无 gate → 该恢复
    orphan = await sessions.create_session(
        user_id=1, topic="o", project_name="datavibe", skill_name="datavibe"
    )
    await sessions.update_session(
        orphan.id,
        platform_session_id="run-o",
        session_state=SessionState(status="in_progress", is_final=False),
    )
    # gate 暂停：不该碰
    gated = await sessions.create_session(
        user_id=1, topic="g", project_name="datavibe", skill_name="datavibe"
    )
    await sessions.update_session(
        gated.id,
        platform_session_id="run-g",
        session_state=SessionState(status="in_progress", gate_id="g1", is_final=False),
    )

    spawned = []
    with patch.object(producers, "spawn_recovery_turn", _fake_spawn(spawned)):
        await streaming.reconcile_orphaned_turns()

    assert orphan.id in spawned
    assert gated.id not in spawned


async def test_reconcile_skips_session_with_live_inflight():
    o = await sessions.create_session(
        user_id=1, topic="o", project_name="datavibe", skill_name="datavibe"
    )
    await sessions.update_session(
        o.id,
        platform_session_id="run-o",
        session_state=SessionState(status="in_progress", is_final=False),
    )
    state = _TurnState()
    _register_inflight(o.id, state)  # 模拟已有 live turn
    spawned = []
    try:
        with patch.object(producers, "spawn_recovery_turn", _fake_spawn(spawned)):
            await streaming.reconcile_orphaned_turns()
    finally:
        _unregister_inflight(o.id, state)
    assert o.id not in spawned  # inflight 锁挡住重复 spawn


# ---------------------------------------------------------------------------
# /stream lazy heal
# ---------------------------------------------------------------------------

import httpx  # noqa: E402
from colab_sso.core.oauth2 import OAuth2AccessToken  # noqa: E402
from httpx import ASGITransport  # noqa: E402

from src import auth, main  # noqa: E402
from src.api import stream as api_stream  # noqa: E402


def _fake_user() -> OAuth2AccessToken:
    return OAuth2AccessToken(tenant_id=1, user_id=1, exp=2_000_000_000, scopes=[], expires_in=3600)


async def test_stream_connect_triggers_lazy_heal_for_orphan():
    main.app.dependency_overrides[auth.current_user] = _fake_user
    s = await sessions.create_session(
        user_id=1, topic="t", project_name="datavibe", skill_name="datavibe"
    )
    await sessions.update_session(
        s.id,
        platform_session_id="run-h",
        session_state=SessionState(status="in_progress", is_final=False),
    )

    spawned = []

    def fake_spawn(session_id, run_id):
        spawned.append((session_id, run_id))
        state = _TurnState()
        _register_inflight(session_id, state)  # 模拟真 spawn 注册 inflight
        # 广播一个 done 让 SSE 循环干净退出
        pubsub.broadcast(session_id, pubsub.sse_event("done", {"done": True}))

        async def _noop():
            return

        return asyncio.create_task(_noop())

    try:
        with patch.object(api_stream, "spawn_recovery_turn", fake_spawn):
            transport = ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
                async with c.stream("GET", f"/api/sessions/{s.id}/stream") as resp:
                    assert resp.status_code == 200
                    body = ""
                    async for chunk in resp.aiter_text():
                        body += chunk
        assert spawned == [(s.id, "run-h")]
        assert "event: session_state" in body
    finally:
        main.app.dependency_overrides.pop(auth.current_user, None)
        cur = get_inflight(s.id)
        if cur is not None:
            _unregister_inflight(s.id, cur)


async def test_stream_connect_no_lazy_heal_when_not_orphan():
    """Final / gate-paused 会话连 /stream 不触发恢复。"""
    main.app.dependency_overrides[auth.current_user] = _fake_user
    s = await sessions.create_session(
        user_id=1, topic="t", project_name="datavibe", skill_name="datavibe"
    )
    await sessions.update_session(
        s.id,
        platform_session_id="run-f",
        session_state=SessionState(status="completed", is_final=True),
    )

    spawned = []

    def fake_spawn(session_id, run_id):
        spawned.append(session_id)

        async def _noop():
            return

        return asyncio.create_task(_noop())

    # 连上后广播 done 让 SSE 循环干净退出（避免 break 中途把服务端挂在 queue.get）。
    async def emit_done():
        await asyncio.sleep(0.05)
        pubsub.broadcast(s.id, pubsub.sse_event("done", {"done": True}))

    try:
        with patch.object(api_stream, "spawn_recovery_turn", fake_spawn):
            done_task = asyncio.create_task(emit_done())
            transport = ASGITransport(app=main.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
                async with c.stream("GET", f"/api/sessions/{s.id}/stream") as resp:
                    body = ""
                    async for chunk in resp.aiter_text():
                        body += chunk
            assert await done_task is None
        assert spawned == []  # 非孤儿 → 不触发恢复
    finally:
        main.app.dependency_overrides.pop(auth.current_user, None)


# ---------------------------------------------------------------------------
# /stream connect-replay 对账帧 turn_idle
# ---------------------------------------------------------------------------


async def test_stream_connect_emits_turn_idle_when_no_inflight():
    """无 in-flight producer 时 connect-replay 必须补发 turn_idle，且在 session_state 之后。

    gate 等待会话（is_final=False）断线期间错过 done 帧，客户端 loading 闩锁
    只能靠这帧解除——session_state 重放被前端有意排除在终态信号之外。
    """
    main.app.dependency_overrides[auth.current_user] = _fake_user
    s = await sessions.create_session(
        user_id=1, topic="t", project_name="datavibe", skill_name="datavibe"
    )
    await sessions.update_session(
        s.id,
        platform_session_id="run-g",
        session_state=SessionState(status="waiting_for_confirmation", gate_id="g1", is_final=False),
    )

    async def emit_done():
        await asyncio.sleep(0.05)
        pubsub.broadcast(s.id, pubsub.sse_event("done", {"done": True}))

    try:
        done_task = asyncio.create_task(emit_done())
        transport = ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            async with c.stream("GET", f"/api/sessions/{s.id}/stream") as resp:
                assert resp.status_code == 200
                body = ""
                async for chunk in resp.aiter_text():
                    body += chunk
        assert await done_task is None
        assert "event: turn_idle" in body
        assert body.index("event: session_state") < body.index("event: turn_idle")
    finally:
        main.app.dependency_overrides.pop(auth.current_user, None)


async def test_stream_connect_no_turn_idle_when_inflight():
    """有 in-flight producer 时走 turn_resume 路径，绝不能发 turn_idle——
    否则正常 mid-turn 重连会把前端正在跑的 loading UI 误杀。"""
    main.app.dependency_overrides[auth.current_user] = _fake_user
    s = await sessions.create_session(
        user_id=1, topic="t", project_name="datavibe", skill_name="datavibe"
    )
    await sessions.update_session(
        s.id,
        platform_session_id="run-i",
        session_state=SessionState(status="in_progress", is_final=False),
    )
    state = _TurnState()
    _register_inflight(s.id, state)

    async def emit_done():
        await asyncio.sleep(0.05)
        pubsub.broadcast(s.id, pubsub.sse_event("done", {"done": True}))

    try:
        done_task = asyncio.create_task(emit_done())
        transport = ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            async with c.stream("GET", f"/api/sessions/{s.id}/stream") as resp:
                body = ""
                async for chunk in resp.aiter_text():
                    body += chunk
        assert await done_task is None
        assert "event: turn_resume" in body
        assert "event: turn_idle" not in body
    finally:
        main.app.dependency_overrides.pop(auth.current_user, None)
        _unregister_inflight(s.id, state)


# ---------------------------------------------------------------------------
# recover_run terminal 优化：idle / 404 立即收尾，不轮询到 180s
# ---------------------------------------------------------------------------

import httpx as _httpx  # noqa: E402

from src.streaming.recovery import RecoverOutcome, recover_run  # noqa: E402
from src.streaming.state import _TurnState as _TS  # noqa: E402


async def test_recover_run_idle_delivers_committed_state_without_polling_to_timeout():
    """平台 idle（无在途 turn）+ 已提交结果 → 立即 DONE，对账 message/state，poll 只调一次。"""
    s = await sessions.create_session(
        user_id=1, topic="t", project_name="datavibe", skill_name="datavibe"
    )
    await sessions.update_session(s.id, platform_session_id="run-idle")

    calls = {"n": 0}

    async def fake_poll_run(run_id):
        calls["n"] += 1
        return {
            "status": "idle",
            "message": "committed while we were down",
            "session_state": {
                "status": "in_progress",
                "gate_id": "gate_clarify",
                "is_final": False,
            },
        }

    async def fake_get_run_resources(run_id):
        return {"resources": []}

    with (
        patch.object(agent, "poll_run", fake_poll_run),
        patch.object(agent, "get_run_resources", fake_get_run_resources),
    ):
        outcome = await recover_run(s.id, "run-idle", _TS())

    assert outcome is RecoverOutcome.DONE
    assert calls["n"] == 1  # 没有一路轮询到超时
    msgs = await sessions.get_messages(s.id)
    assert [m.content for m in msgs if m.role == "assistant"] == ["committed while we were down"]
    refreshed = await sessions.get_session(s.id)
    assert refreshed.session_state.gate_id == "gate_clarify"  # 对账回真实状态


async def test_recover_run_404_is_terminal_failed_fast():
    """平台 404（run 已不存在）→ 立即 FAILED，不当作瞬时错误轮询到超时。"""
    s = await sessions.create_session(
        user_id=1, topic="t", project_name="datavibe", skill_name="datavibe"
    )
    await sessions.update_session(s.id, platform_session_id="run-gone")

    calls = {"n": 0}

    async def fake_poll_run(run_id):
        calls["n"] += 1
        raise _httpx.HTTPStatusError(
            "404", request=_httpx.Request("GET", "http://x"), response=_httpx.Response(404)
        )

    with patch.object(agent, "poll_run", fake_poll_run):
        outcome = await recover_run(s.id, "run-gone", _TS())

    assert outcome is RecoverOutcome.FAILED
    assert calls["n"] == 1  # 没有重试到超时


async def test_recover_run_twice_same_turn_seq_writes_message_once():
    """重复恢复同一 resumed turn（多触发点 / 多进程）→ UNIQUE(session_id, turn_seq)
    + ON CONFLICT DO NOTHING 让 assistant 消息只落一条，用户不会看到重复（migration v13）。"""
    s = await sessions.create_session(
        user_id=1, topic="t", project_name="datavibe", skill_name="datavibe"
    )
    await sessions.update_session(s.id, platform_session_id="run-dup")

    async def fake_poll_run(run_id):
        return {
            "status": "done",
            "message": "recovered answer",
            "turn_seq": 7,
            "session_state": {"status": "completed", "is_final": True},
        }

    async def fake_get_run_resources(run_id):
        return {"resources": []}

    with (
        patch.object(agent, "poll_run", fake_poll_run),
        patch.object(agent, "get_run_resources", fake_get_run_resources),
    ):
        out1 = await recover_run(s.id, "run-dup", _TS())
        out2 = await recover_run(s.id, "run-dup", _TS())  # 第二次恢复同一 turn

    assert out1 is RecoverOutcome.DONE and out2 is RecoverOutcome.DONE
    msgs = await sessions.get_messages(s.id)
    assert [m.content for m in msgs if m.role == "assistant"] == ["recovered answer"]
