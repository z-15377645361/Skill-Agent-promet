"""pull 客户端的两处 Phase 0 行为：归属守卫与绑定清单。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import skill_hub_pull as shp


def test_should_install_new_dir(tmp_path: Path) -> None:
    assert shp._should_install(tmp_path / "not-there") is True


def test_should_install_managed_dir(tmp_path: Path) -> None:
    dest = tmp_path / "skill"
    dest.mkdir()
    (dest / ".content_hash").write_text("abc")
    assert shp._should_install(dest) is True


def test_unmanaged_dir_is_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dest = tmp_path / "skill"
    dest.mkdir()
    (dest / "SKILL.md").write_text("hand written")
    monkeypatch.delenv("SKILL_HUB_TAKEOVER", raising=False)
    assert shp._should_install(dest) is False


def test_takeover_env_adopts_unmanaged_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "skill"
    dest.mkdir()
    monkeypatch.setenv("SKILL_HUB_TAKEOVER", "1")
    assert shp._should_install(dest) is True


def test_write_bindings_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "hub_bindings.json"
    monkeypatch.setenv("SKILL_HUB_BINDINGS_FILE", str(target))
    shp._write_bindings({"demo": ["p1", "p2"], "empty": []})
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload == {"demo": ["p1", "p2"]}


def test_write_bindings_removes_stale_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "hub_bindings.json"
    target.write_text('{"demo": ["p1"]}', encoding="utf-8")
    monkeypatch.setenv("SKILL_HUB_BINDINGS_FILE", str(target))
    shp._write_bindings({})
    assert not target.exists()


def test_pull_without_hub_url_is_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SKILL_HUB_URL", raising=False)
    assert shp.pull_skills() == {}
