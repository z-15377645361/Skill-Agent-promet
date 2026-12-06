"""Unit tests for the marker-health audit aggregation (scripts/marker_health.py).

Covers the pure core (line parse + bucket folding + rate semantics) against
the real STATE_SOURCE line format. The CLI / glob / printing is not tested —
it's a thin shell over these functions.
"""

import importlib.util
import sys
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "marker_health",
    Path(__file__).resolve().parents[2] / "scripts" / "marker_health.py",
)
assert _SPEC is not None and _SPEC.loader is not None
marker_health = importlib.util.module_from_spec(_SPEC)
# Register before exec so dataclass field resolution can find the module.
sys.modules["marker_health"] = marker_health
_SPEC.loader.exec_module(marker_health)

parse_state_source_line = marker_health.parse_state_source_line
aggregate = marker_health.aggregate


# A real line copied from logs/agent_audit.log (fields verified against
# turn.py STATE_SOURCE emit).
_REAL_LINE = (
    "2026-05-29T21:09:10 STATE_SOURCE source=prose "
    "status=waiting_for_confirmation retry=False tool_reason=no_marker "
    "prose_also=true tool_call_count=0 session=79a9e82f "
    "skill=datavibe-research-orchestrator project=datavibe_v2 upstream=- "
    "stage=research_outline gate=gate_summary turn_num=1 model=- stream=1"
)


def test_parse_extracts_fields_and_date():
    row = parse_state_source_line(_REAL_LINE)
    assert row is not None
    assert row["source"] == "prose"
    assert row["retry"] == "False"
    assert row["skill"] == "datavibe-research-orchestrator"
    assert row["project"] == "datavibe_v2"
    assert row["upstream"] == "-"
    assert row["_date"] == "2026-05-29"


def test_parse_ignores_non_state_source_lines():
    assert parse_state_source_line("2026-05-29T10:00:00 STATE_TOOL_INVOKED foo=1") is None
    assert parse_state_source_line("random line") is None


def _row(source, retry, prose_also="false", **extra):
    return {"source": source, "retry": retry, "prose_also": prose_also, **extra}


def test_first_shot_is_no_retry_and_committed():
    rows = [_row("prose", "False")]
    b = aggregate(rows)["ALL"]
    assert b.first_shot == 1
    assert b.first_shot_rate == 1.0
    assert b.retry_rate == 0.0
    assert b.unrecoverable_rate == 0.0


def test_retry_recovered_is_not_first_shot():
    # retry fired but prose recovered → counts as retried, not first_shot.
    rows = [_row("prose", "True")]
    b = aggregate(rows)["ALL"]
    assert b.first_shot == 0
    assert b.retried == 1
    assert b.unrecoverable == 0


def test_source_none_is_unrecoverable():
    rows = [_row("none", "True")]
    b = aggregate(rows)["ALL"]
    assert b.unrecoverable == 1
    assert b.unrecoverable_rate == 1.0
    assert b.first_shot == 0


def test_mixed_distribution_rates():
    rows = [
        _row("prose", "False"),       # first shot
        _row("prose", "False"),       # first shot
        _row("tool_use", "True"),     # retried, recovered via tool
        _row("none", "True"),         # unrecoverable
    ]
    b = aggregate(rows)["ALL"]
    assert b.total == 4
    assert b.first_shot_rate == 0.5
    assert b.retry_rate == 0.5
    assert b.unrecoverable_rate == 0.25
    assert b.source_counts["prose"] == 2
    assert b.source_counts["tool_use"] == 1
    assert b.source_counts["none"] == 1


def test_dual_emission_counted():
    rows = [_row("prose", "False", prose_also="true"), _row("prose", "False")]
    assert aggregate(rows)["ALL"].dual_emission == 1


def test_group_by_skill():
    rows = [
        _row("prose", "False", skill="a"),
        _row("none", "True", skill="b"),
    ]
    buckets = aggregate(rows, "skill")
    assert buckets["a"].first_shot == 1
    assert buckets["b"].unrecoverable == 1


def test_group_by_project_and_upstream():
    # The realestate/qwen slice: a routed project's unrecoverable rate must be
    # readable in isolation from the default-upstream traffic.
    rows = [
        _row("prose", "False", project="datavibe", upstream="-"),
        _row("none", "True", project="realestate", upstream="qwen"),
        _row("none", "True", project="realestate", upstream="qwen"),
    ]
    by_project = aggregate(rows, "project")
    assert by_project["datavibe"].first_shot == 1
    assert by_project["realestate"].unrecoverable == 2
    assert by_project["realestate"].unrecoverable_rate == 1.0

    by_upstream = aggregate(rows, "upstream")
    assert by_upstream["-"].first_shot == 1
    assert by_upstream["qwen"].unrecoverable == 2
