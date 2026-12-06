"""End-to-end integration: Claude SDK → in-process MCP server → upstream web search.

The ``mcp__online__search`` server is mounted automatically by
``config.build_agent_options`` when ``DASHSCOPE_API_KEY`` is set. This test
verifies that Claude, given a query that requires current information,
actually invokes the tool and that real results flow back.

Skipped by default (heavy: needs Anthropic + DashScope credentials, ~1–3 min).
Run with::

    pytest tests/integration/test_online_search_e2e.py -m integration
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

ONLINE_TOOL_NAME = "mcp__online__search"

# Topic engineered to require web data — current-year sales figures the model
# cannot fabricate from training. Phrasing nudges Claude to use the tool.
SEARCH_TOPIC = (
    "请使用搜索工具搜索：2025 年中国新能源汽车销量数据，"
    "然后用一段话总结你搜到的内容。"
)

# Tolerant topic-tokens — at least one must appear in the synthesised reply.
TOPIC_TOKENS = ("新能源", "汽车", "销量", "比亚迪", "电动")

# Heaviest part of the round-trip is the DashScope call (10–30s) plus the SDK
# subprocess + Claude reply. Single turn should comfortably finish within 3 min.
RUN_TIMEOUT_SECONDS = 240


# ---------------------------------------------------------------------------
# Credential check (.env is loaded by tests/integration/conftest.py at collection)
# ---------------------------------------------------------------------------

_REQUIRED_ENV = (
    "DASHSCOPE_API_KEY",
    "ANTHROPIC_BASE_URL",
)


def _have_anthropic_credentials() -> bool:
    return bool(os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY"))


@pytest.fixture(scope="module", autouse=True)
def _require_credentials():
    missing = [v for v in _REQUIRED_ENV if not os.environ.get(v)]
    if missing or not _have_anthropic_credentials():
        pytest.skip(
            "missing credentials for online_search e2e test: "
            f"{missing or 'ANTHROPIC_AUTH_TOKEN/ANTHROPIC_API_KEY'}"
        )


# ---------------------------------------------------------------------------
# Test
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_sdk_dispatches_online_search_tool_and_returns_topical_data(tmp_path):
    """Verify Claude invokes the ``mcp__online__search`` tool and the result reaches the user.

    Pass criteria:
    - The MCP server is mounted (sanity gate; if absent, the SDK can't dispatch)
    - Claude actually calls ``mcp__online__search`` (proves tool routing)
    - Final assistant text is non-empty and topic-relevant (proves the search
      result flowed through Claude's synthesis step)
    """
    import asyncio

    from claude_agent_sdk import (
        AssistantMessage,
        ClaudeSDKClient,
        ResultMessage,
        TextBlock,
        ToolUseBlock,
    )

    from config import build_agent_options

    # Pass a project that has ``mcp_servers = ["online"]`` opted in via
    # metadata.toml — after the per-project MCP gating landed, env var
    # alone no longer mounts the server. ``agent-skill-demo`` is the
    # canonical project for this in repo metadata.
    options = build_agent_options(
        project_name="agent-skill-demo", cwd_override=str(tmp_path),
    )

    # Sanity gate: tool actually mounted on the SDK options.
    assert "online" in options.mcp_servers, (
        "online MCP server was not mounted — either DASHSCOPE_API_KEY is unset, "
        "or metadata.toml dropped 'online' from agent-skill-demo.mcp_servers. "
        "If env was loaded too late, mcp_servers.online_search captured an empty key "
        "at module import time. tests/integration/conftest.py must load .env at collection."
    )
    assert ONLINE_TOOL_NAME in (options.allowed_tools or []), (
        f"{ONLINE_TOOL_NAME!r} not in allowed_tools: {options.allowed_tools}"
    )

    client = ClaudeSDKClient(options=options)
    await client.connect()
    try:
        await client.query(SEARCH_TOPIC)

        tools_used: list[str] = []
        text_chunks: list[str] = []
        result_msg: ResultMessage | None = None

        async def _consume() -> None:
            nonlocal result_msg
            async for msg in client.receive_response():
                if isinstance(msg, AssistantMessage):
                    for block in msg.content:
                        if isinstance(block, ToolUseBlock):
                            tools_used.append(block.name)
                        elif isinstance(block, TextBlock):
                            text_chunks.append(block.text)
                elif isinstance(msg, ResultMessage):
                    result_msg = msg

        await asyncio.wait_for(_consume(), timeout=RUN_TIMEOUT_SECONDS)
    finally:
        await client.disconnect()

    # Tool dispatch — strongest signal that the MCP wiring works end-to-end.
    if ONLINE_TOOL_NAME not in tools_used:
        joined = "\n".join(text_chunks)[:1000]
        pytest.fail(
            f"Claude did not invoke {ONLINE_TOOL_NAME!r}.\n"
            f"tools observed: {tools_used}\n"
            f"reply text (first 1000 chars):\n{joined}"
        )

    # Claude finished the turn (got a ResultMessage).
    assert result_msg is not None, "no ResultMessage observed — turn did not complete"

    # Synthesised reply contains topic-relevant content.
    text = "\n".join(text_chunks).strip()
    assert text, "Claude produced no text output after the tool call"

    matched = [t for t in TOPIC_TOKENS if t in text]
    assert matched, (
        f"reply did not contain any topic token {TOPIC_TOKENS!r}.\n"
        f"text (first 1500 chars):\n{text[:1500]}"
    )

    assert len(text) >= 80, (
        f"reply suspiciously short ({len(text)} chars) — likely the tool result "
        f"was discarded.\ntext:\n{text}"
    )
