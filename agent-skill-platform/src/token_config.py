"""Token 注册表加载器。

支持两种模式（优先级：文件 > 单 env var）：

单 token 模式（向后兼容）：
    API_AUTH_TOKEN=<token>
    → {"<token>": "default"}

多 token TOML 文件模式（多客户端）：
    API_AUTH_TOKENS_FILE=/path/to/tokens.toml
    → {token1: caller_name1, token2: caller_name2, ...}

TOML 格式示例：

    [default]
    name = "通用"
    token = "abc123"

    [clients.portal]
    name = "管理后台"
    token = "def456"

    [clients.datavibe]
    name = "datavibe-backend"
    token = "ghi789"

References: knowledge-engine/src/token_config.py
"""

from __future__ import annotations

import os


class TokenConfigError(ValueError):
    pass


def load_token_registry(
    tokens_file: str | None,
    single_token: str | None,
) -> dict[str, str]:
    """返回 {token: caller_name}。

    两者都未设置时返回空字典（开发模式：不鉴权）。
    优先级：tokens_file > single_token。
    """
    if not tokens_file and not single_token:
        return {}

    if tokens_file:
        return _load_toml_registry(tokens_file)

    return {single_token: "default"}  # type: ignore[index]  # guarded by `not single_token` above


def _load_toml_registry(path: str) -> dict[str, str]:
    import tomllib  # Python 3.11+ stdlib

    expanded = os.path.expanduser(path)
    if not os.path.exists(expanded):
        raise TokenConfigError(f"API_AUTH_TOKENS_FILE not found: {expanded}")

    try:
        with open(expanded, "rb") as f:
            data = tomllib.load(f)
    except Exception as exc:
        raise TokenConfigError(f"Failed to parse tokens file: {exc}") from exc

    registry: dict[str, str] = {}

    if "default" in data:
        _extract_entry(data["default"], "default", registry)

    for client_key, section in data.get("clients", {}).items():
        _extract_entry(section, client_key, registry)

    if not registry:
        raise TokenConfigError("Token file contains no valid token entries")

    return registry


def _extract_entry(section: dict, key: str, registry: dict[str, str]) -> None:
    token = section.get("token", "").strip()
    name = section.get("name", key).strip()
    if not token:
        raise TokenConfigError(f"Token entry [{key}] missing 'token' field")
    if token in registry:
        raise TokenConfigError(f"Duplicate token detected in entry [{key}]")
    registry[token] = name
