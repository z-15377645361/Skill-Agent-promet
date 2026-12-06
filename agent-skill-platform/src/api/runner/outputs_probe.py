"""Session-scoped probe of a skill's declared required outputs.

Resolves a session's skill manifest + workspace and reports which declared
``csip.outputs[]`` *required* deliverables are missing / empty / mis-encoded on
disk — the same scan the server-side outputs gate runs
(``stream_classify.demote_terminal_state_if_outputs_missing``), surfaced so the
``mcp__platform__check_outputs`` tool can let the model self-correct *before*
claiming completion.

Lives in ``api/runner`` (standard type-check mode, like ``batch``) so the
``sessions.get`` → loosely-typed ``dict`` boundary stays out of the strict-gated
MCP server module, which consumes the typed result here instead.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from .. import csip, sessions
from ..storage.scanner import collect_declared_outputs, required_issues
from .content_validators import default_content_validators


@dataclass(frozen=True)
class OutputsProbe:
    """Result of scanning a session's declared required outputs.

    - ``issues``: ``(basename, reason)`` for each required file that is
      missing / empty / invalid_utf8 (empty list = all present).
    - ``present``: basenames currently in ``output/`` (top level), so a caller
      can suggest renaming a mis-named file rather than regenerating.
    - ``required_names``: declared required basenames (for the all-clear message).
    - ``declared``: whether the skill declares any outputs at all.
    """

    issues: list[tuple[str, str]]
    present: list[str]
    required_names: list[str]
    declared: bool


def session_workspace(session_id: str) -> tuple[str, str] | None:
    """Resolve a session to ``(workspace_dir, skill_name)``, or ``None`` when the
    session metadata / workspace can't be resolved. Shared by
    :func:`probe_required_outputs` and the ``check_references`` MCP tool so the
    resolution + "unavailable" rule live in one place."""
    meta = sessions.get(session_id)
    if not meta:
        return None
    workspace = str(meta.get("workspace_dir") or "")
    if not workspace:
        return None
    return workspace, str(meta.get("skill_name") or "")


def probe_required_outputs(session_id: str) -> OutputsProbe | None:
    """Probe ``session_id``'s declared outputs against disk.

    Returns ``None`` when the session metadata / workspace can't be resolved.
    May raise if the skill manifest fails to load — the caller decides how to
    surface that.
    """
    resolved = session_workspace(session_id)
    if resolved is None:
        return None
    workspace, skill_name = resolved

    catalog = csip.load_catalog(skill_name, workspace)
    declared = list(catalog.outputs)
    collected = collect_declared_outputs(
        Path(workspace),
        declared,
        content_validators=default_content_validators(),
    )
    issues = required_issues(collected)
    out_dir = Path(workspace) / "output"
    present = (
        sorted(p.name for p in out_dir.iterdir() if p.is_file())
        if out_dir.is_dir()
        else []
    )
    required_names = [c.name for c in collected if c.required]
    return OutputsProbe(
        issues=issues,
        present=present,
        required_names=required_names,
        declared=bool(declared),
    )


def format_present_files_hint(present: list[str]) -> str:
    """Hint appended when a required output is missing but other files exist in
    ``output/``: tells the model to rename a mis-named file or actually write a
    never-saved one. Shared by the server-side retry nudge
    (``output_contract.build_outputs_retry_prompt``) and the ``check_outputs`` tool so the
    guidance can't drift between them. Empty string when nothing's present."""
    if not present:
        return ""
    files = "、".join(f"`{p}`" for p in present)
    return (
        f"\n\noutput/ 现有：{files}"
        "\n其中若有就是它（名字/路径写错）→Read 确认后 Write 成声明的确切文件名；"
        "没有→现在真正写出来。别拿内容不符的文件改名顶替。"
    )
