"""HTTP API end-to-end (async control plane): drive the whole datavibe workflow
via the platform's async endpoints (``/execute`` + ``/sessions/{id}`` polling +
``/continue``).

Mirrors ``test_datavibe_api_full_flow.py`` but exercises the async surface that
a Business Backend would use when it wants to hand off long-running work to
the platform and poll for progress instead of blocking on the HTTP request:

    POST /api/v1/projects/datavibe/conversations/datavibe/execute   →  202 + session_id
    GET  /api/v1/sessions/{id}                                      →  poll turn_status
    POST /api/v1/sessions/{id}/continue                             →  202, drive next gate
    GET  /api/v1/sessions/{id}/resources                            →  list outputs
    GET  /api/v1/sessions/{id}/resources/{rid}                      →  download report

Underneath each call the platform runs the same Claude SDK + skill chain as
the sync flow; only the control plane differs.

Skipped by default. Run with::

    pytest tests/integration/test_datavibe_api_async_full_flow.py -m integration

Run sync + async concurrently (each ~25 min)::

    uv run pytest tests/integration/test_datavibe_api_full_flow.py -m integration &
    uv run pytest tests/integration/test_datavibe_api_async_full_flow.py -m integration &
    wait
"""

from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


pytestmark = pytest.mark.integration

log = logging.getLogger("test.datavibe.async")


# ---------------------------------------------------------------------------
# Workflow constants — identical to sync test for parity
# ---------------------------------------------------------------------------

PROJECT = "datavibe"
SKILL = "datavibe"

EXECUTE_ENDPOINT = f"/api/v1/projects/{PROJECT}/conversations/{SKILL}/execute"

INITIAL_BRIEFING = """\
请按 datavibe 工作流为我做一个完整的桌面研究，所有需求信息已就绪：

研究目标：分析 2024 年下半年至 2025 年上半年北京二手房市场用户行为与情绪信号
决策目的：辅助投资决策（是否在该时间窗口进入北京海淀/朝阳两个区的二手房市场）
判断对象：北京海淀、朝阳两个区的二手房交易行为与购房者情绪
范围：仅限北京市海淀区与朝阳区两个区域
时间窗口：2024-07 至 2025-05
核心考察维度：挂牌价/成交价走势、库存量、购房者情绪、典型决策场景
可用数据源层：YS 内部社媒库（北京房地产社媒库）+ 公开网络
期望交付形式：完整桌面研究 HTML 报告 + Markdown 全文落盘

所有澄清信息已经在上方提供，请直接产出 Stage 1 的需求摘要并进入 Gate 1 等待我确认。"""


MAX_TURNS = 20

# Total wait budget for a single async task to reach a terminal state. datavibe
# turns are heavy (Stage 3.5 KB queries serially can hit ~10–14 min); 25 min
# matches the per-turn timeout in config.py (1200 s) plus headroom.
PER_TURN_POLL_BUDGET_SECONDS = 1500
POLL_INTERVAL_SECONDS = 5


def _feedback_for(state: dict) -> str:
    """Same gate-driving logic as the sync test."""
    gate_id = state.get("gate_id")
    status = state.get("status")

    if gate_id == "gate_knowledge_fallback":
        return "A"
    if status == "waiting_for_confirmation":
        return "确认，进入下一阶段"
    if status == "waiting_for_choice":
        return "选 A"
    if status == "waiting_for_input":
        return "信息已经足够，请按当前理解直接推进，不需要再问澄清问题"
    if status == "blocked":
        return "请用现有数据继续推进，跳过受阻的部分"
    return "继续"


# ---------------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------------

_REQUIRED_ENV = (
    "ANTHROPIC_BASE_URL",
    "DASHSCOPE_API_KEY",
    "YSINSIGHT_KNOWLEDGE_QA_URL",
    "YSINSIGHT_KNOWLEDGE_QA_TOKEN",
)


