"""Shared configuration builder for ClaudeSDKClient.

Centralises ClaudeAgentOptions construction and project-path resolution
so that CLI runner and API adapter share the same security policy.
"""

import os
import tomllib
from pathlib import Path
from typing import Any, cast

from claude_agent_sdk import ClaudeAgentOptions, HookMatcher
from claude_agent_sdk.types import HookCallback, HookEvent

from api.sdk_stderr import make_sdk_stderr_handler
from config_prompt import (
    _ARTIFACT_REPAIR_POLICY as _ARTIFACT_REPAIR_POLICY,
)
from config_prompt import (
    _EXECUTION_ENVIRONMENT as _EXECUTION_ENVIRONMENT,
)
from config_prompt import (
    _TOOL_DISPATCH_POLICY as _TOOL_DISPATCH_POLICY,
)
from config_prompt import (
    _UNTRUSTED_DATA_ANCHOR as _UNTRUSTED_DATA_ANCHOR,
)
from config_prompt import (
    build_system_prompt,
)


class ProjectNotFoundError(ValueError):
    """Raised when a project directory does not exist."""


class UpstreamProfileError(ValueError):
    """Raised when a project's ``upstream`` label is set but its ``.env`` profile
    (``UPSTREAM_<KEY>_AUTH`` / ``_MODEL``) is incomplete. Fail loud — a half-
    configured profile must never silently fall back to the global default and
    route a project to the wrong model."""


class UpstreamOptionError(ValueError):
    """Raised when a request asks for an ``upstream`` label not in the project's
    ``upstream_options`` allowlist. Fail loud (→ HTTP 400) — never silently serve
    a different model than the caller asked for."""


_DEFAULT_REQUEST_TIMEOUT_SECONDS = int(os.getenv("REQUEST_TIMEOUT_SECONDS", "1800"))
# SDK turn cap per session — accumulates across /chat and /continue (resume
# does NOT reset the counter). 150 fits long datavibe-style workflows where
# the orchestrator fans out to multiple downstream skills; bump via env if
# a workflow trips the SDK's max_turns stop_reason. See
# docs/03.skill-execution-protocol.md §7 for the full resource-cap matrix.
_MAX_TURNS = int(os.getenv("MAX_TURNS", "150"))


# USD hard cap per session — claude-agent-sdk 0.1.x ``max_budget_usd``. Hits
# return ``ResultMessage(subtype="error_max_budget_usd", is_error=True)``. Step
# cap and dollar cap are independent: a single turn can spend $10 in one
# extended-thinking burst even at low turn counts; without a USD cap, an
# indirect-injection loop can chew through budget before ``_MAX_TURNS`` trips.
# Empty / 0 / negative disables the cap (matches SDK semantics for ``None``).
def _parse_max_budget_usd(raw: str) -> float | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        v = float(raw)
    except ValueError:
        return None
    return v if v > 0 else None


_MAX_BUDGET_USD = _parse_max_budget_usd(os.getenv("MAX_BUDGET_USD", ""))

# Fallback model for primary-model failures (rate limit / unavailable). When
# the primary returns 429/5xx, the SDK retries against this model. The repo
# default is unset so production opts in deliberately — silently downgrading
# from Opus to Haiku without ops awareness can mask quality regressions.
_FALLBACK_MODEL = os.getenv("FALLBACK_MODEL", "").strip() or None

# API-side task budget in tokens (claude-agent-sdk 0.1.x ``task_budget``).
# When set, the SDK forwards a ``task-budgets-2026-03-13`` beta header so the
# model is told its remaining budget and can pace tool use accordingly. This
# is a soft pacing signal — the model can still overshoot — distinct from
# ``max_budget_usd`` which is a hard SDK-side stop. Off by default because
# the beta header requires support on the upstream API; third-party
# proxies pointed at by ``ANTHROPIC_BASE_URL`` may not pass it through.
_TASK_BUDGET_TOKENS = int(os.getenv("TASK_BUDGET_TOKENS", "0") or "0")

