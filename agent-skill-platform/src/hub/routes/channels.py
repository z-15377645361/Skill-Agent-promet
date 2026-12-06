"""``/api/v1/channels``：指针、绑定与回滚历史。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from hub import store
from hub.auth import actor_label, require_read, require_write
from hub.db import session
from hub.errors import bad_request, conflict, not_found
from hub.policy import assert_channel_allowed
from hub.schemas import ChannelEntryIn, ChannelEntryOut, ChannelOut

router = APIRouter(prefix="/api/v1/channels", tags=["channels"])


@router.put(
    "/{channel}/entries/{namespace}/{name}",
    response_model=ChannelEntryOut,
    dependencies=[Depends(require_write)],
)
def set_entry(
    channel: str,
    namespace: str,
    name: str,
    payload: ChannelEntryIn,
    request: Request,
) -> ChannelEntryOut:
    settings = request.app.state.settings
    assert_channel_allowed(settings, channel)
    try:
        store.parse_semver(payload.semver)
    except ValueError as exc:
        raise bad_request("invalid_semver", str(exc)) from exc

    skill_id = f"{namespace}/{name}"
    actor = actor_label(request)
    with request.app.state.write_lock, session(settings.db_path) as conn:
        if store.get_skill(conn, skill_id) is None:
            raise not_found("skill_not_found", f"skill not found: {skill_id}")
        version = store.get_version(conn, skill_id, payload.semver)
        if version is None:
            raise not_found("version_not_found", f"version not found: {skill_id}@{payload.semver}")
        if version["state"] == "rejected":
            raise conflict("version_rejected", "a rejected version cannot be published")
        if version["state"] == "deprecated":
            raise conflict("version_deprecated", "a deprecated version cannot be published")

        projects = [p for p in payload.projects if isinstance(p, str) and p]
        previous = store.upsert_channel(
            conn,
            channel=channel,
            skill_id=skill_id,
            semver=payload.semver,
            projects=projects,
            actor=actor,
            reason=payload.reason,
        )
        store.set_version_state(conn, skill_id, payload.semver, "published")
        store.audit(
            conn,
            action="channel.set",
            target=f"{channel}:{skill_id}",
            actor=actor,
            detail={"from": previous, "to": payload.semver, "projects": projects},
        )
        row = store.channel_entry(conn, channel, skill_id)
        if row is None:  # pragma: no cover - 刚写入的指针不可能缺席
            raise not_found("entry_not_found", f"entry not found: {channel}:{skill_id}")
        return ChannelEntryOut(
            channel=channel,
            skill_id=skill_id,
            semver=row["semver"],
            projects=store.parse_projects(row["projects"]),
            updated_at=row["updated_at"],
            previous=previous,
        )


@router.delete(
    "/{channel}/entries/{namespace}/{name}",
    dependencies=[Depends(require_write)],
)
def delete_entry(channel: str, namespace: str, name: str, request: Request) -> dict[str, str]:
    settings = request.app.state.settings
    assert_channel_allowed(settings, channel)
    skill_id = f"{namespace}/{name}"
    actor = actor_label(request)
    with request.app.state.write_lock, session(settings.db_path) as conn:
        removed = store.delete_channel(
            conn, channel=channel, skill_id=skill_id, actor=actor, reason=None
        )
        if not removed:
            raise not_found("entry_not_found", f"entry not found: {channel}:{skill_id}")
        store.audit(
            conn,
            action="channel.delete",
            target=f"{channel}:{skill_id}",
            actor=actor,
        )
    return {"channel": channel, "skill_id": skill_id, "status": "removed"}


@router.get(
    "/{channel}", response_model=ChannelOut, dependencies=[Depends(require_read)]
)
def get_channel(channel: str, request: Request) -> ChannelOut:
    settings = request.app.state.settings
    assert_channel_allowed(settings, channel)
    with session(settings.db_path) as conn:
        rows = store.channel_rows(conn, channel)
    return ChannelOut(
        channel=channel,
        entries=[
            ChannelEntryOut(
                channel=row["channel"],
                skill_id=row["skill_id"],
                semver=row["semver"],
                projects=store.parse_projects(row["projects"]),
                updated_at=row["updated_at"],
                content_hash=row["content_hash"],
            )
            for row in rows
        ],
    )


@router.get("/{channel}/history", dependencies=[Depends(require_read)])
def get_history(channel: str, request: Request, limit: int = 100) -> dict[str, object]:
    settings = request.app.state.settings
    assert_channel_allowed(settings, channel)
    limit = max(1, min(limit, 500))
    with session(settings.db_path) as conn:
        rows = store.history(conn, channel, limit)
    return {
        "channel": channel,
        "history": [
            {
                "skill_id": row["skill_id"],
                "from": row["from_semver"],
                "to": row["to_semver"],
                "projects": store.parse_projects(row["projects"]),
                "actor": row["actor"],
                "reason": row["reason"],
                "at": row["at"],
            }
            for row in rows
        ],
    }
