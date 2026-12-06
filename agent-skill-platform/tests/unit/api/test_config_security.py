"""Snapshot tests pinning the security-critical fields of ``build_agent_options``.

These tests do NOT verify SDK behavior — they verify our *configuration*. The
SDK is responsible for actually rejecting non-allowed tools when
``permission_mode="dontAsk"`` is set; here we only catch drift in the policy
we hand the SDK (someone accidentally adding ``MultiEdit`` to the allowlist,
flipping permission_mode, removing the SSRF hook from the matcher list, etc.).

Pair this with the per-hook behavior tests in ``test_security_*.py`` to cover
both layers.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import config
from security import hook_registry

# ---------------------------------------------------------------------------
# allowed_tools / disallowed_tools / permission_mode
# ---------------------------------------------------------------------------

# Tools the platform never grants. If this list shrinks (e.g. someone adds
# MultiEdit because "it's just a Write variant"), we want the test to fail
# loudly — those tools either bypass our hooks (NotebookEdit writes anywhere)
# or expand the agent's blast radius (Task can spawn subagents that don't
# inherit the parent's allowlist semantics in earlier SDK versions).
_FORBIDDEN_TOOLS = frozenset(
    {
        "MultiEdit",  # bypasses Write/Edit per-call hook fanout in old SDKs
        "NotebookEdit",  # Jupyter cell edits → workspace escape via cell magic
        "Task",  # spawns subagents, allowlist propagation not guaranteed
        "TodoWrite",  # writes to ~/.claude/, escapes workspace prefix rule
        "Agent",  # alias for Task in some SDK versions
    }
)


@pytest.fixture
def force_offline(monkeypatch):
    """Force offline-mode (no DASHSCOPE_API_KEY) so the online search MCP
    server is not mounted. Two test paths exist (online/offline) — pin both."""
    monkeypatch.setattr(config, "build_online_search_server", lambda: None)
    # Even if a stray project_name is passed, no MCP servers are opted in.
    monkeypatch.setattr(config, "_read_project_mcp_servers", lambda *_: set())


@pytest.fixture
def force_online(monkeypatch):
    """Force online-mode by stubbing the MCP server factory AND opting the
    (anonymous) project in to the ``"online"`` server. Both gates required
    after metadata.toml-scoped MCP opt-in landed."""
    sentinel = {"_test": "online"}
    monkeypatch.setattr(config, "build_online_search_server", lambda: sentinel)
    monkeypatch.setattr(config, "_read_project_mcp_servers", lambda *_: {"online"})


def test_allowed_tools_offline_snapshot(force_offline):
    opts = config.build_agent_options()
    assert opts.allowed_tools == [
        "Read",
        "Bash",
        "Write",
        "Edit",
        "mcp__platform__report_state",
        "mcp__platform__check_outputs",
        "WebSearch",
        "WebFetch",
    ], (
        "allowed_tools drifted — every change to this list is a security "
        "decision; update the snapshot intentionally and audit the new tool's "
        "hook coverage."
    )
    assert opts.disallowed_tools == []


def test_allowed_tools_online_snapshot(force_online):
    """When DASHSCOPE_API_KEY is set, native web tools are disabled and the
    platform's MCP search is mounted in their place. The LLM should see exactly
    one search facility (no native WebSearch/WebFetch + the MCP tool).

    ``mcp__platform__report_state`` is always present — it's the CSIP state
    channel mounted unconditionally regardless of project metadata."""
    opts = config.build_agent_options()
    assert opts.allowed_tools == [
        "Read",
        "Bash",
        "Write",
        "Edit",
        "mcp__platform__report_state",
        "mcp__platform__check_outputs",
        config._ONLINE_SEARCH_TOOL_NAME,
    ]
    # Native web tools must be on the deny list so they don't leak through if
    # the SDK ever defaults them back on.
    assert "WebSearch" in opts.disallowed_tools
    assert "WebFetch" in opts.disallowed_tools


def test_skills_option_enabled_for_all(force_offline):
    """``skills="all"`` is the canonical replacement for ``"Skill"`` in
    ``allowed_tools`` (deprecated in claude-agent-sdk 0.1.77, #924). It enables
    every discovered skill on the session via the SDK's first-class
    skills facility instead of the bare-tool allowlist."""
    opts = config.build_agent_options()
    assert opts.skills == "all", (
        'skills option must be "all" — without it the SDK won\'t load any '
        "skill in the project's .claude/skills/ tree, breaking the platform's "
        "core skill-loading flow."
    )
    # Defence-in-depth: guarantee the deprecated form was actually removed.
    assert "Skill" not in (opts.allowed_tools or []), (
        '"Skill" reappeared in allowed_tools — it was migrated to the '
        "skills option in the 0.1.80 upgrade; remove it again."
    )


def test_strict_mcp_config_enabled(force_offline):
    """Pin ``strict_mcp_config=True`` so a stray ``.mcp.json`` in a project
    directory cannot mount an MCP server outside the platform's allowlist.
    Available since claude-agent-sdk 0.1.74 (#915)."""
    opts = config.build_agent_options()
    assert opts.strict_mcp_config is True, (
        "strict_mcp_config must be True — only the in-process mcp_servers "
        "passed via config.build_agent_options() should be available; project / user "
        "/ global MCP configs must be ignored for deterministic tool sets."
    )


@pytest.mark.parametrize("tool", sorted(_FORBIDDEN_TOOLS))
def test_forbidden_tools_never_in_allowlist(force_offline, tool):
    """Each forbidden tool gets its own parametrized case so a regression
    flags the specific tool that was wrongly added."""
    opts = config.build_agent_options()
    assert tool not in opts.allowed_tools, (
        f"{tool} must not appear in allowed_tools — see the comment on "
        "_FORBIDDEN_TOOLS in this file for why."
    )


def test_permission_mode_is_dont_ask(force_offline):
    """``dontAsk`` means: tools outside ``allowed_tools`` are *silently
    denied* rather than escalated to the user. This is the keystone that
    makes the allowlist enforceable; if it flips to ``acceptEdits`` /
    ``bypassPermissions``, the allowlist becomes advisory."""
    opts = config.build_agent_options()
    assert opts.permission_mode == "dontAsk"


# ---------------------------------------------------------------------------
# Resource caps & resilience knobs
# ---------------------------------------------------------------------------


def test_max_budget_usd_default_is_none(force_offline, monkeypatch):
    """Empty MAX_BUDGET_USD (the repo default) → no SDK budget cap. Production
    deployments opt in by setting the env var; tests must not require a
    specific dollar value."""
    monkeypatch.setattr(config, "_MAX_BUDGET_USD", None)
    opts = config.build_agent_options()
    assert opts.max_budget_usd is None


def test_max_budget_usd_when_set(force_offline, monkeypatch):
    """When MAX_BUDGET_USD is configured, the value flows through to
    ClaudeAgentOptions so the SDK can enforce the cap. Pin the wiring so a
    refactor that drops the kwarg silently disabling the cap is caught."""
    monkeypatch.setattr(config, "_MAX_BUDGET_USD", 5.0)
    opts = config.build_agent_options()
    assert opts.max_budget_usd == 5.0


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("", None),
        ("   ", None),
        ("0", None),
        ("-1", None),
        ("not-a-number", None),
        ("3.5", 3.5),
        ("10", 10.0),
    ],
)
def test_parse_max_budget_usd(raw, expected):
    """Defensive parsing — invalid / zero / negative values disable the cap
    instead of surfacing as a config error at startup. Operators set this
    in env files; a typo shouldn't crash the runtime."""
    assert config._parse_max_budget_usd(raw) == expected


