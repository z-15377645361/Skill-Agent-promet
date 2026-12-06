"""Every ``project_sources/skills/workflow/<name>/SKILL.md`` must satisfy
:class:`SkillFrontmatter`.

P1.2 文档/治理: the platform now refuses to start a session whose
SKILL.md has invalid CSIP frontmatter (see ``build_skill_prompt`` →
``_load_skill`` → ``FrontmatterInvalidError`` chain). That hard gate is
only useful if it's enforced *before* deploy — this test catches a bad
SKILL.md at CI time, not when a customer triggers ``/start`` and
receives a 500.

Scope: ``project_sources/skills/workflow/`` only — the **真源** tree.
``_upstream/`` snapshots and ``_shared/`` assets are intentionally
excluded (the platform never reads them at runtime; see
``docs/91.design-rationale.md §14``).
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from api.csip import _FRONTMATTER_RE, SkillFrontmatter

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_WORKFLOW_ROOT = _REPO_ROOT / "project_sources" / "skills" / "workflow"


def _workflow_skill_files() -> list[Path]:
    return sorted(_WORKFLOW_ROOT.glob("*/SKILL.md"))


@pytest.mark.parametrize(
    "skill_path",
    _workflow_skill_files(),
    ids=lambda p: p.parent.name,
)
def test_workflow_skill_frontmatter_validates(skill_path: Path) -> None:
    content = skill_path.read_text(encoding="utf-8")
    match = _FRONTMATTER_RE.match(content)
    # Workflow skills should declare CSIP frontmatter (else they're
    # indistinguishable from a plain-text skill, which the test suite
    # tolerates but the workflow tree convention does not).
    assert match is not None, (
        f"{skill_path.relative_to(_REPO_ROOT)} has no `---`-delimited frontmatter"
    )
    try:
        parsed = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        pytest.fail(
            f"{skill_path.relative_to(_REPO_ROOT)} frontmatter YAML invalid: {exc}"
        )
    assert isinstance(parsed, dict), (
        f"{skill_path.relative_to(_REPO_ROOT)} frontmatter parsed to "
        f"{type(parsed).__name__}, expected dict"
    )
    try:
        SkillFrontmatter.model_validate(parsed)
    except ValidationError as exc:
        details = "; ".join(
            f"{'/'.join(str(p) for p in e['loc'])}={e['msg']}"
            for e in exc.errors()[:5]
        )
        pytest.fail(
            f"{skill_path.relative_to(_REPO_ROOT)} schema fail "
            f"({len(exc.errors())} error(s)): {details}"
        )


def test_workflow_root_actually_has_skills() -> None:
    """Guard against the parametrize fixture silently going empty (which
    would let parametrize register zero cases and pass the suite without
    actually validating anything)."""
    skills = _workflow_skill_files()
    assert len(skills) >= 1, (
        f"No SKILL.md found under {_WORKFLOW_ROOT.relative_to(_REPO_ROOT)} — "
        "did the workflow tree move? Update _WORKFLOW_ROOT or restore the layout."
    )
