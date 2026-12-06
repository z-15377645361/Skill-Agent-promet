"""Unit tests for the report-HTML static check (``mcp_servers/html_check.py``).

``analyze_report`` is pure (no node, no IO) and carries all the assembly logic,
so it's tested directly. The node ``--check`` boundary is injected via the
``js_checker`` arg so the syntax-error path is hermetic.
"""

from __future__ import annotations

import asyncio
import json

from skill_report_validators.html import analyze_report, validate_html

import mcp_servers.html_check as hc

CDN = (
    '<script src="https://cdn.jsdelivr.net/npm/echarts@5/dist/echarts.min.js"></script>'
)
RENDERER = (
    "<script>function renderAllFigures(figs){} "
    "var FigureRender={renderAllFigures:renderAllFigures};</script>"
)
RENDER_CALL = "<script>FigureRender.renderAllFigures(window.__FIGURES__);</script>"


def _figs(arr_json: str) -> str:
    return f"<script>window.__FIGURES__ = {arr_json};</script>"


def _report(*, head="", body="") -> str:
    return f"<html><head>{head}</head><body>{body}</body></html>"


def _kinds(items):
    return {x["kind"] for x in items}


# ── happy path ───────────────────────────────────────────────────────────


def test_clean_report_has_no_findings():
    body = (
        '<div data-fig-id="fig-1" class="chart-box"></div>'
        + RENDERER
        + _figs('[{"id":"fig-1","type":"pie"}]')
        + RENDER_CALL
    )
    res = analyze_report(_report(head=CDN, body=body))
    assert res["failures"] == []
    assert res["warnings"] == []


def test_text_only_report_is_clean():
    # No figures at all → figure checks skipped, nothing flagged.
    res = analyze_report(_report(body="<h1>结论</h1><p>正文</p>"))
    assert res["failures"] == []
    assert res["warnings"] == []


# ── failures ───────────────────────────────────────────────────────────────


def test_figure_without_container_is_failure():
    body = (
        RENDERER + _figs('[{"id":"fig-1","type":"pie"}]') + RENDER_CALL
    )  # no container
    res = analyze_report(_report(head=CDN, body=body))
    assert "figure_no_container" in _kinds(res["failures"])


def test_containers_but_no_figures_data_is_failure():
    body = '<div data-fig-id="fig-1"></div>' + RENDER_CALL  # no __FIGURES__
    res = analyze_report(_report(head=CDN, body=body))
    assert "missing_figures_data" in _kinds(res["failures"])


def test_missing_render_call_is_failure():
    body = (
        '<div data-fig-id="fig-1"></div>'
        + RENDERER
        + _figs('[{"id":"fig-1","type":"pie"}]')
    )  # renderer embedded but never called
    res = analyze_report(_report(head=CDN, body=body))
    assert "missing_render_call" in _kinds(res["failures"])


def test_renderer_not_embedded_is_failure():
    # render call present, but figure-render.js was never embedded.
    body = (
        '<div data-fig-id="fig-1"></div>'
        + _figs('[{"id":"fig-1","type":"pie"}]')
        + RENDER_CALL
    )
    res = analyze_report(_report(head=CDN, body=body))
    assert "renderer_not_embedded" in _kinds(res["failures"])


def test_iframe_local_src_is_failure():
    body = '<iframe src="output/map.html"></iframe>'
    res = analyze_report(_report(body=body))
    assert "iframe_src_path" in _kinds(res["failures"])


def test_iframe_srcdoc_and_remote_src_are_ok():
    body = (
        '<iframe srcdoc="<p>map</p>"></iframe><iframe src="https://x.com/a"></iframe>'
    )
    res = analyze_report(_report(body=body))
    assert "iframe_src_path" not in _kinds(res["failures"])


# ── warnings ─────────────────────────────────────────────────────────────


def test_orphan_container_is_warning():
    body = (
        '<div data-fig-id="fig-1"></div><div data-fig-id="ghost"></div>'
        + RENDERER
        + _figs('[{"id":"fig-1","type":"pie"}]')
        + RENDER_CALL
    )
    res = analyze_report(_report(head=CDN, body=body))
    assert res["failures"] == []
    assert "orphan_container" in _kinds(res["warnings"])


def test_missing_echarts_cdn_is_warning():
    body = (
        '<div data-fig-id="fig-1"></div>'
        + RENDERER
        + _figs('[{"id":"fig-1","type":"pie"}]')
        + RENDER_CALL
    )
    res = analyze_report(_report(body=body))  # no CDN in head
    assert "missing_echarts_cdn" in _kinds(res["warnings"])


def test_unparseable_figures_is_warning():
    body = "<script>window.__FIGURES__ = [not json;</script>"
    res = analyze_report(_report(body=body))
    assert "figures_unparsed" in _kinds(res["warnings"])


# ── syntax check (node boundary injected) ────────────────────────────────


def test_syntax_error_is_failure():
    async def boom(_script):
        return "SyntaxError: Unexpected token"

    body = RENDERER + _figs('[{"id":"fig-1","type":"pie"}]') + RENDER_CALL
    body += '<div data-fig-id="fig-1"></div>'
    res = asyncio.run(validate_html(_report(head=CDN, body=body), js_checker=boom))
    assert res["ok"] is False
    assert "script_syntax_error" in {f["kind"] for f in res["failures"]}


def test_clean_report_passes_validate():
    async def fine(_script):
        return None

    body = (
        '<div data-fig-id="fig-1"></div>'
        + RENDERER
        + _figs('[{"id":"fig-1","type":"pie"}]')
        + RENDER_CALL
    )
    res = asyncio.run(validate_html(_report(head=CDN, body=body), js_checker=fine))
    assert res["ok"] is True
    assert res["failures"] == []


def test_real_node_catches_broken_inline_script():
    # End-to-end with the real node --check (skips cleanly if node absent).
    import shutil

    if shutil.which("node") is None:
        return
    body = "<script>function f({ </script>"  # genuinely unparseable
    res = asyncio.run(validate_html(_report(body=body)))
    assert "script_syntax_error" in {f["kind"] for f in res["failures"]}


# ── MCP wrapper: path confinement ────────────────────────────────────────


def test_wrapper_missing_path_is_error(tmp_path):
    res = asyncio.run(hc.run_check_html(tmp_path, {}))
    assert res.get("is_error") is True
    assert "path" in res["content"][0]["text"]


def test_wrapper_rejects_outside_workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    res = asyncio.run(hc.run_check_html(ws, {"path": "../escape.html"}))
    assert res.get("is_error") is True
    assert "outside" in res["content"][0]["text"]


def test_wrapper_missing_file_is_error(tmp_path):
    res = asyncio.run(hc.run_check_html(tmp_path, {"path": "report.html"}))
    assert res.get("is_error") is True
    assert "not found" in res["content"][0]["text"]


def test_wrapper_validates_real_file(tmp_path):
    body = (
        '<div data-fig-id="fig-1"></div>'
        + RENDERER
        + _figs('[{"id":"fig-1","type":"pie"}]')
        + RENDER_CALL
    )
    (tmp_path / "report.html").write_text(
        _report(head=CDN, body=body), encoding="utf-8"
    )
    res = asyncio.run(hc.run_check_html(tmp_path, {"path": "report.html"}))
    assert "is_error" not in res
    assert json.loads(res["content"][0]["text"])["ok"] is True


def test_build_server_returns_server(tmp_path):
    assert hc.build_html_server(tmp_path) is not None
