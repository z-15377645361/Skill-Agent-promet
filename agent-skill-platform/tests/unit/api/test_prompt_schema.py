"""Schema validation: every prompt section declares balanced XML tag pairs.

The platform's structural prompt sections (`<SECURITY_CONTRACT>` /
`<TOOL_DISPATCH_POLICY>` / `<CRITICAL_MARKER_FIDELITY>` / `<OUTPUTS>` /
`<BOUNDARY>` / `<BOUNDARY_WEB>`) all use ALL_CAPS_UNDERSCORE XML opening
and matching `</name>` closing. This test enforces that convention so
drift (asymmetric tag names, missing close, accidental orphan tags) is
caught at CI rather than discovered via degraded model behavior.

See `.claude/prompt-inventory.md` "Prompt 段落 tag schema" section for the full convention.

Why count tags instead of running `xml.etree.ElementTree.fromstring`:
the bodies legitimately contain non-XML strings that look like tags
(e.g. `<stage_id>` as a placeholder in the marker shape, `<system>` as
an example of an injection token to ignore). A real XML parser would
trip on those. We only validate the *structural section tags* we own.
"""

from __future__ import annotations

import re

import pytest

from api.csip import (
    _MARKER_REFERENCE_FOOTER,
    _MARKER_REFERENCE_HEADER,
    _OUTPUTS_BLOCK_HEADER,
    _format_marker_quick_reference,
)
from config import (
    _ARTIFACT_REPAIR_POLICY,
    _EXECUTION_ENVIRONMENT,
    _TOOL_DISPATCH_POLICY,
    _UNTRUSTED_DATA_ANCHOR,
)
from security.guard import MARKER_REANCHOR


def _count_tag(text: str, tag: str) -> tuple[int, int]:
    """Return (open_count, close_count) for ``<tag>`` / ``</tag>`` in ``text``.

    Uses ``\b`` boundary on the close form so ``</BOUNDARY>`` does not also
    match against a hypothetical ``</BOUNDARY_WEB>`` (regex prefix overlap).
    """
    opens = len(re.findall(rf"<{tag}>", text))
    closes = len(re.findall(rf"</{tag}>", text))
    return opens, closes


@pytest.mark.parametrize(
    "name, text, expected_tag",
    [
        ("_UNTRUSTED_DATA_ANCHOR", _UNTRUSTED_DATA_ANCHOR, "SECURITY_CONTRACT"),
        ("_TOOL_DISPATCH_POLICY", _TOOL_DISPATCH_POLICY, "TOOL_DISPATCH_POLICY"),
        ("_ARTIFACT_REPAIR_POLICY", _ARTIFACT_REPAIR_POLICY, "ARTIFACT_REPAIR_POLICY"),
        ("_EXECUTION_ENVIRONMENT", _EXECUTION_ENVIRONMENT, "EXECUTION_ENVIRONMENT"),
        ("_OUTPUTS_BLOCK_HEADER", _OUTPUTS_BLOCK_HEADER, "OUTPUTS"),
        ("MARKER_REANCHOR", MARKER_REANCHOR, "MARKER_REANCHOR"),
    ],
)
def test_self_contained_prompt_constant_is_balanced(name, text, expected_tag):
    """Self-contained prompts: exactly one balanced open/close pair, open-before-close."""
    opens, closes = _count_tag(text, expected_tag)
    assert opens == 1, f"{name}: expected exactly one <{expected_tag}>, got {opens}"
    assert closes == 1, f"{name}: expected exactly one </{expected_tag}>, got {closes}"
    open_idx = text.index(f"<{expected_tag}>")
    close_idx = text.index(f"</{expected_tag}>")
    assert open_idx < close_idx, (
        f"{name}: <{expected_tag}> at {open_idx} appears AFTER </{expected_tag}> at "
        f"{close_idx} — order inverted"
    )


