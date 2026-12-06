"""Skill execution: synchronous /start /run + async /execute."""

from __future__ import annotations

from fastapi import FastAPI, Request
from slowapi import Limiter

from _logging import get_logger
from config import (
    ProjectNotFoundError,
    get_topic_max_chars,
    project_declares_skill,
    resolve_project_cwd,
)
from security import PromptInjectionError

from .. import csip, runner, sessions
from ..csip import SkillNotInstalledError
from ..models import (
    AsyncStartRequest,
    AsyncStartResponse,
    SkillMetaResponse,
    SkillRunRequest,
    SkillRunResponse,
)
from ._responses import http_error, to_skill_response

log = get_logger("api.routes.skills")


def _check_topic_limit(request_id: str, project: str, topic: str) -> None:
    """Enforce the per-project effective ``topic`` length at submit time.

    The Pydantic model only bounds the absolute backstop; the real limit is
    per-project (default 4000, raised for e.g. pptx so callers can pass a full
    markdown outline). Reject early — before session/workspace allocation — and
    for the async path too, so an over-limit input fails fast at submit rather
    than surfacing later as ``turn_status=error``.
    """
    limit = get_topic_max_chars(project)
    if len(topic) > limit:
        raise http_error(
            request_id,
            400,
            f"topic too long: {len(topic)} chars exceeds this project's limit of {limit}.",
        )


def _check_project_exists(request_id: str, project: str) -> None:
    try:
        resolve_project_cwd(project)
    except ProjectNotFoundError as exc:
        raise http_error(request_id, 404, str(exc)) from exc


def _check_skill_declared(request_id: str, project: str, skill: str) -> None:
    if not project_declares_skill(project, skill):
        raise http_error(
            request_id,
            400,
            f"项目 '{project}' 未声明 skill: {skill}。请检查 metadata.toml project.skills 配置。",
        )


async def _execute_sync(
    request: Request, project: str, skill: str, req: SkillRunRequest
) -> SkillRunResponse:
    from _logging import set_session

    request_id = request.state.request_id
    _check_project_exists(request_id, project)
    _check_skill_declared(request_id, project, skill)
    _check_topic_limit(request_id, project, req.topic)
    session_id = sessions.new_session_id()
    set_session(session_id)
    log.info(
        "[recv-skill] project=%s skill=%s topic_len=%d", project, skill, len(req.topic)
    )
    try:
        result = await runner.run_skill(
            session_id=session_id,
            skill_name=skill,
            topic=req.topic,
            project_name=project,
            upstream=req.upstream,
            attachments=req.attachments,
        )
    except ProjectNotFoundError as exc:
        raise http_error(request_id, 404, str(exc)) from exc
    except (PromptInjectionError, SkillNotInstalledError, ValueError) as exc:
        raise http_error(request_id, 400, str(exc)) from exc
    except Exception as exc:
        log.exception("[unhandled-exception] sync skill run")
        # Never surface raw exception text (SDK ProcessError, upstream provider
        # quota/billing messages, fs paths, internal module names) to clients.
        # Log the real cause server-side; return a generic message on the wire
        # — mirrors the chat endpoint in routes/sessions.py.
        raise http_error(
            request_id, 500, "Service temporarily unavailable. Please retry."
        ) from exc
    return to_skill_response(result)


async def _execute_async(
    request: Request, project: str, skill: str, req: AsyncStartRequest
) -> AsyncStartResponse:
    _check_project_exists(request.state.request_id, project)
    _check_skill_declared(request.state.request_id, project, skill)
    _check_topic_limit(request.state.request_id, project, req.topic)
    log.info("[recv-skill-async] project=%s skill=%s", project, skill)
    session_id = await runner.start_async(
        skill_name=skill,
        topic=req.topic,
        project_name=project,
        upstream=req.upstream,
        attachments=req.attachments,
    )
    return AsyncStartResponse(
        session_id=session_id, status=sessions.TurnStatus.QUEUED.value
    )


def register(app: FastAPI, limiter: Limiter) -> None:
    @app.post(
        "/api/v1/projects/{project}/conversations/{skill}/start",
        response_model=SkillRunResponse,
    )
    @limiter.limit("20/minute")
    async def start_conversation(
        request: Request, project: str, skill: str, req: SkillRunRequest
    ):
        return await _execute_sync(request, project, skill, req)

    @app.post(
        "/api/v1/projects/{project}/tasks/{skill}/run", response_model=SkillRunResponse
    )
    @limiter.limit("20/minute")
    async def run_task(
        request: Request, project: str, skill: str, req: SkillRunRequest
    ):
        return await _execute_sync(request, project, skill, req)

    @app.post(
        "/api/v1/projects/{project}/conversations/{skill}/execute",
        response_model=AsyncStartResponse,
        status_code=202,
    )
    @limiter.limit("20/minute")
    async def execute_conversation(
        request: Request, project: str, skill: str, req: AsyncStartRequest
    ):
        return await _execute_async(request, project, skill, req)

    @app.post(
        "/api/v1/projects/{project}/tasks/{skill}/execute",
        response_model=AsyncStartResponse,
        status_code=202,
    )
    @limiter.limit("20/minute")
    async def execute_task(
        request: Request, project: str, skill: str, req: AsyncStartRequest
    ):
        return await _execute_async(request, project, skill, req)

    @app.get(
        "/api/v1/projects/{project}/conversations/{skill}/meta",
        response_model=SkillMetaResponse,
    )
    async def skill_meta(request: Request, project: str, skill: str):
        # Out-of-band read of a skill's upgrade metadata (version + curated
        # user-facing note + handoff prompt). Server-to-server only (geo-backend
        # snapshots ``version`` at session start, then polls this to decide
        # whether to raise an upgrade banner). Returns nulls for a skill that
        # never declared the fields — caller simply shows no banner.
        request_id = request.state.request_id
        _check_project_exists(request_id, project)
        _check_skill_declared(request_id, project, skill)
        version, upgrade_note, handoff_prompt = csip.read_skill_upgrade_meta(
            skill, resolve_project_cwd(project)
        )
        return SkillMetaResponse(
            version=version, upgrade_note=upgrade_note, handoff_prompt=handoff_prompt
        )
