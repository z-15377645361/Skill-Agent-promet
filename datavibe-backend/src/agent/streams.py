"""Platform SSE streaming endpoints.

Three streams the backend consumes:

* ``/start/stream`` — first turn (platform allocates session_id and
  emits it as the first SSE frame).
* ``/chat/stream`` — continued turns (datavibe knows the run_id).
* ``/thinking/stream`` — reasoning sidecar.

Each opens its own per-call ``httpx.AsyncClient`` (timeout=None) because
turns run 9-19 minutes and the platform doesn't send heartbeats; the
client must hold the connection open for the whole turn. Streaming
clients deliberately don't share the short-call pool in
:mod:`src.agent.client` — they would otherwise starve poll/cancel calls
for the duration of a turn.

Frame parser (``_parse_sse_buffer``) is also exported for reuse in
tests that drive raw byte buffers.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator

import httpx

from src.agent.client import outbound_headers
from src.config import AGENT_PLATFORM_URL

logger = logging.getLogger("datavibe.agent.streams")


class StreamingDisabledError(RuntimeError):
    """Platform returned 404 from a streaming endpoint.

    Most often this means the platform was started without
    ``STREAM_ENDPOINT_ENABLED=true`` (or
    ``STREAM_THINKING_SIDECAR_ENABLED=true`` for the sidecar). The 404
    on ``/thinking/stream`` may also mean "no in-flight turn" — the
    platform doesn't distinguish.

    ``str()`` returns a static message so the SSE error broadcast
    doesn't leak internal env-var names; verbose cause stays on the
    exception args for server-side logging only.
    """

    user_message = "Streaming unavailable"

    def __str__(self) -> str:
        return self.user_message


def _parse_sse_buffer(buf: str) -> tuple[list[dict], str]:
    """Parse complete SSE frames out of ``buf``; return ``(frames, leftover)``.

    A frame is delimited by a blank line. Lines beginning with ``:`` are
    comments and ignored. ``id:`` / ``retry:`` lines exist in the
    protocol but the platform only uses ``id`` for fan-out bookkeeping;
    callers don't need it, so we drop silently.

    Returned frames are ``{"event": str, "data": <json | str>}``;
    missing event defaults to ``"message"`` per the SSE spec. A
    non-JSON data payload is yielded as the raw string rather than
    swallowing the frame.
    """
    frames: list[dict] = []
    parts = buf.split("\n\n")
    leftover = parts[-1]
    for raw in parts[:-1]:
        event_name = "message"
        data_lines: list[str] = []
        for line in raw.split("\n"):
            if not line or line.startswith(":"):
                continue
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].lstrip())
        data_str = "\n".join(data_lines)
        try:
            data: object = json.loads(data_str) if data_str else {}
        except json.JSONDecodeError:
            data = data_str
        frames.append({"event": event_name, "data": data})
    return frames, leftover


async def _consume_sse(response: httpx.Response) -> AsyncIterator[dict]:
    """Yield ``{"event", "data"}`` dicts from an open SSE response."""
    buf = ""
    async for chunk in response.aiter_text():
        if not chunk:
            continue
        buf += chunk
        frames, buf = _parse_sse_buffer(buf)
        for frame in frames:
            yield frame
    # Flush a final frame that wasn't terminated by a blank line. Defensive
    # — platform always sends a trailing blank — but truncating a usable
    # last frame is worse than the cost of trying.
    if buf.strip():
        frames, _ = _parse_sse_buffer(buf + "\n\n")
        for frame in frames:
            yield frame


async def stream_chat(
    run_id: str,
    feedback: str,
    lang: str = "zh",
) -> AsyncIterator[dict]:
    """Open ``/chat/stream`` and yield decoded SSE frames.

    Raises :class:`StreamingDisabledError` on 404 so the producer
    surfaces it as 'platform streaming not enabled' rather than a
    generic HTTP error.
    """
    url = f"{AGENT_PLATFORM_URL}/api/v1/sessions/{run_id}/chat/stream"
    params = {"lang": lang}
    body = {"feedback": feedback}
    headers = {**outbound_headers(), "Accept": "text/event-stream"}
    async with (
        httpx.AsyncClient(timeout=None) as client,
        client.stream(
            "POST",
            url,
            params=params,
            json=body,
            headers=headers,
        ) as resp,
    ):
        if resp.status_code == 404:
            raise StreamingDisabledError(
                f"Platform returned 404 for chat/stream (run_id={run_id}). "
                "Likely STREAM_ENDPOINT_ENABLED=false on the platform."
            )
        resp.raise_for_status()
        async for frame in _consume_sse(resp):
            yield frame


async def start_stream(
    skill_name: str,
    topic: str,
    project_name: str,
    lang: str = "zh",
) -> AsyncIterator[dict]:
    """Streaming counterpart of :func:`src.agent.runs.start_run`.

    The platform allocates session_id on its side — it can't be in the
    URL — and emits it as the first SSE frame (``event: session_id``,
    ``data: {"session_id": "..."}``). The caller MUST capture and
    persist that before broadcasting further frames; downstream
    translation needs ``run_id`` to annotate resource download URLs.
    """
    url = (
        f"{AGENT_PLATFORM_URL}/api/v1/projects/{project_name}"
        f"/conversations/{skill_name}/start/stream"
    )
    params = {"lang": lang}
    body = {"topic": topic}
    headers = {**outbound_headers(), "Accept": "text/event-stream"}
    async with (
        httpx.AsyncClient(timeout=None) as client,
        client.stream(
            "POST",
            url,
            params=params,
            json=body,
            headers=headers,
        ) as resp,
    ):
        if resp.status_code == 404:
            raise StreamingDisabledError(
                f"Platform returned 404 for start/stream "
                f"(project={project_name}, skill={skill_name}). "
                "Likely STREAM_ENDPOINT_ENABLED=false on the platform."
            )
        resp.raise_for_status()
        async for frame in _consume_sse(resp):
            yield frame


async def stream_thinking(
    run_id: str,
    lang: str = "zh",
) -> AsyncIterator[dict]:
    """Open ``/thinking/stream`` (reasoning sidecar) and yield SSE frames.

    Raises :class:`StreamingDisabledError` on 404 (sidecar disabled OR
    no in-flight turn — platform doesn't distinguish).
    """
    url = f"{AGENT_PLATFORM_URL}/api/v1/sessions/{run_id}/thinking/stream"
    params = {"lang": lang}
    headers = {**outbound_headers(), "Accept": "text/event-stream"}
    async with (
        httpx.AsyncClient(timeout=None) as client,
        client.stream(
            "GET",
            url,
            params=params,
            headers=headers,
        ) as resp,
    ):
        if resp.status_code == 404:
            raise StreamingDisabledError(
                f"Platform returned 404 for thinking/stream (run_id={run_id}). "
                "Either STREAM_THINKING_SIDECAR_ENABLED=false, or the "
                "session has no in-flight turn."
            )
        resp.raise_for_status()
        async for frame in _consume_sse(resp):
            yield frame
