"""Alignment check: metadata.toml ``mcp_servers`` opt-ins reference real
MCP servers, and every per-module ``TOOL_NAMES`` is rolled into the
aggregator.

A frequent drift when adding a new MCP server: the server module is
written, ``TOOL_NAMES`` is declared, but either

- metadata.toml ``mcp_servers = ["foo"]`` uses an unknown / mistyped
  name → project silently never receives the tools at runtime, model
  behaves strangely, no error surfaces; OR
- ``mcp_servers/__init__.py`` forgets to merge the new module's
  ``TOOL_NAMES`` into ``ALL_MCP_TOOL_NAMES`` → ``security.sanitize`` and
  ``config.allowed_tools`` don't see the new tool, redaction + whitelist
  diverge from reality.

This test catches both at PR time, without introducing a new
"registry-of-registries" abstraction. Single source of truth remains
``ALL_MCP_TOOL_NAMES`` (aggregated) + each module's local ``TOOL_NAMES``.
"""

from __future__ import annotations

import importlib
import pkgutil
import tomllib
from pathlib import Path

import mcp_servers

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_METADATA_TOML = _REPO_ROOT / "project_sources" / "metadata.toml"

# Always-mounted servers are not opt-in via metadata.toml. Listed here so
# the test doesn't need to special-case them in the per-project assertion.
_ALWAYS_MOUNTED = frozenset({"platform"})


def _server_name(full_tool_name: str) -> str:
    """``mcp__<server>__<tool>`` → ``<server>``."""
    assert full_tool_name.startswith("mcp__"), full_tool_name
    return full_tool_name[len("mcp__") :].split("__", 1)[0]


def _available_optin_servers() -> set[str]:
    return {_server_name(t) for t in mcp_servers.ALL_MCP_TOOL_NAMES} - _ALWAYS_MOUNTED


def test_metadata_mcp_optins_resolve_to_known_servers() -> None:
    data = tomllib.loads(_METADATA_TOML.read_text(encoding="utf-8"))
    projects = data.get("project") or {}
    available = _available_optin_servers()
    drift: list[str] = []
    for proj_name, proj in projects.items():
        opt_in = proj.get("mcp_servers")
        if not isinstance(opt_in, list):
            continue
        for name in opt_in:
            if not isinstance(name, str):
                drift.append(
                    f"[project.{proj_name}] mcp_servers entry is not a string: {name!r}"
                )
                continue
            if name not in available:
                drift.append(
                    f"[project.{proj_name}] mcp_servers includes unknown "
                    f"server {name!r} (available: {sorted(available)})"
                )
    if drift:
        raise AssertionError(
            "metadata.toml mcp_servers drift:\n  " + "\n  ".join(drift)
        )


def test_each_module_tool_names_rolled_into_aggregator() -> None:
    """Every ``mcp_servers/<module>.TOOL_NAMES`` appears in ``ALL_MCP_TOOL_NAMES``.

    Catches the case where a new server module declares ``TOOL_NAMES`` but
    ``mcp_servers/__init__.py`` forgets to import + concat them.
    """
    aggregator = set(mcp_servers.ALL_MCP_TOOL_NAMES)
    missing: list[str] = []
    for mod_info in pkgutil.iter_modules(mcp_servers.__path__):
        if mod_info.name.startswith("_"):
            continue
        module = importlib.import_module(f"{mcp_servers.__name__}.{mod_info.name}")
        tool_names = getattr(module, "TOOL_NAMES", None)
        if not isinstance(tool_names, tuple) or not tool_names:
            continue
        for name in tool_names:
            if name not in aggregator:
                missing.append(
                    f"{mod_info.name}.TOOL_NAMES has {name!r} but it is not "
                    f"in ALL_MCP_TOOL_NAMES — update mcp_servers/__init__.py"
                )
    if missing:
        raise AssertionError(
            "MCP TOOL_NAMES aggregator drift:\n  " + "\n  ".join(missing)
        )
