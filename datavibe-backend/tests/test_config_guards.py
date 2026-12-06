"""Boot-time config validation guards.

Coverage:
- ``DATAVIBE_ENV=production`` + ``SSO_DEV_FAKE_USER_ID`` set → hard fail
  (the dev auth bypass would otherwise auth every request as the same
  fake user and silently merge all visitors into one account).
- Either env unset / dev-shaped → boots cleanly.

These tests exercise ``validate_for_startup`` directly because that's the
function the lifespan hook calls before opening any sockets — exactly
where we want a misconfigured prod deploy to crash instead of warning.
"""

from __future__ import annotations

import importlib

import pytest

# Avoid relying on the test conftest's auth bypass for this file —
# config.py reads env at import time, so we reload it inside each test
# under different env values.


def _reload_config(monkeypatch, *, env: str | None, fake_user: str | None):
    """Reset env to the test fixture, then re-import ``src.config`` so
    the module-level constants reflect the new state.

    Note: ``config.py`` calls ``load_dotenv()`` at module import time,
    which would re-inject any developer-local ``.env`` values on reload
    UNLESS the relevant env var already exists in ``os.environ``. So
    instead of ``delenv``, we explicitly set the "absent" state to ``""``
    (DATAVIBE_ENV) or ``"0"`` (SSO_DEV_FAKE_USER_ID) — both are the
    sentinel "unset" values the production code already special-cases."""
    monkeypatch.setenv("DATAVIBE_ENV", env or "")
    monkeypatch.setenv("SSO_DEV_FAKE_USER_ID", fake_user or "0")
    # Keep ``_validate_always`` happy — these are required regardless.
    monkeypatch.setenv("AGENT_PLATFORM_URL", "http://localhost:8000")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "http://localhost:3000")
    monkeypatch.setenv("DATAVIBE_DB", "/tmp/test-config-guard.db")
    from src import config

    return importlib.reload(config)


def test_prod_env_plus_fake_user_id_hard_fails(monkeypatch):
    """The whole point of the guard: prod + dev-bypass = boot crash."""
    config = _reload_config(monkeypatch, env="production", fake_user="1001")
    with pytest.raises(config.ConfigError) as exc_info:
        config.validate_for_startup()
    msg = str(exc_info.value)
    assert "SSO_DEV_FAKE_USER_ID" in msg
    assert "production" in msg.lower() or "DATAVIBE_ENV" in msg


def test_prod_env_alternate_spellings_also_hard_fail(monkeypatch):
    """``prod`` and ``live`` count as production too — make sure the
    operator's choice of spelling doesn't accidentally bypass the gate."""
    for spelling in ("prod", "PROD", "live", "Production"):
        config = _reload_config(monkeypatch, env=spelling, fake_user="1001")
        with pytest.raises(config.ConfigError):
            config.validate_for_startup()


def test_dev_env_with_fake_user_id_boots_clean(monkeypatch):
    """Default local-dev shape: ``DATAVIBE_ENV`` unset, fake user on.
    Must still boot — this is how every developer's machine runs."""
    config = _reload_config(monkeypatch, env=None, fake_user="1001")
    # No raise.
    config.validate_for_startup()


def test_prod_env_without_fake_user_id_uses_normal_prod_path(monkeypatch):
    """``DATAVIBE_ENV=production`` with no fake-user override falls
    through to ``_validate_production`` (which complains about missing
    SSO env vars). That's the existing prod-readiness check — the new
    guard layer must NOT short-circuit it."""
    config = _reload_config(monkeypatch, env="production", fake_user=None)
    with pytest.raises(config.ConfigError) as exc_info:
        config.validate_for_startup()
    msg = str(exc_info.value)
    # The errors should be _validate_production's complaints about
    # missing SSO_* vars, NOT the new prod+fake-user guard's "is set
    # together with DATAVIBE_ENV" message.
    assert "is set together with DATAVIBE_ENV" not in msg
    # Any one of the SSO env vars _validate_production checks should
    # surface (which is missing depends on the dev's .env, so don't
    # pin to a specific name — just confirm _validate_production ran).
    assert "is required in production" in msg


def test_explicit_dev_env_with_fake_user_id_boots(monkeypatch):
    """``DATAVIBE_ENV=dev`` (anything not in the prod set) + fake user
    is the documented dev shape — boots without issue."""
    config = _reload_config(monkeypatch, env="dev", fake_user="42")
    config.validate_for_startup()