# File checkpointing (claude-agent-sdk 0.1.x ``enable_file_checkpointing``).
# When enabled the SDK snapshots files before each modification so that
# ``ClaudeSDKClient.rewind_files(user_message_id)`` can restore the state at
# any prior user message. Default OFF — disk impact is bounded by the per-
# session workspace under ``RESULTS_DIR/<sid>/workspace/`` but unbounded in
# the number of files modified across the session, and there is no API
# surface yet that exposes ``rewind_files`` to clients. Operators opt in
# when they want the safety net (and have evaluated disk headroom).
_ENABLE_FILE_CHECKPOINTING = os.getenv(
    "ENABLE_FILE_CHECKPOINTING", ""
).strip().lower() in ("1", "true", "yes", "on")

# Partial-message streaming (claude-agent-sdk 0.1.x ``include_partial_messages``).
# When enabled, ``client.receive_response()`` yields ``StreamEvent`` objects
# carrying token-level deltas in addition to the existing ``AssistantMessage``
# block-level events. Default OFF — the streaming UX path in
# ``api.chat.stream_events`` aggregates on the block boundary today; consuming
# token deltas requires reworking the sliding-window text sanitiser to handle
# partial UTF-8 sequences and re-test the cross-block path-leak protection.
# The flag is plumbed end-to-end so the SDK doesn't surprise the consumer with
# new event types when someone flips it on, but the consume loops just log-
# and-drop ``StreamEvent`` until the UX work lands.
_INCLUDE_PARTIAL_MESSAGES = os.getenv(
    "STREAM_PARTIAL_MESSAGES", ""
).strip().lower() in ("1", "true", "yes", "on")

# Extended thinking — when enabled, the model emits ``ThinkingBlock``s before
# user-visible prose, exposing its reasoning. Default ``adaptive`` lets the
# model choose how much to reason; ``enabled`` forces ``ENABLE_THINKING_BUDGET``
# tokens; ``disabled`` (or empty) turns it off. Logged via
# ``api.chat.stream._consume_stream`` at INFO.
_THINKING_MODE = os.getenv("ENABLE_THINKING", "adaptive").lower().strip()
_THINKING_BUDGET = int(os.getenv("ENABLE_THINKING_BUDGET", "10000"))

from mcp_servers.amap import build_amap_server
from mcp_servers.csip_state import (
    build_platform_server,
)
from mcp_servers.descriptors import tool_names_by_server
from mcp_servers.figures import (
    build_figures_server,
)
from mcp_servers.html_check import (
    build_html_server,
)
from mcp_servers.knowledge_qa import (
    build_knowledge_qa_server,
)
from mcp_servers.online_search import (
    build_online_search_server,
)
from mcp_servers.pptx import (
    build_pptx_server,
)

# Repo root is owned by ``paths`` so security and config don't duplicate the
# computation (they used to derive it from ``__file__`` independently).
from paths import REPO_ROOT as _REPO_ROOT
from security import (
    hook_audit_post_tool,
    hook_audit_pre_tool,
    hook_block_ssrf,
    hook_detect_injection,
    hook_log_tool_failure,
    hook_scan_tool_response,
    hook_session_stop,
    hook_track_execution,
    make_hook_bash_policy,
    make_hook_protect_sensitive_files,
    make_hook_protect_writes,
)
from security.hook_registry import verify_hook_registry

_MCP_TOOL_NAMES_BY_SERVER = tool_names_by_server()


def _mcp_tool_names(server_name: str) -> tuple[str, ...]:
    return _MCP_TOOL_NAMES_BY_SERVER[server_name]


_ONLINE_SEARCH_TOOL_NAME = os.environ.get(
    "ONLINE_SEARCH_TOOL_NAME", _mcp_tool_names("online")[0]
)

# Cached at module level — invalidated by calling refresh_metadata_cache().
# Holds the raw [project.<name>] table so per-field readers (model, fallback,
# etc.) can extract their slice without re-parsing the TOML on every call.
_metadata_cache: dict[str, dict[str, Any]] = {}


