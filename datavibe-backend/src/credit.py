"""Credit-quota math — the user-facing concept layer over raw tokens.

DB layer still records ``cumulative_tokens`` (see ``sessions``); this module
maps those tokens to the credit concept the frontend renders:

    used_percentage = clamp(cumulative_tokens / (CREDITS_PER_USER * TOKENS_PER_CREDIT) * 100, 0, 100)

Two knobs in ``config`` (env-tunable) control the math:
    - ``CREDITS_PER_USER``    — number of credits per user (e.g. 5)
    - ``TOKENS_PER_CREDIT``   — tokens redeemed per credit (e.g. 1_000_000)

Why a separate module? The credit concept itself may change (different
quota model, paid tiers, time-windowed usage, etc.). Keeping the math
isolated means swapping or replacing the concept doesn't touch the
storage schema or every API site.
"""

from __future__ import annotations

from src.config import CREDITS_PER_USER, TOKENS_PER_CREDIT
from src.sessions import get_user_credit_state


def _total_quota_tokens() -> int:
    """Tokens granted to each user under the *global* credit configuration."""
    return CREDITS_PER_USER * TOKENS_PER_CREDIT


def _effective_quota_tokens(limit_tokens: int | None) -> int:
    """Resolve a user's effective token pool.

    A per-user override (``user_quota.credit_limit_tokens``) wins when set and
    positive; otherwise the global default applies. A non-positive override is
    ignored rather than treated as "zero quota" — same fail-soft posture as the
    global knobs, so a stray ``0`` can't silently lock a user out.
    """
    if limit_tokens is not None and limit_tokens > 0:
        return limit_tokens
    return _total_quota_tokens()


def credit_used_percentage(
    used_tokens: int,
    *,
    limit_tokens: int | None = None,
) -> float:
    """Map a raw token count to a 0-100 used-percentage.

    ``limit_tokens`` is the per-user override (``None`` → global default).
    Rounded to 2 decimals so the wire payload matches the UI's "已使用 90.25%"
    rendering. Saturates at 100 (going over is "已用完",not "150% used").
    Returns 0.0 when configured quota is zero/negative — treats a
    misconfigured deployment as "no usage shown" rather than divide-by-zero.
    """
    total = _effective_quota_tokens(limit_tokens)
    if total <= 0:
        return 0.0
    pct = used_tokens / total * 100
    if pct < 0:
        return 0.0
    if pct > 100:
        return 100.0
    return round(pct, 2)


async def get_user_credit_used_percentage(*, user_id: int) -> float:
    """Look up ``user_quota.cumulative_tokens`` (+ per-user override) and
    convert to a percentage."""
    used, limit = await get_user_credit_state(user_id=user_id)
    return credit_used_percentage(used, limit_tokens=limit)


async def is_user_over_quota(*, user_id: int) -> bool:
    """``True`` when the user's ``cumulative_tokens`` has hit/exceeded their
    credit pool. Read once at the start of each message-send request so a
    user already over their cap can't queue another (potentially expensive)
    turn against the platform.

    Honours the per-user ``credit_limit_tokens`` override. Comparison is
    ``>=`` (strict reaching the limit blocks). A misconfigured deployment with
    non-positive quota always returns ``False`` — same fail-soft posture as
    ``credit_used_percentage``.
    """
    used, limit = await get_user_credit_state(user_id=user_id)
    return is_token_count_over_quota(used, limit_tokens=limit)


def is_token_count_over_quota(
    used_tokens: int,
    *,
    limit_tokens: int | None = None,
) -> bool:
    """Pure-arith variant of ``is_user_over_quota`` for call sites that
    already fetched ``cumulative_tokens`` + the override (e.g.
    ``POST /api/sessions`` folds both quotas into one ``user_quota`` SELECT
    and doesn't want to round-trip the DB a second time). ``limit_tokens`` is
    the per-user override (``None`` → global default)."""
    total = _effective_quota_tokens(limit_tokens)
    if total <= 0:
        return False
    return used_tokens >= total
