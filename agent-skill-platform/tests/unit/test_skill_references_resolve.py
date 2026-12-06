"""Every ``references/<file>`` mentioned in a workflow SKILL.md body must
exist on disk under that skill's ``references/`` directory.

Why: workflow skills cite specific reference files in body prose
(``Read references/workflow.md before each step.``,
``Apply references/html-style-spec.md as the style baseline.``). At
runtime the model reads those files via the SDK Read tool; if the file
is missing — because a vendor re-delivery dropped it, a rename wasn't
propagated, or the skill author typo'd the path — the model silently
loses the constraint, the workflow degrades, and the failure surfaces
only as "this report looks off" much later. This test catches the drift
at PR / re-delivery time.

Scope:

- Walks ``project_sources/skills/workflow/<skill>/SKILL.md``.
- Matches inline references of shape ``references/<path>.<ext>`` where
  ``<ext>`` is a common text/asset extension (md / txt / json / yaml /
  html / css / js / png / jpg / svg).
- Each reference resolves against
  ``project_sources/skills/workflow/<skill>/<reference>``; missing file
  is a failure.

What's NOT checked:

- Anchors in markdown links (``references/foo.md#section``) — the
  anchor portion is dropped before existence check.
- References to ``_shared/`` or other vendored assets — those have
  their own integrity check (``test_skill_shared_assets``).
- References without a recognised extension (e.g. ``the references/``
  directory in general) — too ambiguous to test mechanically.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_WORKFLOW_ROOT = _REPO_ROOT / "project_sources" / "skills" / "workflow"

_REF_RE = re.compile(
    r"references/"
    r"([A-Za-z0-9_.\-/]+?"
    r"\.(?:md|txt|json|yaml|yml|html|css|js|png|jpg|jpeg|svg))"
)


def _workflow_skill_dirs() -> list[Path]:
    return sorted(p for p in _WORKFLOW_ROOT.iterdir() if (p / "SKILL.md").exists())


@pytest.mark.parametrize(
    "skill_dir",
    _workflow_skill_dirs(),
    ids=lambda p: p.name,
)
def test_skill_references_resolve(skill_dir: Path) -> None:
    body = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    references_root = skill_dir / "references"
    missing: list[str] = []
    seen: set[str] = set()
    for m in _REF_RE.finditer(body):
        rel = m.group(1)
        if rel in seen:
            continue
        seen.add(rel)
        target = references_root / rel
        if not target.exists():
            line_no = body.count("\n", 0, m.start()) + 1
            missing.append(
                f"SKILL.md:{line_no}  references/{rel}  (expected at "
                f"{target.relative_to(_REPO_ROOT)})"
            )
    if missing:
        raise AssertionError(
            f"Skill `{skill_dir.name}` references {len(missing)} file(s) that "
            f"don't exist under its references/ tree. Either the file is "
            f"missing (re-delivery dropped it, rename wasn't propagated, or "
            f"the path is a typo) or the SKILL.md citation is stale. "
            f"Per-citation breakdown:\n  "
            + "\n  ".join(missing)
        )


def test_workflow_root_has_skills_with_references() -> None:
    """Guard against the parametrize fixture going empty (which would
    silently pass without exercising any skill)."""
    dirs = _workflow_skill_dirs()
    assert len(dirs) >= 1, (
        f"No SKILL.md found under {_WORKFLOW_ROOT.relative_to(_REPO_ROOT)} — "
        "did the workflow tree move? Update _WORKFLOW_ROOT or rename this test."
    )
