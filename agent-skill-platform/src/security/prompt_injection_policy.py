"""Prompt-injection policy shared by runner and SDK hook adapters."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from . import injection_classifier
from .constants import INJECTION_KEYWORDS_LOG, INJECTION_KEYWORDS_REJECT


class InjectionAction(Enum):
    ALLOW = "allow"
    AUDIT = "audit"
    WARN = "warn"
    BLOCK = "block"


@dataclass(frozen=True)
class InjectionVerdict:
    action: InjectionAction
    trigger: str = "none"
    pattern: str | None = None
    audit_keywords: tuple[str, ...] = ()
    category: str | None = None
    confidence: float | None = None
    reason: str | None = None


def _reject_keyword(text: str) -> str | None:
    lower = text.lower()
    for kw in INJECTION_KEYWORDS_REJECT:
        if kw in lower:
            return kw
    return None


def _log_keywords(text: str) -> tuple[str, ...]:
    lower = text.lower()
    return tuple(kw for kw in INJECTION_KEYWORDS_LOG if kw in lower)


def _classifier_verdict(result, *, audit_keywords: tuple[str, ...]) -> InjectionVerdict:
    if result is None:
        return (
            InjectionVerdict(
                InjectionAction.AUDIT, "keyword", audit_keywords=audit_keywords
            )
            if audit_keywords
            else InjectionVerdict(InjectionAction.ALLOW)
        )
    if (
        result.is_injection
        and result.confidence > injection_classifier.REJECT_THRESHOLD
    ):
        return InjectionVerdict(
            InjectionAction.BLOCK,
            "classifier",
            audit_keywords=audit_keywords,
            category=result.category,
            confidence=result.confidence,
            reason=result.reason,
        )
    if result.is_injection and result.confidence > injection_classifier.WARN_THRESHOLD:
        return InjectionVerdict(
            InjectionAction.WARN,
            "classifier",
            audit_keywords=audit_keywords,
            category=result.category,
            confidence=result.confidence,
            reason=result.reason,
        )
    if audit_keywords:
        return InjectionVerdict(
            InjectionAction.AUDIT,
            "keyword",
            audit_keywords=audit_keywords,
        )
    return InjectionVerdict(
        InjectionAction.AUDIT,
        "classifier",
        category=result.category,
        confidence=result.confidence,
        reason=result.reason,
    )


async def evaluate_runner_prompt(text: str) -> InjectionVerdict:
    """Runner-side policy: reject keywords and high-confidence classifier only."""
    if not text:
        return InjectionVerdict(InjectionAction.ALLOW)
    keyword = _reject_keyword(text)
    if keyword is not None:
        return InjectionVerdict(InjectionAction.BLOCK, "keyword", pattern=keyword)

    result = await injection_classifier.classify(text)
    if (
        result is not None
        and result.is_injection
        and result.confidence > injection_classifier.REJECT_THRESHOLD
    ):
        return InjectionVerdict(
            InjectionAction.BLOCK,
            "classifier",
            category=result.category,
            confidence=result.confidence,
            reason=result.reason,
        )
    return InjectionVerdict(InjectionAction.ALLOW)


async def evaluate_hook_prompt(prompt_text: str) -> InjectionVerdict:
    """UserPromptSubmit hook policy: keyword fast path plus sampled classifier."""
    if not prompt_text:
        return InjectionVerdict(InjectionAction.ALLOW)

    keyword = _reject_keyword(prompt_text)
    if keyword is not None:
        return InjectionVerdict(InjectionAction.BLOCK, "keyword", pattern=keyword)

    audit_keywords = _log_keywords(prompt_text)
    should_classify = bool(audit_keywords) or injection_classifier.should_sample()
    if not should_classify:
        return InjectionVerdict(InjectionAction.ALLOW)

    result = await injection_classifier.classify(prompt_text)
    return _classifier_verdict(result, audit_keywords=audit_keywords)


__all__ = [
    "InjectionAction",
    "InjectionVerdict",
    "evaluate_hook_prompt",
    "evaluate_runner_prompt",
]
