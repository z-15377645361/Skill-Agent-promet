"""Hub 发布的 skill → runtime 项目绑定清单。

``skill_hub_pull`` 拉取时原子写入 ``project_sources/hub_bindings.json``
（内容来自 ``/registry/resolve/{channel}`` 各项的 ``projects`` 字段）。
两个消费方：

- ``generate_projects``：把绑定并入各项目的 skills 数组（生成 ``projects/<p>/.claude/skills``）；
- ``config.project_declares_skill``：HTTP 路由的 skill 白名单（否则拉下来也调不到）。

文件缺失/损坏时返回空绑定——行为与"没有 Hub"完全一致。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent


def bindings_path() -> Path:
    override = os.getenv("SKILL_HUB_BINDINGS_FILE", "").strip()
    if override:
        return Path(override)
    return _REPO_ROOT / "project_sources" / "hub_bindings.json"


def load() -> dict[str, list[str]]:
    path = bindings_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {
        skill: [p for p in projects if isinstance(p, str)]
        for skill, projects in data.items()
        if isinstance(projects, list) and isinstance(skill, str)
    }


def skills_for_project(project_name: str | None) -> set[str]:
    if not project_name:
        return set()
    return {
        skill
        for skill, projects in load().items()
        if project_name in projects
    }


def projects_for_skill(skill_name: str) -> list[str]:
    return load().get(skill_name, [])