def _build_system_prompt():
    """Compatibility wrapper for tests and older internal imports."""

    return build_system_prompt()


def get_request_timeout(project_name: str | None = None) -> int:
    # Per-project ``request_timeout_seconds`` in metadata.toml wins — e.g. the
    # ``pptx`` project's node-driven generation legitimately runs ~20 min, which
    # leaves thin headroom under the 30-min default. Projects with consistently
    # long single turns (datavibe Stage 3.5/4/5 collapse, etc.) declare the
    # same field explicitly rather than relying on a hardcoded platform set.
    override = _read_project_int_field(project_name, "request_timeout_seconds")
    if override is not None:
        return override
    return _DEFAULT_REQUEST_TIMEOUT_SECONDS


# Default effective char limit for the request ``topic`` / ``feedback``. The
# Pydantic model ``max_length`` is a higher ABSOLUTE backstop (see models.py);
# this is the per-project business limit enforced at the route boundary. Kept
# at the historical 4000 so every project's input surface is unchanged unless
# it explicitly opts into more via metadata.toml ``topic_max_chars`` (e.g. pptx
# raises it so callers can pass a full markdown outline).
_DEFAULT_TOPIC_MAX_CHARS = int(os.getenv("TOPIC_MAX_CHARS", "4000"))


def get_topic_max_chars(project_name: str | None = None) -> int:
    override = _read_project_int_field(project_name, "topic_max_chars")
    if override is not None:
        return override
    return _DEFAULT_TOPIC_MAX_CHARS


def get_project_root() -> Path:
    """Return the repository root (the directory that contains src/, project_sources/, etc.)."""
    return _REPO_ROOT


def get_anthropic_auth_token() -> str:
    return os.environ.get("ANTHROPIC_AUTH_TOKEN", "")


def get_anthropic_base_url() -> str:
    return os.environ.get("ANTHROPIC_BASE_URL", "")


def get_summary_model() -> str:
    # Precedence mirrors the skill-execution path so an env-driven gateway
    # (e.g. ANTHROPIC_BASE_URL pointed at a non-Anthropic provider) routes
    # summary and skill calls to the same upstream:
    #   1. SUMMARY_MODEL  — explicit summary override
    #   2. ANTHROPIC_MODEL — same default the bundled Claude Code CLI honors
    #   3. claude-sonnet-4-6 — last-resort literal for dev with no env config
    return (
        os.environ.get("SUMMARY_MODEL")
        or os.environ.get("ANTHROPIC_MODEL")
        or "claude-sonnet-4-6"
    )


def refresh_metadata_cache() -> None:
    """Reload metadata.toml into the process cache. Call after project regeneration."""
    global _metadata_cache
    metadata_file = _REPO_ROOT / "project_sources" / "metadata.toml"
    if not metadata_file.exists():
        _metadata_cache = {}
        return
    try:
        metadata = tomllib.loads(metadata_file.read_text(encoding="utf-8"))
        # tomllib parses dotted ``[project.foo]`` headers as nested tables:
        # ``{"project": {"foo": {...}, "bar": {...}}}`` — NOT as a flat
        # ``{"project.foo": {...}}``. Earlier versions of this function
        # filtered on ``key.startswith("project.")`` which never matched,
        # so the cache silently stayed empty and every per-project field
        # (model, fallback, mcp_servers) resolved to None / empty set.
        projects = metadata.get("project") or {}
        _metadata_cache = {
            name: data for name, data in projects.items() if isinstance(data, dict)
        }
    except Exception:
        _metadata_cache = {}


def _read_project_field(project_name: str | None, field: str) -> str | None:
    """Read a string field from metadata.toml for the given project (cached)."""
    if not project_name:
        return None
    if not _metadata_cache:
        refresh_metadata_cache()
    entry = _metadata_cache.get(project_name) or {}
    value = entry.get(field)
    return value if isinstance(value, str) and value else None


