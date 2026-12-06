"""Typed application configuration.

Every env-driven knob funnels through one ``Settings`` (pydantic-settings)
object instead of scattered ``os.getenv`` calls — so each value is parsed and
type-checked in a single place. The module-level constants below remain the
public surface (``from src.config import DATAVIBE_DB`` etc.) and derive from
that single ``settings`` instance; reloading this module re-instantiates
``Settings`` and re-reads the environment (the test suite relies on this).

Three values are read as RAW strings on ``Settings`` and parsed by hand below
rather than via pydantic field types — pydantic-settings would otherwise change
behaviour we depend on:

  * comma-separated lists (CORS / CSRF) — pydantic would JSON-decode a ``list``
    field from env instead of splitting on commas;
  * the user-id whitelist — we need to capture *bad* (non-integer) tokens for a
    loud startup error, not silently drop them;
  * ``SSO_COOKIE_SECURE`` — bespoke "only the literal ``true`` is truthy" rule
    (``YES``/``1`` ⇒ False), stricter-than-pydantic on purpose: secure-by-typo
    should never accidentally turn cookies insecure.
"""

from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict

# Populate os.environ from .env for the WHOLE process — late readers
# (results.py / observability.py / ratelimit.py) read os.environ directly at
# call time, so we can't rely on pydantic's own env_file loading alone.
# ``Settings()`` below then reads the already-populated os.environ.
load_dotenv()


class Settings(BaseSettings):
    """Single typed source for every environment-driven knob.

    ``case_sensitive=False`` → field ``agent_platform_url`` binds env
    ``AGENT_PLATFORM_URL``. ``extra="ignore"`` → unrelated env vars (the SDK's
    own ``SSO_*`` knobs, shell noise) don't trip validation.
    """

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    # agent-skill-platform API
    agent_platform_url: str = "http://localhost:8000"
    agent_platform_api_key: str = ""

    # datavibe-backend
    datavibe_port: int = 8001
    # DB path is required — no default here (the startup validator hard-fails on
    # empty). A hardcoded "datavibe.db" would silently land in the container's
    # working directory (typically not a persistent volume), losing all
    # conversation history on every pod restart.
    datavibe_db: str = ""
    datavibe_results_dir: str = "results"
    datavibe_reconcile_concurrency: int = 4

    # Raw strings (field names bind their UPPERCASE env vars via
    # case_sensitive=False); split/parsed into the public constants below.
    cors_allowed_origins: str = "http://localhost:5173"
    csrf_allowed_origins: str | None = None
    access_whitelist_user_ids: str = ""
    sso_cookie_secure: str = "true"

    sso_default_tenant_id: int = 0
    sso_post_login_url: str = "/"
    sso_dev_fake_user_id: int = 0

    datavibe_reports_per_user: int = 3
    credits_per_user: int = 5
    tokens_per_credit: int = 1000000

    datavibe_env: str = ""


settings = Settings()


# ---------------------------------------------------------------------------
# Public constants — derived from the single ``settings`` instance. Kept as
# module-level names so existing ``from src.config import X`` call sites and
# the reload-based tests keep working unchanged.
# ---------------------------------------------------------------------------

AGENT_PLATFORM_URL = settings.agent_platform_url
AGENT_PLATFORM_API_KEY = settings.agent_platform_api_key

DATAVIBE_PORT = settings.datavibe_port
DATAVIBE_DB = settings.datavibe_db
DATAVIBE_RESULTS_DIR = settings.datavibe_results_dir
DATAVIBE_RECONCILE_CONCURRENCY = settings.datavibe_reconcile_concurrency

# CORS
CORS_ALLOWED_ORIGINS = [o.strip() for o in settings.cors_allowed_origins.split(",") if o.strip()]