def _have_anthropic_credentials() -> bool:
    return bool(os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY"))


@pytest.fixture(scope="module", autouse=True)
def _require_credentials():
    missing = [v for v in _REQUIRED_ENV if not os.environ.get(v)]
    if missing or not _have_anthropic_credentials():
        pytest.skip(
            "missing credentials for datavibe async API e2e: "
            f"{missing or 'ANTHROPIC_AUTH_TOKEN/ANTHROPIC_API_KEY'}"
        )


# ---------------------------------------------------------------------------
# Polling helper — wait until the async task reaches a terminal state.
# ---------------------------------------------------------------------------

def _poll_until_terminal(client, session_id: str, headers: dict) -> dict:
    """Block until ``turn_status`` flips to done/error/cancelled.

    Returns the FULL response body of the final ``GET /sessions/{id}`` (so the
    caller has access to ``async_result``, ``turn_error``, and any metadata).
    Fails the test if the task errors, gets cancelled, or exceeds the budget.
    """
    deadline = time.monotonic() + PER_TURN_POLL_BUDGET_SECONDS
    last_status: str | None = None
    poll_count = 0
    while time.monotonic() < deadline:
        resp = client.get(f"/api/v1/sessions/{session_id}", headers=headers)
        if resp.status_code != 200:
            pytest.fail(
                f"GET /sessions/{session_id} returned {resp.status_code}: "
                f"{resp.text[:500]}"
            )
        body = resp.json()
        status = body.get("turn_status")
        if status != last_status:
            log.info(
                "[poll #%d] turn_status %s → %s",
                poll_count, last_status, status,
            )
            last_status = status
        poll_count += 1

        if status == "done":
            return body
        if status == "error":
            pytest.fail(
                f"async task ended in error: {body.get('turn_error')!r}\n"
                f"full body: {body}"
            )
        if status == "cancelled":
            pytest.fail(f"async task was cancelled: {body.get('turn_error')!r}")

        time.sleep(POLL_INTERVAL_SECONDS)

    pytest.fail(
        f"async task did not reach terminal state within "
        f"{PER_TURN_POLL_BUDGET_SECONDS}s. last status: {last_status!r}"
    )
    raise AssertionError("unreachable")  # appease type checker; pytest.fail raises


def _result_from_async_body(async_body: dict) -> dict:
    """Extract the platform's chat result dict from a polling response."""
    result = async_body.get("async_result")
    if result is None:
        pytest.fail(f"done body had no async_result: {async_body}")
        raise AssertionError("unreachable")
    return result


# ---------------------------------------------------------------------------
# Test
# ---------------------------------------------------------------------------

def test_datavibe_full_flow_via_async_http_api():
    """Drive the same workflow over the async endpoints; verify identical outcome.

    Pass criteria mirror the sync test, plus async-specific contracts:
    - ``POST /execute`` returns 202 with ``session_id`` and ``status="queued"``.
    - ``GET /sessions/{id}`` polling progresses through queued → running → done
      and the final ``async_result`` carries the same shape as a sync ``/chat``
      response (session_state, done, message, …).
    - ``POST /continue`` returns 202 between turns and re-queues the task.
    - On final completion, ``GET /resources`` lists artifacts and they download
      via ``GET /resources/{rid}``.
    """
    from fastapi.testclient import TestClient

    from api.app import app

    log.info("=== datavibe ASYNC API e2e: starting ===")

    # Auth: when ``API_AUTH_TOKEN`` is set the app installs
    # ``BearerTokenMiddleware`` which 401s anything missing the header.
    # When unset, middleware is bypassed and headers don't matter.
    auth_token = os.environ.get("API_AUTH_TOKEN", "").strip()
    auth_headers = {"Authorization": f"Bearer {auth_token}"} if auth_token else {}

    with TestClient(app) as client:
        if auth_headers:
            # Sanity: missing-header request must 401 — proves auth wired.
            probe = client.post(EXECUTE_ENDPOINT, json={"topic": "ping"})
            assert probe.status_code == 401, (
                f"API_AUTH_TOKEN set but request without header returned "
                f"{probe.status_code}; auth middleware not installed?"
            )

        # ---- POST /execute ----
        resp = client.post(
            EXECUTE_ENDPOINT,
            json={"topic": INITIAL_BRIEFING},
            headers=auth_headers,
        )
        assert resp.status_code == 202, (
            f"POST /execute returned {resp.status_code}: {resp.text[:1000]}"
        )
        body = resp.json()
        session_id = body["session_id"]
        assert body["status"] == "queued", (
            f"initial async status should be 'queued', got {body['status']!r}"
        )
        assert session_id, "execute response missing session_id"
        log.info("[execute] session_id=%s queued", session_id)

        # ---- Poll until first turn done ----
        async_body = _poll_until_terminal(client, session_id, auth_headers)
        result = _result_from_async_body(async_body)
        state = result["session_state"]
        _log_turn(0, result)

        assert state["status"] != "unstructured", (
            f"turn 0 produced no parseable CSIP marker.\nstate: {state}\n"
            f"message:\n{result.get('message', '')[:1500]}"
        )
        assert state["stage_id"] == "requirement_clarification", (
            f"turn 0 should land on Stage 1, got {state['stage_id']!r}.\nstate: {state}"
        )

        # ---- POST /continue + poll loop until done=true ----
        turns_taken = 1
        last_result = result
        for turn in range(1, MAX_TURNS):
            if state["status"] == "completed":
                break

            feedback = _feedback_for(state)
            log.info(
                "[turn %d] state=%s/%s gate=%s feedback=%r",
                turn,
                state.get("status"),
                state.get("stage_id"),
                state.get("gate_id"),
                feedback,
            )
            # Queue the continuation.
            cont_resp = client.post(
                f"/api/v1/sessions/{session_id}/continue",
                json={"feedback": feedback},
                headers=auth_headers,
            )
            assert cont_resp.status_code == 202, (
                f"POST /continue turn {turn} returned {cont_resp.status_code}: "
                f"{cont_resp.text[:500]}"
            )
            cont_body = cont_resp.json()
            assert cont_body["status"] == "queued", (
                f"continue should re-queue task, got {cont_body['status']!r}"
            )

            # Poll until this turn completes.
            async_body = _poll_until_terminal(client, session_id, auth_headers)
            last_result = _result_from_async_body(async_body)
            state = last_result["session_state"]
            _log_turn(turn, last_result)
            turns_taken = turn + 1
        else:
            pytest.fail(
                f"workflow did not complete within {MAX_TURNS} turns.\n"
                f"last state: {state}\n"
                f"last message:\n{(last_result.get('message') or '')[:1500]}"
            )

        # ---- Final assertions on terminal /chat-shaped result ----
        assert state["status"] == "completed", (
            f"final status was {state['status']!r}, expected 'completed'.\nstate: {state}"
        )
        assert state["stage_id"] == "final_report", (
            f"completed at unexpected stage {state['stage_id']!r}"
        )
        assert last_result["done"] is True

        # ---- Resources ----
        resp = client.get(
            f"/api/v1/sessions/{session_id}/resources", headers=auth_headers,
        )
        assert resp.status_code == 200, (
            f"resources list HTTP {resp.status_code}: {resp.text[:500]}"
        )
        resources = resp.json()["resources"]
        assert resources, "no resources registered after async workflow completion"
        log.info(
            "[resources] %d items: %s",
            len(resources), [r.get("filename") for r in resources],
        )

        md_resource = next(
            (r for r in resources if (r.get("filename") or "").lower().endswith(".md")),
            None,
        )
        assert md_resource is not None, (
            f"no markdown resource registered — datavibe must produce final_report.md "
            f"per the drop-to-disk rule. resources: {resources}"
        )

        # ---- Download ----
        rid = md_resource["resource_id"]
        resp = client.get(
            f"/api/v1/sessions/{session_id}/resources/{rid}", headers=auth_headers,
        )
        assert resp.status_code == 200, (
            f"resource download HTTP {resp.status_code}: {resp.text[:500]}"
        )
        body_text = resp.text
        assert len(body_text) >= 200, (
            f"downloaded report suspiciously short ({len(body_text)} chars).\n"
            f"first 500 chars:\n{body_text[:500]}"
        )
        keywords = ("北京", "二手房", "海淀", "朝阳", "购房", "楼市")
        matched = [k for k in keywords if k in body_text]
        assert matched, (
            f"downloaded report contains no topic keyword from {keywords!r}.\n"
            f"first 1500 chars:\n{body_text[:1500]}"
        )

        # ---- Path-leak guard on the summarised message ----
        message = (last_result.get("message") or "").strip()
        if message:
            assert "/Users/" not in message, (
                f"absolute path leaked into clean message:\n{message[:1500]}"
            )
            assert "results/" not in message
            assert "resource://" not in message

        log.info(
            "=== datavibe ASYNC API e2e: completed in %d turns, %d resources, "
            "%d-byte report ===",
            turns_taken, len(resources), len(body_text),
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _log_turn(turn: int, result: dict) -> None:
    state = result.get("session_state") or {}
    msg_preview = (result.get("message") or "")[:120].replace("\n", " ")
    log.info(
        "[turn %d] done=%s status=%s stage=%s gate=%s msg=%r",
        turn,
        result.get("done"),
        state.get("status"),
        state.get("stage_id"),
        state.get("gate_id"),
        msg_preview,
    )
