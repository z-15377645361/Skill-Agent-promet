"""In-process MCP server: ``mcp__knowledge_qa__*`` — YS Knowledge Base proxy.

Replaces the legacy Bash-invoked ``knowledge_qa.py`` script with two
structured tools any skill can call. Both tools wrap the YS Knowledge Base
async API (``POST /api/v1/qa/async`` → poll ``GET /api/v1/jobs/{job_id}``)
and surface the result text + per-call usage at INFO level.

Environment:
    YSINSIGHT_KNOWLEDGE_QA_URL      — required base URL (e.g. https://kb.example.com)
    YSINSIGHT_KNOWLEDGE_QA_TOKEN    — required bearer token
    YSINSIGHT_KNOWLEDGE_QA_TIMEOUT  — optional, total seconds before giving up (default 600)
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Annotated, Any

import httpx
from claude_agent_sdk import create_sdk_mcp_server, tool

import _load_metrics
from _logging import current_session, get_logger
from _request_usage import record_knowledge_qa

from ._tool_result import error_result, text_result

logger = get_logger(__name__)

_BASE_URL = os.environ.get("YSINSIGHT_KNOWLEDGE_QA_URL", "").rstrip("/")
_AUTH_TOKEN = os.environ.get("YSINSIGHT_KNOWLEDGE_QA_TOKEN", "")
_TOTAL_TIMEOUT_S = int(os.environ.get("YSINSIGHT_KNOWLEDGE_QA_TIMEOUT", "600"))
_POLL_INTERVAL_S = int(os.environ.get("YSINSIGHT_KNOWLEDGE_QA_POLL_INTERVAL", "20"))
_PER_REQUEST_TIMEOUT_S = 60.0

# Advised ceiling on how many GENUINELY-INDEPENDENT KB topics the model fans out
# in one assistant message. This one directly loads the KB upstream, so it scales
# with backend headroom — raise it when the KB engine is idle. Default 8; read at
# import so the tool-description string the model sees is stable per process.
_MAX_PARALLEL = int(os.environ.get("KB_MAX_PARALLEL", "8"))

_SERVER_NAME = "knowledge_qa"
# Tool leaf names — referenced by the ``@tool`` decorators below and by
# ``TOOL_NAMES`` so the full ``mcp__<server>__<tool>`` list has one source.
_ASK_TOOL = "ask"
_LIST_TOOL = "list_databases"

# Full tool name(s) the model sees — see ``mcp_servers.ALL_MCP_TOOL_NAMES``.
TOOL_NAMES: tuple[str, ...] = (
    f"mcp__{_SERVER_NAME}__{_ASK_TOOL}",
    f"mcp__{_SERVER_NAME}__{_LIST_TOOL}",
)
_ASK_DESCRIPTION = (
    "Query the YS Knowledge Base (YS本地知识库 / 悦数知识库) with a complete, "
    "self-contained natural-language question.\n"
    "\n"
    "RULES (violating these wastes minutes and tokens):\n"
    "1. Use full sentences — never keywords or sentence fragments. "
    "Bad: 'API auth'. Good: 'How does this service authenticate requests?'\n"
    "2. MERGE related sub-questions into ONE call. Never fan out "
    "hypothesis × angle queries (e.g. 3 hypotheses × 4 angles = 12 calls is wrong; "
    "1 call with all 12 packed into the question is right). KB queries are "
    "slow (1–5 min) and each call costs separately.\n"
    "3. Split only when topics are GENUINELY unrelated, or a later question "
    f"depends on an earlier answer. Parallel ≤{_MAX_PARALLEL} independent topics OK; never "
    "parallelize same-topic variants.\n"
    "4. `database` is REQUIRED. If unsure which one to use, call "
    "`list_databases` once and pick the exact name. Do not guess."
)
_LIST_DESCRIPTION = (
    "List available YS Knowledge Base names. Call once at the start of a session "
    "to discover database identifiers before issuing `ask` queries."
)


def _headers() -> dict[str, str]:
    headers = {"Accept": "application/json"}
    if _AUTH_TOKEN:
        headers["Authorization"] = f"Bearer {_AUTH_TOKEN}"
    return headers


def _error(text: str) -> dict[str, Any]:
    return error_result(text)


def _text(text: str) -> dict[str, Any]:
    return text_result(text)


async def _submit_job(
    client: httpx.AsyncClient, question: str, database: str | None
) -> str:
    """POST a question, return the ``job_id`` for downstream polling."""
    resp = await client.post(
        f"{_BASE_URL}/api/v1/qa/async",
        headers={**_headers(), "Content-Type": "application/json"},
        json={"question": question, "database": database},
    )
    resp.raise_for_status()
    job_id = resp.json().get("job_id")
    if not job_id:
        raise RuntimeError("KB API returned no job_id")
    return str(job_id)


async def _poll_job(client: httpx.AsyncClient, job_id: str) -> dict[str, Any]:
    """Poll ``/jobs/{job_id}`` until completed/failed or total timeout hit."""
    deadline = time.monotonic() + _TOTAL_TIMEOUT_S
    poll_url = f"{_BASE_URL}/api/v1/jobs/{job_id}"
    while True:
        resp = await client.get(poll_url, headers=_headers())
        resp.raise_for_status()
        data = resp.json()
        status = data.get("status", "")
        if status == "completed":
            return data
        if status == "failed":
            raise RuntimeError(f"KB job failed: {data.get('error', 'unknown error')}")
        if time.monotonic() >= deadline:
            raise TimeoutError(
                f"KB job {job_id} did not complete within {_TOTAL_TIMEOUT_S}s"
            )
        await asyncio.sleep(_POLL_INTERVAL_S)


@tool(
    _ASK_TOOL,
    _ASK_DESCRIPTION,
    {
        "question": Annotated[
            str,
            "Full natural-language question. Use complete sentences, not keywords. "
            "Merge related sub-questions into one call.",
        ],
        "database": Annotated[
            str,
            "Knowledge base name (exact match). Use `list_databases` to discover.",
        ],
    },
)
async def ask(args: dict[str, Any]) -> dict[str, Any]:
    """Submit a question to the KB, poll until done, return the answer."""
    if not _BASE_URL or not _AUTH_TOKEN:
        return _error(
            "YSINSIGHT_KNOWLEDGE_QA_URL or YSINSIGHT_KNOWLEDGE_QA_TOKEN not configured."
        )
    question = (args.get("question") or "").strip()
    database = (args.get("database") or "").strip()
    if not question:
        return _error("question is required")
    if not database:
        return _error("database is required; call list_databases if unsure")

    # Bracket the whole network + processing span so the KB concurrency gauge
    # decrements on every return path (errors included). Skill comes from the
    # request's session contextvar, set at the runner entry.
    skill = _load_metrics.skill_for(current_session())
    with _load_metrics.kb_scope(skill):
        start = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=_PER_REQUEST_TIMEOUT_S) as client:
                job_id = await _submit_job(client, question, database)
                result = await _poll_job(client, job_id)
        except httpx.HTTPStatusError as exc:
            body = exc.response.text[:300] if exc.response is not None else ""
            status = exc.response.status_code if exc.response is not None else "?"
            logger.warning("[knowledge-qa] HTTP %s: %s", status, body)
            # ``str(exc)`` is ``Server error '502 ...' for url 'http://<ip>/...'``
            # which leaks the KB upstream host+path back to the model (and from
            # there into PostToolUse audit). Return the status + truncated body
            # only — both come from response.text which is already upstream-app-
            # level data, no infra identity. See 2026-05-13 chaos run L5.
            return _error(f"KB upstream HTTP {status}: {body}")
        except TimeoutError as exc:
            logger.warning("[knowledge-qa] %s", exc)
            return _error("KB upstream timed out")
        except Exception as exc:
            # Generic httpx failures (ConnectError / ReadError / DNS) embed the
            # target host in ``str(exc)`` — keep the type name for debugging via
            # logger, but the model-facing return must not name the host.
            logger.warning("[knowledge-qa] failed (%s): %s", type(exc).__name__, exc)
            return _error(f"KB call failed ({type(exc).__name__})")

        duration_ms = (time.monotonic() - start) * 1000
        usage = result.get("usage") or {}
        # Token usage here is the *external* KB-side LLM consumption, billed
        # against the YS Insight account — not our MiniMax/Anthropic budget.
        # We log it for visibility but don't aggregate into the platform's
        # est_cost_usd (different provider, different rate card).
        #
        # Field shape mirrors knowledge-engine's UsageInfo (its own
        # ResultMessage.usage was switched to the Anthropic 4-bucket form,
        # so total_tokens / input / output / cache_* are now first-class).
        # cost_usd is what knowledge-engine's SDK reported; treat as advisory
        # only since their upstream may also be a third-party gateway.
        logger.info(
            "[knowledge-qa-usage] database=%s total=%s input=%s output=%s cache_create=%s cache_read=%s cost_usd=%s duration_ms=%.0f usage=%s",
            database,
            usage.get("total_tokens"),
            usage.get("input_tokens"),
            usage.get("output_tokens"),
            usage.get("cache_creation_input_tokens"),
            usage.get("cache_read_input_tokens"),
            usage.get("cost_usd"),
            duration_ms,
            json.dumps(usage, ensure_ascii=False) if usage else "null",
        )
        record_knowledge_qa(usage.get("total_tokens") or 0)

        answer = result.get("result") or ""
        if not answer:
            return _error("KB returned empty result")
        return _text(answer)


@tool(
    _LIST_TOOL,
    _LIST_DESCRIPTION,
    {},
)
async def list_databases(args: dict[str, Any]) -> dict[str, Any]:
    """Return the list of KB database names available for ``ask``."""
    if not _BASE_URL or not _AUTH_TOKEN:
        return _error(
            "YSINSIGHT_KNOWLEDGE_QA_URL or YSINSIGHT_KNOWLEDGE_QA_TOKEN not configured."
        )
    try:
        async with httpx.AsyncClient(timeout=_PER_REQUEST_TIMEOUT_S) as client:
            resp = await client.get(f"{_BASE_URL}/api/v1/databases", headers=_headers())
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code if exc.response is not None else "?"
        body = exc.response.text[:200] if exc.response is not None else ""
        # Same rationale as ``ask`` above: never let ``str(exc)`` carry the
        # upstream URL+IP into model-facing text or audit-log capture.
        return _error(f"KB upstream HTTP {status}: {body}")
    except Exception as exc:
        logger.warning("[knowledge-qa-list] failed (%s): %s", type(exc).__name__, exc)
        return _error(f"KB call failed ({type(exc).__name__})")

    names = [str(db.get("name", "")).strip() for db in data.get("databases", [])]
    names = [n for n in names if n]
    if not names:
        return _text("(no databases configured)")
    return _text("\n".join(names))


def build_knowledge_qa_server() -> Any:
    """Create the SDK MCP server when YS Knowledge Base credentials are set.

    Returns None when either ``YSINSIGHT_KNOWLEDGE_QA_URL`` or
    ``YSINSIGHT_KNOWLEDGE_QA_TOKEN`` is missing — the runtime then skips
    mounting and skills that depend on it will see clear errors via the
    ``ask`` tool's "not configured" message rather than registration failure.
    """
    if not _BASE_URL or not _AUTH_TOKEN:
        return None
    return create_sdk_mcp_server(
        name=_SERVER_NAME,
        tools=[ask, list_databases],
    )
