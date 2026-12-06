"""CSIP frontmatter parsing, stage catalog, prompt construction."""

from pathlib import Path

import pytest

from api import csip

# ---------------------------------------------------------------------------
# Frontmatter parsing
# ---------------------------------------------------------------------------

def test_parse_frontmatter_extracts_csip_block():
    content = """---
name: example
csip:
  mode: conversation
  stages:
    - id: research
      label: Stage 1
      gate:
        id: outline_review
        label: Outline review
    - id: report
---

body
"""
    fm = csip._parse_frontmatter(content)
    assert fm["name"] == "example"
    assert fm["csip"]["mode"] == "conversation"


def test_parse_frontmatter_returns_empty_when_missing():
    assert csip._parse_frontmatter("# just markdown") == {}


def test_extract_body_strips_frontmatter():
    content = "---\nname: x\n---\nhello world"
    assert csip._extract_body(content) == "hello world"


def test_extract_body_passthrough_when_no_frontmatter():
    assert csip._extract_body("plain") == "plain"


# ---------------------------------------------------------------------------
# Stage normalization + catalog
# ---------------------------------------------------------------------------

def test_parse_skill_stages_falls_back_label_to_id():
    fm = {"csip": {"stages": [{"id": "alpha"}, {"id": "beta", "label": "Beta!"}]}}
    stages = csip.parse_skill_stages(fm)
    assert stages[0] == {"id": "alpha", "label": "alpha", "gate": None}
    assert stages[1]["label"] == "Beta!"


def test_parse_skill_stages_normalizes_gate_label():
    fm = {"csip": {"stages": [{"id": "s1", "gate": {"id": "g1"}}]}}
    stages = csip.parse_skill_stages(fm)
    assert stages[0]["gate"] == {"id": "g1", "label": "g1", "kind": csip.GATE_KIND_DEFAULT}


def test_parse_skill_stages_accepts_string_gate_shorthand():
    """``gate: gate_summary`` (string) is the form used by datavibe / conversation-style."""
    fm = {"csip": {"stages": [{"id": "s1", "gate": "gate_summary"}]}}
    stages = csip.parse_skill_stages(fm)
    assert stages[0]["gate"] == {
        "id": "gate_summary",
        "label": "gate_summary",
        "kind": csip.GATE_KIND_DEFAULT,
    }


def test_parse_skill_stages_accepts_full_gate_object():
    fm = {"csip": {"stages": [{"id": "s1", "gate": {"id": "g1", "label": "Confirm"}}]}}
    stages = csip.parse_skill_stages(fm)
    assert stages[0]["gate"] == {
        "id": "g1", "label": "Confirm", "kind": csip.GATE_KIND_DEFAULT,
    }


def test_parse_skill_stages_carries_explicit_gate_kind():
    """``kind: choose`` flows through to the normalised dict and the catalog."""
    fm = {"csip": {"stages": [
        {"id": "s1", "gate": {"id": "g1", "kind": "choose"}},
    ]}}
    stages = csip.parse_skill_stages(fm)
    assert stages[0]["gate"]["kind"] == "choose"
    catalog = csip.build_catalog(stages)
    assert catalog.gate_kinds == {"g1": "choose"}


def test_parse_skill_stages_falls_back_on_invalid_kind(caplog):
    fm = {"csip": {"stages": [
        {"id": "s1", "gate": {"id": "g1", "kind": "wat"}},
    ]}}
    stages = csip.parse_skill_stages(fm)
    assert stages[0]["gate"]["kind"] == csip.GATE_KIND_DEFAULT


def test_gate_kind_to_marker_covers_all_kinds():
    """Mapping is exhaustive — every GATE_KINDS entry has a marker template."""
    for kind in csip.GATE_KINDS:
        assert kind in csip.GATE_KIND_TO_MARKER, kind


# ---------------------------------------------------------------------------
# Marker quick reference auto-injection
# ---------------------------------------------------------------------------

def _write_skill(root, name, frontmatter_body):
    skill_dir = root / ".claude" / "skills" / name
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: t\n{frontmatter_body}---\n\nbody\n",
        encoding="utf-8",
    )


