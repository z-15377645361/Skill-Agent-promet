"""Clean summary fallback / config / credential resolution."""

import pytest

from api.chat import summary as summary_mod

# ---------------------------------------------------------------------------
# SummaryConfig
# ---------------------------------------------------------------------------


def test_summary_config_disabled_when_env_flag_off(monkeypatch):
    monkeypatch.setenv("SUMMARY_ENABLED", "false")
    config = summary_mod.SummaryConfig.from_env()
    assert config.timeout < 0


def test_summary_config_uses_default_model_when_env_unset(monkeypatch):
    monkeypatch.delenv("SUMMARY_MODEL", raising=False)
    monkeypatch.delenv("ANTHROPIC_MODEL", raising=False)
    config = summary_mod.SummaryConfig.from_env()
    assert config.model == "claude-sonnet-4-6"


def test_summary_config_falls_back_to_anthropic_model(monkeypatch):
    monkeypatch.delenv("SUMMARY_MODEL", raising=False)
    monkeypatch.setenv("ANTHROPIC_MODEL", "MiniMax-M2.7")
    config = summary_mod.SummaryConfig.from_env()
    assert config.model == "MiniMax-M2.7"


def test_summary_model_env_wins_over_anthropic_model(monkeypatch):
    monkeypatch.setenv("SUMMARY_MODEL", "explicit-summary")
    monkeypatch.setenv("ANTHROPIC_MODEL", "MiniMax-M2.7")
    config = summary_mod.SummaryConfig.from_env()
    assert config.model == "explicit-summary"


def test_summary_config_resolves_credentials_prefers_api_key():
    config = summary_mod.SummaryConfig(
        api_key="primary",
        auth_token="secondary",
        base_url="https://example.com",
    )
    creds = summary_mod._resolve_credentials(config)
    assert creds == ("primary", "https://example.com")


def test_summary_config_resolves_credentials_falls_back_to_auth_token():
    config = summary_mod.SummaryConfig(api_key="", auth_token="legacy")
    creds = summary_mod._resolve_credentials(config)
    assert creds is not None
    assert creds[0] == "legacy"
    assert "minimaxi" in creds[1]


def test_summary_config_returns_none_without_credentials():
    config = summary_mod.SummaryConfig()
    assert summary_mod._resolve_credentials(config) is None


# ---------------------------------------------------------------------------
# generate_clean_summary
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_generate_clean_summary_returns_raw_when_disabled():
    config = summary_mod.SummaryConfig(timeout=-1)
    out = await summary_mod.generate_clean_summary("raw text", config=config)
    assert out == "raw text"


@pytest.mark.asyncio
async def test_generate_clean_summary_returns_raw_without_credentials():
    config = summary_mod.SummaryConfig(timeout=30, api_key="", auth_token="")
    out = await summary_mod.generate_clean_summary("raw text", config=config)
    assert out == "raw text"


@pytest.mark.asyncio
async def test_generate_clean_summary_swallows_http_error(monkeypatch):
    """Network failures must not propagate — the response cannot be blocked."""

    class _BoomClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, *args, **kwargs):
            raise RuntimeError("network down")

    monkeypatch.setattr(summary_mod.httpx, "AsyncClient", _BoomClient)
    config = summary_mod.SummaryConfig(api_key="x", timeout=30)
    out = await summary_mod.generate_clean_summary("raw", config=config)
    assert out == "raw"


@pytest.mark.asyncio
async def test_generate_clean_summary_uses_api_key_header_without_dangerous_access(
    monkeypatch,
):
    captured = {}

    class _Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "content": [{"type": "text", "text": "clean summary"}],
                "usage": {},
            }

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, *, headers, json):
            captured["url"] = url
            captured["headers"] = headers
            captured["json"] = json
            return _Response()

    monkeypatch.setattr(summary_mod.httpx, "AsyncClient", _Client)
    config = summary_mod.SummaryConfig(
        api_key="sk-api",
        auth_token="legacy-token",
        base_url="https://api.anthropic.com",
        timeout=30,
    )

    out = await summary_mod.generate_clean_summary("raw", config=config)

    assert out == "clean summary"
    headers = captured["headers"]
    assert headers["x-api-key"] == "sk-api"
    assert "Authorization" not in headers
    assert "anthropic-dangerous-direct-password-access" not in headers


@pytest.mark.asyncio
async def test_generate_clean_summary_uses_bearer_for_auth_token_without_dangerous_access(
    monkeypatch,
):
    captured = {}

    class _Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "content": [{"type": "text", "text": "clean summary"}],
                "usage": {},
            }

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, *, headers, json):
            captured["headers"] = headers
            return _Response()

    monkeypatch.setattr(summary_mod.httpx, "AsyncClient", _Client)
    config = summary_mod.SummaryConfig(
        api_key="",
        auth_token="gateway-token",
        base_url="https://api.minimaxi.com/anthropic/",
        timeout=30,
    )

    out = await summary_mod.generate_clean_summary("raw", config=config)

    assert out == "clean summary"
    headers = captured["headers"]
    assert headers["Authorization"] == "Bearer gateway-token"
    assert "x-api-key" not in headers
    assert "anthropic-dangerous-direct-password-access" not in headers
