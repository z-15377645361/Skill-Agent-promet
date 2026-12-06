"""Platform session lifecycle: start / poll / continue / cancel.

The backend uses ``run_id`` as a stable alias for what the platform calls
``session_id`` (the platform doesn't have a separate "run" concept). The
alias keeps callers from confusing it with datavibe's own ``session_id``,
which is a different UUID.
"""

from __future__ import annotations

import logging
import time

from src.agent.client import _get_pool, outbound_headers
from src.config import AGENT_PLATFORM_URL

logger = logging.getLogger("datavibe.agent.runs")


async def start_run(skill_name: str, topic: str, project_name: str) -> dict:
    """Submit a new skill run via the platform's async execute endpoint.

    Returns ``{"run_id": <platform_session_id>, "status": "queued"}``.
    """
    url = f"{AGENT_PLATFORM_URL}/api/v1/projects/{project_name}/conversations/{skill_name}/execute"
    client = _get_pool()
    logger.debug(
        "platform call=start_run project=%s skill=%s",
        project_name,
        skill_name,
    )
    resp = await client.post(url, json={"topic": topic}, headers=outbound_headers())
    resp.raise_for_status()
    body = resp.json()
    return {"run_id": body["session_id"], "status": body.get("status", "queued")}


async def poll_run(run_id: str) -> dict:
    """Poll the platform's session status.

    Only ``turn_status`` indicates in-flight turn lifecycle (``queued`` /
    ``running`` / ``done`` / ``error`` / ``cancelled`` /
    ``interrupted_resumable``). The session-level ``status`` field
    (``active`` / ``completed``) is about session lifetime, not turn state —
    treating ``active`` as ``running`` would make the poller spin forever
    whenever the session has no in-flight turn (e.g. between gates).

    ``turn_status`` replaced the legacy ``async_status`` (platform 2026-06-04);
    read the new field with a fallback to the deprecated alias so this works
    against either platform version during the migration window.
    """
    url = f"{AGENT_PLATFORM_URL}/api/v1/sessions/{run_id}"
    client = _get_pool()
    logger.debug("platform call=poll_run run_id=%s", run_id)
    resp = await client.get(url, headers=outbound_headers())
    resp.raise_for_status()
    body = resp.json()
    turn_status = body.get("turn_status") or body.get("async_status")
    return {
        "status": turn_status if turn_status else "idle",
        "result": body.get("turn_result") or body.get("async_result"),
        "error": body.get("turn_error") or body.get("async_error"),
        "session_id": body.get("session_id"),
        "session_status": body.get("status"),
        # Idempotency: turn_seq is a monotonic per-session counter (one per
        # completed turn); message is the persisted clean summary (survives a
        # platform restart, unlike turn_result). Dedupe recorded turns by
        # turn_seq so a restart-resumed re-run isn't double-recorded/displayed.
        "turn_seq": body.get("turn_seq"),
        "message": body.get("message"),
        # Last committed CSIP state — lets restart recovery decide auto-continue
        # vs gate-pause without the streaming ``state`` event.
        "session_state": body.get("session_state"),
    }


async def continue_run(run_id: str, feedback: str) -> dict:
    """Submit user feedback to an existing platform session.

    The continued-turn streaming path (``stream_chat``) doesn't call this —
    its POST creates the turn directly. ``continue_run`` exists for the
    legacy non-streaming path and isn't on the hot path anymore.
    """
    url = f"{AGENT_PLATFORM_URL}/api/v1/sessions/{run_id}/continue"
    client = _get_pool()
    logger.debug("platform call=continue_run run_id=%s", run_id)
    resp = await client.post(url, json={"feedback": feedback}, headers=outbound_headers())
    resp.raise_for_status()
    body = resp.json()
    return {"run_id": body["session_id"], "status": body.get("status", "queued")}


async def cancel_run(run_id: str) -> bool:
    """Delete (cancel) a platform session. Returns True iff platform 200'd."""
    url = f"{AGENT_PLATFORM_URL}/api/v1/sessions/{run_id}"
    client = _get_pool()
    logger.debug("platform call=cancel_run run_id=%s", run_id)
    resp = await client.delete(url, headers=outbound_headers())
    return resp.status_code == 200


async def interrupt_run(run_id: str) -> dict:
    """Interrupt an in-flight platform turn without closing the session.

    Unlike ``cancel_run`` (DELETE — tears down the session entirely),
    this POSTs to ``/interrupt`` which signals the SDK + cancels the
    inflight task but leaves the session resumable. Idempotent on idle
    sessions (both flags come back false; 200).

    Logs ``[platform-interrupt]`` at INFO with the HTTP round-trip
    duration and the platform's response flags. Pair with the
    backend route's ``[interrupt-recv]`` / ``[interrupt-done]`` and
    the platform's ``[interrupt-recv]`` / ``[interrupt-done]`` lines
    to reconstruct the full click → SSE-close timeline.
    """
    url = f"{AGENT_PLATFORM_URL}/api/v1/sessions/{run_id}/interrupt"
    client = _get_pool()
    t0 = time.monotonic()
    logger.info("[platform-interrupt-call] run_id=%s url=%s", run_id, url)
    resp = await client.post(url, headers=outbound_headers())
    duration_ms = int((time.monotonic() - t0) * 1000)
    resp.raise_for_status()
    body = resp.json()
    client_interrupted = bool(body.get("client_interrupted", False))
    task_cancelled = bool(body.get("task_cancelled", False))
    logger.info(
        "[platform-interrupt] run_id=%s status=%d duration_ms=%d "
        "client_interrupted=%s task_cancelled=%s",
        run_id,
        resp.status_code,
        duration_ms,
        client_interrupted,
        task_cancelled,
    )
    return {
        "client_interrupted": client_interrupted,
        "task_cancelled": task_cancelled,
    }