def _read_project_int_field(project_name: str | None, field: str) -> int | None:
    """Read a positive int field from metadata.toml for the given project (cached).

    Returns ``None`` for missing / non-int / non-positive values (``bool`` is a
    subclass of ``int`` in Python, so it is rejected explicitly). Used for
    per-project ``request_timeout_seconds`` / ``max_turns`` overrides.
    """
    if not project_name:
        return None
    if not _metadata_cache:
        refresh_metadata_cache()
    entry = _metadata_cache.get(project_name) or {}
    value = entry.get(field)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 0 else None


def _read_project_model(project_name: str | None = None) -> str | None:
    """Read ``model`` from metadata.toml for the given project (cached)."""
    return _read_project_field(project_name, "model")


def _read_project_fallback_model(project_name: str | None = None) -> str | None:
    """Read ``fallback`` from metadata.toml for the given project (cached)."""
    return _read_project_field(project_name, "fallback")


def _read_project_mcp_servers(project_name: str | None = None) -> set[str]:
    """Return the set of platform-provided MCP server names this project opts in to.

    Schema in metadata.toml::

        [project.<name>]
        mcp_servers = ["online", "knowledge_qa"]

    Missing field or non-list value → empty set (opt-in default). Per-server
    availability still depends on the deployment-level env vars (e.g. an
    ``"online"`` opt-in is silently ignored when ``DASHSCOPE_API_KEY`` is unset).
    """
    if not project_name:
        return set()
    if not _metadata_cache:
        refresh_metadata_cache()
    raw = (_metadata_cache.get(project_name) or {}).get("mcp_servers")
    if not isinstance(raw, list):
        return set()
    return {str(s).strip() for s in raw if isinstance(s, str) and s.strip()}


def _read_project_upstream_options(project_name: str | None = None) -> set[str]:
    """Return the set of upstream labels a caller MAY request for this project
    (metadata.toml ``upstream_options``). Empty set → per-request selection
    disabled for the project."""
    if not project_name:
        return set()
    if not _metadata_cache:
        refresh_metadata_cache()
    raw = (_metadata_cache.get(project_name) or {}).get("upstream_options")
    if not isinstance(raw, list):
        return set()
    return {str(s).strip() for s in raw if isinstance(s, str) and s.strip()}


def project_declares_skill(project_name: str | None, skill_name: str) -> bool:
    """Return whether ``skill_name`` is declared in metadata.toml for ``project_name``.

    The platform only treats skills listed in ``[project.<name>].skills`` as
    loadable entry points for the HTTP API. Missing or malformed entries are
    treated as "not declared" and validated as client input issues (HTTP 400).
    """
    if not project_name or not skill_name:
        return False
    if not _metadata_cache:
        refresh_metadata_cache()
    raw = (_metadata_cache.get(project_name) or {}).get("skills")
    if not isinstance(raw, list):
        return False
    # metadata.toml declares skills by their SOURCE path
    # (``skills/workflow/<name>``), but the HTTP API + the runtime workspace
    # address a skill by its FLAT basename (``.claude/skills/<name>/SKILL.md``,
    # see csip.read_skill_raw). Compare on the basename so a correctly-declared
    # skill (request ``datavibe`` vs declared ``skills/workflow/datavibe``)
    # isn't wrongly rejected.
    declared = {
        Path(str(s).strip()).name for s in raw if isinstance(s, str) and str(s).strip()
    }
    if skill_name in declared:
        return True
    # Phase 0 解耦：Hub 拉取的 skill 不在 metadata.toml 里，由 pull 写出的
    # hub_bindings.json 声明它属于哪些项目；不并进来的话"拉下来了但调不到"。
    import hub_bindings

    return skill_name in hub_bindings.skills_for_project(project_name)


