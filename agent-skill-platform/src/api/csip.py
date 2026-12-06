"""CSIP prompt construction and SKILL.md loading.

Frontmatter schema, parsing, and catalog construction live in
``api.csip_frontmatter``. This module keeps the runtime-facing prompt
construction interface and re-exports the frontmatter names for compatibility.
"""

from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from _logging import get_logger
from api import csip_prompt
from api.csip_frontmatter import (
    _FRONTMATTER_RE,
    ALLOWED_STATUSES,
    ALLOWED_USER_ACTIONS,
    GATE_KIND_DEFAULT,
    GATE_KIND_TO_MARKER,
    GATE_KINDS,
    GATE_STATUSES,
    CSIPSection,
    FrontmatterInvalidError,
    GateObject,
    OutputSpec,
    SkillFrontmatter,
    StageCatalog,
    StageDecl,
    build_catalog,
    parse_skill_outputs,
    parse_skill_stages,
    validate_skill_frontmatter,
)
from api.csip_frontmatter import (
    empty_catalog as _empty_catalog,
)
from api.csip_frontmatter import (
    extract_body as _extract_body,
)
from api.csip_frontmatter import (
    parse_frontmatter as _parse_frontmatter,
)
from api.csip_frontmatter import (
    parse_frontmatter_strict as _parse_frontmatter_strict,
)

logger = get_logger(__name__)


# ---------------------------------------------------------------------------
# Errors surfaced to the runner / route layers
# ---------------------------------------------------------------------------


class SkillNotInstalledError(Exception):
    """Raised when a skill's SKILL.md is absent from the per-session
    workspace.

    Symptoms: the runner provisioned ``results/<sid>/workspace`` but the
    skill files (``.claude/skills/<skill>/SKILL.md``) didn't land there.
    Usually a deploy / workspace-layout bug (e.g. the GNU vs BSD ``cp``
    trailing-slash bug that caused this class to be introduced).

    ``str()`` returns a static generic message so callers that forward it
    to client-visible error channels (``_publish_terminal_error``, FastAPI
    500 response) cannot leak the internal skill name. The skill name is
    preserved on ``skill_name`` for server-side logging only; the
    underlying ``SKILL.md missing at <path>`` warning emitted inside
    ``_load_skill`` already gives ops the actionable detail.
    """

    user_message = "Session bootstrap failed"

    def __init__(self, skill_name: str):
        self.skill_name = skill_name
        super().__init__(self.user_message)


# ---------------------------------------------------------------------------
# Prompt construction
# ---------------------------------------------------------------------------

_STAGE_MANIFEST_TEMPLATE = csip_prompt.STAGE_MANIFEST_TEMPLATE
_MARKER_REFERENCE_HEADER = csip_prompt.MARKER_REFERENCE_HEADER
_MARKER_REFERENCE_FOOTER = csip_prompt.MARKER_REFERENCE_FOOTER
_OUTPUTS_BLOCK_HEADER = csip_prompt.OUTPUTS_BLOCK_HEADER


def _format_outputs_block(outputs: list[OutputSpec]) -> str:
    return csip_prompt.format_outputs_block(outputs)


def _format_stage_list(stages: list[dict]) -> str:
    return csip_prompt.format_stage_list(stages)


def _format_marker_quick_reference(stages: list[dict]) -> str:
    return csip_prompt.format_marker_quick_reference(
        stages,
        gate_kind_default=GATE_KIND_DEFAULT,
        gate_kind_to_marker=GATE_KIND_TO_MARKER,
    )


@dataclass
class SkillPrompt:
    """Output of prompt construction: text to send + label catalog for response shaping.

    ``raw_content`` is the full ``SKILL.md`` file (empty when the manifest
    is missing) — surfaced so callers can hand it to
    ``security.register_skill_content`` for per-session output scrubbing.
    """

    prompt: str
    catalog: StageCatalog
    raw_content: str = ""


