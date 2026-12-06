"""Deck validation MCP server — ``mcp__pptx__validate_deck``.

Static-analyses a compiled ``.pptx`` (OOXML zip) and reports the layout faults
that otherwise ship silently because nothing renders the deck before delivery:
content placed off the slide canvas, text boxes stacked on top of each other,
leftover placeholder text, and (advisory) text that overflows its box.

Why validate the compiled .pptx and not the slide JS: the .pptx is the artifact
the user opens, and its geometry is declarative (every shape carries an absolute
``<a:off>``/``<a:ext>`` in EMU). Reading that is the PPTX analog of how
``figures`` SSR-renders the real figure-spec — we check the thing that ships, not
the code that produced it, so a passing check matches what opens.

Why pure stdlib (zipfile + ElementTree) and no Node: unlike ``figures`` (which
needs echarts to render), parsing OOXML geometry needs nothing beyond the
standard library, so this server never self-disables.

Severity split (tuned on real decks — see the design notes in the PR):
  * **failure** (block; the skill must fix before delivering): off-slide,
    text-on-text overlap, placeholder text, empty charts (a chart part with
    zero data series). These are zero-false-positive on a real deck — every hit
    is genuinely invisible/broken content.
  * **warning** (advisory only): text overflow and text-on-shape overlap.
    PowerPoint does not clip text boxes, so an overflowing single line spills
    harmlessly; box-overflow estimation is inherently fuzzy (no font metrics),
    so it informs but never blocks — otherwise a must-pass loop never converges.
    Overflow is split by shrink-to-fit: ``overflow_no_autofit`` (no
    ``fit:"shrink"`` → text really spills and covers what is below; the
    actionable, higher-signal case) vs ``overflow`` (autofit may rescale it).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from claude_agent_sdk import create_sdk_mcp_server, tool
from skill_report_validators.pptx import DEFAULT_DECK as _DEFAULT_DECK
from skill_report_validators.pptx import PATH_INPUT_SCHEMA as _PATH_INPUT_SCHEMA
from skill_report_validators.pptx import SERVER_NAME as _SERVER_NAME
from skill_report_validators.pptx import TOOL_DESCRIPTION as _TOOL_DESCRIPTION
from skill_report_validators.pptx import TOOL_NAME as _TOOL_NAME
from skill_report_validators.pptx import err as _err
from skill_report_validators.pptx import validate_deck_file

from _logging import get_logger

from ._tool_result import json_result

logger = get_logger(__name__)

TOOL_NAMES: tuple[str, ...] = (f"mcp__{_SERVER_NAME}__{_TOOL_NAME}",)


# ── MCP wiring ─────────────────────────────────────────────────────────────


async def run_validate_deck(workspace: Path, args: dict[str, Any]) -> dict[str, Any]:
    """Resolve a caller-relative deck path inside ``workspace``, validate it.

    Refuses anything outside ``workspace`` — the same boundary the Write/Edit
    hooks enforce, applied here because this tool reads from disk (unlike
    ``figures``, which takes its input inline). Module-level (not nested in the
    server factory) so it is unit-testable.
    """
    rel = (args.get("path") or _DEFAULT_DECK).strip()
    target = (workspace / rel).resolve()
    if target != workspace and workspace not in target.parents:
        return _err(f"path {rel!r} is outside the workspace")
    if not target.is_file():
        return _err(f"deck not found at {rel!r} — compile it first")

    result = validate_deck_file(target)
    logger.info(
        "[pptx] validate_deck ok=%s slides=%s failures=%d warnings=%d",
        result.get("ok"),
        result.get("slides"),
        len(result.get("failures") or []),
        len(result.get("warnings") or []),
    )
    return json_result(result)


def build_pptx_server(workspace: str | Path) -> Any:
    """Create the ``pptx`` SDK MCP server, confined to ``workspace``.

    Built per-session so the closure captures *this* session's workspace;
    cross-session reads are impossible. Accepts ``str`` because ``runner_cwd``
    is a str at the call site.
    """
    resolved = Path(workspace).resolve()

    @tool(_TOOL_NAME, _TOOL_DESCRIPTION, _PATH_INPUT_SCHEMA)
    async def validate_deck(args: dict[str, Any]) -> dict[str, Any]:
        return await run_validate_deck(resolved, args)

    return create_sdk_mcp_server(name=_SERVER_NAME, tools=[validate_deck])
