"""Unit tests for the figure-validation MCP server (``mcp_servers/figures.py``).

The Node SSR boundary (``figure_validate.js`` + echarts) is mocked for the
always-run unit tests; a skip-gated integration test exercises the real harness
when ``node`` + ``echarts`` are actually present (e.g. in the built image).
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

import mcp_servers.figures as figmod


class _FakeProc:
    """Stand-in for an asyncio subprocess: canned stdout, instant communicate."""

    def __init__(self, stdout: bytes, stderr: bytes = b""):
        self._stdout = stdout
        self._stderr = stderr
        self.killed = False

    async def communicate(self):
        return self._stdout, self._stderr

    def kill(self):
        self.killed = True


def _patch_node(monkeypatch, stdout: bytes):
    async def fake_exec(*_a, **_k):
        return _FakeProc(stdout)

    monkeypatch.setattr(figmod.asyncio, "create_subprocess_exec", fake_exec)
    # Renderer existence is checked before spawning — make it always pass.
    monkeypatch.setattr(Path, "is_file", lambda self: True)


def test_non_list_figures_is_error():
    res = asyncio.run(figmod.validate_figures.handler({"figures": "nope"}))
    assert res.get("is_error") is True
    assert "figures" in res["content"][0]["text"]


def test_returns_harness_json_on_success(monkeypatch):
    payload = {"ok": True, "total": 2, "checked": 2, "failures": []}
    _patch_node(monkeypatch, json.dumps(payload).encode())
    res = asyncio.run(figmod.validate_figures.handler({"figures": [{"id": "a", "type": "pie"}]}))
    assert "is_error" not in res
    out = json.loads(res["content"][0]["text"])
    assert out["ok"] is True and out["total"] == 2


def test_surfaces_failures(monkeypatch):
    payload = {
        "ok": False,
        "total": 1,
        "checked": 0,
        "failures": [{"id": "fig-x", "type": "radar", "stage": "build", "error": "missing indicators"}],
    }
    _patch_node(monkeypatch, json.dumps(payload).encode())
    res = asyncio.run(figmod.validate_figures.handler({"figures": [{"id": "fig-x", "type": "radar"}]}))
    out = json.loads(res["content"][0]["text"])
    assert out["ok"] is False
    assert out["failures"][0]["id"] == "fig-x"


def test_unparseable_harness_output_is_error(monkeypatch):
    _patch_node(monkeypatch, b"not json at all")
    res = asyncio.run(figmod.validate_figures.handler({"figures": [{"id": "a", "type": "pie"}]}))
    assert res.get("is_error") is True


def test_build_server_none_without_node(monkeypatch):
    monkeypatch.setattr(figmod.shutil, "which", lambda _n: None)
    assert figmod.build_figures_server() is None


# --- validate_figures_file: sync file validator used by the per-gate hard gate ---


class _FakeCompleted:
    """Stand-in for subprocess.run result: canned stdout/stderr."""

    def __init__(self, stdout: bytes, stderr: bytes = b""):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = 0


def _patch_run(monkeypatch, stdout: bytes):
    """Make node available + renderer present + subprocess.run return canned JSON."""
    monkeypatch.setattr(figmod.shutil, "which", lambda _n: "/usr/bin/node")
    monkeypatch.setattr(Path, "is_file", lambda self: True)
    monkeypatch.setattr(
        figmod.subprocess, "run", lambda *_a, **_k: _FakeCompleted(stdout)
    )


def _figures_file(tmp_path: Path, figures) -> Path:
    p = tmp_path / "figures.json"
    p.write_text(json.dumps(figures), encoding="utf-8")
    return p


def test_validate_file_returns_false_on_real_failures(monkeypatch, tmp_path):
    payload = {
        "ok": False,
        "total": 1,
        "failures": [{"id": "fig-x", "type": "sankey", "error": "node not in nodes[]"}],
    }
    _patch_run(monkeypatch, json.dumps(payload).encode())
    f = _figures_file(tmp_path, [{"id": "fig-x", "type": "sankey", "nodes": ["a"]}])
    assert figmod.validate_figures_file(f) is False


def test_validate_file_returns_true_when_ok(monkeypatch, tmp_path):
    payload = {"ok": True, "total": 1, "checked": 1, "failures": []}
    _patch_run(monkeypatch, json.dumps(payload).encode())
    f = _figures_file(tmp_path, [{"id": "a", "type": "pie"}])
    assert figmod.validate_figures_file(f) is True


def test_validate_file_fails_open_on_harness_error(monkeypatch, tmp_path):
    """echarts-missing / infra problems must NOT block delivery."""
    payload = {"ok": False, "harness_error": "echarts not available in Node runtime"}
    _patch_run(monkeypatch, json.dumps(payload).encode())
    f = _figures_file(tmp_path, [{"id": "a", "type": "pie"}])
    assert figmod.validate_figures_file(f) is None


def test_validate_file_fails_open_without_node(monkeypatch, tmp_path):
    monkeypatch.setattr(figmod.shutil, "which", lambda _n: None)
    f = _figures_file(tmp_path, [{"id": "a", "type": "pie"}])
    assert figmod.validate_figures_file(f) is None


def test_validate_file_blocks_malformed_json(monkeypatch, tmp_path):
    """A figures.json that isn't valid JSON / isn't an array is a definite defect."""
    monkeypatch.setattr(figmod.shutil, "which", lambda _n: "/usr/bin/node")
    monkeypatch.setattr(Path, "is_file", lambda self: True)
    bad = tmp_path / "figures.json"
    bad.write_text("{not json", encoding="utf-8")
    assert figmod.validate_figures_file(bad) is False


def test_validate_file_fails_open_on_unparseable_output(monkeypatch, tmp_path):
    _patch_run(monkeypatch, b"not json at all")
    f = _figures_file(tmp_path, [{"id": "a", "type": "pie"}])
    assert figmod.validate_figures_file(f) is None


# --- integration: real Node + echarts SSR (skips when echarts unavailable) ---


def _echarts_available() -> bool:
    if shutil.which("node") is None or not figmod._RENDERER.is_file():
        return False
    try:
        r = subprocess.run(
            ["node", "-e", "require('echarts')"],
            capture_output=True,
            timeout=15,
            check=False,
        )
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@pytest.mark.skipif(not _echarts_available(), reason="node+echarts not installed")
def test_real_ssr_catches_bad_radar_and_passes_good():
    good = [
        {"id": "g1", "type": "pie", "data": [{"name": "A", "value": 60}]},
        {"id": "g2", "type": "radar",
         "indicators": [{"name": "地", "max": 5}, {"name": "客", "max": 5}],
         "series": [{"name": "本案", "data": [3.5, 4]}]},
        {"id": "g3", "type": "external_html", "path": "output/x.html"},
    ]
    res = asyncio.run(figmod.validate_figures.handler({"figures": good}))
    assert json.loads(res["content"][0]["text"])["ok"] is True

    bad = [{"id": "b1", "type": "radar", "series": [{"name": "x", "data": [1, 2]}]}]  # no indicators
    res2 = asyncio.run(figmod.validate_figures.handler({"figures": bad}))
    out2 = json.loads(res2["content"][0]["text"])
    assert out2["ok"] is False
    assert out2["failures"][0]["id"] == "b1"
