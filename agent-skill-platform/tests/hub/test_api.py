"""Hub HTTP 契约测试：上传、幂等、channel、resolve、下载、鉴权、负例。"""

from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi.testclient import TestClient

from hub.config import HubSettings

from .conftest import (
    SKILL_MD_TEMPLATE,
    make_skill_tree,
    raw_tar,
    upload_skill,
)


def test_upload_valid_skill(client: TestClient, write_headers, artifact_factory) -> None:
    resp = upload_skill(client, write_headers, artifact_factory())
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["state"] == "validated"
    assert body["gate"]["passed"] is True
    assert len(body["content_hash"]) == 64

    listed = client.get(
        "/api/v1/skills/demo/demo-skill/versions", headers={"Authorization": "Bearer read-token"}
    )
    assert listed.status_code == 200
    assert len(listed.json()["versions"]) == 1


def test_upload_is_idempotent(client: TestClient, write_headers, artifact_factory) -> None:
    data = artifact_factory()
    first = upload_skill(client, write_headers, data)
    second = upload_skill(client, write_headers, data)
    assert first.status_code == 201
    assert second.status_code == 200
    assert first.json()["content_hash"] == second.json()["content_hash"]


def test_same_semver_different_content_conflicts(
    client: TestClient, write_headers, artifact_factory
) -> None:
    first = upload_skill(client, write_headers, artifact_factory())
    assert first.status_code == 201
    changed = artifact_factory(extra_files={"references/notes.md": "changed\n"})
    second = upload_skill(client, write_headers, changed)
    assert second.status_code == 409
    assert second.json()["error"] == "version_conflict"


def test_semver_must_increase(client: TestClient, write_headers, artifact_factory) -> None:
    assert upload_skill(client, write_headers, artifact_factory(), semver="2.0.0").status_code == 201
    lower = upload_skill(
        client,
        write_headers,
        artifact_factory(extra_files={"a.txt": "x"}),
        semver="1.0.0",
    )
    assert lower.status_code == 409
    assert lower.json()["error"] == "semver_not_increasing"


def test_rejected_skill_not_publishable(
    client: TestClient, write_headers, artifact_factory
) -> None:
    bad = artifact_factory(skill_md="# no frontmatter\n")
    resp = upload_skill(client, write_headers, bad)
    assert resp.status_code == 422
    assert resp.json()["state"] == "rejected"
    # 报告不回显原始 YAML
    assert "no frontmatter" not in resp.text

    publish = client.put(
        "/api/v1/channels/stable/entries/demo/demo-skill",
        json={"semver": "1.0.0", "projects": ["agent-skill-demo"]},
        headers=write_headers,
    )
    assert publish.status_code == 409
    assert publish.json()["error"] == "version_rejected"


