"""把 ``project_sources/skills/workflow/*`` 导入 Skill Hub 并发布到 channel。

用法（仓库根目录）：

    .venv/Scripts/python.exe scripts/hub_import_skills.py --dry-run
    .venv/Scripts/python.exe scripts/hub_import_skills.py \
        --hub-url http://127.0.0.1:8100 --token <HUB_WRITE_TOKEN>

绑定项目来自 ``metadata.toml``：列出该 skill 的项目会写进 channel entry 的
``projects``，runtime 拉取后由 ``generate_projects`` 合并成项目 skill。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
_SRC = _REPO / "src"
for path in (str(_SRC), str(_REPO)):
    if path not in sys.path:
        sys.path.insert(0, path)

import httpx  # noqa: E402

from hub.artifacts import build_artifact  # noqa: E402

WORKFLOW_DIR = _REPO / "project_sources" / "skills" / "workflow"
METADATA = _REPO / "project_sources" / "metadata.toml"


def load_projects_by_skill() -> dict[str, list[str]]:
    if not METADATA.is_file():
        return {}
    metadata = tomllib.loads(METADATA.read_text(encoding="utf-8"))
    mapping: dict[str, list[str]] = {}
    for project_name, config in (metadata.get("project") or {}).items():
        for entry in config.get("skills") or []:
            name = Path(entry).name
            mapping.setdefault(name, []).append(project_name)
    return {name: sorted(set(projects)) for name, projects in mapping.items()}


def discover_skills(only: list[str] | None) -> list[Path]:
    skills: list[Path] = []
    for path in sorted(WORKFLOW_DIR.iterdir()):
        if not path.is_dir() or path.name.startswith("_"):
            continue
        if not (path / "SKILL.md").is_file():
            continue
        if only and path.name not in only:
            continue
        skills.append(path)
    return skills


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import workflow skills into Skill Hub")
    parser.add_argument("--hub-url", default=os.getenv("SKILL_HUB_URL", "http://127.0.0.1:8100"))
    parser.add_argument(
        "--token",
        default=os.getenv("HUB_WRITE_TOKEN", os.getenv("SKILL_HUB_WRITE_TOKEN", "")),
    )
    parser.add_argument("--namespace", default="ysinsight")
    parser.add_argument("--channel", default="stable")
    parser.add_argument("--semver", default="1.0.0")
    parser.add_argument("--changelog", default="")
    parser.add_argument("--only", nargs="*", default=None)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    skills = discover_skills(args.only)
    bindings = load_projects_by_skill()
    headers = {"Authorization": f"Bearer {args.token}"} if args.token else {}

    print(f"hub={args.hub_url} channel={args.channel} namespace={args.namespace}")
    print(f"{'skill':28} {'bytes':>8}  hash      projects")
    ok = 0
    failed: list[str] = []
    for skill_dir in skills:
        name = skill_dir.name
        data = build_artifact(skill_dir)
        projects = bindings.get(name, [])
        print(
            f"{name:28} {len(data):8d}  ",
            end="",
        )
        if args.dry_run:
            print(f"{'(dry-run)':10} {projects}")
            ok += 1
            continue
        try:
            resp = httpx.post(
                f"{args.hub_url}/api/v1/skills/{args.namespace}/{name}/versions",
                headers=headers,
                files={"file": (f"{name}.tar.gz", data, "application/gzip")},
                data={"semver": args.semver, "changelog": args.changelog or "imported"},
                timeout=30,
            )
            if resp.status_code not in (200, 201):
                print(f"FAIL upload {resp.status_code} {resp.text[:200]}")
                failed.append(name)
                continue
            content_hash = resp.json()["content_hash"]
            print(f"{content_hash[:10]} {projects}")

            publish = httpx.put(
                f"{args.hub_url}/api/v1/channels/{args.channel}/entries/{args.namespace}/{name}",
                headers=headers,
                json={
                    "semver": args.semver,
                    "projects": projects,
                    "reason": "initial import",
                },
                timeout=30,
            )
            if publish.status_code != 200:
                print(f"FAIL publish {publish.status_code} {publish.text[:200]}")
                failed.append(name)
                continue
            ok += 1
        except httpx.HTTPError as exc:
            print(f"FAIL network {exc.__class__.__name__}: {exc}")
            failed.append(name)

    print(f"\nimported {ok}/{len(skills)} skill(s)")
    if failed:
        print("failed:", json.dumps(failed, ensure_ascii=False))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
