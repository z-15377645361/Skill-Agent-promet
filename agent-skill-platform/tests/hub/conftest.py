"""Hub 测试夹具：临时 DB / artifact 目录 / TestClient / 合法 artifact。"""

from __future__ import annotations

import io
import tarfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from hub.app import create_app
from hub.artifacts import build_artifact
from hub.config import HubSettings

SKILL_MD_TEMPLATE = """---
name: {name}
description: demo skill for hub tests
csip:
  mode: conversation
  stages:
    - id: clarify
      label: "Step 1: clarify"
  outputs: []
---

# Demo skill

Body text.
"""


def make_skill_tree(
    root: Path,
    name: str = "demo-skill",
    *,
    skill_md: str | None = None,
    extra_files: dict[str, str] | None = None,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "SKILL.md").write_text(
        skill_md if skill_md is not None else SKILL_MD_TEMPLATE.format(name=name),
        encoding="utf-8",
    )
    (root / "references").mkdir(exist_ok=True)
    (root / "references" / "notes.md").write_text("notes\n", encoding="utf-8")
    for rel, content in (extra_files or {}).items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return root


@pytest.fixture
def hub_settings(tmp_path: Path) -> HubSettings:
    return HubSettings(
        db_path=tmp_path / "hub.db",
        artifact_dir=tmp_path / "artifacts",
        public_url="http://127.0.0.1:8100",
        read_token="read-token",
        write_token="write-token",
    )


@pytest.fixture
def client(hub_settings: HubSettings) -> TestClient:
    return TestClient(create_app(hub_settings))


@pytest.fixture
def read_headers() -> dict[str, str]:
    return {"Authorization": "Bearer read-token"}


@pytest.fixture
def write_headers() -> dict[str, str]:
    return {"Authorization": "Bearer write-token"}


@pytest.fixture
def artifact_factory(tmp_path: Path):
    def _build(
        name: str = "demo-skill",
        *,
        skill_md: str | None = None,
        extra_files: dict[str, str] | None = None,
    ) -> bytes:
        root = make_skill_tree(
            tmp_path / f"tree-{name}", name=name, skill_md=skill_md, extra_files=extra_files
        )
        return build_artifact(root)

    return _build


def upload_skill(
    client: TestClient,
    headers: dict[str, str],
    data: bytes,
    *,
    namespace: str = "demo",
    name: str = "demo-skill",
    semver: str = "1.0.0",
    changelog: str = "test",
):
    return client.post(
        f"/api/v1/skills/{namespace}/{name}/versions",
        files={"file": ("skill.tar.gz", data, "application/gzip")},
        data={"semver": semver, "changelog": changelog},
        headers=headers,
    )


def raw_tar(members: dict[str, bytes]) -> bytes:
    """构造任意成员的 tar.gz（用于负例：路径穿越、symlink）。"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, payload in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
    return buf.getvalue()


def raw_tar_with_symlink(name: str, target: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        info = tarfile.TarInfo(name)
        info.type = tarfile.SYMTYPE
        info.linkname = target
        tar.addfile(info)
    return buf.getvalue()
