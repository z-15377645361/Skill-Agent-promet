"""``/api/v1/skills``：上传版本、查询、弃用。"""

from __future__ import annotations

import asyncio
import re
import tempfile
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile

from hub import store
from hub.artifacts import ArchiveLimits, build_artifact, safe_extract, sha256_bytes
from hub.auth import actor_label, require_read, require_write
from hub.db import session
from hub.errors import bad_request, conflict, not_found
from hub.gate import run_gate
from hub.schemas import (
    GateCheckOut,
    GateOut,
    SkillListOut,
    SkillOut,
    VersionListOut,
    VersionOut,
)

router = APIRouter(prefix="/api/v1/skills", tags=["skills"])

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def _limits(request: Request) -> ArchiveLimits:
    settings = request.app.state.settings
    return ArchiveLimits(
        max_artifact_bytes=settings.max_artifact_bytes,
        max_unpacked_bytes=settings.max_unpacked_bytes,
        max_entries=settings.max_entries,
    )


def _validate_slug(kind: str, value: str) -> None:
    if not _SLUG_RE.match(value or ""):
        raise bad_request("invalid_name", f"{kind} must match {_SLUG_RE.pattern}")


async def _read_limited(file: UploadFile, limit: int) -> bytes:
    buffer = bytearray()
    while chunk := await file.read(256 * 1024):
        buffer.extend(chunk)
        if len(buffer) > limit:
            raise bad_request(
                "archive.too_large", f"artifact exceeds {limit} bytes"
            )
    return bytes(buffer)


def _version_payload(row) -> VersionOut:
    import json

    gate = json.loads(row["gate_report"])
    return VersionOut(
        skill_id=row["skill_id"],
        semver=row["semver"],
        content_hash=row["content_hash"],
        state=row["state"],
        gate=GateOut(
            passed=bool(gate.get("passed")),
            checks=[GateCheckOut(**check) for check in gate.get("checks", [])],
        ),
        changelog=row["changelog"],
        created_at=row["created_at"],
    )


def _process_upload(
    *,
    db_path: Path,
    store_dir: Path,
    limits: ArchiveLimits,
    skill_id: str,
    namespace: str,
    name: str,
    semver: str,
    changelog: str,
    actor: str | None,
    raw: bytes,
    lock,
) -> tuple[int, VersionOut]:
    """解包 → 硬门 → 规范化重打包 → 落库。返回 (http_status, payload)。"""
    from hub.artifacts import ArtifactStore

    artifacts = ArtifactStore(store_dir)
    with tempfile.TemporaryDirectory(prefix="hub-upload-") as tmp:
        extracted = Path(tmp) / "skill"
        safe_extract(raw, extracted, limits)
        gate = run_gate(name, extracted)
        # 无论门禁结果，都按同一规则重打包：保证 hash 只取决于内容，不取决于上传者的打包工具。
        canonical = build_artifact(extracted)
        content_hash = sha256_bytes(canonical)

        with lock, session(db_path) as conn:
            existing = store.get_version(conn, skill_id, semver)
            if existing is not None:
                if existing["content_hash"] == content_hash:
                    payload = _version_payload(existing)
                    ok = existing["state"] in ("validated", "published")
                    return (200 if ok else 422), payload
                raise conflict(
                    "version_conflict",
                    f"{skill_id}@{semver} already exists with different content",
                )

            highest = store.max_semver(conn, skill_id)
            if highest is not None and store.compare_semver(semver, highest) <= 0:
                raise conflict(
                    "semver_not_increasing",
                    f"semver must be greater than existing {highest}",
                )

            state = "validated" if gate.passed else "rejected"
            artifacts.put(canonical)
            store.upsert_skill(conn, skill_id, namespace, name)
            store.insert_artifact(conn, content_hash, len(canonical))
            store.insert_submission(
                conn,
                skill_id=skill_id,
                semver=semver,
                content_hash=content_hash,
                state=state,
                gate_report=gate.as_dict(),
                actor=actor,
            )
            store.insert_version(
                conn,
                skill_id=skill_id,
                semver=semver,
                content_hash=content_hash,
                state=state,
                gate_report=gate.as_dict(),
                changelog=changelog or None,
                created_by=actor,
            )
            store.audit(
                conn,
                action="version.upload",
                target=f"{skill_id}@{semver}",
                actor=actor,
                detail={"state": state, "content_hash": content_hash},
            )
            row = store.get_version(conn, skill_id, semver)
            if row is None:  # pragma: no cover - 刚插入的行不可能缺席
                raise not_found("version_not_found", f"version not found: {skill_id}@{semver}")
            return (201 if gate.passed else 422), _version_payload(row)


