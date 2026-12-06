"""Tests for the tool_progress detector + the SSE emission path.

Pin: KB queries and WebFetch calls block 1-5 minutes; the wire must
surface a structured ``tool_progress`` event with a sanitized label so
the SPA can render a live progress row.
"""

from __future__ import annotations

import pytest

from src.api.chat.tool_progress import summarize_tool

# ---------------------------------------------------------------------------
# mcp__knowledge_qa__ask  (replaces the legacy Bash → knowledge_qa.py path)
# ---------------------------------------------------------------------------

def test_summarize_kb_query_extracts_question():
    out = summarize_tool("mcp__knowledge_qa__ask", {
        "question": "海淀学区房在价格下行时的真实购买决策",
        "database": "北京房地产社媒库",
    })
    assert out is not None
    assert out["kind"] == "kb_query"
    assert "海淀学区房" in out["label"]
    assert out["label"].startswith("知识库查询：")


def test_summarize_kb_query_truncates_long_question():
    long_q = "想要分析的问题非常之长" * 30  # 270+ chars
    out = summarize_tool("mcp__knowledge_qa__ask", {
        "question": long_q,
        "database": "通用社媒库",
    })
    assert out is not None
    assert len(out["label"]) <= 90
    assert out["label"].endswith("…")


def test_summarize_kb_query_empty_question_falls_back_to_generic():
    """Missing/empty ``question`` arg — surface a generic label so the user
    knows the KB tool ran (e.g. when LLM only passed ``database``)."""
    out = summarize_tool("mcp__knowledge_qa__ask", {"database": "X"})
    assert out is not None
    assert out["kind"] == "kb_query"
    assert out["label"] == "知识库查询"


def test_summarize_kb_list_databases_returns_none():
    """``list_databases`` is fast (one HTTP GET); no progress label needed."""
    assert summarize_tool("mcp__knowledge_qa__list_databases", {}) is None


# ---------------------------------------------------------------------------
# mcp__online__search
# ---------------------------------------------------------------------------

def test_summarize_online_search_extracts_query():
    out = summarize_tool("mcp__online__search", {
        "query": "北京二手房 海淀 2025 价格走势",
    })
    assert out is not None
    assert out["kind"] == "online_search"
    assert "北京二手房" in out["label"]
    assert out["label"].startswith("联网搜索：")


def test_summarize_online_search_empty_query_falls_back_to_generic():
    out = summarize_tool("mcp__online__search", {})
    assert out is not None
    assert out["kind"] == "online_search"
    assert out["label"] == "联网搜索"


def test_summarize_bash_returns_none():
    """Bash no longer has a kb_query special case — every Bash call is hidden
    from progress (terminal noise → tool_progress is for long-running tools
    with clear semantics, which Bash isn't anymore)."""
    out = summarize_tool("Bash", {"command": "ls -la /tmp"})
    assert out is None
    out = summarize_tool("Bash", {"command": "python3 foo.py --question 'hello'"})
    assert out is None


# ---------------------------------------------------------------------------
# WebFetch
# ---------------------------------------------------------------------------

def test_summarize_webfetch_uses_safe_host_path():
    out = summarize_tool("WebFetch", {"url": "https://example.com/api/v1/data?token=secret"})
    assert out is not None
    assert out["kind"] == "web_fetch"
    # Query string with the secret must NOT appear in the label.
    assert "secret" not in out["label"]
    assert "token" not in out["label"]
    assert "example.com" in out["label"]


def test_summarize_webfetch_drops_userinfo():
    """``http://user:pass@host`` — credentials must not survive."""
    out = summarize_tool("WebFetch", {"url": "https://user:pass@example.com/page"})
    assert out is not None
    assert "user" not in out["label"]
    assert "pass" not in out["label"]
    assert "example.com" in out["label"]


def test_summarize_webfetch_no_url_returns_none():
    out = summarize_tool("WebFetch", {})
    assert out is None


# ---------------------------------------------------------------------------
# Skill
# ---------------------------------------------------------------------------

def test_summarize_skill_is_suppressed():
    """``Skill`` invocations must never surface a progress label.

    The ``skill`` input carries the internal skill identifier
    (``datavibe``, ``ysinsight-knowledge-qa``, …) which the
    ``mcp_tool_name_leak`` policy in CLAUDE.md forbids surfacing to end
    users — even via the otherwise sanitized tool_progress channel.
    """
    assert summarize_tool("Skill", {"skill": "ysinsight-knowledge-qa"}) is None
    assert summarize_tool("Skill", {"skill": "datavibe"}) is None
    assert summarize_tool("Skill", {}) is None


# ---------------------------------------------------------------------------
# Unknown / fast tools
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "name, tool_input",
    [
        ("Read", {"file_path": "/etc/hosts"}),  # MUST stay hidden — leaks paths
        ("Edit", {"file_path": "x", "old_string": "a", "new_string": "b"}),
        ("Write", {"file_path": "/tmp/x", "content": "..."}),
        ("TodoWrite", {"todos": []}),
        ("Grep", {"pattern": "TODO"}),
    ],
)
def test_summarize_quiet_tools_return_none(name, tool_input):
    """Anything not on the whitelist must return None — the streaming
    path then drops the event back to silence (just the phase rotator)."""
    assert summarize_tool(name, tool_input) is None


# ---------------------------------------------------------------------------
# Defensive: bad inputs
# ---------------------------------------------------------------------------

def test_summarize_non_dict_input_returns_none():
    """LLM might pass a malformed input dict (rare, but the SDK doesn't
    promise dict at the type level). Must not raise."""
    assert summarize_tool("Bash", "not a dict") is None  # type: ignore[arg-type]
    assert summarize_tool("Bash", None) is None  # type: ignore[arg-type]