def _resolve_upstream_profile(
    label: str | None,
) -> tuple[str | None, str, str] | None:
    """Resolve a per-project upstream profile label to (base_url, auth, model).

    The label (e.g. ``qwen``, or a dotted/hyphenated ``vendor.fast-v2`` mapping
    to ``UPSTREAM_VENDOR_FAST_V2_*``) is an opaque key: uppercase it, ``.``/``-``
    -> ``_``, and read ``UPSTREAM_<KEY>_BASE_URL`` / ``_AUTH`` / ``_MODEL``.
    Returns ``None`` when no label is set (caller keeps global behaviour). An
    empty ``BASE_URL`` is allowed and returned as ``None`` (-> direct to the SDK's
    default Anthropic endpoint, no litellm hop).

    Raises:
        UpstreamProfileError: label set but ``_AUTH`` or ``_MODEL`` missing.
    """
    if not label:
        return None
    key = label.upper().replace(".", "_").replace("-", "_")
    prefix = f"UPSTREAM_{key}_"
    base_url = os.environ.get(prefix + "BASE_URL", "").strip()
    auth = os.environ.get(prefix + "AUTH", "").strip()
    model = os.environ.get(prefix + "MODEL", "").strip()
    if not auth or not model:
        raise UpstreamProfileError(
            f"上游 profile '{label}' 配置不完整：缺 {prefix}AUTH 或 {prefix}MODEL"
        )
    return (base_url or None, auth, model)


def resolve_project_cwd(project_name: str | None = None) -> Path:
    """Resolve the working directory for a skill run.

    Raises:
        ProjectNotFoundError: If the requested project directory does not exist.
    """
    if project_name:
        runner_cwd = _REPO_ROOT / "projects" / project_name
        if not runner_cwd.exists():
            # Surface only the requested project name, never the absolute
            # path — `_REPO_ROOT` leaks server filesystem layout to clients
            # (LEAK-API-1, 2026-05-17 §5 跑测).
            raise ProjectNotFoundError(f"项目不存在: {project_name}")
        return runner_cwd
    return _REPO_ROOT