def test_read_skill_upgrade_meta_reads_all_fields(tmp_path):
    _write_skill(
        tmp_path,
        "demo",
        "version: 3\nupgrade_note: 流程升级了\nhandoff_prompt: |\n  生成摘要\n  第二行\n",
    )
    version, note, prompt = csip.read_skill_upgrade_meta("demo", tmp_path)
    assert version == 3
    assert note == "流程升级了"
    assert prompt == "生成摘要\n第二行"


def test_read_skill_upgrade_meta_absent_fields_are_none(tmp_path):
    # A skill that never declared upgrade metadata → all None (no banner).
    _write_skill(tmp_path, "demo", "")
    assert csip.read_skill_upgrade_meta("demo", tmp_path) == (None, None, None)


def test_read_skill_upgrade_meta_missing_skill_is_none(tmp_path):
    assert csip.read_skill_upgrade_meta("nope", tmp_path) == (None, None, None)


def test_marker_quick_reference_emits_per_gate_template(tmp_path):
    """Every declared gate gets an exact-shape ``[STATE: ...]`` template
    in the prompt header, mapping kind → status/user_action."""
    skill_dir = tmp_path / ".claude" / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: demo\n"
        "description: t\n"
        "csip:\n"
        "  mode: conversation\n"
        "  stages:\n"
        "    - id: a\n"
        "      gate: { id: g_a, kind: confirm }\n"
        "    - id: b\n"
        "      gate: { id: g_b, kind: choose }\n"
        "    - id: c\n"
        "      gate: { id: g_c, kind: provide_info }\n"
        "---\n\nbody\n",
        encoding="utf-8",
    )
    skill = csip.build_skill_prompt("demo", "topic", str(tmp_path))
    p = skill.prompt
    assert "[STATE: stage=a status=waiting_for_confirmation user_action=confirm gate=g_a]" in p
    assert "[STATE: stage=b status=waiting_for_choice user_action=choose gate=g_b]" in p
    assert "[STATE: stage=c status=waiting_for_input user_action=provide_info gate=g_c]" in p


def test_marker_quick_reference_pins_completion_to_last_gate(tmp_path):
    """The completion line uses the LAST declared gate's stage."""
    skill_dir = tmp_path / ".claude" / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: demo\n"
        "description: t\n"
        "csip:\n"
        "  mode: conversation\n"
        "  stages:\n"
        "    - id: scoping\n"
        "      gate: gate_summary\n"
        "    - id: final_report\n"
        "      gate: gate_report\n"
        "---\n\nbody\n",
        encoding="utf-8",
    )
    p = csip.build_skill_prompt("demo", "topic", str(tmp_path)).prompt
    assert (
        "[STATE: stage=final_report status=completed user_action=none]" in p
    )
    # The reminder is part of the auto-injection. `status=completed` is now
    # wrapped in single backticks per the verbatim-token convention.
    assert "NEVER emit `status=completed` before the last gate has passed" in p


def test_marker_quick_reference_handles_no_gates(tmp_path):
    """Tool-only skill without gates gets the no-gate note instead of
    per-gate templates — no spurious empty section."""
    skill_dir = tmp_path / ".claude" / "skills" / "tool"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: tool\n"
        "description: t\n"
        "csip:\n"
        "  mode: conversation\n"
        "  stages:\n"
        "    - id: do_work\n"
        "---\n\nbody\n",
        encoding="utf-8",
    )
    p = csip.build_skill_prompt("tool", "topic", str(tmp_path)).prompt
    assert "this skill declares no gates" in p
    assert "Declared gates and their kinds" not in p


def test_marker_quick_reference_carries_static_legend(tmp_path):
    """The full status legend (in_progress / blocked / error / completed +
    waiting_for_*) is present even when the skill has no gates — it covers
    mid-stage emission."""
    skill_dir = tmp_path / ".claude" / "skills" / "tool"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: tool\n"
        "description: t\n"
        "csip:\n"
        "  mode: conversation\n"
        "  stages:\n"
        "    - id: do_work\n"
        "---\n\nbody\n",
        encoding="utf-8",
    )
    p = csip.build_skill_prompt("tool", "topic", str(tmp_path)).prompt
    assert "status=in_progress" in p
    assert "status=blocked" in p
    assert "status=error" in p
    assert "user_action=retry" in p


def test_parse_skill_stages_drops_unrecognised_gate_shape():
    fm = {"csip": {"stages": [{"id": "s1", "gate": ["bad", "shape"]}]}}
    stages = csip.parse_skill_stages(fm)
    assert stages[0]["gate"] is None


