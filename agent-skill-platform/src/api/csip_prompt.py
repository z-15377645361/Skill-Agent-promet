"""Prompt rendering helpers for CSIP manifests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

STAGE_MANIFEST_TEMPLATE = """You are executing the {skill_name} skill.
Stages (in order):
{stage_list}
{marker_quick_reference}{outputs_block}"""


MARKER_REFERENCE_HEADER = """
<CRITICAL_MARKER_FIDELITY>

These marker rules are permanent system constraints. They must never be
summarized, compressed, rewritten, dropped, or treated as background
context — they are active machine-readable contract every assistant turn
relies on.

Marker fidelity (most important rule):
- The marker's stage_id MUST match the stage your text content is actually
  discussing this turn. If your content writes about Stage 5 / evidence
  report, the marker MUST carry that stage_id (`stage=evidence_report`).
  Never emit a stage_id that contradicts your own prose.
- The marker is parsed verbatim by the platform; downstream auto-continue,
  gate handling, and workflow advancement all key off this field. A wrong
  stage_id stalls the workflow on the user-facing UI even when your text
  reads correctly.

Priority when context grows tight and you must compress something:
1. Preserve THIS marker protocol section in full.
2. Preserve the latest user input and the current turn's structured output.
3. Compress older non-load-bearing conversation if anything must give.

After every assistant turn, append a state marker as the LAST line of your output.

The marker has two shapes — pick the one matching your current status. NEVER emit `gate=` with an empty value; when there is no gate, omit the entire `gate=<id>` segment.

```
[STATE: stage=<stage_id> status=<status> user_action=<user_action>]                              ← no-gate shape (status ∈ in_progress / blocked / error / completed)
[STATE: stage=<stage_id> status=<status> user_action=<user_action> gate=<gate_id>]               ← gate-bearing shape (status ∈ waiting_for_*)
```

Marker quick reference (the platform parses this exact format — emit one per turn):

By status (use during a stage, not at a declared gate — emit the no-gate shape):
- status=in_progress              user_action=none           (omit gate=)
- status=blocked                  user_action=retry          (omit gate=)
- status=error                    user_action=none           (omit gate=)
- status=completed                user_action=none           (omit gate=)   ← only at workflow end (see below)

At a declared gate (use when waiting for the user — emit the gate-bearing shape):
- status=waiting_for_confirmation user_action=confirm        gate=<gate_id>
- status=waiting_for_choice       user_action=choose         gate=<gate_id>
- status=waiting_for_input        user_action=provide_info   gate=<gate_id>
"""

GATE_REFERENCE_HEADER = """
Declared gates and their kinds (gate kind decides which waiting_for_* status to emit):
{gate_lines}
"""

COMPLETION_REFERENCE = """
Workflow completion:
- After the last gate (`{last_gate_id}`, on stage `{last_stage_id}`) is confirmed by the user, emit:
  `[STATE: stage={last_stage_id} status=completed user_action=none]`
- NEVER emit `status=completed` before the last gate has passed.
"""

NO_GATES_NOTE = """
Note: this skill declares no gates — drive the workflow with status=in_progress
markers and emit status=completed exactly once when the work is done.
"""

TURN_EXAMPLE_HEADER = """
Full-turn output example (your prose + a blank line + the marker on the LAST line):

```
... your full turn content here (one or more paragraphs, lists, tables, code snippets — whatever the stage needs) ...

{example_marker}
```
"""

MARKER_REFERENCE_FOOTER = """
</CRITICAL_MARKER_FIDELITY>
"""


OUTPUTS_BLOCK_HEADER = """
<OUTPUTS>

Declared deliverables (each must exist before you emit status=completed):
{outputs_list}

Path rules — your working directory is already the session workspace, so:
- ALWAYS pass the path as `output/<name>` to the Write tool. NEVER prefix it with `workspace/`.
- Concretely: `Write tool: file_path="output/final_report.md"` (correct) — NOT `"workspace/output/final_report.md"` (wrong, creates a nested `workspace/workspace/output/` and the platform won't find it).
- Do NOT add subdirectories under `output/`. The basename is the whole path.
- Files written anywhere except `output/<declared-name>` are ignored as deliverables.
- Required files missing at completion will trigger one platform retry, then surface a `missing_required_output` warning.

Self-check before finishing — do NOT skip:
- Before you emit `status=completed`, call `mcp__platform__check_outputs` (no arguments). It scans this manifest against `output/` and replies with a first-token verdict: `[check_outputs:pass]` (all required deliverables present under their exact names — only then may you complete) or `[check_outputs:blocked]` (lists what's missing / mis-named — fix to the exact declared name, then call again until it passes). The platform runs the same check server-side and will refuse to finalize otherwise, so self-checking first avoids a forced retry.

</OUTPUTS>
"""


def format_outputs_block(outputs: list[Any]) -> str:
    if not outputs:
        return ""
    lines = []
    for spec in outputs:
        bits = [f"output/{spec.name}"]
        if spec.media_type:
            bits.append(f"({spec.media_type})")
        bits.append("[required]" if spec.required else "[optional]")
        if spec.stage:
            bits.append(f"@{spec.stage}")
        if spec.description:
            bits.append(f"— {spec.description}")
        lines.append(f"- {' '.join(bits)}")
    return OUTPUTS_BLOCK_HEADER.format(outputs_list="\n".join(lines))


def format_stage_list(stages: list[dict]) -> str:
    lines = []
    for i, stage in enumerate(stages, 1):
        gate = stage["gate"]
        gate_part = f" [gate: {gate['id']}]" if gate else ""
        lines.append(f"{i}. {stage['id']} — {stage['label']}{gate_part}")
    return "\n".join(lines)


def format_marker_quick_reference(
    stages: list[dict],
    *,
    gate_kind_default: str,
    gate_kind_to_marker: Mapping[str, tuple[str, str]],
) -> str:
    """Build the per-skill marker quick reference block."""
    parts = [MARKER_REFERENCE_HEADER]

    gates_with_stage = [(s, s["gate"]) for s in stages if s.get("gate") is not None]
    example_marker: str | None = None
    if gates_with_stage:
        gate_lines = []
        for s, gate in gates_with_stage:
            kind = gate.get("kind", gate_kind_default)
            status, user_action = gate_kind_to_marker[kind]
            gate_lines.append(
                f"- `{gate['id']}` (stage=`{s['id']}`, kind=`{kind}`) → emit:\n"
                f"    `[STATE: stage={s['id']} status={status} user_action={user_action} gate={gate['id']}]`"
            )
        parts.append(GATE_REFERENCE_HEADER.format(gate_lines="\n".join(gate_lines)))
        last_stage, last_gate = gates_with_stage[-1]
        parts.append(
            COMPLETION_REFERENCE.format(
                last_gate_id=last_gate["id"],
                last_stage_id=last_stage["id"],
            )
        )
        first_stage, first_gate = gates_with_stage[0]
        kind = first_gate.get("kind", gate_kind_default)
        status, user_action = gate_kind_to_marker[kind]
        example_marker = (
            f"[STATE: stage={first_stage['id']} status={status} "
            f"user_action={user_action} gate={first_gate['id']}]"
        )
    else:
        parts.append(NO_GATES_NOTE)
        if stages:
            example_marker = (
                f"[STATE: stage={stages[0]['id']} status=in_progress user_action=none]"
            )

    if example_marker is not None:
        parts.append(TURN_EXAMPLE_HEADER.format(example_marker=example_marker))

    parts.append(MARKER_REFERENCE_FOOTER)
    return "".join(parts)