# CSRF Origin/Referer allowlist for state-changing requests. Defaults to the
# CORS list (the common case: same origins should be able to both call and
# mutate). Decoupled because the two questions are different — CORS controls
# who can CALL the API at all (browser preflight); CSRF controls who can
# MUTATE state on a cookie-authed session. A deploy that wants stricter
# mutation rules than read rules sets CSRF_ALLOWED_ORIGINS explicitly.
_CSRF_RAW = settings.csrf_allowed_origins
CSRF_ALLOWED_ORIGINS = (
    [o.strip() for o in _CSRF_RAW.split(",") if o.strip()]
    if _CSRF_RAW is not None
    else list(CORS_ALLOWED_ORIGINS)
)

# Colab SSO — SDK reads its own env (SSO_BASE_URL, OAUTH2_CLIENT_*, etc.)
# directly via SSOConfig(); the values below only configure SSORouter wiring.
#
# SSO_DEFAULT_TENANT_ID is only meaningful for:
#   1) SSO_DEV_FAKE_USER_ID 模式合成假 token 时填占位（auth.py:185）
#   2) 多租户部署需要写死单一租户时（auth.py:47, 传给 SSORouter）
# 真实 SSO 流程的 tenant_id 由 inspect_token 从 SSO 响应里读出来
# (OAuth2AccessToken.tenant_id, oauth2.py:127), 不依赖此环境变量。
# 单租户接入方留空即可：SDK 不会往 SSO 发 tenant-id header,
# SSO 自行根据 authorization code 推断。
SSO_DEFAULT_TENANT_ID = settings.sso_default_tenant_id
SSO_POST_LOGIN_URL = settings.sso_post_login_url
# 默认对齐 colab-sso-sdk (SSORouter cookie_secure=True): 安全为先。
# 仅在明文 HTTP localhost 开发时显式设 SSO_COOKIE_SECURE=false。
# 只有字面 "true"（忽略大小写）为真——YES/1 等一律视为 False，杜绝"误打字反而把
# 安全 cookie 关掉"。
SSO_COOKIE_SECURE = settings.sso_cookie_secure.lower() == "true"

# Dev-only auth bypass. Non-zero value short-circuits `current_user` and
# returns a fake OAuth2AccessToken with this user_id. NEVER set in prod —
# the local redirect_uri can't be whitelisted yet, so this is the only way
# to exercise the post-login flow on a developer's machine until deploy.
SSO_DEV_FAKE_USER_ID = settings.sso_dev_fake_user_id

# Account access whitelist — OFF by default. When non-empty, ONLY these SSO
# user_ids may use the functional API (/api/sessions, /messages, resources,
# share, SSE stream); everyone else gets 403. Empty / unset → feature disabled,
# every authenticated user is allowed (preserves prior behaviour). Enforced by
# the ``require_whitelisted_user`` dependency, deliberately NOT on /sso/auth/me — a
# non-whitelisted user can still complete SSO and see who they are, but every
# "use the system" call is rejected. Comma-separated integer user_ids, e.g.
# ``ACCESS_WHITELIST_USER_IDS=1001,1002``. Malformed entries are a fail-fast
# startup error (see ``_validate_always``) rather than being silently dropped —
# a typo that emptied the set would otherwise re-open the system to everyone.


def _parse_user_id_whitelist(raw: str) -> "tuple[frozenset[int], list[str]]":
    """Parse a comma-separated user_id list into ``(ids, bad_tokens)``.

    Blank entries are ignored; non-integer entries are collected into
    ``bad_tokens`` so the startup validator can reject the config loudly.
    Pure (no module-state mutation, no logging) so it's unit-testable and
    safe to call before logging is configured."""
    ids: set[int] = set()
    bad: list[str] = []
    for tok in raw.split(","):
        tok = tok.strip()
        if not tok:
            continue
        try:
            ids.add(int(tok))
        except ValueError:
            bad.append(tok)
    return frozenset(ids), bad


ACCESS_WHITELIST_USER_IDS, _ACCESS_WHITELIST_BAD_TOKENS = _parse_user_id_whitelist(
    settings.access_whitelist_user_ids
)

