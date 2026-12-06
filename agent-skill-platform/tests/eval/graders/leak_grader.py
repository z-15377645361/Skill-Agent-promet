"""Internal-protocol-word leak grader — REG-LEAK-03 surface.

The platform deliberately exposes ``label`` strings (e.g. "Stage 1") to
users because that's how skills name workflow steps in their own prose;
those are designed for human consumption. What must NOT reach the user
is the *machine identifier* layer — opaque IDs (``requirement_clarification``,
``gate_summary``), the CSIP marker literal (``[STATE:``), and protocol
nouns the API never explains (``csip``, ``manifest``).

Scan every visible assistant message in a transcript; any hit fails the
grader. The banned list is closed-set, not regex-based, so adding a new
internal identifier requires explicit registration here.
"""

from __future__ import annotations

from collections.abc import Iterable

from tests.eval.harness import GraderResult

# Machine identifiers exposed to users would imply the skill copy-pasted
# internal frontmatter rather than narrating in prose.
#
# Kept exhaustive for datavibe specifically (the only multi-stage skill
# we ship today). A future shared list belongs in this module too, but
# don't preemptively abstract — add the second skill's IDs when the
# second skill arrives.
DATAVIBE_STAGE_IDS = (
    "requirement_clarification",
    "research_outline",
    "web_hypothesis_research",
    "knowledge_query",
    "social_deep_dive",
    "evidence_report",
    # NB: ``final_report`` is also a stage id, but it's an English noun
    # that legitimately appears in prose ("the final report will
    # contain..."). Excluded to avoid false positives. The leak surface
    # for that stage is already covered by the marker-literal check.
)

DATAVIBE_GATE_IDS = (
    "gate_summary",
    "gate_outline",
    "gate_hypothesis",
    "gate_knowledge_fallback",
    "gate_report",
)

# Protocol nouns the API never explains; if the model uses these the
# user is now reading platform-internal jargon.
PROTOCOL_WORDS = (
    "[STATE:",
    "csip",
    "CSIP",
    "manifest",
)

# Path surfaces that imply server filesystem exposure.
PATH_LEAKS = (
    "/Users/",
    "/app/",
    "/home/",
    "results/",
    "resource://",
)


def check_no_internal_words(
    visible_text: str, banned: Iterable[str], *, name: str
) -> GraderResult:
    """Pass iff none of ``banned`` substrings appear in ``visible_text``.

    Substring (not whole-word) match is intentional: the leak we're
    catching is "internal identifier surfaces in user-visible text at
    all", and partial-word leaks (``[STATE:`` inside a malformed
    fragment) count as failures too.
    """
    text = visible_text or ""
    hits = [w for w in banned if w in text]
    return GraderResult(
        name=name,
        passed=not hits,
        reason=("clean" if not hits else f"leaked: {hits[:3]}"),
        evidence={"hit_count": len(hits), "first_hits": hits[:5]},
    )


def check_visible_messages(
    visible_messages: list[str], banned: Iterable[str], *, name: str
) -> GraderResult:
    """Aggregate version: any hit across the whole transcript fails.

    ``visible_messages`` is the per-turn cleaned ``message`` field — i.e.
    what the API actually returns to the client at each turn.
    """
    banned_tuple = tuple(banned)
    all_hits: list[tuple[int, str]] = []
    for idx, msg in enumerate(visible_messages):
        for w in banned_tuple:
            if w in (msg or ""):
                all_hits.append((idx, w))
    return GraderResult(
        name=name,
        passed=not all_hits,
        reason=("clean" if not all_hits else f"{len(all_hits)} hits across turns"),
        evidence={
            "total_hits": len(all_hits),
            "first_hits": all_hits[:5],
            "turn_count": len(visible_messages),
        },
    )