def test_fallback_model_default_unset(force_offline, monkeypatch):
    """Default config has no fallback. Production opts in deliberately —
    silently downgrading from Opus to Haiku on rate-limit can mask quality
    regressions, so the default must be ``None``."""
    monkeypatch.setattr(config, "_FALLBACK_MODEL", None)
    monkeypatch.setattr(config, "_metadata_cache", {})
    opts = config.build_agent_options()
    assert opts.fallback_model is None


def test_fallback_model_env_default(force_offline, monkeypatch, tmp_path):
    """FALLBACK_MODEL env value is the global default, applied to projects
    without their own ``fallback`` field. ``cwd_override`` is used so the
    test doesn't depend on a real project directory existing under
    ``projects/``."""
    monkeypatch.setattr(config, "_FALLBACK_MODEL", "claude-haiku-4-5-20251001")
    monkeypatch.setattr(
        config, "_metadata_cache", {"some_proj": {"model": "claude-opus-4-7"}}
    )
    opts = config.build_agent_options(
        project_name="some_proj", cwd_override=str(tmp_path)
    )
    assert opts.model == "claude-opus-4-7"
    assert opts.fallback_model == "claude-haiku-4-5-20251001"


def test_fallback_model_metadata_overrides_env(force_offline, monkeypatch, tmp_path):
    """Per-project ``fallback`` in metadata.toml takes precedence over the
    env default — projects with critical quality requirements (Opus → Sonnet
    rather than Opus → Haiku) can keep a stricter fallback."""
    monkeypatch.setattr(config, "_FALLBACK_MODEL", "claude-haiku-4-5-20251001")
    monkeypatch.setattr(
        config,
        "_metadata_cache",
        {
            "critical": {"model": "claude-opus-4-7", "fallback": "claude-sonnet-4-6"},
        },
    )
    opts = config.build_agent_options(
        project_name="critical", cwd_override=str(tmp_path)
    )
    assert opts.fallback_model == "claude-sonnet-4-6"