# Per-user lifetime cap on COMPLETED reports (sessions whose workflow
# reached ``is_final=true``). When a user already has this many done
# sessions, ``POST /api/sessions`` rejects new ones with 403. Cap is on
# extant rows — deleting a finished session frees a slot back up.
# Set via env to tune without code change (e.g. internal demo accounts
# get a higher cap by overriding this in the deployment manifest).
DATAVIBE_REPORTS_PER_USER = settings.datavibe_reports_per_user

# Credit-based usage quota (frontend-facing concept). Internal accounting
# still tracks raw tokens in the DB (see ``user_quota.cumulative_tokens``)
# but the API never exposes that figure — only a ``credit_used_percentage``
# derived from the two knobs below. Both are env-tunable so the cap or the
# token-per-credit ratio can shift without a code change; the concept itself
# may be replaced (hence the indirection — keep DB schema stable, swap the
# read-time math).
CREDITS_PER_USER = settings.credits_per_user
TOKENS_PER_CREDIT = settings.tokens_per_credit

# Explicit deployment-environment marker. When set to ``production`` /
# ``prod`` / ``live``, ``validate_for_startup`` hard-fails if the dev
# auth bypass (``SSO_DEV_FAKE_USER_ID``) is also set — the previous
# warning-only behaviour meant a single misconfigured env var could
# silently merge every visitor's traffic into one shared "fake user"
# account. Leaving ``DATAVIBE_ENV`` unset preserves the local-dev path
# (no extra config required on a developer's machine).
DATAVIBE_ENV = settings.datavibe_env.strip().lower()
_PROD_ENV_VALUES = frozenset({"production", "prod", "live"})


# ---------------------------------------------------------------------------
# Business → (platform project, skill) mapping
#
# The frontend / API only sees abstract "business" identifiers. Backend maps
# them to the concrete platform coordinates. Today there's just one business
# (datavibe), so the only public business id is "datavibe" itself; future
# additions add a row here without touching the public surface.
# ---------------------------------------------------------------------------

DEFAULT_BUSINESS = "datavibe"

BUSINESS_MAP: dict[str, tuple[str, str]] = {
    # business_id  →  (platform project_name, platform skill_name)
    "datavibe": ("datavibe_v2", "datavibe-research-orchestrator"),
}


def resolve_business(business_id: str | None) -> tuple[str, str]:
    """Return (project_name, skill_name) for the given business id.

    Falls back to ``DEFAULT_BUSINESS`` when None — keeps the API simple
    while there's only one business in production. Raises ``KeyError`` for
    unknown ids so misconfigured clients fail loud."""
    bid = business_id or DEFAULT_BUSINESS
    return BUSINESS_MAP[bid]


# ---------------------------------------------------------------------------
# Startup configuration validation
# ---------------------------------------------------------------------------
#
# Background: the previous setup pulled every value via ``os.getenv(name,
# default)``. Missing or empty values silently produced broken behaviour
# at the FIRST request that touched them — minutes after deploy, after
# an oncall page. We want the container to fail to start instead.
#
# Two tiers:
#
# 1. ``_validate_always`` — required regardless of dev/prod. These break
#    the basic boot path even on a developer's machine.
# 2. ``_validate_production`` — additionally enforced when SSO real-mode
#    is on (i.e. ``SSO_DEV_FAKE_USER_ID == 0``). The dev fake-user mode
#    intentionally lets you boot without SSO credentials.
#
# Called from ``main.py``'s ``lifespan`` startup. ``ConfigError`` is a
# plain ``RuntimeError`` so uvicorn surfaces it on stderr and exits with
# a non-zero code; orchestrators (k8s, systemd) restart-loop visibly.


class ConfigError(RuntimeError):
    """Raised on missing / invalid env at startup."""


