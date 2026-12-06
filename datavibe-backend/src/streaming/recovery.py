"""恢复一个平台 run：流断 / 自重启后，平台把 turn auto-resume 成 batch；
轮询到终态后把结果（message + resources + session_state）对账回本地。

纯机制，不 import producers——单向依赖 producers → recovery，避免循环。
三个触发点（流断 except、启动 reconcile、/stream lazy heal）共用本模块。
"""

from __future__ import annotations

import asyncio
import enum
import logging

import httpx

from src import agent, pubsub
from src.models import ConversationSession, SessionState
from src.results import schedule_capture
from src.sessions import add_message, update_session_state
from src.streaming.state import _TurnState
from src.urls import resource_download_url

logger = logging.getLogger("datavibe.streaming")

# 平台重启 mid-turn 的恢复调参（从 producers.py 平移，值不变）。当平台 SSE 断开
# （部署 / 重启），平台把 turn auto-resume 成 batch run；轮询到终态再把持久化结果
# 交付，而不是把这次 turn 失败给用户。
_RECOVERY_POLL_INTERVAL_S = 3.0
_RECOVERY_TIMEOUT_S = 180.0


class RecoverOutcome(enum.Enum):
    """recover_run 的三种终局。调用方据此决定广播什么（见 spec §6）。"""

    DONE = "done"  # 平台跑完 → 已落 message + resources + session_state
    FAILED = "failed"  # 平台明确 error/cancelled
    TIMEOUT = "timeout"  # 轮询窗口内未达终态


async def _broadcast_recovered_resources(session_id: str, run_id: str) -> None:
    """抓恢复 turn 的产物并广播（与 live ``warnings`` 路同形）。Best-effort。"""
    try:
        data = await agent.get_run_resources(run_id)
    except Exception as exc:
        logger.debug("[recover] resource fetch failed session_id=%s exc=%r", session_id, exc)
        return
    resources = (data or {}).get("resources") or []
    annotated = [
        {**r, "download_url": resource_download_url(session_id, r["resource_id"])}
        for r in resources
        if isinstance(r, dict) and r.get("resource_id")
    ]
    if annotated:
        pubsub.broadcast(
            session_id,
            pubsub.sse_event(
                "resources",
                {"resources": annotated},
            ),
        )


async def _apply_recovered_session_state(
    session_id: str,
    state: _TurnState,
    raw: dict | None,
) -> None:
    """从 poll 的 ``session_state`` 重水合 state.final_state + workflow_done 并持久化，
    使恢复的 auto-continue 决策（_should_auto_continue）与后续 refresh 都看到真实 stage。
    平台没给（老平台 / 无 marker）则 no-op。"""
    if not raw:
        return
    new_state = SessionState(
        **{
            k: raw[k]
            for k in (
                "stage_id",
                "stage_label",
                "gate_id",
                "gate_label",
                "status",
                "user_action_required",
                "is_final",
            )
            if raw.get(k) is not None
        }
    )
    state.final_state = new_state
    state.workflow_done = bool(new_state.is_final)
    await update_session_state(session_id, session_state=new_state)


