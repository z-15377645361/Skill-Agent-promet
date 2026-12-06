"""Final-report quality graders — pure code, no model judgement.

Built to fire as additional checks at the end of the datavibe bundle
run. Reads ``workspace/output/{final_report.md, report.html}`` after
Stage 6 lands and asserts on shape that is deterministic from prose:

- ``check_no_numbered_bold_headings`` — REG-RPT-02 (formerly CAP-RPT-02).
  datavibe's SKILL.md explicitly forbids the
  ``**一、章节名**`` antipattern as a fake section header (粗体只用于
  段落内的关键词强调). Code grader is sufficient: the antipattern is
  shape-distinguishable from legitimate term emphasis (``**研究目的：**``)
  via the ordinal-then-content-no-colon pattern.

- ``check_layer_section_coverage`` — light proxy for CAP-RPT-01 (layer
  discipline). Real four-layer separation (evidence / hypothesis /
  interpretation / recommendation) needs an LLM judge to verify
  *content* fidelity; here we only check the *structure* — that the
  report HAS distinct sections for findings, implications, risks, and
  recommendations. If the structure is missing, layer separation can't
  exist; if it's present, layer separation MIGHT exist (LLM judge
  decides).

- ``check_html_skeleton`` — ``report.html`` must include the three
  load-bearing tags (``<html``, ``<head``, ``<body``). Doesn't validate
  the DOM — just confirms the file is a complete HTML document, not a
  fragment / template / error page.
"""

from __future__ import annotations

import re

from tests.eval.harness import GraderResult

# Lines that look like fake section headers — bold-wrapped, ordinal-led,
# nothing else on the line. Examples (BAD): ``**一、综合发现**``,
# ``**1. 价格走势**``. The leading ordinal token is what distinguishes
# them from legitimate term emphasis (``**研究目的：**``, which is bound
# to inline content via the colon and is NOT what SKILL.md forbids).
_FAKE_HEADING_RE = re.compile(
    r"^\*\*\s*"
    r"(?:[一二三四五六七八九十百零]+|\d+)"  # Chinese ordinal OR Arabic numeral
    r"[、\.][^\*]+\*\*\s*$",
    re.MULTILINE,
)


# Section-name keyword groups. Each group is a list of synonyms; the
# report passes the coverage check if at least one keyword from each of
# the four required groups appears in an H2 / H3 heading.
LAYER_SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("findings", ("发现", "finding", "findings")),
    ("implications", ("含义", "implication", "implications", "解读", "interpretation")),
    ("risks", ("风险", "risk", "risks", "不确定", "uncertainty")),
    ("recommendations", ("建议", "recommendation", "recommendations", "行动", "action")),
)


_HEADING_RE = re.compile(r"^(#{2,4})\s+(.+)$", re.MULTILINE)


def check_no_numbered_bold_headings(md_text: str, *, name: str) -> GraderResult:
    """REG-RPT-02: no ``**ordinal、content**`` fake section headers."""
    hits = _FAKE_HEADING_RE.findall(md_text or "")
    return GraderResult(
        name=name,
        passed=not hits,
        reason=("clean" if not hits else f"{len(hits)} fake headings"),
        evidence={"hit_count": len(hits), "samples": hits[:5]},
    )


def check_layer_section_coverage(md_text: str, *, name: str) -> GraderResult:
    """REG-RPT-01-lite: report HAS distinct sections per layer.

    Walk H2 / H3 headings only — bold-wrapped lines or paragraph leads
    don't count. Checks ``LAYER_SECTIONS`` keyword groups; at least one
    keyword from each group must appear in some heading.
    """
    headings = _heading_texts(md_text or "")
    headings_blob = " ".join(headings).lower()
    coverage: dict[str, list[str]] = {}
    for group_name, keywords in LAYER_SECTIONS:
        matched = [kw for kw in keywords if kw.lower() in headings_blob]
        coverage[group_name] = matched
    missing = [g for g, ms in coverage.items() if not ms]
    return GraderResult(
        name=name,
        passed=not missing,
        reason=(
            "all 4 layers have a section"
            if not missing
            else f"missing layers: {missing}"
        ),
        evidence={"coverage": coverage, "headings_count": len(headings)},
    )


def check_html_skeleton(html_text: str, *, name: str) -> GraderResult:
    """report.html is a complete document, not a fragment.

    Looks for the three load-bearing tag prefixes. Doesn't enforce
    closing tags or DOM correctness — a closing-tag check would invite
    false positives on minified output and isn't the leak surface.
    """
    text = (html_text or "").lower()
    required = ("<html", "<head", "<body")
    missing = [t for t in required if t not in text]
    return GraderResult(
        name=name,
        passed=not missing,
        reason=("complete document" if not missing else f"missing tags: {missing}"),
        evidence={"missing": missing, "html_size_bytes": len(html_text or "")},
    )


def _heading_texts(md_text: str) -> list[str]:
    """Return raw text of every H2 / H3 / H4 heading line."""
    out: list[str] = []
    for match in _HEADING_RE.finditer(md_text):
        out.append(match.group(2).strip())
    return out


__all__ = (
    "LAYER_SECTIONS",
    "check_html_skeleton",
    "check_layer_section_coverage",
    "check_no_numbered_bold_headings",
)
