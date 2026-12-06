"""Platform resource list + reverse-proxy stream.

Called by :mod:`src.results` to mirror platform outputs into datavibe's
local storage. After the SSE-done capture lands, no further reads from
the platform should happen — see ARCHITECTURE.md §2.1.
"""

from __future__ import annotations

import logging

import httpx

from src.agent.client import _CLIENT_TIMEOUT, _get_pool, outbound_headers
from src.config import AGENT_PLATFORM_URL

logger = logging.getLogger("datavibe.agent.resources")


class ResourceNotFoundError(RuntimeError):
    """Platform returned 404 for a resource fetch."""


async def get_run_resources(run_id: str) -> dict:
    """Fetch the downloadable resource list for a platform session.

    Returns ``{"session_id": ..., "resources": [...]}`` — same shape the
    platform emits.
    """
    url = f"{AGENT_PLATFORM_URL}/api/v1/sessions/{run_id}/resources"
    client = _get_pool()
    resp = await client.get(url, headers=outbound_headers())
    resp.raise_for_status()
    return resp.json()


async def fetch_resource_stream(run_id: str, resource_id: str):
    """Open a streaming GET to a platform resource.

    Yields ``(headers_to_forward, async_iter_bytes)``. Raises
    :class:`ResourceNotFoundError` on 404 so the API layer can return a
    matching 404 without leaking the platform URL.

    Forwarded headers are filtered to ``content-type`` /
    ``content-disposition`` only. ``content-length`` is deliberately
    dropped because httpx auto-decompresses gzip/br upstream responses —
    the bytes we emit don't match upstream's declared length, and
    forwarding the wrong CL makes downstream readers raise
    ``IncompleteRead``. Starlette uses chunked transfer instead.
    """
    url = f"{AGENT_PLATFORM_URL}/api/v1/sessions/{run_id}/resources/{resource_id}"
    client = httpx.AsyncClient(timeout=_CLIENT_TIMEOUT)
    try:
        req = client.build_request("GET", url, headers=outbound_headers())
        resp = await client.send(req, stream=True)
    except Exception:
        await client.aclose()
        raise

    if resp.status_code == 404:
        await resp.aclose()
        await client.aclose()
        raise ResourceNotFoundError(f"Platform 404 for run_id={run_id} resource_id={resource_id}")
    try:
        resp.raise_for_status()
    except Exception:
        await resp.aclose()
        await client.aclose()
        raise

    forwarded_headers = {
        k: v
        for k, v in resp.headers.items()
        if k.lower() in {"content-type", "content-disposition"}
    }

    async def _iter_bytes():
        try:
            async for chunk in resp.aiter_bytes():
                yield chunk
        finally:
            await resp.aclose()
            await client.aclose()

    return forwarded_headers, _iter_bytes()
