"""Report-HTML static check MCP server — ``mcp__html__check``.

Static-analyses a generated report ``.html`` for the assembly faults that make a
report ship blank — WITHOUT a browser or network. The report is a self-contained
single file assembled by the model (embed ``figure-render.js`` verbatim, inject
``window.__FIGURES__``, one ``data-fig-id`` container per figure, a final
``renderAllFigures(...)`` call, ``<iframe srcdoc>`` for external_html). The
classic way those break is an *assembly* mistake, not a figure-spec mistake —
and ``mcp__figures__validate_figures`` already SSR-validates the specs. This
fills the remaining gap.

Why no browser / no network (L1): the figure *specs* are already SSR-checked by
``figures``; what's left is integration — mangled inline JS, a malformed
``__FIGURES__`` injection, figure ids that don't match their containers, a
missing render call, an ``<iframe src=path>`` that resolves to nothing. All of
that is detectable by parsing the HTML + syntax-checking the inline scripts with
``node --check`` (node is already in the image for pptxgenjs/echarts). The only
things this *cannot* see are live runtime execution and whether the CDN actually
loaded — those would need a real browser (a separate L2 service), whose marginal
value over "specs SSR-valid + assembly statically sound" is narrow.

Severity split:
  * **failure** (block): inline-script syntax error, figure with no container
    (blank chart), missing render call, renderer not embedded, ``<iframe src=>``
    pointing at a local path. Each is a report that ships visibly broken.
  * **warning** (advisory): orphan container (empty box), figures present but no
    ECharts CDN reference (could be self-hosted).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from claude_agent_sdk import create_sdk_mcp_server, tool
from skill_report_validators.html import (
    PATH_INPUT_SCHEMA as _PATH_INPUT_SCHEMA,
)
from skill_report_validators.html import (
    SERVER_NAME as _SERVER_NAME,
)
from skill_report_validators.html import (
    TOOL_DESCRIPTION as _TOOL_DESCRIPTION,
)
from skill_report_validators.html import (
    TOOL_NAME as _TOOL_NAME,
)
from skill_report_validators.html import (
    err as _err,
)
from skill_report_validators.html import (
    validate_html,
)

from _logging import get_logger

from ._tool_result import json_result

logger = get_logger(__name__)

TOOL_NAMES: tuple[str, ...] = (f"mcp__{_SERVER_NAME}__{_TOOL_NAME}",)


# ── MCP wiring ───────────────────────────────────────────────────────────────


async def run_check_html(workspace: Path, args: dict[str, Any]) -> dict[str, Any]:
    """Resolve a caller-relative report path inside ``workspace`` and check it.

    Module-level (not nested in the factory) so it is unit-testable; confines the
    path to the workspace like the Write/Edit hooks.
    """
    rel = (args.get("path") or "").strip()
    if not rel:
        return _err("pass `path`: the report HTML file, relative to your workspace")
    target = (workspace / rel).resolve()
    if target != workspace and workspace not in target.parents:
        return _err(f"path {rel!r} is outside the workspace")
    if not target.is_file():
        return _err(f"report not found at {rel!r}")
    try:
        html = target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return _err(f"could not read {rel!r}: {exc}")

    result = await validate_html(html)
    logger.info(
        "[html] check ok=%s failures=%d warnings=%d path=%r",
        result.get("ok"),
        len(result.get("failures") or []),
        len(result.get("warnings") or []),
        rel,
    )
    return json_result(result)


def build_html_server(workspace: str | Path) -> Any:
    """Create the ``html`` SDK MCP server, confined to ``workspace``.

    Built per-session so the closure captures this session's workspace. Accepts
    ``str`` because ``runner_cwd`` is a str at the call site.
    """
    resolved = Path(workspace).resolve()

    @tool(_TOOL_NAME, _TOOL_DESCRIPTION, _PATH_INPUT_SCHEMA)
    async def check(args: dict[str, Any]) -> dict[str, Any]:
        return await run_check_html(resolved, args)

    return create_sdk_mcp_server(name=_SERVER_NAME, tools=[check])