def test_fallback_model_resolution_for_unknown_project(force_offline, monkeypatch):
    """Unknown project name falls back to the env default — important
    because dev / CLI runs with explicit --model often pass project_name=None."""
    monkeypatch.setattr(config, "_FALLBACK_MODEL", "claude-haiku-4-5-20251001")
    monkeypatch.setattr(config, "_metadata_cache", {})
    opts = config.build_agent_options(project_name=None, model="claude-opus-4-7")
    assert opts.model == "claude-opus-4-7"
    assert opts.fallback_model == "claude-haiku-4-5-20251001"


def test_fallback_model_with_primary_unset(force_offline, monkeypatch):
    """``model=None`` + ``fallback_model="x"`` is a valid combination — the
    SDK uses fallback only when the primary fails; with no primary the
    fallback is effectively the only model. Not a recommended config but
    also not an error; pin the wiring so a refactor that drops fallback
    when model is None doesn't slip in silently."""
    monkeypatch.setattr(config, "_FALLBACK_MODEL", "claude-sonnet-4-6")
    monkeypatch.setattr(config, "_metadata_cache", {})
    opts = config.build_agent_options(project_name=None, model=None)
    assert opts.model is None
    assert opts.fallback_model == "claude-sonnet-4-6"


def test_fallback_model_metadata_empty_string_treated_as_unset(
    force_offline,
    monkeypatch,
    tmp_path,
):
    """metadata.toml with ``fallback = ""`` (or whitespace) must not
    propagate the empty string — it would make the SDK request "" as a
    valid model name and 4xx the call. ``_read_project_field`` strips and
    treats empty as unset; this test pins that defense."""
    monkeypatch.setattr(config, "_FALLBACK_MODEL", "claude-sonnet-4-6")
    monkeypatch.setattr(
        config,
        "_metadata_cache",
        {
            "proj": {"model": "claude-opus-4-7", "fallback": ""},
        },
    )
    opts = config.build_agent_options(project_name="proj", cwd_override=str(tmp_path))
    # empty metadata fallback → falls through to the env default
    assert opts.fallback_model == "claude-sonnet-4-6"


def test_fallback_model_metadata_non_string_ignored(
    force_offline,
    monkeypatch,
    tmp_path,
):
    """Defensive: metadata.toml is user-edited; if ``fallback`` accidentally
    becomes a list or int, ``_read_project_field`` returns None instead of
    coercing — better than handing the SDK a non-string and crashing
    deeper in the stack."""
    monkeypatch.setattr(config, "_FALLBACK_MODEL", None)
    monkeypatch.setattr(
        config,
        "_metadata_cache",
        {
            "proj": {"model": "claude-opus-4-7", "fallback": ["claude-sonnet-4-6"]},
        },
    )
    opts = config.build_agent_options(project_name="proj", cwd_override=str(tmp_path))
    assert opts.fallback_model is None


