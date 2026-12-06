"""Unit tests for the ``mcp__platform__check_outputs`` tool + its session probe.

The tool lets the model self-verify its declared required deliverables are on
disk (under their exact declared names) before reporting completion — the
proactive counterpart to the server-side outputs gate.
"""

from __future__ import annotations

import asyncio
import pytest

import _logging
import mcp_servers.csip_state as csipmod
from api import csip
from api.runner import outputs_probe


@pytest.fixture(autouse=True)
def _session_ctx():
    _logging.set_session("sess-co")
    yield
    _logging.set_session("-")


def _catalog():
    return csip.StageCatalog(
        outputs=(
            csip.OutputSpec(name="positioning-report.md", media_type="text/markdown"),
        )
    )


def _call(args=None):
    return asyncio.run(csipmod.check_outputs.handler(args or {}))


def _text(res):
    return res["content"][0]["text"]


def test_check_outputs_all_present(monkeypatch, tmp_path):
    out = tmp_path / "output"
    out.mkdir()
    (out / "positioning-report.md").write_text("# body", encoding="utf-8")
    monkeypatch.setattr(
        "api.sessions.get",
        lambda sid: {"workspace_dir": str(tmp_path), "skill_name": "x"},
    )
    monkeypatch.setattr(csip, "load_catalog", lambda *a, **k: _catalog())

    res = _call()
    assert not res.get("is_error")
    assert _text(res).startswith(csipmod.CHECK_RESULT_PASS)
    assert "positioning-report.md" in _text(res)


def test_check_outputs_reports_missing_with_rename_hint(monkeypatch, tmp_path):
    out = tmp_path / "output"
    out.mkdir()
    (out / "report.md").write_text("# body", encoding="utf-8")  # mis-named on disk
    monkeypatch.setattr(
        "api.sessions.get",
        lambda sid: {"workspace_dir": str(tmp_path), "skill_name": "x"},
    )
    monkeypatch.setattr(csip, "load_catalog", lambda *a, **k: _catalog())

    t = _text(_call())
    assert t.startswith(csipmod.CHECK_RESULT_BLOCKED)
    assert "positioning-report.md" in t  # the missing declared name
    assert "report.md" in t  # present-files hint → model can rename, not regen


def test_check_outputs_no_session_context():
    _logging.set_session("-")
    res = _call()
    assert res.get("is_error") is True
    assert _text(res).startswith(csipmod.CHECK_RESULT_ERROR)


def test_report_state_description_preserves_prose_primary_contract():
    """The auxiliary tool description must not resurrect tool_use-first CSIP."""
    desc = csipmod._TOOL_DESCRIPTION

    assert "The primary state channel is the prose [STATE: ...] marker" in desc
    assert "parsed first by the platform" in desc
    assert "tool_use first" not in desc
    assert "primary state channel + the **hard end-of-turn signal**" not in desc
    assert "platform reads tool_use first" not in desc


def test_check_outputs_session_unavailable(monkeypatch):
    monkeypatch.setattr("api.sessions.get", lambda sid: None)
    res = _call()
    assert res.get("is_error") is True
    assert _text(res).startswith(csipmod.CHECK_RESULT_ERROR)


def test_probe_required_outputs_detects_missing(monkeypatch, tmp_path):
    (tmp_path / "output").mkdir()
    monkeypatch.setattr(
        "api.sessions.get",
        lambda sid: {"workspace_dir": str(tmp_path), "skill_name": "x"},
    )
    monkeypatch.setattr(csip, "load_catalog", lambda *a, **k: _catalog())

    probe = outputs_probe.probe_required_outputs("sess-co")
    assert probe is not None
    assert probe.declared is True
    assert [n for n, _ in probe.issues] == ["positioning-report.md"]
    assert probe.required_names == ["positioning-report.md"]
