"""Schema-registration unit test for the platform online-search MCP tool.

The integration test in ``tests/integration/test_online_search_e2e.py`` covers
the live request path against DashScope; this file pins the *registration
contract* — the JSON Schema the SDK builds from ``@tool`` and presents to
Claude — so a refactor that moves the tool description or parameter signature
to a different SDK pattern can't silently change what Claude sees.

The schema must match what we documented as the API contract for skill
authors in ``docs/03.skill-execution-protocol.md`` §7.1.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest


@pytest.fixture
def online_search_module(monkeypatch):
    """Import the module with a fake API key so ``build_online_search_server``
    actually returns a server instance (the real module disables itself when
    the env is unset)."""
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test-fake-key-not-used")
    import importlib

    import mcp_servers.online_search as mod
    importlib.reload(mod)
    yield mod
    # Reset the module-level state so other tests don't see the fake key.
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    importlib.reload(mod)


async def _list_tools(server_instance: Any) -> list[dict[str, Any]]:
    """Drive the MCP server's tools/list handler the same way the runtime does.

    Returns the ``tools`` array out of ``ServerResult`` — the wrapper that
    the lowlevel ``mcp.server.Server`` returns from a registered handler.
    Going through ``model_dump`` rather than attribute access because
    ``ServerResult`` is a ``RootModel``-style wrapper without direct
    ``.tools`` access.
    """
    from mcp.types import ListToolsRequest
    handler = server_instance.request_handlers[ListToolsRequest]
    result = await handler(ListToolsRequest(method="tools/list"))
    return result.model_dump().get("tools", [])


def test_search_tool_registers_with_expected_name_and_description(online_search_module):
    """Pin the tool name and description — these are what Claude reads when
    deciding *whether* to call the tool. A regression here can silently
    redirect web-search traffic to native WebSearch (lower-quality for
    Chinese content per the description's promise) or strip the dispatch
    rules that keep multi-query workloads from running wave-by-wave."""
    tools = asyncio.run(_list_tools(online_search_module.build_online_search_server()["instance"]))
    assert len(tools) == 1
    t = tools[0]
    assert t["name"] == "search"
    desc = t["description"]
    # Positioning claims — guard against future "one-liner" gutting.
    assert "Chinese-internet" in desc
    # Cost anchor — without this the model can't reason about wall-clock cost
    # of issuing N searches and won't bother batching.
    assert "40–90 seconds" in desc
    # Batch rule — the key behavioural directive at this tool's callsite,
    # complementing the system-prompt-level _TOOL_DISPATCH_POLICY.
    assert "same assistant message" in desc.lower() or "SAME assistant message" in desc


def test_search_tool_input_schema_matches_contract(online_search_module):
    """Pin the JSON Schema the @tool decorator builds from
    ``Annotated[str, "..."]``. Skill authors and the platform API contract
    documented in ``docs/03.skill-execution-protocol.md`` depend on:

    - One required ``query`` parameter
    - String type
    - The exact human-readable description that nudges the model toward
      well-formed natural-language queries (vendor-neutral phrasing —
      switching upstream provider must not require a query-format change)
    """
    tools = asyncio.run(_list_tools(online_search_module.build_online_search_server()["instance"]))
    schema = tools[0]["inputSchema"]
    assert schema["type"] == "object"
    assert schema["required"] == ["query"]
    assert schema["properties"]["query"]["type"] == "string"
    assert "natural language" in schema["properties"]["query"]["description"]
    assert "Be specific" in schema["properties"]["query"]["description"]


def test_search_returns_error_payload_on_missing_query(online_search_module):
    """When Claude calls the tool without ``query`` (or with empty string),
    return a clean error payload instead of crashing the in-process MCP
    server. Pin the error shape because skills may surface it to the user."""
    tool_obj = online_search_module.search
    result = asyncio.run(tool_obj.handler({}))
    assert result.get("is_error") is True
    text = result["content"][0]["text"]
    assert "query is required" in text


def test_build_online_search_server_returns_none_without_key(monkeypatch):
    """The platform's offline mode (no DASHSCOPE_API_KEY) is the test
    fixture default; ensure the server factory returns ``None`` so
    ``config.build_agent_options()`` falls back to native WebSearch."""
    monkeypatch.delenv("DASHSCOPE_API_KEY", raising=False)
    import importlib

    import mcp_servers.online_search as mod
    importlib.reload(mod)
    try:
        assert mod.build_online_search_server() is None
    finally:
        importlib.reload(mod)


# --- transient-failure retry (2026-05-26: "网络搜索工具暂时不可用") --------------
#
# A single DashScope disconnect used to surface as a hard error. One retry on
# transient faults turns it into a non-event; 4xx / parse errors fail fast.

_OK_RESPONSE = {
    "output": [{"type": "message", "content": [{"type": "output_text", "text": "answer ok"}]}],
    "usage": {"total_tokens": 10},
}


def _patch_fast_sleep(online_search_module, monkeypatch):
    """No real backoff in tests."""
    async def _no_sleep(_s):
        return None
    monkeypatch.setattr(online_search_module.asyncio, "sleep", _no_sleep)


def test_retries_once_on_remote_protocol_error_then_succeeds(online_search_module, monkeypatch):
    """The canonical live failure (server disconnected mid-request) must be
    retried, and a success on the second attempt returns the real answer."""
    import httpx
    _patch_fast_sleep(online_search_module, monkeypatch)
    calls = {"n": 0}

    async def flaky_post(payload):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.RemoteProtocolError("Server disconnected without sending a response.")
        return _OK_RESPONSE

    monkeypatch.setattr(online_search_module, "_post_responses", flaky_post)
    out = asyncio.run(online_search_module._call_online_search("q"))
    assert calls["n"] == 2
    assert "answer ok" in out
    assert not out.startswith("Error:")


def test_transient_error_exhausts_retries_then_returns_error(online_search_module, monkeypatch):
    """Two consecutive transient failures (no Bing fallback) end in a clean
    error string, not an exception — and stop after _MAX_ATTEMPTS."""
    import httpx
    _patch_fast_sleep(online_search_module, monkeypatch)
    monkeypatch.delenv("ONLINE_SEARCH_BING_FALLBACK", raising=False)
    calls = {"n": 0}

    async def always_drop(payload):
        calls["n"] += 1
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(online_search_module, "_post_responses", always_drop)
    out = asyncio.run(online_search_module._call_online_search("q"))
    assert calls["n"] == online_search_module._MAX_ATTEMPTS
    assert out.startswith("Error: search provider failed (ReadTimeout)")


def test_4xx_fails_fast_without_retry(online_search_module, monkeypatch):
    """A bad key / quota (HTTP 4xx) is not transient — retrying just wastes a
    40-90s round-trip, so it must NOT retry."""
    import httpx
    _patch_fast_sleep(online_search_module, monkeypatch)
    monkeypatch.delenv("ONLINE_SEARCH_BING_FALLBACK", raising=False)
    calls = {"n": 0}

    async def bad_key(payload):
        calls["n"] += 1
        req = httpx.Request("POST", "https://example.invalid")
        resp = httpx.Response(401, text='{"code":"InvalidApiKey"}', request=req)
        raise httpx.HTTPStatusError("401", request=req, response=resp)

    monkeypatch.setattr(online_search_module, "_post_responses", bad_key)
    out = asyncio.run(online_search_module._call_online_search("q"))
    assert calls["n"] == 1  # no retry
    assert out.startswith("Error: search provider HTTP 401")


def test_5xx_is_retried(online_search_module, monkeypatch):
    """A 5xx is an upstream/proxy hiccup — retry once, then succeed."""
    import httpx
    _patch_fast_sleep(online_search_module, monkeypatch)
    calls = {"n": 0}

    async def flaky_5xx(payload):
        calls["n"] += 1
        if calls["n"] == 1:
            req = httpx.Request("POST", "https://example.invalid")
            resp = httpx.Response(502, text="bad gateway", request=req)
            raise httpx.HTTPStatusError("502", request=req, response=resp)
        return _OK_RESPONSE

    monkeypatch.setattr(online_search_module, "_post_responses", flaky_5xx)
    out = asyncio.run(online_search_module._call_online_search("q"))
    assert calls["n"] == 2
    assert "answer ok" in out