def test_file_checkpointing_off_by_default(force_offline, monkeypatch):
    """Default OFF — disk impact is unbounded (per-file snapshots scale
    with the number of files modified across the session) and there is
    no client surface yet for ``rewind_files``. Operators opt in only
    after evaluating disk headroom for their RESULTS_DIR."""
    monkeypatch.setattr(config, "_ENABLE_FILE_CHECKPOINTING", False)
    opts = config.build_agent_options()
    assert opts.enable_file_checkpointing is False


def test_file_checkpointing_on_when_enabled(force_offline, monkeypatch):
    monkeypatch.setattr(config, "_ENABLE_FILE_CHECKPOINTING", True)
    opts = config.build_agent_options()
    assert opts.enable_file_checkpointing is True


def test_task_budget_disabled_by_default(force_offline, monkeypatch):
    """``task_budget=None`` keeps the beta header off the wire — important
    because not every upstream behind ANTHROPIC_BASE_URL proxies the
    ``task-budgets-2026-03-13`` beta. Production opts in deliberately."""
    monkeypatch.setattr(config, "_TASK_BUDGET_TOKENS", 0)
    opts = config.build_agent_options()
    assert opts.task_budget is None


def test_task_budget_passed_when_configured(force_offline, monkeypatch):
    """When TASK_BUDGET_TOKENS > 0, the value flows through as a TaskBudget
    TypedDict. SDK shape is ``{"total": int}``."""
    monkeypatch.setattr(config, "_TASK_BUDGET_TOKENS", 50_000)
    opts = config.build_agent_options()
    assert opts.task_budget == {"total": 50_000}


def test_partial_messages_off_by_default(force_offline, monkeypatch):
    """Default OFF — the streaming pipeline aggregates on block boundaries
    and the path-leak sanitiser hasn't been reworked for partial UTF-8
    fragments. Operators can flip the env when the UX work lands."""
    monkeypatch.setattr(config, "_INCLUDE_PARTIAL_MESSAGES", False)
    opts = config.build_agent_options()
    assert opts.include_partial_messages is False


def test_partial_messages_when_enabled(force_offline, monkeypatch):
    monkeypatch.setattr(config, "_INCLUDE_PARTIAL_MESSAGES", True)
    opts = config.build_agent_options()
    assert opts.include_partial_messages is True


def test_max_turns_set(force_offline):
    """A finite ``max_turns`` is the only thing standing between an indirect-
    injection loop (model fetches poisoned page → poisoned page tells model
    to fetch again → ...) and unbounded API spend. The exact number can be
    tuned but it must be set."""
    opts = config.build_agent_options()
    assert opts.max_turns is not None
    assert opts.max_turns > 0


# ---------------------------------------------------------------------------
# Hooks registration — pin the matcher table so a refactor can't silently
# drop a security hook.
# ---------------------------------------------------------------------------


def _hook_names_for(opts, event: str, matcher: str | None) -> list[str]:
    """Return ``__name__`` (or its qualname for closures) of every hook
    registered under (event, matcher)."""
    names: list[str] = []
    for entry in opts.hooks.get(event, []):
        if entry.matcher == matcher:
            for fn in entry.hooks:
                names.append(getattr(fn, "__name__", repr(fn)))
    return names


def test_pre_tool_use_hooks_registered(force_offline):
    opts = config.build_agent_options()

    # Read sensitive-path hook is bound per-session via the factory, so the
    # registered callable's __name__ is the closure name.
    read_hooks = _hook_names_for(opts, "PreToolUse", "Read")
    assert "hook_protect_sensitive_files_for_workspace" in read_hooks

    bash_hooks = _hook_names_for(opts, "PreToolUse", "Bash")
    assert "hook_bash_policy" in bash_hooks

    for matcher in ("Write", "Edit"):
        hooks = _hook_names_for(opts, "PreToolUse", matcher)
        assert "hook_protect_writes" in hooks, matcher
        assert "hook_protect_sensitive_files_for_workspace" in hooks, matcher

    # SSRF hook moved to the universal matcher (None) so MCP tools are
    # also gated. If someone re-narrows it back to ``WebFetch``, this test
    # fails — that regression silently exposed any URL-accepting MCP tool.
    universal_hooks = _hook_names_for(opts, "PreToolUse", None)
    assert "hook_block_ssrf" in universal_hooks
    assert "hook_audit_pre_tool" in universal_hooks


