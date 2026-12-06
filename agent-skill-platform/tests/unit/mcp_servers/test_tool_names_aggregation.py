"""Aggregation completeness for ``mcp_servers.ALL_MCP_TOOL_NAMES``.

``mcp_servers/__init__.py`` calls ``ALL_MCP_TOOL_NAMES`` the **single source
of truth** for every ``mcp__<server>__<tool>`` name the model can see. Two
consumers depend on it being complete:

- ``config._build_options`` — what's in ``allowed_tools``. This now consumes
  the descriptor catalog too, so runtime exposure and redaction share the same
  tool-name source.
- ``security.register_mcp_tool_names`` — the **output-redaction denylist**.
  Run at app startup over ``ALL_MCP_TOOL_NAMES``. A new MCP server that's
  wired into ``config.py`` (so the tool runs) but absent from
  ``ALL_MCP_TOOL_NAMES`` (so the denylist doesn't know its names) is
  exactly the leak pattern this aggregate exists to prevent: model knows
  the literal, prose-cites it as a fake source tag, sanitize's shape regex
  may or may not catch it depending on adjacent characters (CJK boundary
  edge cases are documented in ``security/sanitize.py``), user sees
  ``mcp__newserver__do_thing`` in their report.

This test pins the bidirectional invariant:

1. Every module under ``src/mcp_servers/`` that defines ``TOOL_NAMES`` has
   each of its entries present in ``ALL_MCP_TOOL_NAMES`` (forward — catches
   the leak class above).
2. Every entry in ``ALL_MCP_TOOL_NAMES`` traces back to at least one
   module's ``TOOL_NAMES`` (reverse — catches dead entries left after a
   module was renamed / deleted).
3. Every aggregated name matches the canonical ``mcp__<server>__<tool>``
   shape (sanity — anything else would slip past ``_MCP_TOOL_NAME_RE`` and
   the denylist substring match, defeating the whole point).
"""

from __future__ import annotations

import importlib
import pkgutil
import re

import pytest

import mcp_servers

_MCP_NAME_SHAPE = re.compile(r"^mcp__[A-Za-z0-9_]+__[A-Za-z0-9_]+$")


def _modules_with_tool_names() -> list[tuple[str, tuple[str, ...]]]:
    """Walk ``mcp_servers`` submodules and collect ``(module_name, TOOL_NAMES)``
    for every one that declares the attribute.

    Skips the package ``__init__`` itself (its ``ALL_MCP_TOOL_NAMES`` is the
    target of the test, not an input). Skips submodules that legitimately
    don't expose ``TOOL_NAMES`` (e.g. a future shared helper module) — only
    modules that actually declare server tools participate.
    """
    discovered: list[tuple[str, tuple[str, ...]]] = []
    for info in pkgutil.iter_modules(mcp_servers.__path__):
        if info.ispkg:
            continue
        module = importlib.import_module(f"mcp_servers.{info.name}")
        names = getattr(module, "TOOL_NAMES", None)
        if names is None:
            continue
        assert isinstance(names, tuple), (
            f"mcp_servers.{info.name}.TOOL_NAMES must be a tuple; "
            f"got {type(names).__name__}"
        )
        discovered.append((info.name, names))
    return discovered


# ---------------------------------------------------------------------------
# Forward: every module's TOOL_NAMES is in ALL_MCP_TOOL_NAMES.
# ---------------------------------------------------------------------------


def test_every_server_module_is_aggregated() -> None:
    """A new MCP server that adds ``TOOL_NAMES`` but forgets to wire into
    ``ALL_MCP_TOOL_NAMES`` ships a sanitize-denylist hole — model can leak
    the literal in prose. This test catches that at CI time.

    The failure message names the missing entries so the fix is obvious:
    add ``*_<MODULE>_TOOL_NAMES`` to the aggregator tuple.
    """
    modules = _modules_with_tool_names()
    assert modules, (
        "expected at least one mcp_servers submodule to declare TOOL_NAMES; "
        "got none — either the package is empty or the discovery walk broke"
    )

    aggregated = set(mcp_servers.ALL_MCP_TOOL_NAMES)
    missing_by_module: dict[str, list[str]] = {}
    for mod_name, names in modules:
        gap = [n for n in names if n not in aggregated]
        if gap:
            missing_by_module[mod_name] = gap

    assert not missing_by_module, (
        "the following tool names are declared by their module but absent "
        "from ALL_MCP_TOOL_NAMES — wire them into mcp_servers/__init__.py "
        f"(see module docstring for the leak class):\n{missing_by_module}"
    )


# ---------------------------------------------------------------------------
# Reverse: ALL_MCP_TOOL_NAMES has no orphan entries.
# ---------------------------------------------------------------------------


def test_aggregated_names_all_trace_to_a_module() -> None:
    """A name in ``ALL_MCP_TOOL_NAMES`` that no module declares is dead
    weight after a rename / removal. Less severe than the forward case
    (denylist with a phantom entry doesn't leak), but the codebase's
    "single source of truth" claim demands the inverse too — otherwise
    future readers can't trust the aggregate as authoritative."""
    modules = _modules_with_tool_names()
    union: set[str] = set()
    for _mod_name, names in modules:
        union.update(names)

    orphans = [n for n in mcp_servers.ALL_MCP_TOOL_NAMES if n not in union]
    assert not orphans, (
        f"ALL_MCP_TOOL_NAMES contains entries that no current "
        f"mcp_servers submodule declares (likely leftover from a rename "
        f"or removed module): {orphans}"
    )


# ---------------------------------------------------------------------------
# Shape: every aggregated name matches ``mcp__<server>__<tool>``.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", mcp_servers.ALL_MCP_TOOL_NAMES)
def test_aggregated_name_matches_mcp_shape(name: str) -> None:
    """Anything that doesn't match ``mcp__<server>__<tool>`` shape will slip
    past ``_MCP_TOOL_NAME_RE`` (the shape regex in ``security/sanitize.py``)
    AND probably won't get a sensible substring match from the denylist
    either — the redaction would silently no-op on it. Pin the shape so a
    typo (``mcp_X__y`` with one underscore) trips CI."""
    assert _MCP_NAME_SHAPE.match(name), (
        f"tool name {name!r} doesn't match mcp__<server>__<tool> shape; "
        "fix the declaring module's TOOL_NAMES"
    )


# ---------------------------------------------------------------------------
# No duplicates — registration is idempotent but duplicates signal a bug.
# ---------------------------------------------------------------------------


def test_no_duplicate_names_in_aggregate() -> None:
    """Two modules accidentally exporting the same ``mcp__server__tool``
    name (or one module double-listing) would still pass registration
    (the underlying set-build dedupes) but indicates a real conflict —
    one of them won't actually serve the tool. Fail loud at CI."""
    seen = set()
    duplicates = []
    for name in mcp_servers.ALL_MCP_TOOL_NAMES:
        if name in seen:
            duplicates.append(name)
        seen.add(name)
    assert not duplicates, (
        f"duplicate entries in ALL_MCP_TOOL_NAMES: {duplicates} — two "
        "modules probably export the same name; only one will serve it"
    )
