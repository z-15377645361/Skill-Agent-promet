"""In-process MCP server: ``mcp__online__search`` — platform online search facility.

Replaces Claude's native ``WebSearch`` when the platform is configured with an
upstream provider key. The current implementation uses Aliyun Bailian
(DashScope) ``qwen3.6-plus`` via the Responses API, with a Bing HTML RSS
fallback when the primary provider fails. The exposed MCP name stays vendor
neutral so the upstream can be swapped without touching skills.

Environment:
    DASHSCOPE_API_KEY    — required to enable. Bailian general API key (sk-xxx).
    ONLINE_SEARCH_DEBUG  — set to ``1`` / ``true`` to log request/response details.
"""

import asyncio
import json
import os
import re
import time
from html import unescape
from typing import Annotated, Any
from urllib.parse import quote

import httpx
from claude_agent_sdk import create_sdk_mcp_server, tool

# defusedxml, not stdlib ``xml.etree``: the parsed RSS comes from an external
# HTTP response (untrusted input). Drop-in for ``fromstring`` that disables
# DTD / entity expansion, closing the billion-laughs / quadratic-blowup DoS
# vector. (Classic XXE file-read/SSRF is already impossible on stdlib etree —
# expat doesn't resolve external entities — so this hardens the DoS class only.)
from defusedxml.ElementTree import fromstring as xml_fromstring

import _load_metrics
from _logging import current_session, get_logger
from _request_usage import record_online_search

from ._tool_result import error_result, text_result

logger = get_logger(__name__)

_DASHSCOPE_API_KEY = os.environ.get("DASHSCOPE_API_KEY", "")
_DASHSCOPE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/responses"
_BING_SEARCH_RSS_URL = "https://www.bing.com/search?format=rss&q={query}"

# A single search runs 40-90s (the upstream does 1-4 web searches + synthesis),
# so the provider/intermediary occasionally drops the long-lived connection
# (``RemoteProtocolError: Server disconnected``) or 5xx-es mid-stream. Without a
# retry a single blip surfaced to the model as a hard error and the user saw
# "网络搜索工具暂时不可用" (2026-05-26). One retry with a short backoff turns the
# common transient case into a non-event. A 4xx (bad key / quota) or a parse
# error is NOT transient and fails fast — retrying would only waste 40-90s.
_MAX_ATTEMPTS = 2
_RETRY_BACKOFF_S = 2.0
_DEBUG = os.environ.get("ONLINE_SEARCH_DEBUG", "").lower() in ("1", "true", "yes")
_SERVER_NAME = "online"

# Query count above which the model should offload to an Agent subagent instead
# of batching inline. Tracks ``TOOL_DISPATCH_MAX_BATCH`` (config.py): once a
# research fan-out exceeds what one batch comfortably holds, a subagent
# consolidates the queries and returns a single summary. Default 10; read at
# import so the tool-description string is stable per process.
_AGENT_THRESHOLD = int(os.environ.get("SEARCH_AGENT_THRESHOLD", "10"))
_TOOL_NAME = "search"

# Full tool name(s) the model sees (``mcp__<server>__<tool>``). Single source
# of truth consumed by ``config.allowed_tools`` (what's exposed) and the global
# output-redaction denylist (``security.register_mcp_tool_names``) so a new tool
# is auto-covered by both from one edit. See ``mcp_servers.ALL_MCP_TOOL_NAMES``.
TOOL_NAMES: tuple[str, ...] = (f"mcp__{_SERVER_NAME}__{_TOOL_NAME}",)
_TOOL_DESCRIPTION = (
    "Search the web and receive an LLM-synthesized answer with source URLs. "
    "Best for current Chinese-internet content, recent news, regulatory text, "
    "and technical references.\n"
    "\n"
    "RULES (violating these wastes a minute per call):\n"
    "1. Pose ONE focused query per call. The upstream model internally runs "
    "1–4 web searches to answer it, so a broad question bloats both latency "
    "and tokens. Bad: 'tell me everything about Beijing real estate'. "
    "Good: 'what was the residential inventory cycle in Beijing in 2025 Q1'.\n"
    "2. Each call takes 40–90 seconds. Batch independent queries by emitting "
    "multiple tool_use blocks in the SAME assistant message for parallel "
    "dispatch — wave-by-wave issuance multiplies wall-clock.\n"
    "3. Split topics only when they are genuinely independent. Same-entity "
    "drill-down ('tell me about X' → 'and feature Y of X') wastes a call; "
    "merge into one query.\n"
    f"4. For multi-step research that needs {_AGENT_THRESHOLD}+ queries with shared context, "
    "spawn an Agent subagent (subagent_type=Explore) instead — it consolidates "
    "the queries internally and returns a single summary, freeing this "
    "conversation's context."
)