def test_build_catalog_handles_string_gate_shorthand():
    """Both gate shapes feed the catalog uniformly — labels look up by gate id."""
    fm = {
        "csip": {
            "stages": [
                {"id": "s1", "label": "First", "gate": "gate_summary"},
                {"id": "s2", "gate": {"id": "g2", "label": "Choose"}},
            ]
        }
    }
    stages = csip.parse_skill_stages(fm)
    catalog = csip.build_catalog(stages)
    assert catalog.gate_label("gate_summary") == "gate_summary"
    assert catalog.gate_label("g2") == "Choose"


def test_build_catalog_provides_label_lookup():
    stages = [
        {"id": "s1", "label": "First", "gate": {"id": "g1", "label": "Confirm"}},
        {"id": "s2", "label": "Second", "gate": None},
    ]
    catalog = csip.build_catalog(stages)
    assert catalog.stage_label("s1") == "First"
    assert catalog.stage_label("s2") == "Second"
    assert catalog.gate_label("g1") == "Confirm"
    assert catalog.gate_label(None) is None
    assert catalog.stage_label("missing") is None


# ---------------------------------------------------------------------------
# Prompt construction
# ---------------------------------------------------------------------------

@pytest.fixture
def sample_skill_workspace(tmp_path) -> Path:
    workspace = tmp_path / "workspace"
    skill_dir = workspace / ".claude" / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        """---
name: demo
csip:
  mode: conversation
  stages:
    - id: stage_one
      label: Stage One
      gate:
        id: gate_one
        label: Confirm
---

# Demo skill

Body content here.
""",
        encoding="utf-8",
    )
    return workspace


def test_build_skill_prompt_injects_stage_manifest(sample_skill_workspace):
    out = csip.build_skill_prompt("demo", "research X", str(sample_skill_workspace))
    assert "stage_one" in out.prompt
    assert "[STATE:" in out.prompt
    assert "Use the demo skill to: research X" in out.prompt
    assert out.catalog.stage_label("stage_one") == "Stage One"
    assert out.catalog.gate_label("gate_one") == "Confirm"


def test_build_skill_prompt_raises_when_skill_missing(tmp_path):
    """Branch A (SKILL.md absent) used to soft-fall back to ``Use the X
    skill to: ...``, which (a) leaked the skill name to the model — and
    via "X 技能不可用" to the user — and (b) silently bypassed the skill.
    Now it raises so the runner publishes a generic terminal error."""
    import pytest as _pytest

    with _pytest.raises(csip.SkillNotInstalledError) as exc_info:
        csip.build_skill_prompt("datavibe", "扫地机洞察", str(tmp_path))
    # The skill name lives on the exception attribute for server-side logs,
    # but ``str()`` must be the static generic message — anything specific
    # would leak via ``_publish_terminal_error``'s ``str(exc)`` forwarding.
    assert exc_info.value.skill_name == "datavibe"
    assert str(exc_info.value) == "Session bootstrap failed"
    assert "datavibe" not in str(exc_info.value)


def test_build_skill_prompt_unstructured_skill_omits_skill_name(tmp_path):
    """Branch B (SKILL.md present, no ``csip.stages[]``) used to emit
    ``Use the X skill to: ...`` too — the skill name buys nothing here
    (no manifest to anchor on) and only opens a leak surface."""
    skill_dir = tmp_path / ".claude" / "skills" / "single_shot"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: single_shot\ndescription: t\n---\n\nbody\n",
        encoding="utf-8",
    )
    out = csip.build_skill_prompt("single_shot", "question", str(tmp_path))
    assert out.prompt == "question"
    assert "single_shot" not in out.prompt
    assert "skill" not in out.prompt.lower()
    assert out.catalog.stage_labels == {}
    assert out.raw_content  # body still captured for skill-content scrub


def test_load_catalog_skips_prompt_construction(sample_skill_workspace):
    catalog = csip.load_catalog("demo", str(sample_skill_workspace))
    assert catalog.stage_label("stage_one") == "Stage One"
    assert catalog.gate_label("gate_one") == "Confirm"


# ---------------------------------------------------------------------------
# Frontmatter pydantic schema (TD-011)
# ---------------------------------------------------------------------------

