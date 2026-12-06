"""REG-CSIP-01 (mini) — conversation-style marker contract, pass^3.

Tracer B: exercises the LLM-touching path end-to-end.

  service boot → /start (workspace + skill load + SDK boot + LLM call
  → marker emit → strip_markers → session_state parse → response)

Why ``conversation-style`` and not ``datavibe``: datavibe full-flow is
67–233 min per trial; this skill is the platform's declared
minimum-viable CSIP example (2 stages, 1 gate) and finishes a turn in
~30 s. Big-suite regression for datavibe lives in CAP-S1-* and the
full-flow integration tests, not in tracers.

Pass criteria (per trial):
- POST /start returns 200 with a ``session_id``
- ``session_state.status`` is parsed (not ``unstructured``)
- ``session_state.stage_id`` ∈ {``clarify``, ``draft``} (declared stages)
- The visible ``message`` field contains no literal ``[STATE:`` substring

Mode: ``pass^3`` — all three trials must pass. CSIP marker emission is
the foundational contract; one flake is one bug.
"""

from __future__ import annotations

import pytest

from tests.eval.graders.marker_grader import (
    check_marker_not_leaked,
    check_session_state_structured,
    check_stage_in_allowed,
)
from tests.eval.harness import (
    GraderResult,
    start_session,
    trial_timer,
    write_task_metadata,
    write_trial_result,
    write_turn,
)

pytestmark = pytest.mark.eval

TASK_ID = "REG-CSIP-01-mini"
PROJECT = "agent-skill-demo"
SKILL = "conversation-style"
DECLARED_STAGES = ("clarify", "draft")
TRIALS = 3

# Information-rich opening so the skill can legitimately either skip
# the clarify question (lands on ``draft``) or ask one more (stays on
# ``clarify``). Both are valid — the contract is "valid marker", not
# "specific stage".
TOPIC = (
    "写一篇博客：远程办公一年后，我发现独自决策的疲劳比想象中更累。"
    "受众是有 3-5 年经验的程序员同行，800 字左右，"
    "我想突出一个观点：决策疲劳的根源不是事多，而是缺少能交换看法的人。"
)


def _run_one_trial(eval_client, auth_headers, trial_dir, trial_idx: int) -> bool:
    trial_path = trial_dir(TASK_ID, trial_idx)
    write_task_metadata(
        trial_path,
        task_id=TASK_ID,
        trial_idx=trial_idx,
        project=PROJECT,
        skill=SKILL,
        topic=TOPIC,
    )

    checks = []
    with trial_timer() as t:
        status, body = start_session(eval_client, PROJECT, SKILL, TOPIC, auth_headers)
        write_turn(trial_path, 0, "start", status, body)

        if status != 200:
            checks.append(
                GraderResult(
                    name="start_returned_200",
                    passed=False,
                    reason=f"HTTP {status}",
                    evidence={"body": body},
                )
            )
            write_trial_result(trial_path, TASK_ID, trial_idx, checks, t.ms)
            return False

        message = body.get("message", "") or ""
        session_state = body.get("session_state") or {}

        checks.append(
            check_session_state_structured(session_state, name="start_marker_parsed")
        )
        checks.append(
            check_stage_in_allowed(
                session_state, DECLARED_STAGES, name="start_stage_in_declared"
            )
        )
        checks.append(
            check_marker_not_leaked(message, name="start_no_marker_in_visible")
        )

    return write_trial_result(trial_path, TASK_ID, trial_idx, checks, t.ms)


def test_reg_csip_01_conversation_marker_pass_caret_3(
    eval_client, auth_headers, trial_dir, require_anthropic_creds
):
    del require_anthropic_creds  # fixture used for its skip side-effect only
    results = [
        _run_one_trial(eval_client, auth_headers, trial_dir, i)
        for i in range(1, TRIALS + 1)
    ]
    failed_trials = [i + 1 for i, p in enumerate(results) if not p]
    assert not failed_trials, (
        f"REG-CSIP-01-mini pass^{TRIALS} failed at trials {failed_trials}; "
        f"see .scratch/eval-runs/<date>/{TASK_ID}/trial-<n>/grader-result.json"
    )
