"""HTTP API end-to-end: drive the whole datavibe workflow via real endpoints.

Walks the production code path that a Business Backend integration would hit:

    POST /api/v1/projects/datavibe/conversations/datavibe/start   (open conversation)
    POST /api/v1/sessions/{id}/chat                               (drive each gate)
    GET  /api/v1/sessions/{id}/resources                          (list outputs)
    GET  /api/v1/sessions/{id}/resources/{rid}                    (download report)

Underneath each call, the platform runs the full Claude SDK + skill chain:
- workspace provisioning, CSIP marker → session_state
- Stage 3 web hypothesis → ``mcp__online__search`` → upstream provider
- Stage 3.5 knowledge query → ``ysinsight-knowledge-qa`` → YS KB
- Stage 6 final report → ``final_report.md`` + ``output/report.html`` on disk
- Resource registry serves the file via ``GET /resources/{rid}``

Skipped by default. Run with::

    pytest tests/integration/test_datavibe_api_full_flow.py -m integration
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


pytestmark = pytest.mark.integration

log = logging.getLogger("test.datavibe.api")


# ---------------------------------------------------------------------------
# Workflow constants
# ---------------------------------------------------------------------------

PROJECT = "datavibe"
SKILL = "datavibe"

START_ENDPOINT = f"/api/v1/projects/{PROJECT}/conversations/{SKILL}/start"

# Pre-answer all six Stage-1 clarifying questions in one shot so Stage 1
# emits Gate 1 on the first turn instead of pinging back six times.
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

def _feedback_for(state: dict) -> str:
    """Pick the next user reply based on the workflow state from the API."""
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
    """Skip if creds missing; avoids implicit network errors deep inside SDK."""
    missing = [v for v in _REQUIRED_ENV if not os.environ.get(v)]
    if missing or not _have_anthropic_credentials():
        pytest.skip(
            "missing credentials for datavibe API e2e: "
            f"{missing or 'ANTHROPIC_AUTH_TOKEN/ANTHROPIC_API_KEY'}"
        )


# ---------------------------------------------------------------------------
# Test
# ---------------------------------------------------------------------------

def test_datavibe_full_flow_via_http_api():
    """Open conversation → drive gates → download final report — all via HTTP.

    Pass criteria:
    - ``POST /start`` returns 200 with a ``session_id`` and a parsed ``session_state``
      pointing at Stage 1 (proves CSIP wiring + project resolution + workspace
      provisioning all work over HTTP).
    - ``POST /chat`` advances the workflow on every turn; total ≤ MAX_TURNS.
    - Final response has ``done=true``, ``stage_id="final_report"``,
      ``status="completed"``.
    - ``GET /sessions/{id}/resources`` returns at least one ``.md`` resource
      (per the skill's mandatory drop-to-disk rule).
    - ``GET /sessions/{id}/resources/{rid}`` actually streams the bytes back —
      the registry → file → HTTP response chain is intact.
    - Downloaded markdown contains topic-relevant content.
    """
    # Import here so the env is fully loaded before app import (which imports
    # ``mcp_servers.online_search`` and reads ``DASHSCOPE_API_KEY`` at module load).
    from fastapi.testclient import TestClient

    from api.app import app

    log.info("=== datavibe API e2e: starting ===")

    # Auth: when ``API_AUTH_TOKEN`` is set the app installs
    # ``BearerTokenMiddleware`` which 401s anything missing the header.
    # When unset, middleware is bypassed and headers don't matter.
    auth_token = os.environ.get("API_AUTH_TOKEN", "").strip()
    auth_headers = {"Authorization": f"Bearer {auth_token}"} if auth_token else {}

    with TestClient(app) as client:
        if auth_headers:
            # Sanity: missing-header request must 401 — proves auth wired.
            probe = client.post(START_ENDPOINT, json={"topic": "ping"})
            assert probe.status_code == 401, (
                f"API_AUTH_TOKEN set but request without header returned "
                f"{probe.status_code}; auth middleware not installed?"
            )

        # ---- POST /start ----
        resp = client.post(
            START_ENDPOINT,
            json={"topic": INITIAL_BRIEFING},
            headers=auth_headers,
        )
        assert resp.status_code == 200, (
            f"POST /start returned {resp.status_code}: {resp.text[:1000]}"
        )
        body = resp.json()
        session_id = body["session_id"]
        state = body["session_state"]
        _log_turn(0, body)

        assert session_id, "API did not return a session_id"
        assert state["status"] != "unstructured", (
            f"turn 0 produced no parseable CSIP marker.\nstate: {state}\n"
            f"message:\n{body.get('message', '')[:1500]}"
        )
        assert state["stage_id"] == "requirement_clarification", (
            f"turn 0 should land on Stage 1, got {state['stage_id']!r}.\nstate: {state}"
        )

        # ---- POST /chat loop until done ----
        turns_taken = 1
        last_body = body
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
            resp = client.post(
                f"/api/v1/sessions/{session_id}/chat",
                json={"feedback": feedback},
                headers=auth_headers,
            )
            assert resp.status_code == 200, (
                f"POST /chat turn {turn} returned {resp.status_code}: {resp.text[:1000]}"
            )
            last_body = resp.json()
            state = last_body["session_state"]
            _log_turn(turn, last_body)
            turns_taken = turn + 1
        else:
            pytest.fail(
                f"workflow did not complete within {MAX_TURNS} turns.\n"
                f"last state: {state}\n"
                f"last message:\n{(last_body.get('message') or '')[:1500]}"
            )

        # ---- Final assertions on /chat body ----
        assert state["status"] == "completed", (
            f"final status was {state['status']!r}, expected 'completed'.\nstate: {state}"
        )
        assert state["stage_id"] == "final_report", (
            f"completed at unexpected stage {state['stage_id']!r}"
        )
        assert last_body["done"] is True

        # ---- GET /sessions/{id}/resources ----
        resp = client.get(
            f"/api/v1/sessions/{session_id}/resources",
            headers=auth_headers,
        )
        assert resp.status_code == 200, f"resources list HTTP {resp.status_code}: {resp.text}"
        resources = resp.json()["resources"]
        assert resources, "no resources registered after workflow completion"
        log.info("[resources] %d items: %s", len(resources), [r.get("filename") for r in resources])

        md_resource = next(
            (r for r in resources if (r.get("filename") or "").lower().endswith(".md")),
            None,
        )
        assert md_resource is not None, (
            f"no markdown resource registered — skill must produce final_report.md "
            f"per the drop-to-disk rule. resources: {resources}"
        )

        # ---- GET /sessions/{id}/resources/{rid} ----
        rid = md_resource["resource_id"]
        resp = client.get(
            f"/api/v1/sessions/{session_id}/resources/{rid}",
            headers=auth_headers,
        )
        assert resp.status_code == 200, (
            f"resource download HTTP {resp.status_code}: {resp.text[:500]}"
        )
        # Markdown should serve as text/markdown.
        assert "markdown" in resp.headers.get("content-type", "").lower() or \
               resp.headers.get("content-type", "").startswith("text/"), (
            f"unexpected content-type for .md resource: {resp.headers.get('content-type')!r}"
        )

        body_text = resp.text
        assert len(body_text) >= 200, (
            f"downloaded report suspiciously short ({len(body_text)} chars).\n"
            f"first 500 chars:\n{body_text[:500]}"
        )
        # Topic-relevance: report must mention the research subject.
        keywords = ("北京", "二手房", "海淀", "朝阳", "购房", "楼市")
        matched = [k for k in keywords if k in body_text]
        assert matched, (
            f"downloaded report contains no topic keyword from {keywords!r}.\n"
            f"first 1500 chars:\n{body_text[:1500]}"
        )

        # ---- Sanity on the summarised /chat message ----
        message = (last_body.get("message") or "").strip()
        assert message, "final /chat message was empty"
        # Critically: the platform's clean-summary layer must NOT leak paths.
        assert "/Users/" not in message, (
            f"absolute path leaked into clean message:\n{message[:1500]}"
        )
        assert "results/" not in message
        assert "resource://" not in message

        log.info(
            "=== datavibe API e2e: completed in %d turns, %d resources, "
            "%d-byte report ===",
            turns_taken, len(resources), len(body_text),
        )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _log_turn(turn: int, body: dict) -> None:
    state = body.get("session_state") or {}
    msg_preview = (body.get("message") or "")[:120].replace("\n", " ")
    log.info(
        "[turn %d] done=%s status=%s stage=%s gate=%s msg=%r",
        turn,
        body.get("done"),
        state.get("status"),
        state.get("stage_id"),
        state.get("gate_id"),
        msg_preview,
    )
