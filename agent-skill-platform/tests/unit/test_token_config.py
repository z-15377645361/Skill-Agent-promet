"""token_config.load_token_registry — 单 token + TOML 多 token 两种模式。"""

from __future__ import annotations

import textwrap

import pytest

from token_config import TokenConfigError, load_token_registry

# ---------------------------------------------------------------------------
# 空 / 开发模式
# ---------------------------------------------------------------------------


def test_no_args_returns_empty_registry():
    assert load_token_registry(None, None) == {}


# ---------------------------------------------------------------------------
# 单 token 模式
# ---------------------------------------------------------------------------


def test_single_token_maps_to_default_caller():
    registry = load_token_registry(None, "abc123")
    assert registry == {"abc123": "default"}


# ---------------------------------------------------------------------------
# TOML 多 token 模式
# ---------------------------------------------------------------------------


def _write_toml(tmp_path, content: str) -> str:
    p = tmp_path / "tokens.toml"
    p.write_text(textwrap.dedent(content))
    return str(p)


def test_toml_default_section(tmp_path):
    path = _write_toml(
        tmp_path,
        """
        [default]
        name = "通用"
        token = "tok-default"
        """,
    )
    registry = load_token_registry(path, None)
    assert registry == {"tok-default": "通用"}


def test_toml_clients_section(tmp_path):
    path = _write_toml(
        tmp_path,
        """
        [default]
        name = "通用"
        token = "tok-a"

        [clients.portal]
        name = "管理后台"
        token = "tok-b"

        [clients.datavibe]
        name = "datavibe-backend"
        token = "tok-c"
        """,
    )
    registry = load_token_registry(path, None)
    assert registry == {
        "tok-a": "通用",
        "tok-b": "管理后台",
        "tok-c": "datavibe-backend",
    }


def test_toml_file_takes_priority_over_single_token(tmp_path):
    """tokens_file wins when both are provided."""
    path = _write_toml(
        tmp_path,
        """
        [default]
        name = "file-caller"
        token = "file-token"
        """,
    )
    registry = load_token_registry(path, "env-token")
    assert "file-token" in registry
    assert "env-token" not in registry


def test_toml_missing_file_raises():
    with pytest.raises(TokenConfigError, match="not found"):
        load_token_registry("/nonexistent/path/tokens.toml", None)


def test_toml_missing_token_field_raises(tmp_path):
    path = _write_toml(
        tmp_path,
        """
        [default]
        name = "no-token-here"
        """,
    )
    with pytest.raises(TokenConfigError, match="missing 'token'"):
        load_token_registry(path, None)


def test_toml_duplicate_token_raises(tmp_path):
    path = _write_toml(
        tmp_path,
        """
        [default]
        name = "first"
        token = "same-token"

        [clients.second]
        name = "second"
        token = "same-token"
        """,
    )
    with pytest.raises(TokenConfigError, match=r"[Dd]uplicate"):
        load_token_registry(path, None)


def test_toml_empty_file_raises(tmp_path):
    path = _write_toml(tmp_path, "")
    with pytest.raises(TokenConfigError, match="no valid token"):
        load_token_registry(path, None)