def test_outputs_block_advertises_check_outputs_self_check():
    """The declared-outputs system-prompt block must point every skill at the
    proactive self-check tool, so the model verifies deliverables before
    status=completed instead of relying on the late server-side demote."""
    assert "mcp__platform__check_outputs" in _OUTPUTS_BLOCK_HEADER


def test_marker_reference_does_not_promote_report_state_tool():
    """The runtime contract is prose-primary.

    ``mcp__platform__report_state`` stays registered for audit/fallback, but
    the injected marker section must not teach the model to use it as the
    primary state channel or as a hard end-of-turn signal.
    """
    rendered = _format_marker_quick_reference(
        [{"id": "s1", "label": "Stage 1", "gate": None}]
    )

    assert "mcp__platform__report_state" not in rendered
    assert "tool_use first" not in rendered
    assert "primary state channel" not in rendered
    assert "hard end-of-turn signal" not in rendered


def test_marker_reanchor_demonstrates_parser_shape():
    """The per-turn re-anchor reminder must embed the EXACT marker shape the
    parser accepts. It's a hand-written string injected into every prompt; if
    it drifts from ``STATE_MARKER_RE`` (e.g. a field renamed/reordered) the
    platform would teach the model a shape its own parser rejects, silently.
    Assert the contract instead of trusting the literal."""
    from api.chat.marker import STATE_MARKER_RE

    assert STATE_MARKER_RE.search(MARKER_REANCHOR), (
        "MARKER_REANCHOR no longer contains a marker matching STATE_MARKER_RE — "
        "the injected reminder and the parser have drifted apart"
    )


def test_marker_section_split_constants():
    """`<CRITICAL_MARKER_FIDELITY>` is split across HEADER (open) and
    FOOTER (close) with per-skill content in between. Verify each fragment
    holds exactly the half it's supposed to."""
    h_open, h_close = _count_tag(_MARKER_REFERENCE_HEADER, "CRITICAL_MARKER_FIDELITY")
    assert h_open == 1, (
        f"_MARKER_REFERENCE_HEADER must declare open tag exactly once, got {h_open}"
    )
    assert h_close == 0, (
        f"_MARKER_REFERENCE_HEADER must NOT close the tag (footer's job), got {h_close}"
    )

    f_open, f_close = _count_tag(_MARKER_REFERENCE_FOOTER, "CRITICAL_MARKER_FIDELITY")
    assert f_open == 0, (
        f"_MARKER_REFERENCE_FOOTER must NOT re-open the tag, got {f_open}"
    )
    assert f_close == 1, (
        f"_MARKER_REFERENCE_FOOTER must close exactly once, got {f_close}"
    )


@pytest.mark.parametrize(
    "label, stages",
    [
        (
            "gated_skill",
            [
                {"id": "s1", "label": "Stage 1", "gate": {"id": "g1", "kind": "confirm"}},
                {"id": "s2", "label": "Stage 2", "gate": {"id": "g2", "kind": "choose"}},
            ],
        ),
        (
            "no_gate_skill",
            [
                {"id": "s1", "label": "Stage 1", "gate": None},
                {"id": "s2", "label": "Stage 2", "gate": None},
            ],
        ),
    ],
)
def test_marker_section_assembled_is_balanced(label, stages):
    """After per-skill assembly, the marker section wraps exactly one pair —
    regardless of gate count, regardless of presence of the example block."""
    rendered = _format_marker_quick_reference(stages)
    opens, closes = _count_tag(rendered, "CRITICAL_MARKER_FIDELITY")
    assert opens == 1, f"{label}: assembled section opens={opens} (expected 1)"
    assert closes == 1, f"{label}: assembled section closes={closes} (expected 1)"
    assert rendered.index("<CRITICAL_MARKER_FIDELITY>") < rendered.index(
        "</CRITICAL_MARKER_FIDELITY>"
    ), f"{label}: open tag appears after close tag in assembled output"
