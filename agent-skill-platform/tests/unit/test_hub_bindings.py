"""Hub 绑定桥：pull 写入的 hub_bindings.json 必须并进 metadata.toml 的项目。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import generate_projects as gp


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    meta = tmp_path / "project_sources"
    skill = meta / "skills" / "workflow" / "demo"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: demo\n---\n", encoding="utf-8")
    (meta / "metadata.toml").write_text(
        '[project.p1]\nname = "p1"\nskills = []\n\n'
        '[project.p2]\nname = "p2"\nskills = ["skills/workflow/existing"]\n',
        encoding="utf-8",
    )
    (meta / "skills" / "workflow" / "existing").mkdir(parents=True)
    monkeypatch.setattr(gp, "get_project_meta_root", lambda: meta)
    monkeypatch.setattr(gp, "get_projects_root", lambda: tmp_path / "projects")
    monkeypatch.setenv("SKILL_HUB_BINDINGS_FILE", str(meta / "hub_bindings.json"))
    return meta, tmp_path


def _write_bindings(meta: Path, payload: dict[str, list[str]]) -> None:
    (meta / "hub_bindings.json").write_text(json.dumps(payload), encoding="utf-8")


def test_binding_is_merged_into_project(repo) -> None:
    meta, tmp_path = repo
    _write_bindings(meta, {"demo": ["p1"]})
    gp.regenerate_all(confirmator=gp.LambdaConfirmator(True))
    assert (tmp_path / "projects" / "p1" / ".claude" / "skills" / "demo").exists()
    assert not (tmp_path / "projects" / "p2" / ".claude" / "skills" / "demo").exists()


def test_binding_keeps_metadata_skills(repo) -> None:
    meta, tmp_path = repo
    _write_bindings(meta, {"demo": ["p2"]})
    gp.regenerate_all(confirmator=gp.LambdaConfirmator(True))
    skills_dir = tmp_path / "projects" / "p2" / ".claude" / "skills"
    assert (skills_dir / "existing").exists()
    assert (skills_dir / "demo").exists()


def test_unknown_project_is_ignored(repo) -> None:
    meta, tmp_path = repo
    _write_bindings(meta, {"demo": ["nope"]})
    gp.regenerate_all(confirmator=gp.LambdaConfirmator(True))
    assert not (tmp_path / "projects" / "nope").exists()


def test_missing_skill_dir_is_ignored(repo) -> None:
    meta, tmp_path = repo
    _write_bindings(meta, {"ghost": ["p1"]})
    gp.regenerate_all(confirmator=gp.LambdaConfirmator(True))
    assert not (tmp_path / "projects" / "p1" / ".claude" / "skills" / "ghost").exists()


def test_corrupt_bindings_do_not_block_generation(repo) -> None:
    meta, tmp_path = repo
    (meta / "hub_bindings.json").write_text("{not json", encoding="utf-8")
    gp.regenerate_all(confirmator=gp.LambdaConfirmator(True))
    assert (tmp_path / "projects" / "p1" / ".claude").is_dir()


def test_no_bindings_file_keeps_previous_behaviour(repo) -> None:
    _, tmp_path = repo
    assert gp.load_hub_bindings() == {}
    gp.regenerate_all(confirmator=gp.LambdaConfirmator(True))
    assert (tmp_path / "projects" / "p1" / ".claude").is_dir()


def test_project_declares_skill_uses_bindings(tmp_path: Path, monkeypatch) -> None:
    """路由白名单必须认 Hub 绑定，否则拉下来也调不到（400 未声明）。"""
    import config

    bindings = tmp_path / "bindings.json"
    bindings.write_text(json.dumps({"demo": ["p1"]}), encoding="utf-8")
    monkeypatch.setenv("SKILL_HUB_BINDINGS_FILE", str(bindings))
    monkeypatch.setattr(config, "_metadata_cache", {"p1": {"skills": []}})
    assert config.project_declares_skill("p1", "demo") is True
    assert config.project_declares_skill("p2", "demo") is False
    assert config.project_declares_skill("p1", "other") is False