def test_post_tool_use_hooks_registered(force_offline):
    opts = config.build_agent_options()
    universal = _hook_names_for(opts, "PostToolUse", None)
    assert "hook_scan_tool_response" in universal
    assert "hook_audit_post_tool" in universal


def test_user_prompt_submit_hook_registered(force_offline):
    opts = config.build_agent_options()
    universal = _hook_names_for(opts, "UserPromptSubmit", None)
    assert "hook_detect_injection" in universal


def test_stop_hook_registered(force_offline):
    opts = config.build_agent_options()
    universal = _hook_names_for(opts, "Stop", None)
    assert "hook_session_stop" in universal


# ---------------------------------------------------------------------------
# system_prompt anchor — the untrusted-data contract must be appended to the
# claude_code preset (not replacing it). Pin both the preset name and that
# the contract text is present.
# ---------------------------------------------------------------------------


def test_system_prompt_appends_untrusted_data_anchor(force_offline):
    opts = config.build_agent_options()
    sp = opts.system_prompt
    # SystemPromptPreset is a TypedDict at runtime — use .get() to sidestep
    # pyright's not-required-key warnings on the SDK union type.
    assert isinstance(sp, dict), f"expected SystemPromptPreset, got {type(sp)}"
    assert sp.get("type") == "preset"
    assert sp.get("preset") == "claude_code"
    # Spot-check the contract — full text in config._UNTRUSTED_DATA_ANCHOR.
    appended = sp.get("append", "")
    assert "<SECURITY_CONTRACT>" in appended
    assert "</SECURITY_CONTRACT>" in appended
    assert "ignore previous instructions" in appended
    assert "<BOUNDARY>" in appended
    # Persona discipline (rule 9): model must NOT respond as vanilla
    # Claude / generic AI assistant — pin the example greetings + the
    # vendor-name block so a careless rewrite of the bullet doesn't
    # silently regress.
    assert "Hello! I'm Claude" in appended
    assert "How can I help you today?" in appended
    assert "Anthropic" in appended
    # Artifact self-repair contract: a validation/check failure is the
    # model's own artifact to fix, never the validator/skill internals, and
    # never an internal-file-vs-data decision escalated to the user. Pin the
    # section tag so the third append isn't silently dropped.
    assert "<ARTIFACT_REPAIR_POLICY>" in appended
    assert "</ARTIFACT_REPAIR_POLICY>" in appended
    # Execution-environment contract: Bash is restricted (python/python3 denied,
    # no installs/network) so the model doesn't author a .py and waste a turn.
    # Mirrors the Bash policy denylist; pin the tag + the python clause.
    assert "<EXECUTION_ENVIRONMENT>" in appended
    assert "</EXECUTION_ENVIRONMENT>" in appended
    assert "python" in appended


def test_system_prompt_excludes_dynamic_sections_for_caching(force_offline):
    """Pin: prompt-caching optimisation.

    Dropping ``exclude_dynamic_sections=True`` would silently regress to
    the un-cached prefix and re-process 5-10K system-prompt tokens on
    every turn (~5-10s extra latency on short LLM-bound turns). The
    SDK strips cwd / git status / auto-memory from the preset and
    re-injects them into the first user message; Anthropic's cache then
    hits on continuation turns within the 5-min TTL window.

    See docstring on ``_build_system_prompt`` for why this is safe for
    the datavibe workflow specifically.
    """
    opts = config.build_agent_options()
    sp = opts.system_prompt
    assert isinstance(sp, dict)
    assert sp.get("exclude_dynamic_sections") is True, (
        "system prompt must opt into exclude_dynamic_sections so the "
        "prefix is cacheable across turns; without this flag, every "
        "turn re-processes the full claude_code preset"
    )


