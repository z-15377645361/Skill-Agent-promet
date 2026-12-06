"""Unit tests for ``mcp__figures__check_references`` + its pure cross-check helper.

The tool catches the report.md ↔ figures.json *binding* errors that
``validate_figures`` structurally can't see (it only ever gets figures.json):
cited fig-ids with no spec, dead specs, and external_html paths that don't exist.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import _logging
import mcp_servers.figures as figmod


def _write(workspace: Path, *, figures: list | None, report_md: str | None) -> None:
    out = workspace / "output"
    out.mkdir(parents=True, exist_ok=True)
    if figures is not None:
        (out / "figures.json").write_text(
            json.dumps(figures, ensure_ascii=False), encoding="utf-8"
        )
    if report_md is not None:
        (out / "positioning-report.md").write_text(report_md, encoding="utf-8")


# --- pure helper ------------------------------------------------------------


def test_helper_all_bound_is_clean(tmp_path):
    _write(
        tmp_path,
        figures=[{"id": "fig-3-1", "type": "pie"}],
        report_md="见 figures.json#fig-3-1",
    )
    r = figmod.check_figure_references(tmp_path)
    assert r["figures_json_found"] and r["report_md_found"]
    assert r["missing"] == [] and r["orphans"] == [] and r["bad_paths"] == []


def test_helper_flags_cited_but_unregistered(tmp_path):
    _write(
        tmp_path,
        figures=[{"id": "fig-3-1", "type": "pie"}],
        report_md="见 fig-3-1 和 fig-9-9",  # fig-9-9 has no spec
    )
    assert figmod.check_figure_references(tmp_path)["missing"] == ["fig-9-9"]


def test_helper_flags_orphan_spec(tmp_path):
    _write(
        tmp_path,
        figures=[{"id": "fig-3-1", "type": "pie"}, {"id": "fig-2-1", "type": "bar"}],
        report_md="只引用 fig-3-1",  # fig-2-1 never cited
    )
    assert figmod.check_figure_references(tmp_path)["orphans"] == ["fig-2-1"]


def test_helper_flags_external_html_missing_file(tmp_path):
    _write(
        tmp_path,
        figures=[
            {"id": "fig-1-1", "type": "external_html", "path": "output/missing.html"}
        ],
        report_md="地图见 fig-1-1",
    )
    assert figmod.check_figure_references(tmp_path)["bad_paths"] == ["fig-1-1"]


def test_helper_external_html_present_file_ok(tmp_path):
    _write(
        tmp_path,
        figures=[{"id": "fig-1-1", "type": "external_html", "path": "output/map.html"}],
        report_md="地图见 fig-1-1",
    )
    (tmp_path / "output" / "map.html").write_text("<html></html>", encoding="utf-8")
    assert figmod.check_figure_references(tmp_path)["bad_paths"] == []


def test_helper_no_figures_json(tmp_path):
    (tmp_path / "output").mkdir()
    assert figmod.check_figure_references(tmp_path)["figures_json_found"] is False


# --- tool (session-aware) ---------------------------------------------------


@pytest.fixture(autouse=True)
def _session_ctx():
    _logging.set_session("sess-ref")
    yield
    _logging.set_session("-")


def _call():
    return asyncio.run(figmod.check_references.handler({}))


def _text(res):
    return res["content"][0]["text"]


def test_tool_no_session():
    _logging.set_session("-")
    res = _call()
    assert res.get("is_error") is True
    assert _text(res).startswith(figmod.CHECK_REFS_ERROR)


def test_tool_noop_without_figures_json(monkeypatch, tmp_path):
    (tmp_path / "output").mkdir()
    monkeypatch.setattr(
        "api.sessions.get", lambda sid: {"workspace_dir": str(tmp_path)}
    )
    assert _text(_call()).startswith(figmod.CHECK_REFS_NOOP)


def test_tool_pass(monkeypatch, tmp_path):
    _write(tmp_path, figures=[{"id": "fig-3-1", "type": "pie"}], report_md="见 fig-3-1")
    monkeypatch.setattr(
        "api.sessions.get", lambda sid: {"workspace_dir": str(tmp_path)}
    )
    assert _text(_call()).startswith(figmod.CHECK_REFS_PASS)


def test_tool_fail_lists_missing(monkeypatch, tmp_path):
    _write(tmp_path, figures=[{"id": "fig-3-1", "type": "pie"}], report_md="见 fig-9-9")
    monkeypatch.setattr(
        "api.sessions.get", lambda sid: {"workspace_dir": str(tmp_path)}
    )
    t = _text(_call())
    assert t.startswith(figmod.CHECK_REFS_FAIL)
    assert "fig-9-9" in t


def test_helper_orphan_not_masked_by_substring_collision(tmp_path):
    """fig-4-1 must be flagged orphan even when only fig-4-10 is cited
    (exact set-diff, not substring)."""
    _write(
        tmp_path,
        figures=[{"id": "fig-4-1", "type": "bar"}, {"id": "fig-4-10", "type": "bar"}],
        report_md="只引用 fig-4-10",
    )
    r = figmod.check_figure_references(tmp_path)
    assert r["orphans"] == ["fig-4-1"]
    assert r["missing"] == []


def test_helper_external_html_absolute_path_rejected(tmp_path):
    """An absolute path (escapes the workspace) is a bad external_html target
    even if the file happens to exist on disk."""
    _write(
        tmp_path,
        figures=[{"id": "fig-1-1", "type": "external_html", "path": "/etc/hosts"}],
        report_md="地图见 fig-1-1",
    )
    assert figmod.check_figure_references(tmp_path)["bad_paths"] == ["fig-1-1"]


def test_helper_external_html_traversal_path_rejected(tmp_path):
    """A ``..`` path that escapes the workspace is rejected even if it resolves
    to a real file."""
    secret = tmp_path.parent / "secret.html"
    secret.write_text("x", encoding="utf-8")
    _write(
        tmp_path,
        figures=[{"id": "fig-1-1", "type": "external_html", "path": "../secret.html"}],
        report_md="地图见 fig-1-1",
    )
    assert figmod.check_figure_references(tmp_path)["bad_paths"] == ["fig-1-1"]