@router.get("", response_model=SkillListOut, dependencies=[Depends(require_read)])
def list_skills(request: Request) -> SkillListOut:
    settings = request.app.state.settings
    with session(settings.db_path) as conn:
        rows = store.list_skills(conn)
    return SkillListOut(
        skills=[
            SkillOut(
                skill_id=row["id"],
                namespace=row["namespace"],
                name=row["name"],
                owner=row["owner"],
                created_at=row["created_at"],
            )
            for row in rows
        ]
    )


@router.get(
    "/{namespace}/{name}/versions",
    response_model=VersionListOut,
    dependencies=[Depends(require_read)],
)
def list_versions(namespace: str, name: str, request: Request) -> VersionListOut:
    settings = request.app.state.settings
    skill_id = f"{namespace}/{name}"
    with session(settings.db_path) as conn:
        if store.get_skill(conn, skill_id) is None:
            raise not_found("skill_not_found", f"skill not found: {skill_id}")
        rows = store.list_versions(conn, skill_id)
    return VersionListOut(
        skill_id=skill_id, versions=[_version_payload(row) for row in rows]
    )


@router.get(
    "/{namespace}/{name}/versions/{semver}",
    response_model=VersionOut,
    dependencies=[Depends(require_read)],
)
def get_version(namespace: str, name: str, semver: str, request: Request) -> VersionOut:
    settings = request.app.state.settings
    skill_id = f"{namespace}/{name}"
    with session(settings.db_path) as conn:
        row = store.get_version(conn, skill_id, semver)
    if row is None:
        raise not_found("version_not_found", f"version not found: {skill_id}@{semver}")
    return _version_payload(row)


@router.post(
    "/{namespace}/{name}/versions",
    response_model=VersionOut,
    status_code=201,
    responses={200: {"description": "idempotent replay"}, 422: {"description": "gate rejected"}},
)
async def upload_version(
    namespace: str,
    name: str,
    request: Request,
    semver: Annotated[str, Form()],
    file: Annotated[UploadFile, File()],
    changelog: Annotated[str, Form()] = "",
) -> VersionOut:
    require_write(request)
    _validate_slug("namespace", namespace)
    _validate_slug("name", name)
    try:
        store.parse_semver(semver)
    except ValueError as exc:
        raise bad_request("invalid_semver", str(exc)) from exc

    settings = request.app.state.settings
    raw = await _read_limited(file, settings.max_artifact_bytes)
    status, payload = await asyncio.to_thread(
        _process_upload,
        db_path=settings.db_path,
        store_dir=settings.artifact_dir,
        limits=_limits(request),
        skill_id=f"{namespace}/{name}",
        namespace=namespace,
        name=name,
        semver=semver,
        changelog=changelog,
        actor=actor_label(request),
        raw=raw,
        lock=request.app.state.write_lock,
    )
    from fastapi.responses import JSONResponse

    # 新建 201 / 硬门拒绝 422 / 同内容重放 200 —— 三种都是“已处理”，
    # 用显式状态码表达，而不是让 FastAPI 统一成 200。
    return JSONResponse(status_code=status, content=payload.model_dump())  # type: ignore[return-value]


@router.post(
    "/{namespace}/{name}/versions/{semver}/deprecate",
    response_model=VersionOut,
    dependencies=[Depends(require_write)],
)
def deprecate_version(
    namespace: str, name: str, semver: str, request: Request
) -> VersionOut:
    settings = request.app.state.settings
    skill_id = f"{namespace}/{name}"
    with request.app.state.write_lock, session(settings.db_path) as conn:
        row = store.get_version(conn, skill_id, semver)
        if row is None:
            raise not_found("version_not_found", f"version not found: {skill_id}@{semver}")
        channels = store.skills_pointing_at(conn, skill_id, semver)
        if channels:
            raise conflict(
                "version_in_use",
                f"still referenced by channel(s): {', '.join(sorted(channels))}",
            )
        store.set_version_state(conn, skill_id, semver, "deprecated")
        store.audit(
            conn,
            action="version.deprecate",
            target=f"{skill_id}@{semver}",
            actor=actor_label(request),
        )
        row = store.get_version(conn, skill_id, semver)
        if row is None:  # pragma: no cover - 刚更新的行不可能缺席
            raise not_found("version_not_found", f"version not found: {skill_id}@{semver}")
        return _version_payload(row)