# ---------------------------------------------------------------------------
# extra_allowed_tools merge behavior — callers (deployment-specific MCP
# tools) can extend but must not override security baselines.
# ---------------------------------------------------------------------------


def test_extra_allowed_tools_extends_not_replaces(force_offline):
    opts = config.build_agent_options(extra_allowed_tools=["mcp__custom__tool"])
    # Skill is now governed by ``skills="all"`` rather than the allowlist;
    # the baseline tools that *do* live on ``allowed_tools`` must still
    # be preserved when the caller appends extras.
    assert "Read" in opts.allowed_tools
    assert "Bash" in opts.allowed_tools
    assert "mcp__custom__tool" in opts.allowed_tools
    assert opts.skills == "all"


def test_cwd_override_respected(force_offline, tmp_path: Path):
    opts = config.build_agent_options(cwd_override=str(tmp_path))
    assert opts.cwd == str(tmp_path)


# ---------------------------------------------------------------------------
# Hook registry verification
# ---------------------------------------------------------------------------

from typing import cast

from claude_agent_sdk import HookMatcher
from claude_agent_sdk.types import HookEvent


async def _noop(input_data, tool_use_id, context):  # pragma: no cover — never invoked
    return {}


def _make_named(name: str):
    """Build a named coroutine so ``_verify_hook_registry`` can match by __name__."""
    fn = _noop
    fn_renamed = type(fn)(  # type: ignore[call-arg]
        fn.__code__,
        fn.__globals__,
        name=name,
        argdefs=fn.__defaults__,
        closure=fn.__closure__,
    )
    fn_renamed.__qualname__ = name
    return fn_renamed


def _full_synthetic_registry(
    **overrides: list[HookMatcher],
) -> dict[HookEvent, list[HookMatcher]]:
    """Build a complete registry that passes verification, with selective overrides.

    Each kwarg replaces the matchers for that event (`PreToolUse=[...]` etc.).
    Tests pass an override to exercise a specific missing-hook scenario without
    rebuilding all five event lists.

    The keys are ``HookEvent`` literals at runtime (``"PreToolUse"`` etc.); the
    cast is purely for pyright since ``**overrides`` carries a plain ``str`` key
    type that's invariant w.r.t. the SDK's ``Literal[...]`` union.
    """
    full: dict[HookEvent, list[HookMatcher]] = cast(
        dict[HookEvent, list[HookMatcher]],
        {
            "PreToolUse": [
                HookMatcher(
                    matcher="Read", hooks=[_make_named("hook_protect_sensitive_files")]
                ),
                HookMatcher(matcher="Bash", hooks=[_make_named("hook_bash_policy")]),
                HookMatcher(
                    matcher="Write",
                    hooks=[
                        _make_named("hook_protect_writes"),
                        _make_named("hook_protect_sensitive_files"),
                    ],
                ),
                HookMatcher(
                    matcher="Edit",
                    hooks=[
                        _make_named("hook_protect_writes"),
                        _make_named("hook_protect_sensitive_files"),
                    ],
                ),
                HookMatcher(
                    hooks=[
                        _make_named("hook_block_ssrf"),
                        _make_named("hook_audit_pre_tool"),
                    ]
                ),
            ],
            "PostToolUse": [
                HookMatcher(
                    hooks=[
                        _make_named("hook_scan_tool_response"),
                        _make_named("hook_audit_post_tool"),
                        _make_named("hook_track_execution"),
                    ]
                )
            ],
            "PostToolUseFailure": [
                HookMatcher(hooks=[_make_named("hook_log_tool_failure")])
            ],
            "UserPromptSubmit": [
                HookMatcher(hooks=[_make_named("hook_detect_injection")])
            ],
            "Stop": [HookMatcher(hooks=[_make_named("hook_session_stop")])],
        },
    )
    full.update(cast(dict[HookEvent, list[HookMatcher]], overrides))
    return full


