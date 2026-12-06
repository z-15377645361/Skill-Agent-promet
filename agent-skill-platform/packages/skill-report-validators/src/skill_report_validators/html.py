"""Report-HTML static check core — ``mcp__html__check``.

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

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import tempfile
from html.parser import HTMLParser
from typing import Any

logger = logging.getLogger(__name__)

_SERVER_NAME = "html"
_TOOL_NAME = "check"

TOOL_NAMES: tuple[str, ...] = (f"mcp__{_SERVER_NAME}__{_TOOL_NAME}",)

_NODE_CHECK_TIMEOUT_S = 15.0
_MAX_REPORTED = 40

_TOOL_DESCRIPTION = (
    "Statically check a generated report .html for assembly faults that ship a "
    "blank report — no browser, no network. Call this AFTER writing the report "
    "HTML (and after figures validate_figures passes); fix every `failures` entry "
    "until ok=true.\n"
    "\n"
    "Pass `path`: the report HTML path relative to your workspace. Returns "
    "{ok, failures:[...], warnings:[...]}. FAILURES block: `script_syntax_error` "
    "(an inline <script> won't parse — e.g. mangled figure-render.js or a broken "
    "window.__FIGURES__ injection), `figure_no_container` (a figure in __FIGURES__ "
    "has no matching data-fig-id div → blank chart), `missing_render_call` / "
    "`renderer_not_embedded` (charts never draw), `iframe_src_path` (external_html "
    "uses src=<local path> instead of srcdoc → blank). WARNINGS are advisory."
)

# Public aliases for consumers
SERVER_NAME = _SERVER_NAME
TOOL_NAME = _TOOL_NAME
TOOL_DESCRIPTION = _TOOL_DESCRIPTION
MAX_REPORTED = _MAX_REPORTED
PATH_INPUT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": "Report HTML path relative to the workspace.",
        }
    },
    "required": ["path"],
}


# ── HTML extraction (tolerant, stdlib only) ──────────────────────────────────


class _ReportParser(HTMLParser):
    """Pulls the few things the assembly checks need out of the report HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.inline_scripts: list[str] = []
        self.external_script_srcs: list[str] = []
        self.data_fig_ids: list[str] = []
        self.iframe_srcs: list[str] = []
        self.iframe_srcdoc = 0
        self._cur: list[str] | None = None  # accumulates current inline <script>

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        d = {k: (v or "") for k, v in attrs}
        if tag == "script":
            src = d.get("src")
            if src:
                self.external_script_srcs.append(src)
                self._cur = None
            else:
                self._cur = []  # inline script — capture its body
        elif tag == "iframe":
            if "srcdoc" in d:
                self.iframe_srcdoc += 1
            if d.get("src"):
                self.iframe_srcs.append(d["src"])
        if d.get("data-fig-id"):
            self.data_fig_ids.append(d["data-fig-id"])

    def handle_data(self, data: str) -> None:
        if self._cur is not None:
            self._cur.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._cur is not None:
            self.inline_scripts.append("".join(self._cur))
            self._cur = None


def _figures_in_injection(joined_scripts: str) -> tuple[str, list[str]]:
    """Find ``window.__FIGURES__ = [...]`` and pull each figure's id.

    Returns ``(status, ids)`` where status is ``absent`` / ``unparsed`` / ``ok``.
    Matches the *assignment* (``__FIGURES__ = [``) — not just the token, which
    also appears in the ``renderAllFigures(window.__FIGURES__)`` call. Uses
    ``raw_decode`` so it stops at the end of the JSON array regardless of trailer.
    """
    m = re.search(r"__FIGURES__\s*=\s*\[", joined_scripts)
    if m is None:
        return "absent", []
    b = m.end() - 1  # index of the '[' that opens the array
    try:
        arr, _ = json.JSONDecoder().raw_decode(joined_scripts, b)
    except ValueError:
        return "unparsed", []
    if not isinstance(arr, list):
        return "unparsed", []
    ids = [x["id"] for x in arr if isinstance(x, dict) and isinstance(x.get("id"), str)]
    return "ok", ids


def _is_remote(src: str) -> bool:
    s = src.strip().lower()
    return s.startswith(("http://", "https://", "//", "data:", "blob:"))


