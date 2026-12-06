"""Hub 配置：环境变量 → 不可变 settings。

所有路径相对仓库根解析（与 ``paths.REPO_ROOT`` 同源），便于用
``HUB_DB_PATH`` / ``HUB_ARTIFACT_DIR`` 在测试与容器里改指向。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

_DEFAULT_CHANNELS = ("stable", "staging")


def _repo_root() -> Path:
    # src/hub/config.py → src/hub → src → repo
    return Path(__file__).resolve().parents[2]


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc
    if value <= 0:
        raise ValueError(f"{name} must be positive, got {value}")
    return value


def _token(name: str) -> str:
    """``NAME`` 或 ``NAME_FILE``（文件优先），用于容器 secret 挂载。"""
    file_path = os.getenv(f"{name}_FILE", "").strip()
    if file_path:
        return Path(file_path).read_text(encoding="utf-8").strip()
    return os.getenv(name, "").strip()


def _public_url(raw: str) -> str:
    """校验并归一化对外地址：必须是 http(s) 绝对地址，且不带路径。

    runtime 的 ``_assert_safe_url`` 要求 artifact_url 与 ``SKILL_HUB_URL``
    host+port 完全一致，所以这里不允许带 path/query/fragment。
    """
    raw = raw.strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"HUB_PUBLIC_URL must be an absolute http(s) URL, got {raw!r}")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError(f"HUB_PUBLIC_URL must not carry a path/query: {raw!r}")
    return f"{parsed.scheme}://{parsed.netloc}"


@dataclass(frozen=True, slots=True)
class HubSettings:
    db_path: Path
    artifact_dir: Path
    public_url: str = ""
    read_token: str = ""
    write_token: str = ""
    max_artifact_bytes: int = 2 * 1024 * 1024
    max_unpacked_bytes: int = 32 * 1024 * 1024
    max_entries: int = 500
    allowed_channels: tuple[str, ...] = _DEFAULT_CHANNELS
    # 仅本机（127.0.0.1/::1）有效的免填 token 开关：
    #   "" / "0" / "off" → 关（默认）
    #   "r"              → 只自动给 read token
    #   "1"/"true"/"rw"  → read + write token
    ui_local_autologin: str = ""

    @classmethod
    def from_env(cls, repo_root: Path | None = None) -> HubSettings:
        root = repo_root or _repo_root()

        def _path(name: str, default: str) -> Path:
            raw = os.getenv(name, "").strip() or default
            path = Path(raw)
            return path if path.is_absolute() else (root / path)

        channels_raw = os.getenv("HUB_ALLOWED_CHANNELS", "").strip()
        channels = tuple(
            c.strip() for c in channels_raw.split(",") if c.strip()
        ) or _DEFAULT_CHANNELS

        return cls(
            db_path=_path("HUB_DB_PATH", "var/hub/hub.db"),
            artifact_dir=_path("HUB_ARTIFACT_DIR", "var/hub/artifacts"),
            public_url=_public_url(os.getenv("HUB_PUBLIC_URL", "")),
            read_token=_token("HUB_READ_TOKEN"),
            write_token=_token("HUB_WRITE_TOKEN"),
            max_artifact_bytes=_int_env("HUB_MAX_ARTIFACT_BYTES", 2 * 1024 * 1024),
            max_unpacked_bytes=_int_env("HUB_MAX_UNPACKED_BYTES", 32 * 1024 * 1024),
            max_entries=_int_env("HUB_MAX_ENTRIES", 500),
            allowed_channels=channels,
            ui_local_autologin=os.getenv("HUB_UI_LOCAL_AUTOLOGIN", "").strip().lower(),
        )
