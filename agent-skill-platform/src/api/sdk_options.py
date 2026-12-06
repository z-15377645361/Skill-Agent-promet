"""SDK ``ClaudeAgentOptions`` factory.

Thin wrapper around ``config.build_agent_options`` exposed for callers
that don't need to think about MCP injection or per-project security
policy. Lived in ``api.csip`` historically; pulled out so the protocol
module is left with grammar / schema / prompt construction only — no
SDK transport coupling.

Re-exported from ``api.csip`` for back-compat (``csip.build_options``
still works), but new code should import from here directly.
"""

from __future__ import annotations

from claude_agent_sdk import ClaudeAgentOptions

from config import build_agent_options


def build_options(
    project_name: str | None,
    *,
    model: str | None = None,
    upstream_label: str | None = None,
    resume: str | None = None,
    cwd_override: str | None = None,
    session_id: str | None = None,
) -> ClaudeAgentOptions:
    """Wrap ``config.build_agent_options`` for the runner.

    ``session_id`` is forwarded so the SDK subprocess stderr callback can
    tag captured lines with the owning session — without it, ProcessError
    leaves no breadcrumb in agent.log.
    """
    return build_agent_options(
        project_name=project_name,
        model=model,
        upstream_label=upstream_label,
        resume=resume,
        cwd_override=cwd_override,
        session_id=session_id,
    )
