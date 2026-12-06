"""CSIP frontmatter schema, parsing, and stage catalog construction."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from _logging import get_logger

logger = get_logger(__name__)


class FrontmatterInvalidError(Exception):
    """Raised when SKILL.md frontmatter is present but invalid.

    Two failure modes are intentionally loud in runtime session-start paths:
    YAML/non-mapping failures, and pydantic schema failures. Lenient helpers
    still exist for tests and out-of-band metadata reads.
    """

    def __init__(self, skill_name: str, reason: str):
        self.skill_name = skill_name
        self.reason = reason
        super().__init__(f"frontmatter invalid for {skill_name}: {reason}")


ALLOWED_STATUSES = frozenset(
    {
        "in_progress",
        "waiting_for_confirmation",
        "waiting_for_input",
        "waiting_for_choice",
        "blocked",
        "completed",
        "error",
    }
)

ALLOWED_USER_ACTIONS = frozenset(
    {
        "none",
        "confirm",
        "revise",
        "provide_info",
        "choose",
        "retry",
    }
)

GATE_STATUSES = frozenset({"waiting_for_confirmation", "waiting_for_choice"})

GATE_KINDS: frozenset[str] = frozenset({"confirm", "choose", "provide_info"})

GATE_KIND_TO_MARKER: dict[str, tuple[str, str]] = {
    "confirm": ("waiting_for_confirmation", "confirm"),
    "choose": ("waiting_for_choice", "choose"),
    "provide_info": ("waiting_for_input", "provide_info"),
}

GATE_KIND_DEFAULT = "confirm"


@dataclass(frozen=True)
class StageCatalog:
    """Frozen lookup tables built from ``csip.stages`` and ``csip.outputs``."""

    stage_labels: dict[str, str] = field(default_factory=dict)
    gate_labels: dict[str, str] = field(default_factory=dict)
    gate_kinds: dict[str, str] = field(default_factory=dict)
    stage_to_declared_gate: dict[str, str] = field(default_factory=dict)
    outputs: tuple[OutputSpec, ...] = field(default_factory=tuple)
    terminal_stage_id: str | None = None

    def stage_label(self, stage_id: str | None) -> str | None:
        if not stage_id:
            return None
        return self.stage_labels.get(stage_id)

    def gate_label(self, gate_id: str | None) -> str | None:
        if not gate_id:
            return None
        return self.gate_labels.get(gate_id)

    def declared_gate_for_stage(self, stage_id: str | None) -> str | None:
        if not stage_id:
            return None
        return self.stage_to_declared_gate.get(stage_id)


def empty_catalog() -> StageCatalog:
    return StageCatalog()


class GateObject(BaseModel):
    """Object form of a gate declaration: ``{id, label, kind}``."""

    id: str
    label: str | None = None
    kind: str | None = None
    model_config = ConfigDict(extra="forbid")

    @field_validator("kind")
    @classmethod
    def _kind_must_be_valid(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if v not in GATE_KINDS:
            raise ValueError(
                f"gate.kind must be one of {sorted(GATE_KINDS)}, got {v!r}"
            )
        return v


class StageDecl(BaseModel):
    """One stage in ``csip.stages[]``."""

    id: str
    label: str | None = None
    gate: str | GateObject | None = None
    model_config = ConfigDict(extra="forbid")


class OutputSpec(BaseModel):
    """One declared deliverable in ``csip.outputs[]``."""

    name: str
    media_type: str | None = Field(
        default=None,
        validation_alias="type",
        serialization_alias="type",
    )
    required: bool = True
    stage: str | None = None
    description: str | None = None
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    @field_validator("name")
    @classmethod
    def _name_must_be_basename(cls, v: str) -> str:
        if not v or v in (".", ".."):
            raise ValueError(f"output name must be non-empty and not '.'/'..': {v!r}")
        if "/" in v or "\\" in v:
            raise ValueError(
                f"output name must be a basename (no path separators): {v!r}"
            )
        return v


class CSIPSection(BaseModel):
    """``csip:`` block. Currently only ``conversation`` mode is supported."""

    mode: str = Field(default="conversation")
    stages: list[StageDecl] = Field(default_factory=list)
    outputs: list[OutputSpec] = Field(default_factory=list)
    model_config = ConfigDict(extra="forbid")


class SkillFrontmatter(BaseModel):
    """Validated SKILL.md frontmatter; tolerates extra top-level fields."""

    name: str
    description: str | None = None
    csip: CSIPSection | None = None
    version: int | None = None
    upgrade_note: str | None = None
    handoff_prompt: str | None = None
    model_config = ConfigDict(extra="allow")


_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---", re.DOTALL)
_FRONTMATTER_END_RE = re.compile(r"^---\n.*?\n---\n", re.DOTALL)


def parse_frontmatter(content: str) -> dict:
    """Extract and leniently parse the YAML frontmatter block."""
    match = _FRONTMATTER_RE.match(content)
    if not match:
        return {}
    try:
        parsed = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        logger.warning("[csip] frontmatter YAML parse failed: %s", exc)
        return {}
    return parsed if isinstance(parsed, dict) else {}


def parse_frontmatter_strict(content: str, skill_name: str) -> dict | None:
    """Strict frontmatter parser used by session-start runtime paths."""
    match = _FRONTMATTER_RE.match(content)
    if not match:
        return None
    try:
        parsed = yaml.safe_load(match.group(1))
    except yaml.YAMLError as exc:
        raise FrontmatterInvalidError(skill_name, f"YAML parse: {exc}") from exc
    if not isinstance(parsed, dict):
        raise FrontmatterInvalidError(
            skill_name,
            f"frontmatter parsed to non-mapping {type(parsed).__name__}",
        )
    return parsed


def validate_skill_frontmatter(content: str) -> SkillFrontmatter | None:
    """Validate SKILL.md frontmatter against the pydantic schema."""
    raw = parse_frontmatter(content)
    if not raw:
        return None
    try:
        return SkillFrontmatter.model_validate(raw)
    except ValidationError as exc:
        logger.error("[csip] frontmatter validation failed:\n%s", exc)
        return None


def extract_body(content: str) -> str:
    match = _FRONTMATTER_END_RE.match(content)
    return content[match.end() :] if match else content


def parse_skill_stages(frontmatter: dict) -> list[dict]:
    """Extract ``csip.stages[]`` from frontmatter and normalize gate forms."""
    stages = frontmatter.get("csip", {}).get("stages", [])
    normalized: list[dict] = []
    for stage in stages:
        stage_id = stage["id"]
        normalized.append(
            {
                "id": stage_id,
                "label": stage.get("label", stage_id),
                "gate": _normalize_gate(stage.get("gate")),
            }
        )
    return normalized


def parse_skill_outputs(frontmatter: dict) -> list[OutputSpec]:
    """Extract and validate ``csip.outputs[]`` from frontmatter."""
    raw_outputs = frontmatter.get("csip", {}).get("outputs", []) or []
    parsed: list[OutputSpec] = []
    for entry in raw_outputs:
        try:
            parsed.append(OutputSpec.model_validate(entry))
        except ValidationError as exc:
            logger.warning("[csip-outputs] skipping invalid entry %r: %s", entry, exc)
    return parsed


def _normalize_gate(gate) -> dict | None:
    if gate is None:
        return None
    if isinstance(gate, str):
        return {"id": gate, "label": gate, "kind": GATE_KIND_DEFAULT}
    if isinstance(gate, dict) and "id" in gate:
        gate_id = gate["id"]
        kind = gate.get("kind") or GATE_KIND_DEFAULT
        if kind not in GATE_KINDS:
            logger.warning(
                "[csip-frontmatter] gate %s has unknown kind=%r — defaulting to %s",
                gate_id,
                kind,
                GATE_KIND_DEFAULT,
            )
            kind = GATE_KIND_DEFAULT
        return {
            "id": gate_id,
            "label": gate.get("label", gate_id),
            "kind": kind,
        }
    logger.warning("[csip-frontmatter] unrecognised gate shape: %r", gate)
    return None


def build_catalog(
    stages: list[dict],
    outputs: list[OutputSpec] | None = None,
) -> StageCatalog:
    stage_ids = {stage["id"] for stage in stages}
    cleaned: list[OutputSpec] = []
    for spec in outputs or ():
        if spec.stage is not None and spec.stage not in stage_ids:
            logger.warning(
                "[csip-outputs] output %r tags unknown stage=%r (declared: %s) "
                "— dropping stage tag, terminal-only enforcement",
                spec.name,
                spec.stage,
                sorted(stage_ids),
            )
            spec = spec.model_copy(update={"stage": None})
        cleaned.append(spec)

    stage_labels = {stage["id"]: stage["label"] for stage in stages}
    gate_labels = {
        stage["gate"]["id"]: stage["gate"]["label"]
        for stage in stages
        if stage["gate"] is not None
    }
    gate_kinds = {
        stage["gate"]["id"]: stage["gate"].get("kind", GATE_KIND_DEFAULT)
        for stage in stages
        if stage["gate"] is not None
    }
    stage_to_declared_gate = {
        stage["id"]: stage["gate"]["id"]
        for stage in stages
        if stage["gate"] is not None
    }
    return StageCatalog(
        stage_labels=stage_labels,
        gate_labels=gate_labels,
        gate_kinds=gate_kinds,
        stage_to_declared_gate=stage_to_declared_gate,
        outputs=tuple(cleaned),
        terminal_stage_id=stages[-1]["id"] if stages else None,
    )


__all__ = [
    "ALLOWED_STATUSES",
    "ALLOWED_USER_ACTIONS",
    "GATE_KINDS",
    "GATE_KIND_DEFAULT",
    "GATE_KIND_TO_MARKER",
    "GATE_STATUSES",
    "CSIPSection",
    "FrontmatterInvalidError",
    "GateObject",
    "OutputSpec",
    "SkillFrontmatter",
    "StageCatalog",
    "StageDecl",
    "build_catalog",
    "empty_catalog",
    "extract_body",
    "parse_frontmatter",
    "parse_frontmatter_strict",
    "parse_skill_outputs",
    "parse_skill_stages",
    "validate_skill_frontmatter",
]
