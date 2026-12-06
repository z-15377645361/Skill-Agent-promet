"""pptx-generator skill frontmatter 契约（ADAPTATIONS 不变量 1/2）。"""

from pathlib import Path

from api.csip import validate_skill_frontmatter

_SKILL = (
    Path(__file__).resolve().parents[3]
    / "project_sources/skills/workflow/pptx-generator/SKILL.md"
)


def _frontmatter():
    return validate_skill_frontmatter(_SKILL.read_text(encoding="utf-8"))


def test_skill_md_exists():
    assert _SKILL.is_file()


def test_frontmatter_validates():
    fm = _frontmatter()
    assert fm is not None
    assert fm.name == "pptx-generator"
    assert fm.csip is not None
    assert fm.csip.mode == "conversation"


def test_single_stage_no_gate():
    fm = _frontmatter()
    assert fm is not None and fm.csip is not None
    assert len(fm.csip.stages) == 1
    assert fm.csip.stages[0].id == "generate"
    assert fm.csip.stages[0].gate is None  # 单次式：无 gate


def test_declares_pptx_output():
    fm = _frontmatter()
    assert fm is not None and fm.csip is not None
    names = {o.name for o in fm.csip.outputs}
    assert "presentation.pptx" in names
    spec = next(o for o in fm.csip.outputs if o.name == "presentation.pptx")
    assert spec.required is True
    assert spec.media_type == (
        "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    )


def test_output_path_is_platform_convention():
    body = _SKILL.read_text(encoding="utf-8")
    assert "output/presentation.pptx" in body
    assert "slides/output" not in body  # 不得残留 upstream 路径
