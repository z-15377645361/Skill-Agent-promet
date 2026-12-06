"""Startup production-config sanity check (``_verify_production_config``).

The check is opt-in via ``STRICT_PRODUCTION_CHECK=1``. When set, missing
``API_AUTH_TOKEN`` or empty ``CORS_ALLOWED_ORIGINS`` becomes a startup
crash instead of the existing lenient warning — so a prod deploy with
mis-set env vars dies before binding the listening socket rather than
coming up unauthenticated.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import httpx
import pytest

from api.app import _probe_llm_endpoint, _verify_production_config

_VARS = (
    "STRICT_PRODUCTION_CHECK",
    "API_AUTH_TOKEN",
    "CORS_ALLOWED_ORIGINS",
    "GATEWAY_AUTH_TOKEN",
    "GATEWAY_AUTH_TOKENS_FILE",
    "LLM_STARTUP_PROBE",
    "ANTHROPIC_BASE_URL",
    "WEB_CONCURRENCY",
    "GUNICORN_CMD_ARGS",
    "FORWARDED_ALLOW_IPS",
)


@pytest.fixture(autouse=True)
def clear_env(monkeypatch):
    """Wipe the relevant vars before every test so prior shell state can't
    leak in — tests that need a value setenv it explicitly."""
    for name in _VARS:
        monkeypatch.delenv(name, raising=False)


def test_strict_check_disabled_by_default():
    """Without ``STRICT_PRODUCTION_CHECK`` set, the function is a no-op
    regardless of missing auth / CORS — preserves dev workflow."""
    _verify_production_config()  # no raise


def test_strict_check_passes_with_full_config(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION_CHECK", "1")
    monkeypatch.setenv("API_AUTH_TOKEN", "real-token-value")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.example.com")
    monkeypatch.setenv("GATEWAY_AUTH_TOKEN", "gw-token-value")
    _verify_production_config()  # no raise


def test_strict_check_rejects_missing_gateway_token(monkeypatch):
    """The /mcp gateway mount bypasses the platform API token gate, so an unset
    gateway token would leave /mcp open. Strict mode turns that into a crash."""
    monkeypatch.setenv("STRICT_PRODUCTION_CHECK", "1")
    monkeypatch.setenv("API_AUTH_TOKEN", "real-token-value")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.example.com")
    with pytest.raises(RuntimeError, match="GATEWAY_AUTH_TOKEN"):
        _verify_production_config()


def test_strict_check_rejects_missing_auth_token(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION_CHECK", "1")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.example.com")
    with pytest.raises(RuntimeError, match="API_AUTH_TOKEN"):
        _verify_production_config()


def test_strict_check_rejects_missing_cors(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION_CHECK", "1")
    monkeypatch.setenv("API_AUTH_TOKEN", "real-token-value")
    with pytest.raises(RuntimeError, match="CORS_ALLOWED_ORIGINS"):
        _verify_production_config()


def test_strict_check_reports_all_problems_at_once(monkeypatch):
    """When both auth and CORS are missing, the error message lists both —
    avoids the "fix one, redeploy, fix the next" loop during deploy setup."""
    monkeypatch.setenv("STRICT_PRODUCTION_CHECK", "1")
    with pytest.raises(RuntimeError) as exc_info:
        _verify_production_config()
    message = str(exc_info.value)
    assert "API_AUTH_TOKEN" in message
    assert "CORS_ALLOWED_ORIGINS" in message


@pytest.mark.parametrize("truthy", ["1", "true", "yes"])
def test_strict_check_accepts_common_truthy_flags(monkeypatch, truthy):
    """Documented accepted values for the env var."""
    monkeypatch.setenv("STRICT_PRODUCTION_CHECK", truthy)
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.example.com")
    with pytest.raises(RuntimeError):
        _verify_production_config()


def test_strict_check_blank_token_is_treated_as_missing(monkeypatch):
    """Whitespace-only token doesn't count as set — matches the existing
    ``.strip()`` check in ``BearerTokenMiddleware`` setup."""
    monkeypatch.setenv("STRICT_PRODUCTION_CHECK", "1")
    monkeypatch.setenv("API_AUTH_TOKEN", "   ")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.example.com")
    with pytest.raises(RuntimeError, match="API_AUTH_TOKEN"):
        _verify_production_config()


# ---------------------------------------------------------------------------
# Multi-worker misconfig detection — see _detect_multi_worker_misconfig.
# ---------------------------------------------------------------------------


from api.app import _detect_multi_worker_misconfig


@pytest.mark.parametrize("value", ["", "1"])
def test_detect_multi_worker_passes_for_single_worker(monkeypatch, value):
    """Unset or =1 is the single-process default — no misconfig."""
    if value:
        monkeypatch.setenv("WEB_CONCURRENCY", value)
    assert _detect_multi_worker_misconfig() is None


def test_detect_multi_worker_flags_web_concurrency(monkeypatch):
    monkeypatch.setenv("WEB_CONCURRENCY", "4")
    assert _detect_multi_worker_misconfig() == "WEB_CONCURRENCY=4"


@pytest.mark.parametrize(
    "gun_args,expected_match",
    [
        ("--workers 4", "GUNICORN_CMD_ARGS"),
        ("-w 4", "GUNICORN_CMD_ARGS"),
        ("--workers=4", "GUNICORN_CMD_ARGS"),
        ("--bind 0.0.0.0:8000 --workers 8 --timeout 60", "GUNICORN_CMD_ARGS"),
    ],
)
def test_detect_multi_worker_flags_gunicorn_args(monkeypatch, gun_args, expected_match):
    monkeypatch.setenv("GUNICORN_CMD_ARGS", gun_args)
    result = _detect_multi_worker_misconfig()
    assert result is not None and expected_match in result


def test_detect_multi_worker_ignores_gunicorn_args_with_workers_one(monkeypatch):
    """A literal ``--workers 1`` is the explicit single-process declaration
    and must pass — operators sometimes spell it out for clarity."""
    monkeypatch.setenv("GUNICORN_CMD_ARGS", "--bind 0.0.0.0:8000 --workers 1")
    assert _detect_multi_worker_misconfig() is None


def test_detect_multi_worker_ignores_non_numeric_value(monkeypatch):
    """Garbage values shouldn't crash the detector — under-detect rather than
    misparse (operators see their malformed env on startup error anyway)."""
    monkeypatch.setenv("WEB_CONCURRENCY", "auto")
    assert _detect_multi_worker_misconfig() is None


def test_strict_check_rejects_web_concurrency_gt_one(monkeypatch):
    """The whole point of the new check: silent multi-worker corruption
    becomes a startup crash."""
    monkeypatch.setenv("STRICT_PRODUCTION_CHECK", "1")
    monkeypatch.setenv("API_AUTH_TOKEN", "real-token-value")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.example.com")
    monkeypatch.setenv("GATEWAY_AUTH_TOKEN", "gw-token-value")
    monkeypatch.setenv("WEB_CONCURRENCY", "4")
    with pytest.raises(RuntimeError, match="Multi-worker"):
        _verify_production_config()


def test_strict_check_rejects_gunicorn_workers(monkeypatch):
    monkeypatch.setenv("STRICT_PRODUCTION_CHECK", "1")
    monkeypatch.setenv("API_AUTH_TOKEN", "real-token-value")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.example.com")
    monkeypatch.setenv("GATEWAY_AUTH_TOKEN", "gw-token-value")
    monkeypatch.setenv("GUNICORN_CMD_ARGS", "--workers 8")
    with pytest.raises(RuntimeError, match="Multi-worker"):
        _verify_production_config()


def test_strict_check_multi_worker_unenforced_without_strict_flag(monkeypatch):
    """Dev workflow must not break: WEB_CONCURRENCY > 1 alone (without the
    strict flag) is a no-op, matching the auth/CORS pattern. Strict mode
    is the explicit opt-in to production guardrails."""
    monkeypatch.setenv("WEB_CONCURRENCY", "4")
    _verify_production_config()  # no raise


# ---------------------------------------------------------------------------
# FORWARDED_ALLOW_IPS=* rejection — fires regardless of STRICT mode, matching
# the CORS=* pattern: '*' is never a legitimate value, so the error message
# should reach operators in dev too.
# ---------------------------------------------------------------------------


def test_forwarded_allow_ips_unset_is_ok():
    """Empty / unset is the default — uvicorn falls back to 127.0.0.1."""
    _verify_production_config()  # no raise


@pytest.mark.parametrize("value", ["10.0.0.5", "10.0.0.5,10.0.0.6", "192.168.1.0/24"])
def test_forwarded_allow_ips_explicit_list_is_ok(monkeypatch, value):
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", value)
    _verify_production_config()  # no raise


@pytest.mark.parametrize("value", ["*", " * ", "10.0.0.5,*", "*,10.0.0.5"])
def test_forwarded_allow_ips_star_rejected_outside_strict(monkeypatch, value):
    """Hard error even when STRICT_PRODUCTION_CHECK is unset — '*' is a
    fundamental security mistake (any client can forge XFF)."""
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", value)
    with pytest.raises(ValueError, match="FORWARDED_ALLOW_IPS"):
        _verify_production_config()


def test_forwarded_allow_ips_star_rejected_inside_strict(monkeypatch):
    """Same hard error inside strict mode — the check runs before the
    STRICT gate so the message is identical in both modes."""
    monkeypatch.setenv("STRICT_PRODUCTION_CHECK", "1")
    monkeypatch.setenv("API_AUTH_TOKEN", "real-token-value")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "https://app.example.com")
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    with pytest.raises(ValueError, match="FORWARDED_ALLOW_IPS"):
        _verify_production_config()


# ---------------------------------------------------------------------------
# LLM endpoint probe — opt-in pre-bind reachability smoke test.
# ---------------------------------------------------------------------------


def _mock_response(status_code: int, body: str) -> MagicMock:
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.text = body
    return resp


def test_probe_disabled_by_default():
    """Without ``LLM_STARTUP_PROBE`` set, the function is a no-op even if
    no network would be reachable."""
    _probe_llm_endpoint()  # no raise


def test_probe_passes_on_clean_upstream_response(monkeypatch):
    """Any non-proxy-signature body means we reached the upstream — even a
    401/403 from the LLM API itself is fine (creds are out of scope)."""
    monkeypatch.setenv("LLM_STARTUP_PROBE", "1")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://api.example.com")
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = _mock_response(
        401, '{"error": {"type": "authentication_error"}}'
    )
    with patch("httpx.Client", return_value=mock_client):
        _probe_llm_endpoint()  # no raise


def test_probe_raises_on_squid_block(monkeypatch):
    """Squid's error page in the body must trigger an actionable RuntimeError
    naming the host + pointing at ``deploy/squid.conf``."""
    monkeypatch.setenv("LLM_STARTUP_PROBE", "1")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://api.new-provider.example")
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = _mock_response(
        403, "ERROR: The requested URL could not be retrieved\n..."
    )
    with patch("httpx.Client", return_value=mock_client):
        with pytest.raises(RuntimeError, match=r"squid\.conf"):
            _probe_llm_endpoint()


def test_probe_raises_on_connect_error(monkeypatch):
    monkeypatch.setenv("LLM_STARTUP_PROBE", "1")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://api.example.com")
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.side_effect = httpx.ConnectError(
        "Cannot connect to host"
    )
    with patch("httpx.Client", return_value=mock_client):
        with pytest.raises(RuntimeError, match="cannot reach"):
            _probe_llm_endpoint()


def test_probe_raises_on_timeout(monkeypatch):
    monkeypatch.setenv("LLM_STARTUP_PROBE", "1")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://api.example.com")
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.side_effect = httpx.ConnectTimeout(
        "timeout"
    )
    with patch("httpx.Client", return_value=mock_client):
        with pytest.raises(RuntimeError, match="cannot reach"):
            _probe_llm_endpoint()


def test_probe_defaults_to_anthropic_when_base_url_unset(monkeypatch):
    """No ``ANTHROPIC_BASE_URL`` → probe still runs against the public
    Anthropic endpoint; this matches the SDK's own default."""
    monkeypatch.setenv("LLM_STARTUP_PROBE", "1")
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = _mock_response(
        200, '{"id": "ok"}'
    )
    with patch("httpx.Client", return_value=mock_client):
        _probe_llm_endpoint()
    posted_url = mock_client.__enter__.return_value.post.call_args.args[0]
    assert posted_url.startswith("https://api.anthropic.com")
