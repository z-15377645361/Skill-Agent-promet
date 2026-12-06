"""Whitelist-based detector for long-running tool invocations.

Some tools the LLM calls (KB queries, deep web fetches) block for minutes.
The default streaming model hides ToolUseBlock from the wire — operators
inspect the audit log — which leaves end users staring at a generic
"调用工具" placeholder with no idea what's actually happening.

This module surfaces a structured ``tool_progress`` event for the
**specific** known-slow tools we want to give live feedback for, with the
input scrubbed through the platform sanitizer so file paths / tokens don't
leak. Unknown / fast tools return ``None`` and stay hidden as before.

Event shape (forwarded by datavibe-backend / consumed by the SPA):

    {
      "kind": "kb_query" | "web_fetch",
      "label": "<short, sanitized, ≤80 chars>",
      "tool_use_id": "<ToolUseBlock.id, used to pair with done event>",
    }

The corresponding ``tool_progress_done`` event carries just
``{"tool_use_id": ..., "ok": bool}`` so the frontend can stop the timer.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from security import sanitize_text

# ---------------------------------------------------------------------------
# Hard cap on label length — protects the wire from accidentally shipping
# multi-KB tool inputs (LLMs sometimes paste long context into ``--question``).
# ---------------------------------------------------------------------------
_LABEL_MAX_CHARS = 80


def _truncate(text: str, limit: int = _LABEL_MAX_CHARS) -> str:
    text = text.strip().replace("\n", " ")
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def _safe_url_summary(url: str) -> str:
    """Render a URL as ``host/path`` (no query, no fragment, no userinfo)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return "网页"
    host = parts.hostname or "网页"
    path = parts.path or ""
    if path == "/":
        path = ""
    return f"{host}{path}"


def summarize_tool(name: str, tool_input: Any) -> dict[str, str] | None:
    """Return a sanitized progress summary for known long-running tools.

    Returns ``None`` for tools we don't want surfaced (Read, TodoWrite,
    quick Bash commands like ``ls``). The returned dict is the
    ``data`` payload of a ``tool_progress`` event minus ``tool_use_id``
    (the caller fills that in from ``ToolUseBlock.id``).
    """
    if not isinstance(tool_input, dict):
        return None

    # --- WebFetch on arbitrary URLs ------------------------------------
    if name == "WebFetch":
        url = str(tool_input.get("url", ""))
        if not url:
            return None
        label = _truncate(sanitize_text(_safe_url_summary(url)))
        return {"kind": "web_fetch", "label": f"网页抓取：{label}"}

    # --- Online search MCP (mcp_servers/online_search.py) --------------
    # Long-running (typ. 5-30s; LLM-side summarisation by DashScope) so
    # surfacing a progress label avoids the "did it freeze?" feeling.
    if name == "mcp__online__search":
        query = str(tool_input.get("query", "")).strip()
        if not query:
            return {"kind": "online_search", "label": "联网搜索"}
        return {
            "kind": "online_search",
            "label": f"联网搜索：{_truncate(sanitize_text(query))}",
        }

    # --- Knowledge-base MCP (mcp_servers/knowledge_qa.py) --------------
    # Same UX rationale as online_search — KB calls are 1-5 min, the
    # client must see *something* happening. Reuses the legacy ``kb_query``
    # kind so SSE consumers built for the old Bash path keep working.
    if name == "mcp__knowledge_qa__ask":
        question = str(tool_input.get("question", "")).strip()
        if not question:
            return {"kind": "kb_query", "label": "知识库查询"}
        return {
            "kind": "kb_query",
            "label": f"知识库查询：{_truncate(sanitize_text(question))}",
        }

    # ``Skill`` deliberately omitted — load is fast (sub-second to ~1s)
    # and the ``skill`` input is the internal skill identifier
    # (``datavibe``, ``ysinsight-knowledge-qa``, …) which the
    # ``mcp_tool_name_leak`` policy in CLAUDE.md forbids surfacing to
    # end users. The audit log still captures the call.

    return None
