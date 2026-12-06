"""Unit tests for the P1.2 frontmatter hard gate.

``_load_skill`` / ``build_skill_prompt`` raise / convert as designed:

- No frontmatter delimiters → fall-soft to unstructured (no exception).
- Delimiters + valid YAML + schema pass → returns stages/outputs.
- Delimiters + YAML parse fail → :class:`FrontmatterInvalidError`.
- Delimiters + YAML parses to non-dict → :class:`FrontmatterInvalidError`.
- Delimiters + schema fail → :class:`FrontmatterInvalidError`.
- ``build_skill_prompt`` converts every ``FrontmatterInvalidError`` to
  :class:`SkillNotInstalledError` so the client boundary keeps the
  user-safe ``"Session bootstrap failed"`` message.
- ``load_catalog`` swallows ``FrontmatterInvalidError`` → empty catalog
  (continued-chat fail-soft).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from api.csip import (
    FrontmatterInvalidError,
    SkillNotInstalledError,
    _load_skill,
    build_skill_prompt,
    load_catalog,
)


def _write_skill(workspace: Path, skill_name: str, body: str) -> Path:
    skill_dir = workspace / ".claude" / "skills" / skill_name
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_path = skill_dir / "SKILL.md"
    skill_path.write_text(body, encoding="utf-8")
    return skill_path


def test_no_frontmatter_is_unstructured_skill(tmp_path: Path) -> None:
    _write_skill(tmp_path, "plain", "Just a plain skill body, no frontmatter.\n")
    loaded = _load_skill("plain", str(tmp_path))
    assert loaded is not None
    content, stages, outputs = loaded
    assert "plain skill body" in content
    assert stages == []
    assert outputs == []


def test_valid_frontmatter_returns_stages(tmp_path: Path) -> None:
    body = (
        "---\n"
        "name: example\n"
        "description: example skill\n"
        "csip:\n"
        "  stages:\n"
        "    - id: stage_a\n"
        "      label: Stage A\n"
        "---\n"
        "Body.\n"
    )
    _write_skill(tmp_path, "example", body)
    loaded = _load_skill("example", str(tmp_path))
    assert loaded is not None
    _, stages, _ = loaded
    assert stages == [{"id": "stage_a", "label": "Stage A", "gate": None}]


def test_yaml_parse_failure_raises(tmp_path: Path) -> None:
    body = (
        "---\n"
        "name: bad\n"
        "csip:\n"
        "  stages: [\n"  # unclosed bracket → YAML error
        "---\n"
        "Body.\n"
    )
    _write_skill(tmp_path, "bad-yaml", body)
    with pytest.raises(FrontmatterInvalidError) as exc_info:
        _load_skill("bad-yaml", str(tmp_path))
    assert exc_info.value.skill_name == "bad-yaml"
    assert "YAML" in exc_info.value.reason


def test_non_mapping_frontmatter_raises(tmp_path: Path) -> None:
    body = (
        "---\n"
        "- just_a_list_item\n"
        "---\n"
        "Body.\n"
    )
    _write_skill(tmp_path, "bad-shape", body)
    with pytest.raises(FrontmatterInvalidError) as exc_info:
        _load_skill("bad-shape", str(tmp_path))
    assert "non-mapping" in exc_info.value.reason


def test_schema_failure_raises(tmp_path: Path) -> None:
    body = (
        "---\n"
        # ``name`` is required by SkillFrontmatter; ``csip.mode`` accepts only
        # known values via ``extra='forbid'`` on CSIPSection — unknown field
        # triggers schema fail.
        "name: schema-fail\n"
        "csip:\n"
        "  mode: conversation\n"
        "  unknown_field: 1\n"
        "---\n"
        "Body.\n"
    )
    _write_skill(tmp_path, "schema-fail", body)
    with pytest.raises(FrontmatterInvalidError) as exc_info:
        _load_skill("schema-fail", str(tmp_path))
    assert "schema" in exc_info.value.reason.lower()


def test_missing_file_returns_none(tmp_path: Path) -> None:
    assert _load_skill("nonexistent", str(tmp_path)) is None


def test_build_skill_prompt_converts_to_skill_not_installed(tmp_path: Path) -> None:
    """Hard gate at session boundary: any frontmatter-invalid skill must
    surface as the generic user-safe SkillNotInstalledError, never as
    FrontmatterInvalidError directly. This pins the conversion contract
    so a refactor can't accidentally leak the schema diagnostic to the
    client response.
    """
    body = (
        "---\n"
        "name: schema-fail\n"
        "csip:\n"
        "  mode: conversation\n"
        "  unknown_field: 1\n"
        "---\n"
        "Body.\n"
    )
    _write_skill(tmp_path, "schema-fail", body)
    with pytest.raises(SkillNotInstalledError):
        build_skill_prompt("schema-fail", "topic", str(tmp_path))


def test_build_skill_prompt_yaml_fail_converts_too(tmp_path: Path) -> None:
    body = "---\n[\n---\nBody.\n"
    _write_skill(tmp_path, "yaml-fail", body)
    with pytest.raises(SkillNotInstalledError):
        build_skill_prompt("yaml-fail", "topic", str(tmp_path))


def test_load_catalog_invalid_frontmatter_returns_empty(tmp_path: Path) -> None:
    """Continued-chat fail-soft: an invalid frontmatter mid-session
    degrades to an empty catalog rather than raising — preserves the
    existing missing-SKILL.md degradation path."""
    body = "---\n[\n---\nBody.\n"
    _write_skill(tmp_path, "yaml-fail", body)
    catalog = load_catalog("yaml-fail", str(tmp_path))
    assert catalog.stage_labels == {}
    assert catalog.gate_labels == {}