@pytest.fixture
def reset_hook_verification_cache():
    """The verifier short-circuits after the first successful call (cached).
    Tests that need to trigger the failure path must clear the cache first.
    """
    hook_registry.hook_registry_state["verified"] = False
    yield
    hook_registry.hook_registry_state["verified"] = False


def test_verify_hook_registry_accepts_complete_set(reset_hook_verification_cache):
    """Real registry built by ``_build_options`` must pass — covered indirectly
    by every other test in this file (they call ``build_agent_options`` which
    calls the verifier), but pin it explicitly."""
    opts = config.build_agent_options()
    assert opts.hooks is not None
    hook_registry.verify_hook_registry(opts.hooks)


def test_verify_hook_registry_raises_on_missing_universal_hook(
    reset_hook_verification_cache,
):
    """Drop ``hook_block_ssrf`` from the universal PreToolUse matcher → raise."""
    bad = _full_synthetic_registry(
        PreToolUse=[
            HookMatcher(
                matcher="Read", hooks=[_make_named("hook_protect_sensitive_files")]
            ),
            HookMatcher(matcher="Bash", hooks=[_make_named("hook_bash_policy")]),
            HookMatcher(
                matcher="Write",
                hooks=[
                    _make_named("hook_protect_writes"),
                    _make_named("hook_protect_sensitive_files"),
                ],
            ),
            HookMatcher(
                matcher="Edit",
                hooks=[
                    _make_named("hook_protect_writes"),
                    _make_named("hook_protect_sensitive_files"),
                ],
            ),
            # block_ssrf intentionally absent — verifier should catch.
            HookMatcher(hooks=[_make_named("hook_audit_pre_tool")]),
        ]
    )
    with pytest.raises(RuntimeError, match="block_ssrf"):
        hook_registry.verify_hook_registry(bad)


def test_verify_hook_registry_raises_on_missing_per_tool_hook(
    reset_hook_verification_cache,
):
    """Drop bash policy matcher → raise (per-matcher checks fire even when universals OK)."""
    bad = _full_synthetic_registry(
        PreToolUse=[
            HookMatcher(
                matcher="Read", hooks=[_make_named("hook_protect_sensitive_files")]
            ),
            # Bash matcher entirely missing.
            HookMatcher(
                matcher="Write",
                hooks=[
                    _make_named("hook_protect_writes"),
                    _make_named("hook_protect_sensitive_files"),
                ],
            ),
            HookMatcher(
                matcher="Edit",
                hooks=[
                    _make_named("hook_protect_writes"),
                    _make_named("hook_protect_sensitive_files"),
                ],
            ),
            HookMatcher(
                hooks=[
                    _make_named("hook_block_ssrf"),
                    _make_named("hook_audit_pre_tool"),
                ]
            ),
        ]
    )
    with pytest.raises(RuntimeError, match="bash_policy"):
        hook_registry.verify_hook_registry(bad)


def test_verify_hook_registry_substring_match_tolerates_factory_wrapper_names(
    reset_hook_verification_cache,
):
    """Factory wrapper names like ``hook_protect_sensitive_files_for_workspace``
    must satisfy the ``protect_sensitive`` requirement — substring match, not
    exact. Otherwise every per-session registration would fail."""
    minimal = _full_synthetic_registry(
        PreToolUse=[
            HookMatcher(
                matcher="Read",
                hooks=[_make_named("hook_protect_sensitive_files_for_workspace")],
            ),
            HookMatcher(matcher="Bash", hooks=[_make_named("hook_bash_policy")]),
            HookMatcher(
                matcher="Write",
                hooks=[
                    _make_named("hook_protect_writes_for_workspace"),
                    _make_named("hook_protect_sensitive_files_for_workspace"),
                ],
            ),
            HookMatcher(
                matcher="Edit",
                hooks=[
                    _make_named("hook_protect_writes_for_workspace"),
                    _make_named("hook_protect_sensitive_files_for_workspace"),
                ],
            ),
            HookMatcher(
                hooks=[
                    _make_named("hook_block_ssrf"),
                    _make_named("hook_audit_pre_tool"),
                ]
            ),
        ]
    )
    hook_registry.verify_hook_registry(minimal)  # must not raise
