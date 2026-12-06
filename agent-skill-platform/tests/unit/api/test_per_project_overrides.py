"""Per-project metadata.toml overrides: request_timeout_seconds + max_turns.

``pptx`` is a high-tool-count generation skill (~20 min, many serial Write +
``node compile.js`` cycles). metadata.toml raises both default ceilings for it
so long runs are not truncated by the 30-min turn timeout or the 150 agentic
turn cap. See ``config.get_request_timeout`` / ``build_agent_options``.
"""

from __future__ import annotations

import pytest

import config


def test_pptx_request_timeout_override():
    # metadata.toml [project.pptx] request_timeout_seconds = 3600
    assert config.get_request_timeout("pptx") == 3600
    assert config.get_request_timeout("pptx") > config._DEFAULT_REQUEST_TIMEOUT_SECONDS


def test_pptx_max_turns_override(tmp_path):
    # metadata.toml [project.pptx] max_turns = 300
    opts = config.build_agent_options(project_name="pptx", cwd_override=str(tmp_path))
    assert opts.max_turns == 300


def test_default_project_keeps_global_max_turns(tmp_path):
    opts = config.build_agent_options(cwd_override=str(tmp_path))
    assert opts.max_turns == config._MAX_TURNS


def test_pptx_topic_max_chars_override():
    # metadata.toml [project.pptx] topic_max_chars = 50000
    assert config.get_topic_max_chars("pptx") == 50000


@pytest.mark.parametrize("project", [None, "", "agent-skill-demo", "datavibe"])
def test_other_projects_keep_default_topic_limit(project):
    assert config.get_topic_max_chars(project) == config._DEFAULT_TOPIC_MAX_CHARS


@pytest.mark.parametrize("project", [None, "", "agent-skill-demo"])
def test_no_override_returns_none(project):
    # agent-skill-demo declares neither field → no override.
    assert config._read_project_int_field(project, "request_timeout_seconds") is None
    assert config._read_project_int_field(project, "max_turns") is None


def test_int_field_rejects_bad_values(monkeypatch):
    monkeypatch.setattr(
        config,
        "_metadata_cache",
        {"x": {"zero": 0, "neg": -5, "flag": True, "text": "300", "ok": 42}},
    )
    assert config._read_project_int_field("x", "zero") is None  # non-positive
    assert config._read_project_int_field("x", "neg") is None  # negative
    assert config._read_project_int_field("x", "flag") is None  # bool (int subclass)
    assert config._read_project_int_field("x", "text") is None  # string, not int
    assert config._read_project_int_field("x", "ok") == 42


def test_resolve_upstream_via_litellm(monkeypatch):
    monkeypatch.setenv("UPSTREAM_QWEN_BASE_URL", "http://skill-litellm:4000")
    monkeypatch.setenv("UPSTREAM_QWEN_AUTH", "sk-noauth")
    monkeypatch.setenv("UPSTREAM_QWEN_MODEL", "qwen")
    assert config._resolve_upstream_profile("qwen") == (
        "http://skill-litellm:4000",
        "sk-noauth",
        "qwen",
    )


def test_resolve_upstream_label_mangling(monkeypatch):
    # label is opaque: dots AND hyphens both map to "_" in the env key
    monkeypatch.setenv("UPSTREAM_VENDOR_FAST_V2_BASE_URL", "http://skill-litellm:4000")
    monkeypatch.setenv("UPSTREAM_VENDOR_FAST_V2_AUTH", "sk-noauth")
    monkeypatch.setenv("UPSTREAM_VENDOR_FAST_V2_MODEL", "fast-v2")
    assert config._resolve_upstream_profile("vendor.fast-v2") == (
        "http://skill-litellm:4000",
        "sk-noauth",
        "fast-v2",
    )


def test_resolve_upstream_direct_empty_base_url(monkeypatch):
    monkeypatch.setenv("UPSTREAM_CLAUDE_SONNET_BASE_URL", "")
    monkeypatch.setenv("UPSTREAM_CLAUDE_SONNET_AUTH", "sk-ant-x")
    monkeypatch.setenv("UPSTREAM_CLAUDE_SONNET_MODEL", "claude-sonnet-4-6")
    # empty base_url -> None (direct to the SDK's default Anthropic endpoint)
    assert config._resolve_upstream_profile("claude-sonnet") == (
        None,
        "sk-ant-x",
        "claude-sonnet-4-6",
    )


def test_resolve_upstream_none_or_blank_label():
    assert config._resolve_upstream_profile(None) is None
    assert config._resolve_upstream_profile("") is None


def test_resolve_upstream_incomplete_fails_loud(monkeypatch):
    monkeypatch.setenv("UPSTREAM_QWEN_BASE_URL", "http://skill-litellm:4000")
    monkeypatch.delenv("UPSTREAM_QWEN_AUTH", raising=False)
    monkeypatch.delenv("UPSTREAM_QWEN_MODEL", raising=False)
    with pytest.raises(config.UpstreamProfileError):
        config._resolve_upstream_profile("qwen")


