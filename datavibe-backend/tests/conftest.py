"""Shared pytest setup for the backend test suite.

Forces a single temp SQLite DB and disables the dev auth bypass BEFORE
any test file imports ``src.*``. This prevents two issues:

1. ``src.sessions.DATAVIBE_DB`` is captured at module import time. If
   each test file sets its own ``os.environ["DATAVIBE_DB"]``, only the
   FIRST file to import takes effect — subsequent files silently share
   the first file's DB path and step on each other's data.

2. ``main.SSO_DEV_FAKE_USER_ID`` is similarly captured. Without forcing
   it to 0 here, the developer's ``.env`` (which has it set to 1001 for
   local UI testing) bleeds into the test process and every
   "unauthenticated" test would silently masquerade as user 1001.
"""

import os
import tempfile

# delete=False 故意：此临时文件要作为整个测试会话的 DB 路径长存，不能随 with 块销毁——
# 用上下文管理器反而是错误语义。
_TMP_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)  # noqa: SIM115
_TMP_DB.close()
# Clear ROOT_PATH so the app starts with root_path="" in tests.
# The `test_root_path_prefix_preserved_in_redirect` test explicitly sets
# it to "/be" to verify the prefix-preservation behaviour — that test is
# unaffected by this blanket reset.
os.environ["ROOT_PATH"] = ""
os.environ["DATAVIBE_DB"] = _TMP_DB.name
os.environ["AGENT_PLATFORM_URL"] = "http://platform.test"
os.environ["SSO_DEV_FAKE_USER_ID"] = "0"
# Pin a tenant id so SSORouter import-time construction is happy
# (default 0 = "unset" — fine after SDK refactor, harmless either way).
os.environ.setdefault("SSO_DEFAULT_TENANT_ID", "1")
# Lock CORS / CSRF allowlist to the origin tests POST with. Don't rely
# on the developer's `.env` — CI has no `.env`, so falling through to the
# default `http://localhost:5173` mismatches `origin: http://localhost:3000`
# and trips CSRF (→ 403).
os.environ.setdefault("CORS_ALLOWED_ORIGINS", "http://localhost:3000")
# Force HSTS off in tests: SSO_COOKIE_SECURE default flipped to true to
# match the SDK, but test_hsts_only_when_cookie_secure asserts HSTS is
# absent in plain-HTTP dev mode. Explicit > implicit.
os.environ.setdefault("SSO_COOKIE_SECURE", "false")
# Set the quota cap so quota tests exercise the real cap logic.
# The dev .env has this at 999 which would bypass all quota enforcement.
os.environ.setdefault("DATAVIBE_REPORTS_PER_USER", "3")

# Re-export so test files can find the path if they want to inspect it.
TMP_DB_PATH = _TMP_DB.name


# ---------------------------------------------------------------------------
# Shared helpers + autouse DB reset.
#
# Most session-aware test files (test_ratelimit / test_resources /
# test_quota / test_session_lifecycle / test_credit_usage) need the same
# three pieces of plumbing:
#   1. an ``OAuth2AccessToken`` factory bound to a per-test user_id
#   2. a way to override the ``current_user`` dependency to that token
#   3. a fresh SQLite DB before every test (autouse)
#
# Inlining all three in each file produced ~80 LOC of identical
# boilerplate. They live here now; per-file constants like
# ``_USER_A = 1`` stay where they are (different files pick different
# ids on purpose to surface cross-user leaks).
# ---------------------------------------------------------------------------

# Late imports — these can't sit at top-of-file because the os.environ
# setup above MUST run before ``src.*`` imports (see docstring §1/§2).
import pytest  # noqa: E402
from colab_sso.core.oauth2 import OAuth2AccessToken  # noqa: E402

from src import auth, main, sessions  # noqa: E402


def make_user_token(user_id: int) -> OAuth2AccessToken:
    """Synthesize an SSO token for the given user_id. ``exp`` is the
    far-future sentinel — these tokens never naturally expire mid-test."""
    return OAuth2AccessToken(
        tenant_id=1,
        user_id=user_id,
        exp=2_000_000_000,
        scopes=[],
        expires_in=3600,
    )


def override_current_user(user_id: int) -> None:
    """Install the ``current_user`` dependency override for the given
    user. Reverted automatically by the ``_init_db`` autouse fixture's
    teardown so cross-test leaks don't happen."""
    main.app.dependency_overrides[auth.current_user] = lambda: make_user_token(user_id)


@pytest.fixture(autouse=True)
async def _init_db():
    """Per-test DB reset + ``current_user`` override teardown.

    Runs before EVERY test in the directory. Each test starts with an
    empty SQLite file at ``TMP_DB_PATH`` and ends with the dependency
    overrides cleared — no per-file ``@pytest.fixture(autouse=True)``
    duplication needed.
    """
    if os.path.exists(TMP_DB_PATH):
        os.unlink(TMP_DB_PATH)
    await sessions.init_db()
    yield
    main.app.dependency_overrides.pop(auth.current_user, None)
