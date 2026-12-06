"""Skill Hub pull client。

启动期从 Skill Hub registry 拉取指定 channel 的 skill artifact，
落地到 project_sources/skills/workflow/<name>/。

配置（.env）：
  SKILL_HUB_URL     — Skill Hub 地址，如 http://localhost:8100
                      未设置时整个 pull 跳过（backward compat）
  SKILL_HUB_TOKEN   — Bearer token（与 Hub 的 API_AUTH_TOKEN 对应）
  SKILL_HUB_CHANNEL — 拉取的 channel，默认 "stable"

不变量：pull 必须在 app.lifespan 的 regenerate_all 之前完成落地，
使 skill_registry.py 的 denylist 构建对拉取结果无感知。
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import tarfile
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import httpx

from _logging import get_logger
from paths import REPO_ROOT

log = get_logger(__name__)

_SKILLS_DEST = REPO_ROOT / "project_sources" / "skills" / "workflow"
_DEFAULT_CHANNEL = "stable"

# 归属守卫：目标目录没有 .content_hash（= 非本客户端安装的）时默认不覆盖，
# 避免把仓库里手写的同名 skill 静默抹掉。SKILL_HUB_TAKEOVER=1 才接管。
_TAKEOVER_ENV = "SKILL_HUB_TAKEOVER"
_BINDINGS_ENV = "SKILL_HUB_BINDINGS_FILE"

# 已知内网 hostname — 不含 localhost：同源校验（step 3）已确保 artifact_url
# 与 hub origin 完全匹配，若 hub 本身在 localhost 则 artifact 也必须在 localhost，
# 无 SSRF 风险；列入黑名单反而误拒开发环境。
_BLOCKED_HOSTNAMES = frozenset(
    {
        "metadata.google.internal",  # GCP IMDS
        "169.254.169.254",  # AWS/GCP/Azure IMDS IP
        "kubernetes.default",
        "kubernetes.default.svc",
    }
)


def _hub_url() -> str | None:
    return os.getenv("SKILL_HUB_URL", "").strip() or None


def _hub_token() -> str:
    return os.getenv("SKILL_HUB_TOKEN", "").strip()


def _hub_channel() -> str:
    return os.getenv("SKILL_HUB_CHANNEL", _DEFAULT_CHANNEL).strip()


def poll_interval() -> int:
    """后台轮询间隔（秒）。0 表示禁用后台轮询，仅在启动期拉取一次。默认 300s。"""
    try:
        v = int(os.getenv("SKILL_HUB_POLL_INTERVAL", "300"))
        return max(0, v)
    except ValueError:
        return 300


def _headers() -> dict[str, str]:
    token = _hub_token()
    if token:
        return {"Authorization": f"Bearer {token}"}
    return {}


def _assert_safe_url(url: str, hub_origin: str) -> None:
    """确保 artifact_url 是安全的绝对 URL，且与 hub origin 同源。

    artifact_url 来自 Hub JSON 响应（半可信），防止恶意/被攻陷的 Hub
    把 runtime 引导到内网地址（SSRF）或外部恶意域名。

    检查项：
    1. 必须是绝对 URL（有 scheme + netloc），拒绝相对/协议相对 URL
    2. scheme 必须是 http 或 https
    3. hostname 必须与 hub_origin 相同（port 也要一致）
    4. hostname 不得是已知内网主机名

    DNS rebinding 防护：依赖部署层 L3 出口防火墙（见 docs/92.security.md），
    不在此做 DNS 解析（避免拖慢启动 + 误拒 localhost 开发环境）。
    """
    parsed = urlparse(url)

    # 1. 必须是绝对 URL
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"artifact_url must be absolute: {url!r}")

    # 2. scheme 必须是 http/https
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"unsupported scheme in artifact_url: {parsed.scheme!r}")

    # 3. hostname+port 必须与 hub origin 完全匹配
    hub_parsed = urlparse(hub_origin)

    def _effective_port(p, default_http: int = 80, default_https: int = 443) -> int:
        if p.port:
            return p.port
        return default_https if p.scheme == "https" else default_http

    artifact_host = (parsed.hostname or "").lower().rstrip(".")
    hub_host = (hub_parsed.hostname or "").lower().rstrip(".")
    if artifact_host != hub_host or _effective_port(parsed) != _effective_port(
        hub_parsed
    ):
        raise ValueError(
            f"artifact_url host '{artifact_host}:{_effective_port(parsed)}' "
            f"does not match hub '{hub_host}:{_effective_port(hub_parsed)}'"
        )

    # 4. 已知内网 hostname 黑名单（literal check；DNS rebinding 由 L3 防火墙兜底）
    if artifact_host in _BLOCKED_HOSTNAMES:
        raise ValueError(f"blocked hostname in artifact_url: {artifact_host}")


def _takeover_enabled() -> bool:
    return os.getenv(_TAKEOVER_ENV, "").strip().lower() in ("1", "true", "yes", "on")


def _is_managed(dest_dir: Path) -> bool:
    """本客户端安装过的目录会带 .content_hash marker。"""
    return (dest_dir / ".content_hash").is_file()


def _should_install(dest_dir: Path) -> bool:
    """不存在 → 可写；本客户端装的 → 可写；其它（仓库手写）→ 需显式接管。"""
    if not dest_dir.exists():
        return True
    if _is_managed(dest_dir):
        return True
    return _takeover_enabled()


def _bindings_path() -> Path:
    override = os.getenv(_BINDINGS_ENV, "").strip()
    if override:
        return Path(override)
    return REPO_ROOT / "project_sources" / "hub_bindings.json"


def _write_bindings(mapping: dict[str, list[str]]) -> None:
    """原子写 skill→projects 绑定清单，供 generate_projects 合并。

    Hub 的 resolve 响应里 ``projects`` 是可选的；没有绑定时删除旧文件，
    避免删掉的 skill 继续留在项目里。
    """
    payload = {
        name: projects
        for name, projects in sorted(mapping.items())
        if projects
    }
    path = _bindings_path()
    if not payload:
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp_text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    try:
        tmp.write_text(tmp_text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def pull_skills() -> dict[str, str]:
    """同步拉取。返回 {skill_id: content_hash} 已落地的映射。

    失败时 log warning 然后 return {}（不阻断启动）。
    """
    hub = _hub_url()
    if not hub:
        # 未配置 = 功能未开启,静默跳过(不打日志制造噪音)
        return {}

    channel = _hub_channel()
    log.info("[skill-hub-pull] pulling channel=%s from %s", channel, hub)

    try:
        with httpx.Client(
            base_url=hub, headers=_headers(), timeout=30, follow_redirects=False
        ) as client:
            # 1. Resolve channel → {skill_id: {semver, content_hash, artifact_url}}
            r = client.get(f"/registry/resolve/{channel}")
            r.raise_for_status()
            data = r.json()
            skills: dict = data.get("skills", {})

            if not skills:
                log.info("[skill-hub-pull] channel=%s has no published skills", channel)
                return {}

            pulled: dict[str, str] = {}
            bindings: dict[str, list[str]] = {}
            for skill_id, info in skills.items():
                content_hash: str = info["content_hash"]
                artifact_url: str = info["artifact_url"]
                name = skill_id.split("/")[-1]  # <namespace>/<name> → <name>
                dest_dir = _SKILLS_DEST / name

                projects = [
                    p for p in (info.get("projects") or []) if isinstance(p, str) and p
                ]
                if projects:
                    bindings[name] = projects

                if not _should_install(dest_dir):
                    log.warning(
                        "[skill-hub-pull] skip unmanaged local skill=%s "
                        "(set %s=1 to adopt it)",
                        name,
                        _TAKEOVER_ENV,
                    )
                    continue

                if _is_up_to_date(dest_dir, content_hash):
                    log.info("[skill-hub-pull] up-to-date skill=%s", name)
                    pulled[skill_id] = content_hash
                    continue

                # SSRF guard：artifact_url 必须与 hub origin 同源
                try:
                    _assert_safe_url(artifact_url, hub)
                except ValueError as e:
                    log.warning(
                        "[skill-hub-pull] unsafe artifact_url for %s: %s", skill_id, e
                    )
                    continue

                # 2. Download artifact
                r2 = client.get(artifact_url)
                r2.raise_for_status()

                # 3. 验证 content_hash（SHA-256），不通过则丢弃
                actual_hash = hashlib.sha256(r2.content).hexdigest()
                if actual_hash != content_hash:
                    log.warning(
                        "[skill-hub-pull] hash mismatch for skill=%s expected=%s got=%s — discarding",
                        name,
                        content_hash[:12],
                        actual_hash[:12],
                    )
                    continue

                # 4. 原子性解包：先写 tempdir，再 rename
                _extract_artifact_atomic(r2.content, dest_dir, content_hash)
                log.info(
                    "[skill-hub-pull] installed skill=%s semver=%s hash=%s",
                    name,
                    info.get("semver", "?"),
                    content_hash[:12],
                )
                pulled[skill_id] = content_hash

            _write_bindings(bindings)
            log.info(
                "[skill-hub-pull] done: %d skill(s) pulled, %d binding(s)",
                len(pulled),
                len(bindings),
            )
            return pulled

    except Exception as exc:
        log.warning("[skill-hub-pull] failed: %s — continuing without pull", exc)
        return {}


def _is_up_to_date(dest_dir: Path, content_hash: str) -> bool:
    """仅当 dest_dir/.content_hash 匹配时跳过（hash 已在下载后本地验证写入）。"""
    marker = dest_dir / ".content_hash"
    return marker.exists() and marker.read_text().strip() == content_hash


def _extract_artifact_atomic(data: bytes, dest_dir: Path, content_hash: str) -> None:
    """原子性解包 tar.gz artifact 到 dest_dir。

    流程：解包到 sibling tempdir → rename 替换 dest_dir → 写 .content_hash marker。
    任何步骤失败都不会产生半写状态的 dest_dir。
    """
    parent = dest_dir.parent
    parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(dir=parent, prefix=".tmp-skill-") as tmp_str:
        tmp_dir = Path(tmp_str)

        # 使用 Python 3.12 的 tarfile filter="data" 防路径穿越 + 拒绝 symlink/hardlink/device
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            tar.extractall(path=tmp_dir, filter="data")  # type: ignore[call-overload]

        # 写 content_hash marker（hash 来自本地验证后的值，非服务端断言）
        (tmp_dir / ".content_hash").write_text(content_hash)

        # 原子替换：先移走旧目录，再 rename tempdir
        if dest_dir.exists():
            old_backup = dest_dir.parent / f".old-{dest_dir.name}"
            shutil.move(str(dest_dir), str(old_backup))
            try:
                shutil.move(str(tmp_dir), str(dest_dir))
            except Exception:
                # rename 失败：尝试恢复旧目录
                shutil.move(str(old_backup), str(dest_dir))
                raise
            shutil.rmtree(str(old_backup), ignore_errors=True)
        else:
            shutil.move(str(tmp_dir), str(dest_dir))