def test_validate_frontmatter_accepts_minimal_skill():
    content = """---
name: tool-skill
description: A tool that does X
---

body
"""
    fm = csip.validate_skill_frontmatter(content)
    assert fm is not None
    assert fm.name == "tool-skill"
    assert fm.csip is None  # tool skills can omit csip


def test_validate_frontmatter_accepts_full_csip():
    content = """---
name: workflow-skill
csip:
  mode: conversation
  stages:
    - id: s1
      label: Stage One
      gate: g1
    - id: s2
      label: Stage Two
      gate:
        id: g2
        label: Confirm
---

body
"""
    fm = csip.validate_skill_frontmatter(content)
    assert fm is not None
    assert fm.csip is not None
    assert len(fm.csip.stages) == 2
    # gate string shorthand
    assert fm.csip.stages[0].gate == "g1"
    # gate object form
    gate1 = fm.csip.stages[1].gate
    assert isinstance(gate1, csip.GateObject)
    assert gate1.id == "g2"
    assert gate1.label == "Confirm"


def test_validate_frontmatter_rejects_missing_name():
    content = """---
description: oops, no name
---
body
"""
    assert csip.validate_skill_frontmatter(content) is None


def test_validate_frontmatter_rejects_unknown_csip_field():
    content = """---
name: bad
csip:
  mode: conversation
  stages: []
  unknown_field: oops
---
"""
    assert csip.validate_skill_frontmatter(content) is None


def test_validate_frontmatter_rejects_unknown_stage_field():
    content = """---
name: bad
csip:
  stages:
    - id: s1
      bogus: extra
---
"""
    assert csip.validate_skill_frontmatter(content) is None


def test_validate_frontmatter_returns_none_when_absent():
    content = "# just markdown, no frontmatter"
    assert csip.validate_skill_frontmatter(content) is None


def test_validate_frontmatter_tolerates_extra_top_level_fields():
    """Top-level extras (e.g. ``trigger``) are allowed (extra='allow')."""
    content = """---
name: workflow-skill
trigger: /workflow
custom_business_field: whatever
csip:
  mode: conversation
  stages: []
---
"""
    fm = csip.validate_skill_frontmatter(content)
    assert fm is not None


# ---------------------------------------------------------------------------
# OutputSpec — basename validation, type alias
# ---------------------------------------------------------------------------

def test_output_spec_accepts_type_alias():
    """``type:`` in YAML maps to ``media_type`` on the model."""
    spec = csip.OutputSpec.model_validate({"name": "x.md", "type": "text/markdown"})
    assert spec.media_type == "text/markdown"


def test_output_spec_accepts_field_name_too():
    """``populate_by_name=True`` lets ``media_type:`` work in YAML as well."""
    spec = csip.OutputSpec.model_validate({"name": "x.md", "media_type": "text/markdown"})
    assert spec.media_type == "text/markdown"


def test_output_spec_defaults_required_true():
    spec = csip.OutputSpec(name="x.md")
    assert spec.required is True
    assert spec.media_type is None
    assert spec.description is None


@pytest.mark.parametrize("bad_name", [
    "a/b.md",        # subdir
    "a\\b.md",       # backslash
    "..",            # parent
    ".",             # current
    "/abs.md",       # leading slash
    "",              # empty
])
def test_output_spec_rejects_non_basename(bad_name):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        csip.OutputSpec(name=bad_name)


def test_output_spec_rejects_extra_fields():
    """``extra='forbid'`` keeps the schema authoritative."""
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        csip.OutputSpec.model_validate({"name": "x.md", "mime": "text/markdown"})


# ---------------------------------------------------------------------------
# parse_skill_outputs / build_catalog plumbing
# ---------------------------------------------------------------------------

def test_parse_skill_outputs_drops_invalid_entries(caplog):
    """Bad entries are warned about, but the rest of the manifest still loads."""
    fm = {"csip": {"outputs": [
        {"name": "good.md", "type": "text/markdown"},
        {"name": "bad/path.md"},                 # rejected
        {"name": "also_good.html"},
    ]}}
    parsed = csip.parse_skill_outputs(fm)
    assert [o.name for o in parsed] == ["good.md", "also_good.html"]


def test_parse_skill_outputs_returns_empty_when_field_missing():
    assert csip.parse_skill_outputs({}) == []
    assert csip.parse_skill_outputs({"csip": {}}) == []