def _extract_search_result(data: dict[str, Any]) -> str:
    """Parse Responses API output into a single text result.

    Extracts:
    - web_search_call sources (URLs searched)
    - final message text
    """
    output = data.get("output", [])
    if not output:
        return "Error: No output from search service."

    parts: list[str] = []
    sources: list[str] = []
    answer = ""

    for item in output:
        item_type = item.get("type")
        if item_type == "web_search_call" and item.get("status") == "completed":
            action = item.get("action", {})
            query = action.get("query", "")
            for src in action.get("sources", []):
                url = src.get("url", "")
                if url:
                    sources.append(url)
            if _DEBUG and sources:
                logger.debug(
                    "[online-search] SEARCH | query=%r | sources=%d",
                    query,
                    len(sources),
                )
        elif item_type == "message":
            for block in item.get("content", []):
                if block.get("type") == "output_text":
                    answer = block.get("text", "")

    if answer:
        parts.append(answer)
    else:
        parts.append("No search results found.")

    if sources:
        parts.append("\n\n--- Sources ---")
        for i, url in enumerate(sources, 1):
            parts.append(f"{i}. {url}")

    return "\n".join(parts)


def _strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text)
    text = unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _extract_bing_results(html_text: str, limit: int = 5) -> list[dict[str, str]]:
    results: list[dict[str, str]] = []
    pattern = re.compile(
        r'<li class="b_algo".*?<h2[^>]*>\s*<a[^>]*href="(?P<url>[^"]+)"[^>]*>(?P<title>.*?)</a>\s*</h2>(?P<body>.*?)</li>',
        re.DOTALL,
    )
    for match in pattern.finditer(html_text):
        title = _strip_html(match.group("title"))
        url = unescape(match.group("url"))
        body = match.group("body")
        snippet_match = re.search(r"<p[^>]*>(?P<snippet>.*?)</p>", body, re.DOTALL)
        snippet = _strip_html(snippet_match.group("snippet")) if snippet_match else ""
        if not title or not url:
            continue
        results.append({"title": title, "url": url, "snippet": snippet})
        if len(results) >= limit:
            break
    return results


async def _fallback_html_search(query: str) -> str:
    url = _BING_SEARCH_RSS_URL.format(query=quote(query))
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36"
        )
    }
    start = time.monotonic()
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        resp = await client.get(url, headers=headers)
        resp.raise_for_status()
        root = xml_fromstring(resp.text)

    results: list[dict[str, str]] = []
    for item in root.findall("./channel/item")[:5]:
        title = (item.findtext("title") or "").strip()
        result_url = (item.findtext("link") or "").strip()
        snippet = (item.findtext("description") or "").strip()
        if not title or not result_url:
            continue
        results.append({"title": title, "url": result_url, "snippet": snippet})

    # No-token search path. Log every fallback hit so operators can see
    # exactly which traffic bypassed DashScope — both for traffic accounting
    # ("how often does primary fail?") and for sanity-checking that any
    # downstream quality drop correlates with this branch.
    duration_ms = (time.monotonic() - start) * 1000
    logger.info(
        "[online-search-fallback] provider=bing results=%d duration_ms=%.0f query=%r",
        len(results),
        duration_ms,
        query,
    )

    if not results:
        return "Error: search fallback returned no parseable results."

    lines = ["Fallback web search results:"]
    for i, item in enumerate(results, 1):
        lines.append(f"{i}. {item['title']}")
        lines.append(f"   URL: {item['url']}")
        if item["snippet"]:
            lines.append(f"   Snippet: {item['snippet']}")
    return "\n".join(lines)


