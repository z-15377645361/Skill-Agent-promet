"""Shared helpers: HTTP errors + dict→Pydantic response builders."""

from __future__ import annotations

from fastapi import HTTPException

from _logging import get_logger

from ..models import (
    ArtifactInfo,
    ChatResponse,
    ResourceInfo,
    SessionState,
    SkillRunResponse,
)

log = get_logger("api.routes")


def http_error(
    request_id: str,
    status_code: int,
    detail: str,
    *,
    expected: bool = False,
) -> HTTPException:
    # 4xx is a client-side condition (bad request, not found, conflict,
    # auth failure) — emitting at ERROR level treats them as server
    # incidents and floods the audit log with expected noise (sidecar
    # 404 between turns, /chat 409 on concurrent sends, etc.). 5xx is
    # the only band where the server itself is at fault.
    #
    # ``expected=True`` further demotes to INFO for known-recurring
    # races whose only honest level is "no-op informational" — e.g. the
    # thinking sidecar 404 fired by frontend's pre-emptive subscribe
    # at every turn boundary. Without this, agent.log gets ~3 WARNINGs
    # per turn for an event the system is engineered to absorb. 2026-
    # 05-16 §2 round 2 跑测 quantified ~30+ WARNINGs across 3 runs.
    #
    # ``request_id`` is intentionally not logged here — the
    # ``_ContextAdapter`` prefix already carries ``req=<id>`` on every
    # line, so a second copy would just be noise. We keep the parameter
    # so existing callers don't need to be updated.
    del request_id
    if status_code >= 500:
        log.error("[error-response] status=%d detail=%s", status_code, detail)
    elif expected:
        log.info("[error-response] status=%d detail=%s expected=1", status_code, detail)
    else:
        log.warning("[error-response] status=%d detail=%s", status_code, detail)
    return HTTPException(status_code=status_code, detail=detail)


def build_resources(items: list | None) -> list[ResourceInfo]:
    return [ResourceInfo(**r) for r in (items or []) if isinstance(r, dict)]


def build_artifacts(items: list | None) -> list[ArtifactInfo]:
    return [
        ArtifactInfo(**a)
        for a in (items or [])
        if isinstance(a, dict) and a.get("type")
    ]


def build_session_state(state: dict | None) -> SessionState:
    return SessionState() if not state else SessionState(**state)


def to_skill_response(result: dict) -> SkillRunResponse:
    return SkillRunResponse(
        session_id=result.get("session_id", ""),
        message=result.get("message", ""),
        skill_loaded=bool(result.get("skill_loaded")),
        done=bool(result.get("done")),
        session_state=build_session_state(result.get("session_state")),
        artifacts=build_artifacts(result.get("artifacts")),
        resources=build_resources(result.get("resources")),
        warnings=list(result.get("warnings") or []),
        duration_ms=result.get("duration_ms"),
        total_tokens=result.get("total_tokens"),
    )


def to_chat_response(result: dict) -> ChatResponse:
    return ChatResponse(
        session_id=result.get("session_id", ""),
        message=result.get("message", ""),
        done=bool(result.get("done")),
        session_state=build_session_state(result.get("session_state")),
        artifacts=build_artifacts(result.get("artifacts")),
        resources=build_resources(result.get("resources")),
        warnings=list(result.get("warnings") or []),
        duration_ms=result.get("duration_ms"),
        total_tokens=result.get("total_tokens"),
    )