async def recover_run(
    session_id: str,
    run_id: str,
    state: _TurnState,
) -> RecoverOutcome:
    """轮询平台直到 run 达终态，把结果对账回本地。

    DONE：落 message（去重——live 文本增量是临时的、从未持久化；这里把带稳定
    DB id 的最终 message 落且仅落一次，替换 in-flight 气泡，与正常 ``done`` handler
    一致，用户看不到重复）+ resources + session_state + schedule_capture。
    FAILED：平台明确 error/cancelled。
    TIMEOUT：窗口内未达终态。
    三种结果都不写误导性 session_state（仅 DONE 写平台给的真实 final state）。
    """
    deadline = asyncio.get_event_loop().time() + _RECOVERY_TIMEOUT_S
    logger.info(
        "[recover] polling for resume session_id=%s run_id=%s",
        session_id,
        run_id,
    )
    while asyncio.get_event_loop().time() < deadline:
        try:
            status = await agent.poll_run(run_id)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                # run 在平台侧已不存在（TTL 清理 / 从未落地）→ 无可恢复，立即 FAILED，
                # 不当作「平台仍在重启」一路轮询到超时。
                logger.warning(
                    "[recover] platform 404 run gone session_id=%s run_id=%s",
                    session_id,
                    run_id,
                )
                return RecoverOutcome.FAILED
            logger.debug("[recover] poll retry session_id=%s exc=%r", session_id, exc)
            await asyncio.sleep(_RECOVERY_POLL_INTERVAL_S)
            continue
        except Exception as exc:
            logger.debug("[recover] poll retry session_id=%s exc=%r", session_id, exc)
            await asyncio.sleep(_RECOVERY_POLL_INTERVAL_S)
            continue
        s = status.get("status")
        if s in ("done", "idle"):
            # done = 平台 turn 跑完；idle = 平台无在途 turn。被打断的真孤儿平台会标
            # interrupted_resumable / running（仍在下面的轮询桶里），所以 idle 真正含义
            # 是「没有还在跑 / 在 resume 的 turn 可等」：要么我们 down 的时候它已完成、平台
            # 把 turn_status 清了，要么是早已结束的陈旧孤儿。两种都该立即把平台已提交的
            # 结果（message / session_state / resources）对账过来收尾，不必轮询到超时——这
            # 同时修了「平台在停机窗口内跑完、turn_status 转 idle」会丢结果的缺口。无可提交
            # 内容时也照常 DONE 收尾（finally 据 final_state 发 done；state 仍 None →
            # auto_continue false）。
            await _apply_recovered_session_state(
                session_id,
                state,
                status.get("session_state"),
            )
            final_text = (
                status.get("message")
                or state.summary_text
                or "".join(state.accumulated_text).strip()
            )
            if final_text:
                # Pass turn_seq so re-recovery of the same resumed turn (more
                # than one trigger, or multi-worker) dedupes at the DB via
                # UNIQUE(session_id, turn_seq) instead of writing a twin row.
                msg = await add_message(
                    session_id,
                    "assistant",
                    final_text,
                    turn_seq=status.get("turn_seq"),
                )
                state.final_message_id = msg.id
                pubsub.broadcast(
                    session_id,
                    pubsub.sse_event(
                        "message",
                        {
                            "id": msg.id,
                            "role": "assistant",
                            "content": final_text,
                        },
                    ),
                )
            await _broadcast_recovered_resources(session_id, run_id)
            schedule_capture(session_id, run_id)
            logger.info(
                "[recover] recovered status=%s session_id=%s run_id=%s",
                s,
                session_id,
                run_id,
            )
            return RecoverOutcome.DONE
        if s in ("error", "cancelled"):
            logger.warning(
                "[recover] terminal=%s session_id=%s run_id=%s",
                s,
                session_id,
                run_id,
            )
            return RecoverOutcome.FAILED
        # queued / running / interrupted_resumable → 仍在恢复
        await asyncio.sleep(_RECOVERY_POLL_INTERVAL_S)
    logger.warning("[recover] timed out session_id=%s run_id=%s", session_id, run_id)
    return RecoverOutcome.TIMEOUT


def is_orphaned_inflight(session: ConversationSession) -> bool:
    """会话是否「被重启打断的、当时正在自动跑的」in-flight turn。

    必须排除「合法停在 gate / 等用户输入」的会话——它们 is_final=False 但
    不是孤儿，误恢复会白白轮询超时并干扰正常 gate 等待。gate/user 两项检查
    与 producers._should_auto_continue 同义（都指「无 gate、无 user-action 的
    in-progress turn」）。
    """
    if session.platform_session_id is None:
        return False  # 无 run_id 不可 poll（首轮 pre-bind 孤儿）
    st = session.session_state
    if st is None:
        return True  # bind 了 run_id 但还没处理 state 帧 → 正在启动
    if st.is_final:
        return False  # 已正常完成
    if st.gate_id is not None:
        return False  # 停在 gate → 合法暂停，绝不能碰
    # 命门函数：逐条带注释的守卫链比合并成单个 bool 表达式更可读，有意保留拆分写法。
    if st.user_action_required != "none":  # noqa: SIM103
        return False  # 等用户输入 → 合法暂停
    return True  # in_progress + 无 gate + 不等用户 = 孤儿
