"""Shared CSIP marker retry policy for batch and stream turns."""

from __future__ import annotations

# Retry nudge sent after a turn finishes without a parseable ``[STATE: ...]``
# marker. Strong stop-and-emit-marker framing because weaker variants were
# routinely overridden by skill-level workflow priors: the model treated the
# nudge as a continuation signal and started the next stage instead of just
# appending the marker for the completed turn.
RETRY_NUDGE = (
    "Your previous turn did not include the required [STATE: ...] marker.\n\n"
    "STOP. Do not continue the workflow. Do not advance to the next stage. "
    "Do not call any tool. Do not write any new prose or reasoning. Your "
    "only task right now is to append the marker line for the turn you "
    "just finished — not for the stage you would do next.\n"
    "This is a state-machine snapshot: keep the workflow's current stage / "
    "gate / status consistent with what just happened, and do not invent a "
    "new stage name or guess a future one. If the turn is waiting at a gate, "
    "include gate=<gate_id> and the matching waiting_* status; if the "
    "workflow is actually complete, only the declared terminal stage may use "
    "status=completed. Use the exact stage_id from the workflow context, not "
    "a semantic alias.\n\n"
    "Output it in the format described in the skill manifest. Respond "
    "with ONLY that single marker line — nothing before it, nothing after it."
)

# CSIP retry timeout floor. The constant is a floor, not a ceiling: heavy
# projects need retry budgets larger than 60s because the model may keep
# writing stage outputs during the retry pass instead of just emitting the
# missing marker.
RETRY_TIMEOUT_FLOOR_SECONDS = 60


def compute_retry_timeout(main_timeout: int) -> int:
    """Return the one-shot marker retry budget derived from main turn timeout."""
    return max(RETRY_TIMEOUT_FLOOR_SECONDS, main_timeout // 4)


__all__ = [
    "RETRY_NUDGE",
    "RETRY_TIMEOUT_FLOOR_SECONDS",
    "compute_retry_timeout",
]