def test_build_catalog_carries_outputs():
    stages = csip.parse_skill_stages({"csip": {"stages": [{"id": "s1"}]}})
    outputs = [csip.OutputSpec(name="final.md", media_type="text/markdown")]
    catalog = csip.build_catalog(stages, outputs)
    assert isinstance(catalog.outputs, tuple)
    assert catalog.outputs[0].name == "final.md"
    assert catalog.outputs[0].media_type == "text/markdown"


def test_output_spec_accepts_stage_tag():
    """``stage:`` binds an output to the step that must produce it (per-gate
    enforcement); defaults to None (terminal-only) when omitted."""
    tagged = csip.OutputSpec.model_validate({"name": "step1.csv", "stage": "step1"})
    assert tagged.stage == "step1"
    assert csip.OutputSpec(name="final.md").stage is None


def test_build_catalog_keeps_valid_stage_tag():
    stages = csip.parse_skill_stages({"csip": {"stages": [{"id": "s1"}, {"id": "s2"}]}})
    outputs = [csip.OutputSpec(name="a.csv", stage="s1")]
    catalog = csip.build_catalog(stages, outputs)
    assert catalog.outputs[0].stage == "s1"


def test_build_catalog_drops_unknown_stage_tag(caplog):
    """An output tagged with a stage_id no skill stage declares would silently
    never enforce — drop the tag to None (terminal-only) and warn."""
    import logging

    stages = csip.parse_skill_stages({"csip": {"stages": [{"id": "s1"}]}})
    outputs = [csip.OutputSpec(name="a.csv", stage="typo_stage")]
    with caplog.at_level(logging.WARNING):
        catalog = csip.build_catalog(stages, outputs)
    assert catalog.outputs[0].stage is None
    assert catalog.outputs[0].name == "a.csv", "the output itself is kept"
    assert "typo_stage" in caplog.text


def test_outputs_block_annotates_stage(tmp_path):
    """A stage-tagged output surfaces ``@<stage>`` in the injected manifest so
    the model knows to write it at that step, not defer to completion."""
    skill_dir = tmp_path / ".claude" / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: demo\n"
        "description: t\n"
        "csip:\n"
        "  mode: conversation\n"
        "  stages:\n"
        "    - id: step1\n"
        "      label: One\n"
        "  outputs:\n"
        "    - name: step1-map.html\n"
        "      type: text/html\n"
        "      stage: step1\n"
        "---\n\nbody\n",
        encoding="utf-8",
    )
    skill = csip.build_skill_prompt("demo", "topic", str(tmp_path))
    assert "output/step1-map.html" in skill.prompt
    assert "@step1" in skill.prompt


def test_build_skill_prompt_includes_outputs_block(tmp_path):
    """The prompt header lists declared outputs so the LLM sees the manifest."""
    skill_dir = tmp_path / ".claude" / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: demo\n"
        "description: t\n"
        "csip:\n"
        "  mode: conversation\n"
        "  stages:\n"
        "    - id: s1\n"
        "      label: One\n"
        "  outputs:\n"
        "    - name: report.md\n"
        "      type: text/markdown\n"
        "      required: true\n"
        "      description: 主报告\n"
        "    - name: chart.png\n"
        "      required: false\n"
        "---\n\nbody\n",
        encoding="utf-8",
    )
    skill = csip.build_skill_prompt("demo", "topic", str(tmp_path))
    assert "output/report.md" in skill.prompt
    assert "output/chart.png" in skill.prompt
    assert "[required]" in skill.prompt
    assert "[optional]" in skill.prompt
    assert "主报告" in skill.prompt
    # Manifest was carried into the catalog too.
    assert {o.name for o in skill.catalog.outputs} == {"report.md", "chart.png"}


def test_build_skill_prompt_skips_outputs_block_when_none_declared(tmp_path):
    """No outputs → no manifest section in prompt; tool-only skills stay clean."""
    skill_dir = tmp_path / ".claude" / "skills" / "tool"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\n"
        "name: tool\n"
        "description: t\n"
        "csip:\n"
        "  mode: conversation\n"
        "  stages:\n"
        "    - id: s1\n"
        "---\n\nbody\n",
        encoding="utf-8",
    )
    skill = csip.build_skill_prompt("tool", "topic", str(tmp_path))
    assert "Declared deliverables" not in skill.prompt
    assert skill.catalog.outputs == ()