async def _post_responses(payload: dict[str, Any]) -> dict[str, Any]:
    """One POST to the DashScope Responses API. Raises ``httpx`` errors.

    Isolated from ``_call_online_search`` so the retry loop there can be
    exercised in tests by monkeypatching this single seam.
    """
    async with httpx.AsyncClient(timeout=180.0) as client:
        resp = await client.post(
            _DASHSCOPE_URL,
            headers={
                "Authorization": f"Bearer {_DASHSCOPE_API_KEY}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
        resp.raise_for_status()
        return resp.json()


async def _provider_failure(query: str, detail: str) -> str:
    """Terminal handling after retries are exhausted (or a non-retryable error).

    Falls back to Bing HTML search when ``ONLINE_SEARCH_BING_FALLBACK`` is on,
    else returns a user-safe error string. ``detail`` is the tail after
    "search provider " (e.g. ``HTTP 502: ...`` / ``failed (ReadTimeout): ...``).
    """
    if os.environ.get("ONLINE_SEARCH_BING_FALLBACK", "false").lower() in (
        "true",
        "1",
        "yes",
    ):
        logger.warning(
            "[online-search] primary provider %s, falling back to Bing HTML search",
            detail,
        )
        return await _fallback_html_search(query)
    logger.warning(
        "[online-search] primary provider %s (Bing fallback disabled)",
        detail,
    )
    return f"Error: search provider {detail}"


async def _call_online_search(query: str) -> str:
    """Call DashScope Responses API with web_search tool (one transient retry)."""
    if not _DASHSCOPE_API_KEY:
        return "Error: DASHSCOPE_API_KEY not configured."

    payload = {
        "model": "qwen3.6-plus",
        "input": query,
        "tools": [{"type": "web_search"}],
    }

    if _DEBUG:
        logger.debug(
            "[online-search] REQUEST | url=%s | model=%s | query=%r",
            _DASHSCOPE_URL,
            payload["model"],
            query,
        )
        logger.debug(
            "[online-search] REQUEST BODY | %s",
            json.dumps(payload, ensure_ascii=False, indent=2),
        )

    start = time.monotonic()
    data: dict[str, Any] = {}
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        try:
            data = await _post_responses(payload)
            break
        except httpx.HTTPStatusError as exc:
            # Surface the actual provider error body — `str(HTTPStatusError)` is
            # often empty when the API returns a structured JSON error (Aliyun
            # DashScope's `{"code":"InvalidApiKey",...}` is the canonical case).
            try:
                err_detail = exc.response.text[:500]
            except Exception:
                err_detail = repr(exc)
            status = exc.response.status_code
            # 5xx is an upstream/proxy hiccup (retryable); 4xx (bad key, quota)
            # is a hard error — retrying just wastes a 40-90s round-trip.
            if status >= 500 and attempt < _MAX_ATTEMPTS:
                logger.warning(
                    "[online-search] HTTP %s (attempt %d/%d), retrying in %.0fs: %s",
                    status,
                    attempt,
                    _MAX_ATTEMPTS,
                    _RETRY_BACKOFF_S,
                    err_detail,
                )
                await asyncio.sleep(_RETRY_BACKOFF_S)
                continue
            return await _provider_failure(query, f"HTTP {status}: {err_detail}")
        except httpx.TransportError as exc:
            # Connection-level faults: RemoteProtocolError (server disconnected),
            # ReadTimeout, ConnectError, etc. — the transient class worth a retry.
            if attempt < _MAX_ATTEMPTS:
                logger.warning(
                    "[online-search] %s (attempt %d/%d), retrying in %.0fs: %s",
                    type(exc).__name__,
                    attempt,
                    _MAX_ATTEMPTS,
                    _RETRY_BACKOFF_S,
                    exc,
                )
                await asyncio.sleep(_RETRY_BACKOFF_S)
                continue
            return await _provider_failure(
                query, f"failed ({type(exc).__name__}): {exc}"
            )
        except Exception as exc:
            # Non-transient (JSON parse, unexpected) — fail fast, no retry.
            return await _provider_failure(
                query, f"failed ({type(exc).__name__}): {exc}"
            )

    duration_ms = (time.monotonic() - start) * 1000

    # Always-on per-call summary so operators can see online-search activity
    # at default INFO level. Token fields mirror DashScope's ``usage`` shape
    # (``input_tokens`` / ``output_tokens`` / ``total_tokens``);
    # ``search_count`` comes from ``usage.x_tools.web_search.count`` and is
    # the canonical signal for how many web round-trips a single tool call
    # triggered. ``x_tools`` is dumped raw so any future Qwen tool fields
    # (web_extractor, code_interpreter, …) get logged without code change.
    usage = data.get("usage") or {}
    x_tools = usage.get("x_tools") or {}
    search_count = (x_tools.get("web_search") or {}).get("count", 0)
    logger.info(
        "[online-search-usage] model=%s input=%s output=%s total=%s search_count=%s duration_ms=%.0f x_tools=%s",
        data.get("model", "?"),
        usage.get("input_tokens"),
        usage.get("output_tokens"),
        usage.get("total_tokens"),
        search_count,
        duration_ms,
        json.dumps(x_tools, ensure_ascii=False) if x_tools else "null",
    )
    record_online_search(usage.get("total_tokens") or 0)

    if _DEBUG:
        logger.debug(
            "[online-search] RESPONSE | status=200 | duration_ms=%.0f",
            duration_ms,
        )
        usage = data.get("usage", {})
        model = data.get("model", "?")
        output_len = len(data.get("output", []))
        logger.debug(
            "[online-search] RESPONSE META | model=%s | output_items=%d",
            model,
            output_len,
        )
        if usage:
            logger.debug(
                "[online-search] RESPONSE USAGE | input=%s | output=%s | total=%s",
                usage.get("input_tokens", "?"),
                usage.get("output_tokens", "?"),
                usage.get("total_tokens", "?"),
            )
            x_tools = usage.get("x_tools", {})
            if x_tools:
                logger.debug(
                    "[online-search] RESPONSE TOOL USAGE | %s",
                    json.dumps(x_tools, ensure_ascii=False),
                )
        # Log output item types
        for item in data.get("output", []):
            item_type = item.get("type", "?")
            if item_type == "web_search_call":
                action = item.get("action", {})
                q = action.get("query", "?")
                src_count = len(action.get("sources", []))
                logger.debug(
                    "[online-search] OUTPUT web_search_call | query=%r | sources=%d",
                    q,
                    src_count,
                )
            elif item_type == "message":
                text_len = sum(
                    len(b.get("text", ""))
                    for b in item.get("content", [])
                    if b.get("type") == "output_text"
                )
                logger.debug(
                    "[online-search] OUTPUT message | text_len=%d",
                    text_len,
                )
            else:
                logger.debug("[online-search] OUTPUT %s", item_type)
        # Full raw response (truncated)
        raw = json.dumps(data, ensure_ascii=False)
        if len(raw) > 4000:
            raw = raw[:4000] + " ... [truncated]"
        logger.debug("[online-search] RESPONSE RAW | %s", raw)

    return _extract_search_result(data)


@tool(
    _TOOL_NAME,
    _TOOL_DESCRIPTION,
    # Per-parameter ``Annotated[type, "description"]`` is the
    # claude-agent-sdk 0.1.52+ replacement for the hand-written JSON Schema
    # dict. The decorator builds the same schema at registration time but
    # keeps the description next to the type so they can't drift apart
    # across edits.
    {"query": Annotated[str, "Search query in natural language. Be specific."]},
)
async def search(args: dict[str, Any]) -> dict[str, Any]:
    """Execute a web search; returns plain text answer + sources."""
    query = args.get("query", "")
    if not query:
        return error_result("Error: query is required.")

    if _DEBUG:
        logger.debug("[online-search] TOOL CALL | query=%r", query)

    # Bracket the network call so the search concurrency gauge pairs enter/exit
    # on every path. Skill comes from the request's session contextvar.
    skill = _load_metrics.skill_for(current_session())
    with _load_metrics.search_scope(skill):
        result = await _call_online_search(query)

    if _DEBUG:
        logger.debug(
            "[online-search] TOOL RESULT | length=%d | preview=%r",
            len(result),
            result[:200],
        )

    if result.startswith("Error:"):
        return error_result(result)
    return text_result(result)


def build_online_search_server() -> Any:
    """Create the SDK MCP server (vendor-neutral name ``online``).

    Returns None when no upstream provider key is configured — the runtime
    then falls back to whatever native search the SDK exposes.
    """
    if not _DASHSCOPE_API_KEY:
        return None
    return create_sdk_mcp_server(name=_SERVER_NAME, tools=[search])
