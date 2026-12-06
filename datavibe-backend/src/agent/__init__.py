"""HTTP / SSE client to agent-skill-platform.

The platform exposes:

* Short-call endpoints — execute / poll / continue / cancel /
  list-resources, all served by the shared httpx pool in
  :mod:`.client`.
* Streaming endpoints — ``/start/stream`` (first turn),
  ``/chat/stream`` (continued turn), ``/thinking/stream`` (reasoning
  sidecar). Each uses its own per-call client (timeout=None) and yields
  decoded ``{"event", "data"}`` frames; see :mod:`.streams`.
* Reverse-proxy resource downloads — see :mod:`.resources`.

Public API is re-exported here; callers should import from ``src.agent``
rather than from submodules.

NOTE: ``run_id`` is an alias for the platform's ``session_id`` (the
platform doesn't have its own "run" concept). The alias keeps callers
from confusing it with datavibe's own ``session_id``, which is a
different UUID.
"""

from __future__ import annotations

# Re-export the httpx module so tests can patch ``agent.httpx.AsyncClient``
# without needing to know which submodule actually calls it. The redundant
# ``as httpx`` alias is the PEP 484 explicit re-export form — it tells both
# ruff (F401) and pyright (reportUnusedImport) the import is intentional.
import httpx as httpx

from src.agent.client import close_pool, outbound_headers
from src.agent.resources import (
    ResourceNotFoundError,
    fetch_resource_stream,
    get_run_resources,
)
from src.agent.runs import cancel_run, continue_run, interrupt_run, poll_run, start_run
from src.agent.streams import (
    StreamingDisabledError,
    _parse_sse_buffer,
    start_stream,
    stream_chat,
    stream_thinking,
)

__all__ = [
    "ResourceNotFoundError",
    "StreamingDisabledError",
    "_parse_sse_buffer",
    "cancel_run",
    "close_pool",
    "continue_run",
    "fetch_resource_stream",
    "get_run_resources",
    "interrupt_run",
    "outbound_headers",
    "poll_run",
    "start_run",
    "start_stream",
    "stream_chat",
    "stream_thinking",
]