def analyze_report(html: str) -> dict[str, Any]:
    """Pure (no node, no IO) assembly analysis. Returns failures/warnings + the
    inline scripts still needing a syntax check."""
    p = _ReportParser()
    p.feed(html)
    joined = "\n".join(p.inline_scripts)
    failures: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    status, fig_ids = _figures_in_injection(joined)
    containers = set(p.data_fig_ids)
    has_figures = status != "absent" or bool(containers)

    if status == "unparsed":
        warnings.append(
            {
                "kind": "figures_unparsed",
                "detail": "found window.__FIGURES__ but could not parse it as a JSON array",
            }
        )
    elif status == "absent" and containers:
        failures.append(
            {
                "kind": "missing_figures_data",
                "detail": f"{len(containers)} data-fig-id container(s) but no window.__FIGURES__",
            }
        )

    # figure id ↔ container matching
    fig_set = set(fig_ids)
    for fid in sorted(fig_set - containers):
        failures.append(
            {
                "kind": "figure_no_container",
                "detail": f"figure {fid!r} has no matching data-fig-id container → blank chart",
            }
        )
    for cid in sorted(containers - fig_set):
        if status == "ok":  # only meaningful when we actually parsed the figures
            warnings.append(
                {
                    "kind": "orphan_container",
                    "detail": f"container data-fig-id={cid!r} has no figure in __FIGURES__ → empty box",
                }
            )

    # render call + renderer embedded. The CALL is a method call
    # (``FigureRender.renderAllFigures(``); the DEFINITION is
    # ``function renderAllFigures`` — checking distinct markers so the call's own
    # text can't masquerade as the renderer being present.
    if has_figures:
        if ".renderAllFigures(" not in joined:
            failures.append(
                {
                    "kind": "missing_render_call",
                    "detail": "figures present but no FigureRender.renderAllFigures(...) call → charts never draw",
                }
            )
        elif "function renderAllFigures" not in joined:
            failures.append(
                {
                    "kind": "renderer_not_embedded",
                    "detail": "renderAllFigures called but figure-render.js not embedded → ReferenceError, charts blank",
                }
            )
        if not any("echarts" in s.lower() for s in p.external_script_srcs):
            warnings.append(
                {
                    "kind": "missing_echarts_cdn",
                    "detail": "figures present but no <script src=...echarts...> found → charts may not render",
                }
            )

    # iframe pointing at a local path (external_html must use srcdoc)
    for src in p.iframe_srcs:
        if not _is_remote(src):
            failures.append(
                {
                    "kind": "iframe_src_path",
                    "detail": f"<iframe src={src!r}> is a local path → blank; external_html must use srcdoc",
                }
            )

    return {
        "failures": failures,
        "warnings": warnings,
        "inline_scripts": p.inline_scripts,
    }


# ── inline-script syntax check (node --check) ─────────────────────────────────


async def _node_check(script: str) -> str | None:
    """Return a syntax-error message for ``script``, or None if it parses.

    Uses ``node --check`` (parse-only, no execution) — node ships in the image
    for pptxgenjs/echarts. Returns None (skip) if node is unexpectedly absent.
    """
    if shutil.which("node") is None:
        return None
    tmp = tempfile.NamedTemporaryFile(  # noqa: SIM115 — closed explicitly below
        "w", suffix=".js", encoding="utf-8", delete=False
    )
    try:
        tmp.write(script)
        tmp.close()
        proc = await asyncio.create_subprocess_exec(
            "node",
            "--check",
            tmp.name,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _out, err = await asyncio.wait_for(
                proc.communicate(), _NODE_CHECK_TIMEOUT_S
            )
        except TimeoutError:
            proc.kill()
            return "syntax check timed out"
    except OSError as exc:
        logger.warning("[html] node --check spawn failed: %s", exc)
        return None
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp.name)

    if proc.returncode == 0:
        return None
    # node stderr is: <file>:<line>, the offending source, a caret, the
    # ``SyntaxError: …`` line, a stack, then a ``Node.js vX`` footer. We want the
    # ``…Error:`` line — not the last line (the version) or the temp path.
    lines = [
        ln.strip()
        for ln in err.decode("utf-8", "replace")
        .replace(tmp.name, "<script>")
        .splitlines()
        if ln.strip()
    ]
    err_line = next((ln for ln in lines if "Error:" in ln), None)
    return err_line or (lines[0] if lines else "syntax error")


async def validate_html(html: str, *, js_checker: Any = None) -> dict[str, Any]:
    """Run the pure assembly analysis + syntax-check each inline script."""
    check = js_checker or _node_check
    result = analyze_report(html)
    failures: list[dict[str, Any]] = result["failures"]
    warnings: list[dict[str, Any]] = result["warnings"]

    for idx, script in enumerate(result["inline_scripts"]):
        if not script.strip():
            continue
        err = await check(script)
        if err:
            failures.append(
                {
                    "kind": "script_syntax_error",
                    "detail": f"inline script #{idx + 1}: {err}",
                }
            )

    out: dict[str, Any] = {
        "ok": not failures,
        "failure_count": len(failures),
        "warning_count": len(warnings),
        "failures": failures[:_MAX_REPORTED],
        "warnings": warnings[:_MAX_REPORTED],
    }
    if len(failures) > _MAX_REPORTED or len(warnings) > _MAX_REPORTED:
        out["note"] = f"lists truncated to {_MAX_REPORTED} each; see *_count for totals"
    return out


def _err(msg: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": f"Error: {msg}"}], "is_error": True}


err = _err