def read_skill_upgrade_meta(
    skill_name: str,
    project_cwd: str | Path,
) -> tuple[int | None, str | None, str | None]:
    """Read ``(version, upgrade_note, handoff_prompt)`` from a project's SKILL.md.

    Reads from the generated project tree (``<project_cwd>/.claude/skills/<skill>/``),
    not a session workspace — this is queried out-of-band (no session) by the
    project-meta endpoint. Lenient: any missing file / unparseable frontmatter /
    absent field returns ``None`` in that slot rather than raising, so a skill
    that never opted into upgrade metadata simply reports no version.
    """
    skill_path = Path(project_cwd) / ".claude" / "skills" / skill_name / "SKILL.md"
    if not skill_path.is_file():
        return (None, None, None)
    try:
        frontmatter = _parse_frontmatter(skill_path.read_text(encoding="utf-8"))
        fm = SkillFrontmatter.model_validate(frontmatter)
    except (OSError, ValidationError):
        return (None, None, None)
    return (fm.version, fm.upgrade_note, fm.handoff_prompt)


def _load_skill(
    skill_name: str,
    workspace_dir: str,
) -> tuple[str, list[dict], list[OutputSpec]] | None:
    """Read SKILL.md and parse stages / outputs from its frontmatter.

    Returns ``None`` when the file itself is missing (let caller decide
    whether to soft-fall or raise). Raises :class:`FrontmatterInvalidError`
    when frontmatter delimiters are present but the content fails YAML
    parse or :class:`SkillFrontmatter` schema validation — the platform
    refuses to drive a skill whose declared CSIP block is broken, since
    silent fall-back to ``unstructured`` masks the failure (no marker /
    no outputs / no stage labels).
    """
    skill_path = Path(workspace_dir) / ".claude" / "skills" / skill_name / "SKILL.md"
    if not skill_path.exists():
        logger.warning("[skill-missing] SKILL.md missing at %s", skill_path)
        return None
    try:
        content = skill_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        logger.error(
            "[skill-read-failed] %s: unable to read SKILL.md at %s: %s",
            skill_name,
            skill_path,
            exc,
        )
        raise FrontmatterInvalidError(skill_name, "skill file read failed") from exc
    frontmatter = _parse_frontmatter_strict(content, skill_name)
    if frontmatter is None:
        # No frontmatter delimiters — legitimate skill without CSIP block.
        return content, [], []
    try:
        SkillFrontmatter.model_validate(frontmatter)
    except ValidationError as exc:
        logger.error(
            "[skill-invalid-frontmatter] %s: schema failed with %d error(s)",
            skill_name,
            len(exc.errors()),
        )
        raise FrontmatterInvalidError(skill_name, "schema validation failed") from exc
    stages = parse_skill_stages(frontmatter)
    outputs = parse_skill_outputs(frontmatter)
    return content, stages, outputs


def build_skill_prompt(
    skill_name: str,
    topic: str,
    workspace_dir: str,
    *,
    session_id: str | None = None,
) -> SkillPrompt:
    """Read SKILL.md from workspace, build manifest-prefixed prompt + label catalog.

    Three branches:

    - **SKILL.md missing** → raise :class:`SkillNotInstalledError`. Used to
      soft-fall back to ``"Use the {skill_name} skill to: {topic}"``, which
      leaked the skill name to the model (and via it to the user as
      "<X> 技能不可用") *and* silently bypassed the skill's stages/gates.
      Fail-loud here is correct: the SDK has no skill to execute, so any
      response is by definition wrong.
    - **SKILL.md present, no ``csip.stages[]``** → unstructured / single-shot
      skill. Returns ``topic`` unchanged (no ``"Use the {skill_name}"``
      wrapper, no manifest) — the skill name buys nothing in this branch
      and only opens a leak surface if the SDK falls through.
    - **SKILL.md present with stages** → full manifest-prefixed prompt; the
      skill name in the manifest is functional (the model is *executing*
      the skill, not narrating about its availability).

    The outputs manifest is injected into the prompt header for the
    structured branch so the LLM sees the declared deliverables alongside
    the stage list.
    """
    try:
        loaded = _load_skill(skill_name, workspace_dir)
    except FrontmatterInvalidError as exc:
        # Hard gate at session start: invalid CSIP frontmatter must not
        # silently degrade to unstructured. Surface as the existing
        # user-safe SkillNotInstalledError (specific reason stays in the
        # ``[skill-invalid-frontmatter]`` log line raised inside _load_skill).
        logger.error(
            "[skill-frontmatter-gate] refusing session start for skill=%s: %s",
            skill_name,
            exc.reason,
        )
        raise SkillNotInstalledError(skill_name) from exc
    if loaded is None:
        raise SkillNotInstalledError(skill_name)
    content, stages, outputs = loaded
    if not stages:
        return SkillPrompt(
            prompt=topic,
            catalog=_empty_catalog(),
            raw_content=content,
        )

    manifest = _STAGE_MANIFEST_TEMPLATE.format(
        skill_name=skill_name,
        stage_list=_format_stage_list(stages),
        marker_quick_reference=_format_marker_quick_reference(stages),
        outputs_block=_format_outputs_block(outputs),
    )
    body = _extract_body(content)
    # Plant the per-session canary tripwire at the top of the skill body so a
    # verbatim dump of the skill content carries it out (see security/canary.py).
    from security.canary import embed_canary

    body = embed_canary(body, session_id or "-")
    prompt = f"{manifest}\n\n{body}\n\nUse the {skill_name} skill to: {topic}"
    return SkillPrompt(
        prompt=prompt,
        catalog=build_catalog(stages, outputs),
        raw_content=content,
    )