def test_resolve_matches_runtime_contract(
    client: TestClient,
    write_headers,
    read_headers,
    artifact_factory,
    hub_settings: HubSettings,
) -> None:
    data = artifact_factory()
    upload_skill(client, write_headers, data)
    client.put(
        "/api/v1/channels/stable/entries/demo/demo-skill",
        json={"semver": "1.0.0", "projects": ["agent-skill-demo"]},
        headers=write_headers,
    )

    resp = client.get("/registry/resolve/stable", headers=read_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["channel"] == "stable"
    skill = body["skills"]["demo/demo-skill"]
    assert set(skill) >= {"semver", "content_hash", "artifact_url", "projects"}
    assert skill["artifact_url"].startswith(hub_settings.public_url + "/artifacts/")
    assert skill["projects"] == ["agent-skill-demo"]

    download = client.get(
        skill["artifact_url"].split(hub_settings.public_url, 1)[1], headers=read_headers
    )
    assert download.status_code == 200
    assert download.headers["content-type"] == "application/gzip"
    # runtime 的校验方式：对 HTTP body 算 sha256
    assert hashlib.sha256(download.content).hexdigest() == skill["content_hash"]
    assert download.headers["etag"] == f'"{skill["content_hash"]}"'


def test_channel_rollback(client: TestClient, write_headers, read_headers, artifact_factory) -> None:
    first = upload_skill(client, write_headers, artifact_factory()).json()
    second = upload_skill(
        client,
        write_headers,
        artifact_factory(extra_files={"a.txt": "v1.1"}),
        semver="1.1.0",
    ).json()
    assert first["content_hash"] != second["content_hash"]

    for semver in ("1.0.0", "1.1.0"):
        assert (
            client.put(
                "/api/v1/channels/stable/entries/demo/demo-skill",
                json={"semver": semver, "projects": ["agent-skill-demo"]},
                headers=write_headers,
            ).status_code
            == 200
        )
    rolled = client.put(
        "/api/v1/channels/stable/entries/demo/demo-skill",
        json={"semver": "1.0.0", "projects": ["agent-skill-demo"], "reason": "rollback"},
        headers=write_headers,
    )
    assert rolled.json()["semver"] == "1.0.0"
    resolved = client.get("/registry/resolve/stable", headers=read_headers).json()
    assert resolved["skills"]["demo/demo-skill"]["semver"] == "1.0.0"

    history = client.get("/api/v1/channels/stable/history", headers=read_headers).json()
    assert [row["to"] for row in history["history"]][:1] == ["1.0.0"]


def test_deprecate_blocked_while_published(
    client: TestClient, write_headers, artifact_factory
) -> None:
    upload_skill(client, write_headers, artifact_factory())
    client.put(
        "/api/v1/channels/stable/entries/demo/demo-skill",
        json={"semver": "1.0.0", "projects": []},
        headers=write_headers,
    )
    resp = client.post(
        "/api/v1/skills/demo/demo-skill/versions/1.0.0/deprecate", headers=write_headers
    )
    assert resp.status_code == 409
    assert resp.json()["error"] == "version_in_use"


def test_auth_required(client: TestClient, artifact_factory) -> None:
    assert client.get("/registry/resolve/stable").status_code == 401
    assert client.get("/api/v1/skills").status_code == 401
    assert (
        client.post(
            "/api/v1/skills/demo/demo-skill/versions",
            files={"file": ("x.tar.gz", artifact_factory(), "application/gzip")},
            data={"semver": "1.0.0"},
        ).status_code
        == 401
    )


def test_write_disabled_without_token(tmp_path: Path, artifact_factory) -> None:
    settings = HubSettings(
        db_path=tmp_path / "hub.db",
        artifact_dir=tmp_path / "artifacts",
        public_url="http://127.0.0.1:8100",
        read_token="",
        write_token="",
    )
    client = TestClient(__import__("hub.app", fromlist=["create_app"]).create_app(settings))
    resp = client.post(
        "/api/v1/skills/demo/demo-skill/versions",
        files={"file": ("x.tar.gz", artifact_factory(), "application/gzip")},
        data={"semver": "1.0.0"},
    )
    assert resp.status_code == 503
    assert resp.json()["error"] == "write_disabled"


def test_unknown_channel_is_404(client: TestClient, read_headers) -> None:
    resp = client.get("/registry/resolve/nope", headers=read_headers)
    assert resp.status_code == 404
    assert resp.json()["error"] == "unknown_channel"


def test_traversal_artifact_is_rejected(client: TestClient, write_headers) -> None:
    data = raw_tar({"../evil.txt": b"pwn"})
    resp = upload_skill(client, write_headers, data)
    assert resp.status_code == 422
    assert resp.json()["error"] == "archive.path"


def test_oversized_artifact_is_rejected(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient as _Client

    from hub.app import create_app

    settings = HubSettings(
        db_path=tmp_path / "hub.db",
        artifact_dir=tmp_path / "artifacts",
        public_url="http://127.0.0.1:8100",
        read_token="r",
        write_token="w",
        max_artifact_bytes=128,
    )
    client = _Client(create_app(settings))
    tree = make_skill_tree(tmp_path / "tree", skill_md=SKILL_MD_TEMPLATE.format(name="demo-skill") * 5)
    from hub.artifacts import build_artifact

    data = build_artifact(tree)
    assert len(data) > 128
    resp = upload_skill(
        client, {"Authorization": "Bearer w"}, data
    )
    assert resp.status_code == 422
    assert resp.json()["error"] == "archive.too_large"


def test_health_is_open(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_root_landing_is_readable(client: TestClient) -> None:
    """根路径给导航信息，不能是 404（浏览器直接打开 8100 的场景）。"""
    resp = client.get("/")
    assert resp.status_code == 200
    body = resp.json()
    assert body["service"] == "skill-hub"
    assert body["docs"] == "/docs"


def test_ui_page_is_self_contained(client: TestClient) -> None:
    """管理台是一个自包含页面：200 + text/html + 无外部 CDN。"""
    resp = client.get("/ui")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    body = resp.text
    assert "Skill Hub" in body
    for marker in (
        "/api/v1/skills", "/api/v1/channels",
        'class="sidebar"', 'data-nav="skills"',  # 左侧导航
        "overviewNotice", "请填写有效的 read token",  # 首次打开必须告诉用户要填 token
        "#/settings",  # token 配置入口
        "consumeHashToken", "hashchange",  # #token= 一键打开
    ):
        assert marker in body
    assert "cdn." not in body and "unpkg" not in body and "jsdelivr" not in body


def test_channel_list_exposes_hash_and_readable_errors(
    client: TestClient, write_headers, read_headers, artifact_factory
) -> None:
    body = upload_skill(client, write_headers, artifact_factory()).json()
    client.put(
        "/api/v1/channels/stable/entries/demo/demo-skill",
        json={"semver": "1.0.0", "projects": ["agent-skill-demo"]},
        headers=write_headers,
    )
    listing = client.get("/api/v1/channels/stable", headers=read_headers).json()
    entry = listing["entries"][0]
    assert entry["content_hash"] == body["content_hash"]  # UI 的 hash 列不是空的

    missing = client.put(
        "/api/v1/channels/stable/entries/demo/demo-skill",
        json={"semver": "9.9.9", "projects": []},
        headers=write_headers,
    )
    assert missing.status_code == 404
    assert "version not found" in missing.json()["message"]


def _app_with(tmp_path, **overrides):
    from fastapi.testclient import TestClient as _Client

    from hub.app import create_app as _create

    base: dict[str, object] = {
        "db_path": tmp_path / "hub.db",
        "artifact_dir": tmp_path / "artifacts",
        "public_url": "http://127.0.0.1:8100",
        "read_token": "r",
        "write_token": "w",
    }
    base.update(overrides)
    return _Client(_create(HubSettings(**base)))  # type: ignore[arg-type]


def test_ui_session_autologin_returns_tokens(tmp_path: Path) -> None:
    client = _app_with(tmp_path, ui_local_autologin="rw")
    resp = client.get("/ui/session")
    assert resp.status_code == 200
    assert resp.json() == {"read_token": "r", "write_token": "w"}
    assert resp.headers["cache-control"] == "no-store"


def test_ui_session_autologin_read_only(tmp_path: Path) -> None:
    client = _app_with(tmp_path, ui_local_autologin="r")
    body = client.get("/ui/session").json()
    assert body == {"read_token": "r"}


def test_ui_session_autologin_off_by_default(client: TestClient) -> None:
    resp = client.get("/ui/session")
    assert resp.status_code == 404
    assert resp.json()["error"] == "ui_autologin_disabled"
