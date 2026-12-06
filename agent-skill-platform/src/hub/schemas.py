"""Hub 请求/响应模型（OpenAPI 契约）。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class GateCheckOut(BaseModel):
    id: str
    ok: bool
    message: str | None = None


class GateOut(BaseModel):
    passed: bool
    checks: list[GateCheckOut]


class VersionOut(BaseModel):
    skill_id: str
    semver: str
    content_hash: str
    state: str
    gate: GateOut
    changelog: str | None = None
    created_at: str | None = None


class VersionListOut(BaseModel):
    skill_id: str
    versions: list[VersionOut]


class SkillOut(BaseModel):
    skill_id: str
    namespace: str
    name: str
    owner: str | None = None
    created_at: str


class SkillListOut(BaseModel):
    skills: list[SkillOut]


class ChannelEntryIn(BaseModel):
    semver: str
    projects: list[str] = Field(default_factory=list)
    reason: str | None = None


class ChannelEntryOut(BaseModel):
    channel: str
    skill_id: str
    semver: str
    projects: list[str]
    updated_at: str
    previous: str | None = None
    content_hash: str | None = None


class ChannelOut(BaseModel):
    channel: str
    entries: list[ChannelEntryOut]


class ResolveSkillOut(BaseModel):
    semver: str
    content_hash: str
    artifact_url: str
    size_bytes: int
    projects: list[str]


class ResolveOut(BaseModel):
    channel: str
    resolved_at: str
    skills: dict[str, ResolveSkillOut]


class HealthOut(BaseModel):
    status: str
    db: str
