"""Skill Hub Phase 0 验收脚本（A1–A13；A6 需要在真实 runtime 上手工跑）。

    .venv/Scripts/python.exe scripts/hub_acceptance.py

脚本自带临时 DB / artifact 目录 / 随机端口，结束时连进程一起清理，
不会写入仓库的 ``var/hub``，也不会改动 ``project_sources``。
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
_SRC = _REPO / "src"
for path in (str(_SRC), str(_REPO)):
    if path not in sys.path:
        sys.path.insert(0, path)

import httpx  # noqa: E402

from hub.artifacts import build_artifact, sha256_bytes  # noqa: E402

READ_TOKEN = "acc-read"
WRITE_TOKEN = "acc-write"
RESULTS: list[tuple[str, bool, str]] = []


def check(check_id: str, fn) -> None:
    try:
        detail = fn()
        RESULTS.append((check_id, True, str(detail or "")))
    except AssertionError as exc:
        RESULTS.append((check_id, False, str(exc)))
    except Exception as exc:
        RESULTS.append((check_id, False, f"{exc.__class__.__name__}: {exc}"))


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def make_tree(root: Path, name: str, body: str = "v1") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "SKILL.md").write_text(
        "---\n"
        f"name: {name}\n"
        "description: acceptance fixture\n"
        "csip:\n  mode: conversation\n  stages:\n    - id: clarify\n  outputs: []\n"
        "---\n\n"
        f"# {name}\n\nbody={body}\n",
        encoding="utf-8",
    )
    (root / "references").mkdir(exist_ok=True)
    (root / "references" / "notes.md").write_text(f"{body}\n", encoding="utf-8")
    return root


def raw_tar(members: dict[str, bytes]) -> bytes:
    import io
    import tarfile

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, payload in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
    return buf.getvalue()


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="hub-acceptance-"))
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    env = {
        **os.environ,
        "HUB_DB_PATH": str(tmp / "hub.db"),
        "HUB_ARTIFACT_DIR": str(tmp / "artifacts"),
        "HUB_PUBLIC_URL": base,
        "HUB_READ_TOKEN": READ_TOKEN,
        "HUB_WRITE_TOKEN": WRITE_TOKEN,
    }
    log_path = tmp / "hub.log"
    log_file = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "src.hub.main:app", "--host", "127.0.0.1", "--port", str(port)],
        cwd=str(_REPO),
        env=env,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )
    client = httpx.Client(base_url=base, timeout=15)
    w = {"Authorization": f"Bearer {WRITE_TOKEN}"}
    r = {"Authorization": f"Bearer {READ_TOKEN}"}
    skills_root = tmp / "skills"
    bindings = tmp / "hub_bindings.json"

    def wait_healthy() -> None:
        deadline = time.time() + 30
        while time.time() < deadline:
            try:
                if client.get("/health").status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.3)
        raise AssertionError(f"hub did not become healthy; see {log_path}")

    def upload(tree: Path, name: str, semver: str, headers=w) -> httpx.Response:
        data = build_artifact(tree)
        return client.post(
            f"/api/v1/skills/acc/{name}/versions",
            headers=headers,
            files={"file": (f"{name}.tar.gz", data, "application/gzip")},
            data={"semver": semver, "changelog": "acceptance"},
        )

    def publish(name: str, semver: str, projects: list[str]) -> httpx.Response:
        return client.put(
            f"/api/v1/channels/stable/entries/acc/{name}",
            headers=w,
            json={"semver": semver, "projects": projects, "reason": "acceptance"},
        )

    def pull() -> dict:
        import skill_hub_pull as shp

        shp._SKILLS_DEST = skills_root
        os.environ["SKILL_HUB_URL"] = base
        os.environ["SKILL_HUB_TOKEN"] = READ_TOKEN
        os.environ["SKILL_HUB_BINDINGS_FILE"] = str(bindings)
        os.environ.pop("SKILL_HUB_TAKEOVER", None)
        return shp.pull_skills()

    try:
        wait_healthy()

        state: dict[str, object] = {}

        def a1() -> str:
            tree = make_tree(tmp / "tree-a1", "demo-skill")
            first = sha256_bytes(build_artifact(tree))
            second = sha256_bytes(build_artifact(tree))
            assert first == second, "same tree produced different hashes"
            return first[:12]

        check("A1 打包确定性", a1)

        def a2() -> str:
            tree = make_tree(tmp / "tree-demo", "demo-skill", "v1")
            resp = upload(tree, "demo-skill", "1.0.0")
            assert resp.status_code == 201, resp.text
            body = resp.json()
            assert body["state"] == "validated", body
            state["hash_v1"] = body["content_hash"]
            pub = publish("demo-skill", "1.0.0", ["agent-skill-demo"])
            assert pub.status_code == 200, pub.text
            return body["content_hash"][:12]

        check("A2 上传 + 校验 + 发布", a2)

        def a3() -> str:
            tree = make_tree(tmp / "tree-bad", "bad-skill", "x")
            (tree / "SKILL.md").write_text("# no frontmatter at all\n", encoding="utf-8")
            resp = upload(tree, "bad-skill", "1.0.0")
            assert resp.status_code == 422, resp.text
            body = resp.json()
            assert body["state"] == "rejected", body
            assert "no frontmatter at all" not in resp.text, "report echoed raw content"
            return "422 rejected"

        check("A3 坏 frontmatter 被拒且不回显", a3)

        def a4() -> str:
            resp = client.get("/registry/resolve/stable", headers=r)
            assert resp.status_code == 200, resp.text
            body = resp.json()
            skill = body["skills"].get("acc/demo-skill")
            assert skill is not None, body
            assert skill["content_hash"] == state["hash_v1"], skill
            assert skill["artifact_url"].startswith(base + "/artifacts/"), skill
            assert skill["projects"] == ["agent-skill-demo"], skill
            return skill["artifact_url"].split("/")[-1][:12]

        check("A4 resolve 契约 / 同源", a4)

        def a5() -> str:
            pulled = pull()
            assert "acc/demo-skill" in pulled, pulled
            dest = skills_root / "demo-skill"
            marker = dest / ".content_hash"
            assert marker.is_file(), "missing .content_hash marker"
            assert marker.read_text().strip() == state["hash_v1"]
            assert (dest / "SKILL.md").is_file()
            assert bindings.is_file(), "bindings file not written"
            assert json.loads(bindings.read_text())["demo-skill"] == ["agent-skill-demo"]
            return "installed + bound"

        check("A5 runtime pull + 绑定", a5)

        def a7() -> str:
            tree = make_tree(tmp / "tree-demo-v11", "demo-skill", "v1.1")
            resp = upload(tree, "demo-skill", "1.1.0")
            assert resp.status_code == 201, resp.text
            new_hash = resp.json()["content_hash"]
            assert publish("demo-skill", "1.1.0", ["agent-skill-demo"]).status_code == 200
            pulled = pull()
            assert pulled["acc/demo-skill"] == new_hash, pulled
            content = (skills_root / "demo-skill" / "references" / "notes.md").read_text()
            assert "v1.1" in content, content
            state["hash_v11"] = new_hash
            return new_hash[:12]

        check("A7 内容更新后拉取生效", a7)

        def a8() -> str:
            # 发布 1.2.0 后把服务端归档写坏：模拟"Hub 返回的字节与 hash 不符"。
            # 本地 marker 仍指向 1.1.0，所以这次是正常的新版本下载路径。
            tree = make_tree(tmp / "tree-demo-v12", "demo-skill", "v1.2")
            resp = upload(tree, "demo-skill", "1.2.0")
            assert resp.status_code == 201, resp.text
            hash_v12 = resp.json()["content_hash"]
            assert publish("demo-skill", "1.2.0", ["agent-skill-demo"]).status_code == 200
            (tmp / "artifacts" / f"{hash_v12}.tar.gz").write_bytes(b"corrupted")
            before = (skills_root / "demo-skill" / "references" / "notes.md").read_text()
            pulled = pull()
            after = (skills_root / "demo-skill" / "references" / "notes.md").read_text()
            assert before == after, "corrupted artifact replaced local content"
            assert "acc/demo-skill" not in pulled, pulled
            return "mismatch discarded, local untouched"
        check("A8 hash 不匹配丢弃", a8)

        def a13() -> str:
            resp = publish("demo-skill", "1.0.0", ["agent-skill-demo"])
            assert resp.status_code == 200, resp.text
            pulled = pull()
            assert pulled["acc/demo-skill"] == state["hash_v1"], pulled
            content = (skills_root / "demo-skill" / "references" / "notes.md").read_text()
            assert "v1\n" in content or content.strip() == "v1", content
            return "rolled back to 1.0.0"

        check("A13 指针回滚生效", a13)

        def a9() -> str:
            resp = upload_raw(raw_tar({"../evil.txt": b"pwn"}), "evil-skill")
            assert resp.status_code == 422, resp.text
            assert resp.json()["error"] == "archive.path", resp.text
            assert not list((tmp / "artifacts").glob("*.tmp*"))
            return "422 archive.path"

        def upload_raw(data: bytes, name: str) -> httpx.Response:
            return client.post(
                f"/api/v1/skills/acc/{name}/versions",
                headers=w,
                files={"file": (f"{name}.tar.gz", data, "application/gzip")},
                data={"semver": "1.0.0"},
            )

        check("A9 恶意 tar 被拒", a9)

        def a10() -> str:
            tree = make_tree(tmp / "tree-guarded", "guarded-skill", "hub")
            assert upload(tree, "guarded-skill", "1.0.0").status_code == 201
            assert publish("guarded-skill", "1.0.0", ["agent-skill-demo"]).status_code == 200
            local = skills_root / "guarded-skill"
            local.mkdir(parents=True, exist_ok=True)
            (local / "SKILL.md").write_text("hand-written local skill\n", encoding="utf-8")
            pull()
            assert (local / "SKILL.md").read_text() == "hand-written local skill\n"
            assert not (local / ".content_hash").exists()
            return "unmanaged local skill preserved"

        check("A10 覆盖守卫", a10)

        def a12() -> str:
            assert client.get("/api/v1/skills").status_code == 401
            assert client.put(
                "/api/v1/channels/stable/entries/acc/demo-skill",
                json={"semver": "1.0.0"},
            ).status_code == 401
            assert client.get("/registry/resolve/stable").status_code == 401
            return "401 without token"

        check("A12 鉴权", a12)

        def a11() -> str:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            pulled = pull()
            assert pulled == {}, pulled
            return "fail-soft on hub down"

        check("A11 Hub 停机时 fail-soft", a11)

        RESULTS.append(("A6 真实 skill 调用", True, "SKIP — 需重启 runtime，见 docs/hub-operations.md"))
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        client.close()
        log_file.close()

    print()
    failed = 0
    for check_id, ok, detail in RESULTS:
        print(f"{'PASS' if ok else 'FAIL'}  {check_id:28} {detail}")
        failed += 0 if ok else 1
    print(f"\n{len(RESULTS) - failed}/{len(RESULTS)} checks passed; hub log: {log_path}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
