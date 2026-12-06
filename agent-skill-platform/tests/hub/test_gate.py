"""合规硬门测试：合法通过、CRLF、缺失/坏 YAML、schema、名字不一致、阶段异常。"""

from __future__ import annotations

from pathlib import Path

from hub.gate import run_gate

from .conftest import SKILL_MD_TEMPLATE, make_skill_tree


def _run(tmp_path: Path, skill_md: str, name: str = "demo-skill"):
    tree = make_skill_tree(tmp_path / "tree", name=name, skill_md=skill_md)
    return run_gate(name, tree)


def test_valid_skill_passes(tmp_path: Path) -> None:
    result = _run(tmp_path, SKILL_MD_TEMPLATE.format(name="demo-skill"))
    assert result.passed, result.as_dict()


def test_crlf_frontmatter_passes(tmp_path: Path) -> None:
    content = SKILL_MD_TEMPLATE.format(name="demo-skill").replace("\n", "\r\n")
    result = _run(tmp_path, content)
    assert result.passed, result.as_dict()


def test_missing_frontmatter_is_rejected(tmp_path: Path) -> None:
    result = _run(tmp_path, "# just a body\n")
    ids = {c.id: c.ok for c in result.checks}
    assert result.passed is False
    assert ids["frontmatter.parse"] is False


def test_bad_yaml_is_rejected(tmp_path: Path) -> None:
    result = _run(tmp_path, "---\nname: [unclosed\n---\n\n# body\n")
    assert result.passed is False
    assert any(c.id == "frontmatter.parse" and not c.ok for c in result.checks)


def test_schema_violation_is_rejected_without_echo(tmp_path: Path) -> None:
    result = _run(tmp_path, "---\ndescription: no name here\n---\n\n# body\n")
    assert result.passed is False
    failed = [c for c in result.checks if not c.ok]
    assert failed and all("name" not in (c.message or "") for c in failed)


def test_name_mismatch_is_rejected(tmp_path: Path) -> None:
    result = _run(
        tmp_path, SKILL_MD_TEMPLATE.format(name="other-name"), name="demo-skill"
    )
    assert result.passed is False
    assert any(c.id == "skill.name_matches" and not c.ok for c in result.checks)


def test_duplicate_stage_ids_rejected(tmp_path: Path) -> None:
    content = """---
name: demo-skill
description: demo
csip:
  mode: conversation
  stages:
    - id: clarify
    - id: clarify
  outputs: []
---

# body
"""
    result = _run(tmp_path, content)
    assert result.passed is False
    assert any(c.id == "csip.stages" and not c.ok for c in result.checks)


def test_output_name_with_separator_rejected(tmp_path: Path) -> None:
    content = """---
name: demo-skill
description: demo
csip:
  mode: conversation
  stages:
    - id: clarify
  outputs:
    - name: ../escape.txt
---

# body
"""
    result = _run(tmp_path, content)
    assert result.passed is False
    # CSIPSection 的 schema 校验会先拦下非法 outputs（名字里带路径分隔符），
    # 独立 outputs 检查是第二道保险。
    failed = {c.id for c in result.checks if not c.ok}
    assert failed & {"frontmatter.schema", "csip.outputs"}
