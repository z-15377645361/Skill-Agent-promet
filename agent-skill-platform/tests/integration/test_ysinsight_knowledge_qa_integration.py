"""Integration test: ysinsight-knowledge-qa MCP tools against the real YS KB.

Calls the in-process SDK MCP tools (``ask`` / ``list_databases``) defined in
``src/mcp_servers/knowledge_qa.py`` directly. The old Bash-subprocess script
(``project_sources/skills/tools/ysinsight-knowledge-qa/scripts/knowledge_qa.py``)
was retired in commit ``e65c3bb`` (2026-05-11) when the platform moved to the
SDK MCP server pattern; this test was rewritten on 2026-05-21 to match.

Skipped automatically when ``YSINSIGHT_KNOWLEDGE_QA_URL`` / ``_TOKEN`` are
absent. Marked ``integration`` so the default ``pytest`` run does not hit the
network — invoke explicitly with ``pytest -m integration`` (or rely on
auto-skip if vars unset).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

# Database known to live on the production YS server (verified via
# list_databases). Pinning avoids fuzzy routing flakes.
REAL_ESTATE_DATABASE = "北京房地产社媒库"

# Real-estate question used as the integration probe. Crafted to match the
# Beijing real-estate social-media corpus so retrieval should succeed.
REAL_ESTATE_QUESTION = "近期社媒上北京楼市的主要讨论话题有哪些？"

# Tokens that must appear somewhere in a real-estate answer for it to count
# as "topical". Tolerant on purpose — the KB phrasing varies.
REAL_ESTATE_TOKENS = ("房", "楼市", "地产", "住宅", "购房", "成交", "房价")


pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

def _load_dotenv_if_present() -> dict[str, str]:
    """Surface the .env file's KB vars into a dict (does not mutate os.environ)."""
    env_file = REPO_ROOT / ".env"
    if not env_file.exists():
        return {}
    out: dict[str, str] = {}
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


@pytest.fixture(scope="module", autouse=True)
def _require_kb_credentials():
    """Skip the whole module when the KB endpoint isn't reachable.

    The MCP server reads env at module-import time (see
    ``mcp_servers/knowledge_qa.py``), so any test fixture that sets env after
    that import has no effect on ``_BASE_URL`` / ``_AUTH_TOKEN``. The
    integration conftest already loads ``.env`` at collection time, so by the
    time this fixture runs the module-level constants are populated when
    creds exist.
    """
    dotenv = _load_dotenv_if_present()
    url = os.environ.get("YSINSIGHT_KNOWLEDGE_QA_URL") or dotenv.get("YSINSIGHT_KNOWLEDGE_QA_URL")
    token = os.environ.get("YSINSIGHT_KNOWLEDGE_QA_TOKEN") or dotenv.get("YSINSIGHT_KNOWLEDGE_QA_TOKEN")
    if not url or not token:
        pytest.skip(
            "YSINSIGHT_KNOWLEDGE_QA_URL / _TOKEN not configured — set them or "
            "populate .env to run this integration test"
        )


def _extract_text(mcp_response: dict) -> str:
    """Pull the assistant-facing text out of an MCP tool response.

    The SDK MCP tool result shape is::

        {"content": [{"type": "text", "text": "..."}]}

    Both ``ask`` and ``list_databases`` (and the error helper) return this
    shape, so a single extractor works for everything.
    """
    blocks = mcp_response.get("content") or []
    return "\n".join(b.get("text", "") for b in blocks if b.get("type") == "text")


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

async def test_list_databases_smoke():
    """Sanity gate: KB is reachable, auth works, real-estate DB is registered.

    If this fails, the query test below cannot succeed either — it isolates
    "is the server up" from "did the query produce content".
    """
    from mcp_servers.knowledge_qa import list_databases

    result = await list_databases.handler({})
    text = _extract_text(result)
    assert text, f"list_databases returned empty content: {result!r}"

    databases = [line.strip() for line in text.splitlines() if line.strip()]
    assert databases, f"server returned an empty database list — text: {text!r}"
    assert REAL_ESTATE_DATABASE in databases, (
        f"expected real-estate KB {REAL_ESTATE_DATABASE!r} not registered on server.\n"
        f"available: {databases}"
    )


async def test_real_estate_query_returns_topical_answer():
    """Ask a real-estate question; assert the response is non-empty and on-topic.

    "On-topic" is judged by the presence of at least one real-estate token —
    deliberately tolerant because phrasing in retrieved snippets varies. We
    do NOT assert specific facts (the KB content can change).
    """
    from mcp_servers.knowledge_qa import ask

    result = await ask.handler({
        "question": REAL_ESTATE_QUESTION,
        "database": REAL_ESTATE_DATABASE,
    })
    answer = _extract_text(result)
    assert answer, f"ask returned empty content: {result!r}"

    matched = [t for t in REAL_ESTATE_TOKENS if t in answer]
    assert matched, (
        f"answer did not contain any real-estate token {REAL_ESTATE_TOKENS!r}.\n"
        f"answer (first 1000 chars):\n{answer[:1000]}"
    )

    # Length sanity — real KB responses for trend questions tend to be at
    # least a couple of sentences. Very short answers usually indicate a
    # routing failure (e.g. KB selected was unrelated).
    assert len(answer) >= 60, (
        f"answer suspiciously short ({len(answer)} chars) — likely KB routing miss.\n"
        f"answer:\n{answer}"
    )