def read_skill_raw(skill_name: str, workspace_dir: str) -> str:
    """Return the raw ``SKILL.md`` content for ``skill_name`` (empty
    string when the file is missing).

    Used by the continued-chat producer to refresh the per-session skill
    fingerprint without rebuilding the full prompt+catalog (which is only
    needed on the first turn).
    """
    skill_path = Path(workspace_dir) / ".claude" / "skills" / skill_name / "SKILL.md"
    if not skill_path.exists():
        return ""
    return skill_path.read_text(encoding="utf-8")


def load_catalog(skill_name: str, workspace_dir: str) -> StageCatalog:
    """Rebuild the label catalog (and outputs manifest) without constructing
    a full prompt.

    Used by chat() — the stage manifest text is only injected on the first
    turn (start); continued turns inherit it via SDK resume but still need
    the catalog to translate marker ids back into labels and to drive
    manifest-based output collection at turn-done.

    Continued-chat path stays fail-soft on invalid frontmatter: by this
    point the session is already running, so the only realistic invalidation
    mode is a mid-flight SKILL.md edit. Soft-fall to an empty catalog —
    the marker parser already handles "no catalog" by falling back to id
    strings, matching the existing missing-file behavior.
    """
    try:
        loaded = _load_skill(skill_name, workspace_dir)
    except FrontmatterInvalidError as exc:
        logger.warning(
            "[skill-frontmatter-degrade] continued-chat sees invalid "
            "frontmatter for skill=%s (%s); empty catalog",
            skill_name,
            exc.reason,
        )
        return _empty_catalog()
    if loaded is None:
        return _empty_catalog()
    _, stages, outputs = loaded
    if not stages:
        return _empty_catalog()
    return build_catalog(stages, outputs)


# ---------------------------------------------------------------------------
# Agent options — moved to ``api.sdk_options``
# ---------------------------------------------------------------------------
#
# ``build_options`` previously lived here, but it's an SDK transport
# concern (``ClaudeAgentOptions`` factory), not CSIP grammar. Re-exported
# from ``api.sdk_options`` so existing callers (`csip.build_options(...)`)
# keep working; new code should import from ``api.sdk_options``.

from .sdk_options import build_options  # noqa: E402  (back-compat re-export)

__all__ = [
    "ALLOWED_STATUSES",
    "ALLOWED_USER_ACTIONS",
    "GATE_KINDS",
    "GATE_KIND_DEFAULT",
    "GATE_KIND_TO_MARKER",
    "GATE_STATUSES",
    "_FRONTMATTER_RE",
    "_MARKER_REFERENCE_FOOTER",
    "_MARKER_REFERENCE_HEADER",
    "_OUTPUTS_BLOCK_HEADER",
    "CSIPSection",
    "FrontmatterInvalidError",
    "GateObject",
    "OutputSpec",
    "SkillFrontmatter",
    "SkillNotInstalledError",
    "SkillPrompt",
    "StageCatalog",
    "StageDecl",
    "_empty_catalog",
    "_extract_body",
    "_format_marker_quick_reference",
    "_parse_frontmatter",
    "_parse_frontmatter_strict",
    "build_catalog",
    "build_options",
    "build_skill_prompt",
    "load_catalog",
    "parse_skill_outputs",
    "parse_skill_stages",
    "read_skill_raw",
    "read_skill_upgrade_meta",
    "validate_skill_frontmatter",
]