def test_upstream_profile_injects_env_and_model(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "_metadata_cache", {"foo": {"upstream": "qwen"}})
    monkeypatch.setenv("UPSTREAM_QWEN_BASE_URL", "http://skill-litellm:4000")
    monkeypatch.setenv("UPSTREAM_QWEN_AUTH", "sk-noauth")
    monkeypatch.setenv("UPSTREAM_QWEN_MODEL", "qwen")
    opts = config.build_agent_options(project_name="foo", cwd_override=str(tmp_path))
    assert opts.env["ANTHROPIC_BASE_URL"] == "http://skill-litellm:4000"
    assert opts.env["ANTHROPIC_AUTH_TOKEN"] == "sk-noauth"
    assert opts.model == "qwen"


def test_upstream_direct_omits_base_url(monkeypatch, tmp_path):
    monkeypatch.setattr(
        config, "_metadata_cache", {"foo": {"upstream": "claude-sonnet"}}
    )
    monkeypatch.setenv("UPSTREAM_CLAUDE_SONNET_BASE_URL", "")
    monkeypatch.setenv("UPSTREAM_CLAUDE_SONNET_AUTH", "sk-ant-x")
    monkeypatch.setenv("UPSTREAM_CLAUDE_SONNET_MODEL", "claude-sonnet-4-6")
    opts = config.build_agent_options(project_name="foo", cwd_override=str(tmp_path))
    assert "ANTHROPIC_BASE_URL" not in opts.env  # empty base_url -> not injected
    assert opts.env["ANTHROPIC_AUTH_TOKEN"] == "sk-ant-x"
    assert opts.model == "claude-sonnet-4-6"


def test_no_upstream_keeps_global_behaviour(monkeypatch, tmp_path):
    monkeypatch.setattr(
        config, "_metadata_cache", {"foo": {"model": "claude-opus-4-7"}}
    )
    opts = config.build_agent_options(project_name="foo", cwd_override=str(tmp_path))
    assert opts.env == {}  # no per-client env override
    assert opts.model == "claude-opus-4-7"  # existing model field still wins


def test_explicit_model_arg_wins_but_base_url_from_profile(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "_metadata_cache", {"foo": {"upstream": "qwen"}})
    monkeypatch.setenv("UPSTREAM_QWEN_BASE_URL", "http://skill-litellm:4000")
    monkeypatch.setenv("UPSTREAM_QWEN_AUTH", "sk-noauth")
    monkeypatch.setenv("UPSTREAM_QWEN_MODEL", "qwen")
    opts = config.build_agent_options(
        project_name="foo", model="deepseek", cwd_override=str(tmp_path)
    )
    assert opts.model == "deepseek"  # explicit --model picks the alias
    assert (
        opts.env["ANTHROPIC_BASE_URL"] == "http://skill-litellm:4000"
    )  # endpoint from profile


def test_resolve_upstream_hyphen_mangling(monkeypatch):
    monkeypatch.setenv("UPSTREAM_QWEN_MAX_BASE_URL", "http://skill-litellm:4000")
    monkeypatch.setenv("UPSTREAM_QWEN_MAX_AUTH", "sk-noauth")
    monkeypatch.setenv("UPSTREAM_QWEN_MAX_MODEL", "qwen-max")
    assert config._resolve_upstream_profile("qwen-max") == (
        "http://skill-litellm:4000",
        "sk-noauth",
        "qwen-max",
    )


def test_read_upstream_options(monkeypatch):
    monkeypatch.setattr(
        config,
        "_metadata_cache",
        {"x": {"upstream_options": ["claude-sonnet", "qwen-max"]}},
    )
    assert config._read_project_upstream_options("x") == {"claude-sonnet", "qwen-max"}
    assert config._read_project_upstream_options("nokey") == set()


def test_upstream_label_in_allowlist_resolves(monkeypatch, tmp_path):
    monkeypatch.setattr(
        config,
        "_metadata_cache",
        {
            "x": {
                "upstream": "claude-sonnet",
                "upstream_options": ["claude-sonnet", "qwen-max"],
            }
        },
    )
    monkeypatch.setenv("UPSTREAM_QWEN_MAX_BASE_URL", "http://skill-litellm:4000")
    monkeypatch.setenv("UPSTREAM_QWEN_MAX_AUTH", "sk-noauth")
    monkeypatch.setenv("UPSTREAM_QWEN_MAX_MODEL", "qwen-max")
    opts = config.build_agent_options(
        project_name="x", upstream_label="qwen-max", cwd_override=str(tmp_path)
    )
    assert opts.env["ANTHROPIC_BASE_URL"] == "http://skill-litellm:4000"
    assert opts.model == "qwen-max"


def test_upstream_label_not_in_allowlist_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(
        config, "_metadata_cache", {"x": {"upstream_options": ["claude-sonnet"]}}
    )
    with pytest.raises(config.UpstreamOptionError):
        config.build_agent_options(
            project_name="x", upstream_label="qwen-max", cwd_override=str(tmp_path)
        )


def test_no_upstream_label_uses_project_default(monkeypatch, tmp_path):
    monkeypatch.setattr(
        config,
        "_metadata_cache",
        {"x": {"upstream": "claude-sonnet", "upstream_options": ["claude-sonnet"]}},
    )
    monkeypatch.setenv("UPSTREAM_CLAUDE_SONNET_BASE_URL", "")
    monkeypatch.setenv("UPSTREAM_CLAUDE_SONNET_AUTH", "sk-ant-x")
    monkeypatch.setenv("UPSTREAM_CLAUDE_SONNET_MODEL", "claude-sonnet-4-6")
    opts = config.build_agent_options(project_name="x", cwd_override=str(tmp_path))
    assert opts.model == "claude-sonnet-4-6"