def build_agent_options(
    project_name: str | None = None,
    model: str | None = None,
    upstream_label: str | None = None,
    resume: str | None = None,
    extra_mcp_servers: dict[str, Any] | None = None,
    extra_allowed_tools: list[str] | None = None,
    cwd_override: str | None = None,
    session_id: str | None = None,
) -> ClaudeAgentOptions:
    """Build ClaudeAgentOptions with the standard security policy.

    Model resolution order:
    1. Explicit ``model`` argument (CLI --model override)
    2. Project's ``model`` field in metadata.toml
    3. None (SDK default)

    Fallback model resolution (used by SDK when primary fails or is rate-
    limited):
    1. Project's ``fallback`` field in metadata.toml
    2. ``FALLBACK_MODEL`` environment variable
    3. None (no fallback — primary failures propagate as errors)

    `extra_mcp_servers` and `extra_allowed_tools` let callers register additional
    in-process MCP servers when a deployment needs custom tools beyond the
    built-in set.

    Web search provider:
    - When DASHSCOPE_API_KEY is set, native WebSearch/WebFetch are disabled and
      the platform's ``mcp__online__search`` MCP server is mounted instead. The
      MCP name is vendor-neutral so the upstream provider can change without
      affecting skill code.
    - When unset, native WebSearch/WebFetch remain available (subject to API
      provider support).
    """
    runner_cwd = (
        cwd_override if cwd_override else str(resolve_project_cwd(project_name))
    )
    resolved_model = model or _read_project_model(project_name)

    # Per-project upstream profile: metadata.toml ``upstream`` label → .env profile.
    # When set it overrides base_url + auth (via ClaudeAgentOptions.env, which the
    # SDK merges on top of os.environ) and the model (upstream + model are coupled
    # — can't send a claude name to qwen). Explicit ``model`` arg still picks the
    # alias sent to the profile's endpoint. Unset → global ANTHROPIC_BASE_URL +
    # the model resolved above: zero behaviour change.
    # Per-request upstream override (caller-supplied) must be in the project's
    # allowlist; falls back to the project's default ``upstream`` when absent.
    if (
        upstream_label is not None
        and upstream_label not in _read_project_upstream_options(project_name)
    ):
        raise UpstreamOptionError(
            f"项目 '{project_name}' 不允许请求上游 '{upstream_label}'(不在 upstream_options 内)"
        )
    effective_label = upstream_label or _read_project_field(project_name, "upstream")
    upstream = _resolve_upstream_profile(effective_label)
    upstream_env: dict[str, str] = {}
    if upstream is not None:
        up_base_url, up_auth, up_model = upstream
        if not model:
            resolved_model = up_model
        upstream_env["ANTHROPIC_AUTH_TOKEN"] = up_auth
        if up_base_url:
            upstream_env["ANTHROPIC_BASE_URL"] = up_base_url

    resolved_fallback = _read_project_fallback_model(project_name) or _FALLBACK_MODEL

    # Per-project MCP opt-in (metadata.toml ``mcp_servers``) gates the
    # platform-provided servers; deployment-level env vars still gate
    # availability. A project may opt in to a server that isn't deployed
    # (silently skipped) but cannot use a server it didn't opt in to.
    enabled_mcps = _read_project_mcp_servers(project_name)
    online_server = build_online_search_server() if "online" in enabled_mcps else None
    online_enabled = online_server is not None
    knowledge_qa_server = (
        build_knowledge_qa_server() if "knowledge_qa" in enabled_mcps else None
    )
    knowledge_qa_enabled = knowledge_qa_server is not None
    amap_server = build_amap_server() if "amap" in enabled_mcps else None
    amap_enabled = amap_server is not None
    figures_server = build_figures_server() if "figures" in enabled_mcps else None
    figures_enabled = figures_server is not None
    # Confined to this session's workspace (captures runner_cwd) — the tool reads
    # the compiled deck from disk, so it needs the boundary the Write/Edit hooks
    # also enforce. Pure stdlib, so it never self-disables.
    pptx_server = build_pptx_server(runner_cwd) if "pptx" in enabled_mcps else None
    pptx_enabled = pptx_server is not None
    # Report-HTML static check (no browser/network). Workspace-confined like pptx.
    html_server = build_html_server(runner_cwd) if "html" in enabled_mcps else None
    html_enabled = html_server is not None
    # platform server is *always* mounted — it carries CSIP state reporting
    # (``mcp__platform__report_state``) which every CSIP skill needs. Gating
    # it per-project would mean every new project must remember to opt in,
    # and the runtime would silently degrade to prose-only marker parsing
    # for any project that forgot. See ``mcp_servers/csip_state.py``.
    platform_server = build_platform_server()

    # Write/Edit are allowed but confined to the session's workspace by
    # ``make_hook_protect_writes`` below. Bash is allowed but parsed and
    # filtered against an executable allowlist by ``make_hook_bash_policy``.
    # See docs/03.skill-execution-protocol.md §7.1 for the full policy.
    #
    # Skill discovery moved off ``allowed_tools`` to the dedicated
    # ``skills="all"`` option below — the ``"Skill"`` entry was deprecated
    # in claude-agent-sdk 0.1.77 (#924) and the ``skills`` option offers
    # finer-grained control (per-skill allowlist + ``[]`` to disable).
    allowed_tools = ["Read", "Bash", "Write", "Edit"]
    # Platform CSIP state channel — always allowed (server is always mounted).
    allowed_tools.extend(_mcp_tool_names("platform"))
    disallowed_tools: list[str] = []

    if online_enabled:
        # Native WebSearch/WebFetch disabled when the platform online search is
        # available, so the LLM only sees one search facility.
        disallowed_tools.extend(["WebSearch", "WebFetch"])
        allowed_tools.append(_ONLINE_SEARCH_TOOL_NAME)
    else:
        allowed_tools.extend(["WebSearch", "WebFetch"])
    if knowledge_qa_enabled:
        allowed_tools.extend(_mcp_tool_names("knowledge_qa"))
    if amap_enabled:
        allowed_tools.extend(_mcp_tool_names("amap"))
    if figures_enabled:
        allowed_tools.extend(_mcp_tool_names("figures"))
    if pptx_enabled:
        allowed_tools.extend(_mcp_tool_names("pptx"))
    if html_enabled:
        allowed_tools.extend(_mcp_tool_names("html"))
    if extra_allowed_tools:
        allowed_tools.extend(extra_allowed_tools)

    mcp_servers: dict[str, Any] = {"platform": platform_server}
    if online_server:
        mcp_servers["online"] = online_server
    if knowledge_qa_server:
        mcp_servers["knowledge_qa"] = knowledge_qa_server
    if amap_server:
        mcp_servers["amap"] = amap_server
    if figures_server:
        mcp_servers["figures"] = figures_server
    if pptx_server:
        mcp_servers["pptx"] = pptx_server
    if html_server:
        mcp_servers["html"] = html_server
    if extra_mcp_servers:
        mcp_servers.update(extra_mcp_servers)

    # Per-session hooks bound to the workspace path. Building the closures
    # here means each agent instance enforces *its own* workspace boundary;
    # cross-session leaks are impossible at the hook layer. The sensitive-
    # file hook is also factory-built so workspace-internal paths bypass the
    # ``BLOCKED_PATH_PREFIXES`` rule (the workspace itself lives under ``~/``
    # which would otherwise match the home prefix and deny every legitimate
    # workspace operation).
    hook_bash_policy = make_hook_bash_policy(runner_cwd)
    hook_protect_writes = make_hook_protect_writes(runner_cwd)
    hook_protect_sensitive = make_hook_protect_sensitive_files(runner_cwd)

    # Build the hooks dict first so we can verify it before handing it to
    # ClaudeAgentOptions. ``verify_hook_registry`` raises if a required
    # security hook is missing — that fails session creation fast rather
    # than booting a degraded runtime where a deletion / refactor silently
    # removed e.g. ``hook_block_ssrf``.
    #
    # Type plumbing: our hook implementations in ``security/guard.py`` are
    # typed as the looser ``Callable[[dict, str, Any], Awaitable[dict]]``
    # (HookFn) — runtime-equivalent to the SDK's ``HookCallback`` protocol
    # but not statically assignable to it. The ``_hm`` helper casts at the
    # SDK boundary so we don't have to either (a) annotate every hook's
    # return as ``HookJSONOutput`` TypedDict (high-blast-radius edit of all
    # ~10 hooks in guard.py) or (b) sprinkle ``cast(list[HookCallback], …)``
    # at each of the 8 call sites below.
    def _hm(*fns: Any, matcher: str | None = None) -> HookMatcher:
        return HookMatcher(matcher=matcher, hooks=cast(list[HookCallback], list(fns)))

    hook_registry: dict[HookEvent, list[HookMatcher]] = {
        "PreToolUse": [
            _hm(hook_protect_sensitive, matcher="Read"),
            _hm(hook_bash_policy, matcher="Bash"),
            _hm(hook_protect_writes, hook_protect_sensitive, matcher="Write"),
            _hm(hook_protect_writes, hook_protect_sensitive, matcher="Edit"),
            # SSRF hook is universal (no matcher) — it self-filters to
            # WebFetch + mcp__* internally so any MCP tool that accepts a
            # URL argument under any field name still gets gated.
            _hm(hook_block_ssrf),
            _hm(hook_audit_pre_tool),
        ],
        "PostToolUse": [
            # External-result tools (WebFetch/WebSearch/Bash/MCP) are scanned
            # for indirect-injection keywords; on match the LLM gets an
            # additionalContext warning and the operator gets a system
            # message (the result itself is not mutated — see
            # hook_scan_tool_response docstring).
            # ``hook_track_execution`` is observation-only — increments the
            # per-stage Agent/web/KB counters that emit
            # ``STAGE_EXECUTION_PATTERN`` on stage transition / session stop.
            _hm(hook_scan_tool_response, hook_audit_post_tool, hook_track_execution),
        ],
        "PostToolUseFailure": [
            _hm(hook_log_tool_failure),
        ],
        "UserPromptSubmit": [
            _hm(hook_detect_injection),
        ],
        "Stop": [
            _hm(hook_session_stop),
        ],
    }
    verify_hook_registry(hook_registry)

    thinking_cfg: Any = None
    if _THINKING_MODE == "adaptive":
        thinking_cfg = {"type": "adaptive"}
    elif _THINKING_MODE in ("enabled", "on", "true", "1"):
        thinking_cfg = {"type": "enabled", "budget_tokens": _THINKING_BUDGET}

    # Per-project ``max_turns`` in metadata.toml wins over the global default.
    # The default (150) is tuned for research/conversation skills; a generation
    # skill like pptx-generator does many serial Write+Bash(node) cycles within
    # one turn for a multi-slide deck and can legitimately need more agentic
    # headroom. Safe to raise per-project because pptx's tool surface is minimal
    # and workspace-confined (Write/Edit/Bash only, no online/KB/Task).
    max_turns = _read_project_int_field(project_name, "max_turns") or _MAX_TURNS

    return ClaudeAgentOptions(
        cwd=str(runner_cwd),
        setting_sources=["project"],
        system_prompt=_build_system_prompt(),
        allowed_tools=allowed_tools,
        skills="all",
        permission_mode="dontAsk",
        disallowed_tools=disallowed_tools,
        max_turns=max_turns,
        # Hard USD cap as a complement to ``max_turns`` — see _MAX_BUDGET_USD
        # comment for the threat model. ``None`` disables the cap (SDK default).
        max_budget_usd=_MAX_BUDGET_USD,
        # Resilience knob: SDK retries on this model when the primary fails.
        # Resolved as project metadata.toml ``fallback`` first, then env, then
        # ``None``. ``None`` is intentional default — silently downgrading
        # without ops awareness can mask quality regressions.
        fallback_model=resolved_fallback,
        # File-level snapshots so ``client.rewind_files(message_id)`` can
        # roll back. See ``_ENABLE_FILE_CHECKPOINTING`` for the deployment
        # tradeoff; off by default.
        enable_file_checkpointing=_ENABLE_FILE_CHECKPOINTING,
        # Soft pacing signal: tells the model how many tokens it has left so
        # it can wrap up before hitting hard caps. ``None`` = unset (no beta
        # header sent). See ``_TASK_BUDGET_TOKENS``.
        task_budget=(
            {"total": _TASK_BUDGET_TOKENS} if _TASK_BUDGET_TOKENS > 0 else None
        ),
        # Token-level streaming. The downstream consumers (turn/_consume_stream
        # and stream_events.stream_turn) drop StreamEvent until the UX rework
        # lands; flipping this on without that work yields no benefit but
        # won't crash the pipeline.
        include_partial_messages=_INCLUDE_PARTIAL_MESSAGES,
        mcp_servers=mcp_servers,
        # Only mount in-process ``mcp_servers`` passed above — ignore any
        # project/user/global ``.mcp.json`` the bundled CLI might pick up.
        # Aligns with CLAUDE.md "deterministic MCP set" requirement and
        # closes a soft surface where a stray ``.mcp.json`` in a project
        # directory could shadow the platform's allowlist. Available since
        # claude-agent-sdk 0.1.74 (#915).
        strict_mcp_config=True,
        thinking=thinking_cfg,
        hooks=hook_registry,
        model=resolved_model,
        # Per-project upstream override (empty dict → no override; SDK merges
        # this on top of os.environ, so a partial dict is safe). See
        # _resolve_upstream_profile.
        env=upstream_env,
        resume=resume,
        # Capture subprocess stderr so the next ProcessError is debuggable.
        # The SDK hard-codes ``ProcessError.stderr="Check stderr output for
        # details"`` (subprocess_cli.py:676) — without this callback there's
        # no stderr anywhere. ``None`` (no session id) keeps the default
        # inherit-fd behavior for CLI / tests.
        stderr=make_sdk_stderr_handler(session_id),
    )