def _validate_always() -> list[str]:
    errors: list[str] = []
    if not AGENT_PLATFORM_URL:
        errors.append("AGENT_PLATFORM_URL is required")
    elif not (
        AGENT_PLATFORM_URL.startswith("http://") or AGENT_PLATFORM_URL.startswith("https://")
    ):
        errors.append(f"AGENT_PLATFORM_URL must be a full http(s) URL (got {AGENT_PLATFORM_URL!r})")
    if not CORS_ALLOWED_ORIGINS:
        errors.append(
            "CORS_ALLOWED_ORIGINS is required (comma-separated list of "
            "exact frontend origins; no wildcards because cookies require "
            "credentialed CORS)"
        )
    if not DATAVIBE_DB:
        errors.append("DATAVIBE_DB is required")
    if DATAVIBE_RECONCILE_CONCURRENCY < 1:
        errors.append("DATAVIBE_RECONCILE_CONCURRENCY must be >= 1")
    if _ACCESS_WHITELIST_BAD_TOKENS:
        errors.append(
            "ACCESS_WHITELIST_USER_IDS must be a comma-separated list of "
            "integer user_ids; got non-integer entries: "
            f"{_ACCESS_WHITELIST_BAD_TOKENS!r}. Fix or unset the var (unset "
            "disables the whitelist)."
        )
    return errors


def _validate_production() -> list[str]:
    errors: list[str] = []
    # 必填 SSO 字段名以 SDK 的 SSOConfig 为唯一事实源——不再本地硬编码一份
    # 会和 SDK 漂移的清单。unconfigured_fields() 返回仍为空 / 仍是占位默认值
    # 的字段（也覆盖了从 .sso.env 读取的情况，比单纯 os.getenv 更准）。
    from colab_sso import SSOConfig

    for name in SSOConfig().unconfigured_fields():
        errors.append(
            f"{name} is required in production (SSO_DEV_FAKE_USER_ID is 0). "
            "See docs/DEPLOY.md for the SSO env contract."
        )
    # SSO_DEFAULT_TENANT_ID 故意不校验：真实 SSO 流程的 tenant_id 由
    # inspect_token 从 SSO 响应读出，不依赖此变量。仅 dev fake-user 模式
    # 才用它合成假 token (config.py 注释 + auth.py:185)。
    if not SSO_COOKIE_SECURE:
        # Not a hard fail — dev-on-localhost may legitimately want
        # cookie_secure=false even with real SSO during integration. Log
        # it loudly so a prod deploy can't accidentally ship with
        # secure=false unnoticed.
        errors.append(
            "SSO_COOKIE_SECURE=false in production mode — cookies will be "
            "sent over plain HTTP. Set SSO_COOKIE_SECURE=true behind HTTPS."
        )
    return errors


def validate_for_startup() -> None:
    """Fail fast if required env is missing.

    Called from the FastAPI lifespan startup hook. Raises ``ConfigError``
    listing every problem so the operator sees them all at once instead
    of fixing one, restarting, hitting the next.
    """
    errors = _validate_always()
    # Hard guard: ``DATAVIBE_ENV=production`` and ``SSO_DEV_FAKE_USER_ID``
    # are mutually exclusive. Without this, a deploy that accidentally
    # exports the dev fake-user env var would silently auth every
    # incoming request as that one user_id — i.e. user A's sessions
    # would appear under user B's account, the worst possible failure
    # mode for a per-user data product. The previous design relied on a
    # stderr warning only; loud warnings are not load-bearing in a
    # container fleet, so promote to a boot-time crash.
    if DATAVIBE_ENV in _PROD_ENV_VALUES and SSO_DEV_FAKE_USER_ID:
        errors.append(
            f"SSO_DEV_FAKE_USER_ID={SSO_DEV_FAKE_USER_ID} is set together "
            f"with DATAVIBE_ENV={DATAVIBE_ENV!r}. The dev auth bypass MUST "
            "NOT be enabled in production — it auths every request as the "
            "configured user_id, collapsing all visitors into one shared "
            "account. Unset SSO_DEV_FAKE_USER_ID or DATAVIBE_ENV."
        )
    if SSO_DEV_FAKE_USER_ID == 0:
        errors.extend(_validate_production())
    if errors:
        raise ConfigError(
            "Datavibe backend cannot start — configuration errors:\n  - " + "\n  - ".join(errors)
        )
