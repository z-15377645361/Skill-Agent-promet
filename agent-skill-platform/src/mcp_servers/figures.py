"""Figure validation MCP server — ``mcp__figures__validate_figures``.

Renders every figure-spec in a session's ``figures.json`` through ECharts
**SSR (Node, headless, no browser)** using the *same* canonical renderer the
report HTML embeds (``references/figure-render.js``). A figure that would throw
in the browser — the classic being a radar with its ``indicator`` misplaced, or
a heatmap with out-of-range data — throws here too, so the model can fix it
*before* delivering a report that blanks on load.

Why SSR and not a browser: ECharts ships a Node SSR path
(``echarts.init(null, null, {ssr:true, renderer:'svg'})``); validating the
option SHAPE is exactly what catches this bug class, and it needs no 300 MB
Chromium in the image — just the ``echarts`` node module (added alongside the
existing pptxgenjs node toolchain).

Self-disables (``build_figures_server`` → ``None``) when ``node`` isn't on PATH,
mirroring how ``amap`` disables without its key.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from claude_agent_sdk import create_sdk_mcp_server, tool

from _logging import current_session, get_logger
from paths import REPO_ROOT

from ._tool_result import error_result, json_result, token_result

logger = get_logger(__name__)

_SERVER_NAME = "figures"
_TOOL_NAME = "validate_figures"
_CHECK_REFS_TOOL_NAME = "check_references"

TOOL_NAMES: tuple[str, ...] = (
    f"mcp__{_SERVER_NAME}__{_TOOL_NAME}",
    f"mcp__{_SERVER_NAME}__{_CHECK_REFS_TOOL_NAME}",
)

# Machine-readable result tokens for check_references — first token of the reply,
# branched on exactly (never fuzzy prose). Exposed for tests.
CHECK_REFS_PASS = "[check_references:pass]"  # noqa: S105 — result token, not a secret
CHECK_REFS_FAIL = "[check_references:fail]"
CHECK_REFS_NOOP = (
    "[check_references:noop]"  # no figures.json yet — nothing to cross-check
)
CHECK_REFS_ERROR = "[check_references:error]"  # couldn't run (no session / workspace)

# Figure id convention: ``fig-<chapter>-<seq>`` (see report-figure-spec.zh-CN.md).
_FIG_REF_RE = re.compile(r"fig-\d+-\d+")

# Platform figure-spec convention: skills write their figure-spec array to this
# basename under ``output/``. Single source of truth for the per-gate content
# gate (``api.storage.scanner``) so it triggers on the same file the model is
# told to write and ``validate_figures`` checks — no skill-specific patching.
FIGURES_JSON_BASENAME = "figures.json"

# The Node SSR harness (ships next to this module) and the canonical renderer
# it loads (the single source of truth the report HTML also embeds — keeping
# both consumers on one file means a passing validation matches what renders).
_HARNESS = Path(__file__).with_name("figure_validate.js")
_RENDERER = (
    REPO_ROOT
    / "project_sources"
    / "skills"
    / "workflow"
    / "single-site-positioning-workflow"
    / "references"
    / "figure-render.js"
)

# A single report has tens of figures; SSR for all of them is sub-second, but
# cap so a pathological input can't hang the runtime.
_VALIDATE_TIMEOUT_S = 30.0

_TOOL_DESCRIPTION = (
    "Validate a report's figures.json by SSR-rendering every figure through the "
    "canonical ECharts renderer (headless, no browser). Call this AFTER writing "
    "figures.json and BEFORE writing the report HTML; fix every reported figure "
    "until ok=true. Catches the figure-spec mistakes that otherwise ship a report "
    "that throws on load and blanks its charts (e.g. radar indicators misplaced, "
    "heatmap data indices out of range, missing required fields).\n"
    "\n"
    "Pass `figures`: the FULL array you wrote to figures.json. Returns "
    "{ok, total, checked, failures:[{id, type, stage, error}]}. The report HTML "
    "MUST embed references/figure-render.js verbatim and call renderAllFigures() "
    "— do not hand-write ECharts option code; that is the exact thing this guards."
)


def build_figures_server() -> Any:
    """Create the SDK MCP server (``figures``). ``None`` when Node is absent."""
    if shutil.which("node") is None:
        logger.info("[figures] node not on PATH — validate_figures disabled")
        return None
    return create_sdk_mcp_server(
        name=_SERVER_NAME, tools=[validate_figures, check_references]
    )


def validate_figures_file(path: Path) -> bool | None:
    """SSR-validate a ``figures.json`` FILE synchronously, for the per-gate hard gate.

    The MCP ``validate_figures`` tool is model-invoked and async; this is its
    sync sibling the platform calls itself during the per-gate output scan, so a
    malformed figures.json is caught even when the model skips the tool or ships
    despite failures. Returns a verdict rather than MCP content:

    - ``True``  — every figure renders (harness ``ok``).
    - ``False`` — a definite defect to BLOCK on: non-JSON / non-array content, or
      a figure that fails SSR (the string-node sankey / out-of-range heatmap
      class the browser would blank on).
    - ``None``  — could not validate; **FAIL OPEN** (never block delivery on
      infrastructure): node/renderer absent, echarts missing (``harness_error``),
      spawn/timeout failure, or unparseable harness output.

    Fail-open is deliberate: blocking a valid report because echarts isn't in
    some runtime would be worse than letting a rare bad figure through; the
    block path fires only on an unambiguous figure-spec defect.
    """
    node = shutil.which("node")
    if node is None or not _RENDERER.is_file():
        return None
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None  # unreadable → fail open (cheap exists/empty checks own this)
    try:
        figures = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return False  # a figures.json that isn't valid JSON is a definite defect
    if not isinstance(figures, list):
        return False  # must be the figure-spec array

    tmp = tempfile.NamedTemporaryFile(  # noqa: SIM115 — closed explicitly below
        "w", suffix=".json", encoding="utf-8", delete=False
    )
    try:
        json.dump(figures, tmp, ensure_ascii=False)
        tmp.close()
        proc = subprocess.run(  # noqa: S603 — argv are platform constants (_HARNESS/_RENDERER) + our own tempfile; no untrusted input
            [node, str(_HARNESS), str(_RENDERER), tmp.name],
            capture_output=True,
            timeout=_VALIDATE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("[figures] sync validate spawn failed: %s", exc)
        return None
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp.name)

    try:
        result = json.loads(proc.stdout.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        logger.warning("[figures] sync validate: unparseable harness output")
        return None
    if result.get("harness_error"):
        return None  # echarts missing / renderer load failure → fail open
    ok = bool(result.get("ok"))
    if not ok:
        logger.info(
            "[figures] gate validate failures=%d", len(result.get("failures") or [])
        )
    return ok


@tool(
    _TOOL_NAME,
    _TOOL_DESCRIPTION,
    {
        "type": "object",
        "properties": {
            "figures": {
                "type": "array",
                "items": {"type": "object"},
                "description": "The full figures.json array (every figure-spec). lng,lat not relevant here — these are the declarative figure-specs.",
            },
        },
        "required": ["figures"],
    },
)
async def validate_figures(args: dict[str, Any]) -> dict[str, Any]:
    """SSR-validate the passed figure-specs; return per-figure failures."""
    figures = args.get("figures")
    if not isinstance(figures, list):
        return error_result("Error: `figures` must be the figures.json array.")
    if not _RENDERER.is_file():
        return error_result(f"Error: renderer not found at {_RENDERER}.")

    # The harness reads the figures from a temp file (avoids argv length limits
    # for a report with many figures) and prints a single JSON object.
    tmp = tempfile.NamedTemporaryFile(  # noqa: SIM115 — closed explicitly below
        "w", suffix=".json", encoding="utf-8", delete=False
    )
    try:
        json.dump(figures, tmp, ensure_ascii=False)
        tmp.close()
        # Inherit NODE_PATH so ``require('echarts')`` resolves from the image's
        # global node_modules (same place pptxgenjs lives); harness fail-softs
        # with harness_error if echarts is missing.
        env = dict(os.environ)
        proc = await asyncio.create_subprocess_exec(
            "node",
            str(_HARNESS),
            str(_RENDERER),
            tmp.name,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), _VALIDATE_TIMEOUT_S
            )
        except TimeoutError:
            proc.kill()
            return error_result("Error: figure validation timed out.")
    except OSError as exc:
        logger.warning("[figures] node spawn failed: %s", exc)
        return error_result(f"Error: could not run validator: {exc}")
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp.name)

    try:
        result = json.loads(stdout.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        tail = (stderr.decode("utf-8", "replace") or stdout.decode("utf-8", "replace"))[
            -500:
        ]
        logger.warning("[figures] unparseable harness output: %s", tail)
        return error_result(f"Error: validator produced no JSON. {tail}")

    logger.info(
        "[figures] validate ok=%s total=%s failures=%d",
        result.get("ok"),
        result.get("total"),
        len(result.get("failures") or []),
    )
    return json_result(result)


# ---------------------------------------------------------------------------
# check_references — report .md ↔ figures.json cross-check
# ---------------------------------------------------------------------------


def _external_html_path_ok(workspace: Path, out: Path, path: Any) -> bool:
    """True iff ``path`` is a valid external_html target: a RELATIVE path that
    resolves to an existing file inside the workspace. Absolute paths and ``..``
    escapes are rejected — they're non-portable for a deliverable, and the check
    must never bless a path that points outside the session workspace (the
    convention is a relative ``output/xxx.html``)."""
    if not isinstance(path, str) or not path.strip():
        return False
    p = Path(path)
    if p.is_absolute():
        return False
    for base in (workspace, out):
        candidate = (base / p).resolve()
        try:
            candidate.relative_to(base.resolve())
        except ValueError:
            continue  # ``..`` escaped this base — not a valid in-workspace target
        if candidate.is_file():
            return True
    return False


def check_figure_references(workspace: Path) -> dict[str, Any]:
    """Cross-check a session's report markdown against its figures.json.

    ``validate_figures`` only ever sees figures.json, so it structurally cannot
    catch the *binding* errors the skill mandates (every ``fig-x-y`` cited in the
    report must have a spec; external_html figures must point at a real file).
    This reads both off disk and returns:

    - ``missing``: ``fig-x-y`` ids cited in any ``output/**/*.md`` with no spec in
      figures.json (the report points at a chart the renderer can't draw → blank).
    - ``orphans``: figures.json ids never cited in any markdown (dead spec).
    - ``bad_paths``: ``external_html`` figures whose ``path`` is absent/empty or
      whose target file isn't on disk (the embed would be blank).
    """
    out = workspace / "output"
    figures_json = out / FIGURES_JSON_BASENAME
    figures_json_found = figures_json.is_file()

    registered: set[str] = set()
    bad_paths: list[str] = []
    if figures_json_found:
        try:
            specs = json.loads(figures_json.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            specs = None
        if isinstance(specs, list):
            for spec in specs:
                if not isinstance(spec, dict):
                    continue
                fid = spec.get("id")
                if isinstance(fid, str) and fid:
                    registered.add(fid)
                if spec.get("type") == "external_html":
                    path = spec.get("path")
                    if not _external_html_path_ok(workspace, out, path):
                        bad_paths.append(str(fid or path or "external_html"))

    combined_md = ""
    report_md_found = False
    if out.is_dir():
        for md in sorted(out.rglob("*.md")):
            report_md_found = True
            try:
                combined_md += md.read_text(encoding="utf-8") + "\n"
            except OSError:
                continue

    cited = set(_FIG_REF_RE.findall(combined_md))
    missing = sorted(cited - registered)
    # Exact set-diff (both sides are tokenised by the same regex) — a substring
    # test would mis-judge ``fig-4-1`` as cited when only ``fig-4-10`` appears.
    orphans = sorted(registered - cited)
    return {
        "figures_json_found": figures_json_found,
        "report_md_found": report_md_found,
        "missing": missing,
        "orphans": orphans,
        "bad_paths": sorted(bad_paths),
    }


_CHECK_REFS_DESCRIPTION = (
    "Cross-check the report markdown against figures.json — the binding errors "
    "validate_figures cannot see (it only gets figures.json). No arguments: it "
    "reads output/**/*.md and output/figures.json from your session itself. Call "
    "it after both the report .md and figures.json are written, before you write "
    "the HTML / report status=completed.\n"
    "\n"
    "The reply's FIRST token is the verdict — branch on it, not the prose:\n"
    f"  {CHECK_REFS_PASS} — every cited fig-id has a spec and every external_html "
    "path resolves; you may proceed.\n"
    f"  {CHECK_REFS_FAIL} — lists fig-ids cited in the report with no spec "
    "(add the spec or fix the citation) and/or external_html figures whose path "
    "file is missing (write it / fix the path); also lists orphan specs never "
    "cited (advisory). Fix and call again until pass.\n"
    f"  {CHECK_REFS_NOOP} — no figures.json yet (nothing to cross-check).\n"
    f"  {CHECK_REFS_ERROR} — the check couldn't run."
)


@tool(
    _CHECK_REFS_TOOL_NAME, _CHECK_REFS_DESCRIPTION, {"type": "object", "properties": {}}
)
async def check_references(args: dict[str, Any]) -> dict[str, Any]:
    """Report .md ↔ figures.json cross-check; leads with a CHECK_REFS_* token."""
    session = current_session() or "-"
    if session == "-":
        return token_result(CHECK_REFS_ERROR, "no active session.", is_error=True)
    # lazy — keep api.* out of the module load graph; shares the session→workspace
    # resolver with the outputs probe so the "unavailable" rule lives in one place.
    from api.runner.outputs_probe import session_workspace

    resolved = session_workspace(session)
    if resolved is None:
        return token_result(
            CHECK_REFS_ERROR, "session workspace unavailable.", is_error=True
        )
    workspace, _ = resolved

    probe = check_figure_references(Path(workspace))
    if not probe["figures_json_found"]:
        return token_result(CHECK_REFS_NOOP, "未找到 output/figures.json。")

    missing, orphans, bad_paths = probe["missing"], probe["orphans"], probe["bad_paths"]
    logger.info(
        "[figures] check_references missing=%d orphans=%d bad_paths=%d",
        len(missing),
        len(orphans),
        len(bad_paths),
    )
    if not missing and not bad_paths:
        note = (
            f"（{len(orphans)} 个已注册图未被引用，建议清理或补引用）"
            if orphans
            else ""
        )
        return token_result(CHECK_REFS_PASS, f"图号绑定一致{note}。")

    parts: list[str] = []
    if missing:
        parts.append("报告引用了 figures.json 里不存在的图号：" + "、".join(missing))
    if bad_paths:
        parts.append("external_html 的 path 缺失或文件不存在：" + "、".join(bad_paths))
    if orphans:
        parts.append("（已注册但从未引用：" + "、".join(orphans) + "）")
    return token_result(CHECK_REFS_FAIL, "；".join(parts) + "。修正后再调本工具复检。")
