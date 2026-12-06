"""Upstream error classifier + egress_proxy_leak output pattern.

The classifier is the *primary* defense: SDK ``ResultMessage.result`` carrying
a squid error page or a network-failure body gets replaced with a generic
user-safe message before it flows into ``text_chunk`` emission. The
``egress_proxy_leak`` entry in ``OUTPUT_PATTERNS`` is the audit-only
tripwire for anything that slips past — e.g. a future code path that
surfaces a proxy body via a different field.
"""

from __future__ import annotations

import pytest

from security import (
    EGRESS_BLOCKED,
    UPSTREAM_AUTH,
    UPSTREAM_CONTENT_POLICY,
    UPSTREAM_QUOTA,
    UPSTREAM_REJECTED,
    classify_upstream_error,
    safe_result_message,
)
from security.sanitize import scan_output_patterns

# ---------------------------------------------------------------------------
# Classifier — Squid signatures
# ---------------------------------------------------------------------------


def test_squid_url_could_not_be_retrieved_is_classified():
    """The exact body the user reported in the original incident."""
    text = (
        "Failed to authenticate. API Error: ERROR: The requested URL could "
        "not be retrieved\n\nWhile trying to retrieve the URL: ..."
    )
    result = classify_upstream_error(text)
    assert result is not None
    safe_msg, category = result
    assert category == EGRESS_BLOCKED
    assert "服务暂时不可用" in safe_msg
    # The safe message must NOT echo squid's signature back.
    assert "URL could not be retrieved" not in safe_msg


def test_squid_access_denied_is_classified():
    text = (
        "Access Denied. Access control configuration prevents your request "
        "from being allowed at this time."
    )
    result = classify_upstream_error(text)
    assert result is not None
    _, category = result
    assert category == EGRESS_BLOCKED


def test_squid_footer_is_classified():
    text = "...\nGenerated Tue, 21 May 2026 by proxy.example (squid/5.7)\n"
    result = classify_upstream_error(text)
    assert result is not None
    _, category = result
    assert category == EGRESS_BLOCKED


def test_squid_header_echo_is_classified():
    text = "upstream returned X-Squid-Error: ERR_DNS_FAIL 0\n"
    result = classify_upstream_error(text)
    assert result is not None


# ---------------------------------------------------------------------------
# Classifier — Network / TCP / DNS signatures
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        "dial tcp: connection refused",
        "read tcp 10.0.0.1->10.0.0.2: connection reset by peer",
        "lookup api.example.com: no such host\nName or service not known",
        "getaddrinfo: nodename nor servname provided, or not known",
        "Temporary failure in name resolution",
        "connect: network is unreachable",
        "proxyconnect tcp: dial tcp: lookup ...",
        "connect: no route to host",
    ],
)
def test_network_signatures_are_classified(body):
    result = classify_upstream_error(body)
    assert result is not None, f"expected classification for: {body!r}"
    _, category = result
    assert category == EGRESS_BLOCKED


# ---------------------------------------------------------------------------
# Classifier — pass-through cases (the conservative-by-design contract)
# ---------------------------------------------------------------------------


def test_clean_upstream_auth_error_passes_through():
    """A real 401 from the upstream LLM has a clean JSON body — it must NOT
    be classified as egress (would mask a real misconfig)."""
    text = '{"error": {"type": "authentication_error", "message": "invalid x-api-key"}}'
    assert classify_upstream_error(text) is None


def test_clean_upstream_rate_limit_passes_through():
    text = '{"error": {"type": "rate_limit_error", "message": "too many requests"}}'
    assert classify_upstream_error(text) is None


def test_clean_upstream_5xx_passes_through():
    text = '{"error": {"type": "api_error", "message": "Internal server error"}}'
    assert classify_upstream_error(text) is None


def test_empty_text_is_none():
    assert classify_upstream_error("") is None


def test_unrelated_prose_is_none():
    """The classifier must not false-positive on benign assistant prose."""
    text = "I retrieved the URL successfully and parsed the response."
    assert classify_upstream_error(text) is None


# ---------------------------------------------------------------------------
# OUTPUT_PATTERNS — defensive tripwire for the audit log
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "ERROR: The requested URL could not be retrieved",
        "Access Denied. Access control configuration prevents your request",
        "Generated Tue, 21 May 2026 by proxy.example (squid/5.7)",
        "X-Squid-Error: ERR_DNS_FAIL 0",
    ],
)
def test_squid_signature_triggers_output_pattern(text):
    """If a squid body ever reaches ``scan_output_patterns`` (i.e. classifier
    was bypassed somewhere), the scanner reports ``egress_proxy_leak`` so
    the audit log can record the missing primary defense.
    """
    assert "egress_proxy_leak" in scan_output_patterns(text, source="test")


def test_clean_text_does_not_trigger_egress_pattern():
    assert "egress_proxy_leak" not in scan_output_patterns(
        "regular assistant prose with no proxy signature", source="test"
    )


# ---------------------------------------------------------------------------
# safe_result_message — the response-boundary policy (stricter than the
# egress-only classifier). Hides upstream API rejections too.
# ---------------------------------------------------------------------------


# The exact body the user reported: an upstream LLM gateway 403 that leaks the
# provider's identity (kimi.com), a billing URL, and an "upgrade" upsell.
_REPORTED = (
    "Failed to authenticate. API Error: 403 You've reached your usage limit "
    "for this billing cycle. Your quota will be refreshed in the next cycle. "
    "Upgrade to get more: https://www.kimi.com/code/console?from=quota-upgrade"
)


def test_reported_quota_error_is_hidden_at_boundary():
    result = safe_result_message(_REPORTED, api_status=403)
    assert result is not None
    safe_msg, category = result
    assert category in (UPSTREAM_AUTH, UPSTREAM_QUOTA)
    # None of the leaky tokens may survive into the user-facing message.
    for leak in ("kimi", "http", "quota", "billing", "usage limit", "upgrade", "403"):
        assert leak.lower() not in safe_msg.lower(), f"leaked: {leak!r}"


def test_reported_error_hidden_even_without_status():
    """Signature match alone is enough — don't rely on the SDK populating
    ``api_error_status`` for this CLI-wrapper phrasing."""
    result = safe_result_message(_REPORTED)
    assert result is not None
    _, category = result
    assert category in (UPSTREAM_AUTH, UPSTREAM_QUOTA)


@pytest.mark.parametrize(
    "body",
    [
        "You've reached your usage limit for this billing cycle.",
        "Insufficient credits. Upgrade to get more.",
        "Your quota will be refreshed in the next cycle.",
        "out of credits",
        "exceeded your current quota",
    ],
)
def test_quota_signatures_hidden(body):
    result = safe_result_message(body)
    assert result is not None, f"expected hide for: {body!r}"
    _, category = result
    assert category == UPSTREAM_QUOTA


@pytest.mark.parametrize(
    "body",
    [
        "Failed to authenticate.",
        '{"error": {"type": "authentication_error", "message": "invalid x-api-key"}}',
        "permission_error: your key lacks access",
        "invalid bearer token",
    ],
)
def test_auth_signatures_hidden(body):
    result = safe_result_message(body)
    assert result is not None, f"expected hide for: {body!r}"
    _, category = result
    assert category == UPSTREAM_AUTH


# The exact body the user reported: Azure OpenAI content filter / Prompt Shield
# refusal, wrapped by litellm, surfaced verbatim to the user mid-turn. Leaks the
# gateway stack (litellm), the provider (Azure OpenAI), and the model (gpt-5).
_REPORTED_CONTENT_POLICY = (
    "APIError: 400 litellm.BadRequestError: litellm.ContentPolicyViolationError: "
    "The response was filtered due to the prompt triggering Azure OpenAI's content "
    "management policy. Please modify your prompt and retry. "
    "model=gpt-5. content_policy_fallback=None. fallbacks=None. "
    "'innererror': {'code': 'ResponsibleAIPolicyViolation', 'content_filter_result': "
    "{'jailbreak': {'detected': True, 'filtered': True}}}"
)


def test_reported_content_policy_error_is_hidden_at_boundary():
    """The reported incident: Azure content-filter 400 must not reach the user
    verbatim — it leaks litellm / Azure / gpt-5."""
    result = safe_result_message(_REPORTED_CONTENT_POLICY, api_status=400)
    assert result is not None
    safe_msg, category = result
    assert category == UPSTREAM_CONTENT_POLICY
    for leak in (
        "litellm",
        "azure",
        "gpt-5",
        "content management policy",
        "ContentPolicyViolation",
        "ResponsibleAIPolicy",
        "jailbreak",
        "400",
    ):
        assert leak.lower() not in safe_msg.lower(), f"leaked: {leak!r}"


def test_content_policy_hidden_without_status():
    """Signature alone is sufficient — 400 is NOT a hard-status backstop, so the
    text signature is the only thing catching this family."""
    result = safe_result_message(_REPORTED_CONTENT_POLICY)
    assert result is not None
    _, category = result
    assert category == UPSTREAM_CONTENT_POLICY


@pytest.mark.parametrize(
    "body",
    [
        (
            "The response was filtered due to the prompt triggering Azure OpenAI's "
            "content management policy."
        ),
        "litellm.ContentPolicyViolationError: content_policy_violation",
        "Prompt Shield detected a jailbreak attempt",
        "'content_filter_result': {'hate': {'filtered': True}}",
        "Your request was rejected as a result of our safety system.",
        "ResponsibleAIPolicyViolation",
    ],
)
def test_content_policy_signatures_hidden(body):
    result = safe_result_message(body)
    assert result is not None, f"expected hide for: {body!r}"
    _, category = result
    assert category == UPSTREAM_CONTENT_POLICY


def test_benign_prose_mentioning_content_passes_through():
    """Don't false-positive on ordinary assistant prose that happens to say
    'content' or 'policy' without the moderation-rejection shape."""
    assert (
        safe_result_message(
            "I reviewed the content policy document and summarised section 3.",
        )
        is None
    )


@pytest.mark.parametrize("status", [401, 402, 403, 429, 500, 502, 503, 529])
def test_hard_status_backstop_hides_unrecognised_body(status):
    """A body whose phrasing no signature matches is STILL hidden when the
    upstream HTTP status says the request was rejected."""
    body = "some opaque gateway error blob the regexes don't know"
    result = safe_result_message(body, api_status=status)
    assert result is not None
    _, category = result
    assert category == UPSTREAM_REJECTED


def test_egress_body_still_classified_via_boundary():
    """safe_result_message delegates to the egress classifier first."""
    result = safe_result_message(
        "ERROR: The requested URL could not be retrieved",
        api_status=403,
    )
    assert result is not None
    _, category = result
    assert category == EGRESS_BLOCKED


def test_internal_termination_passes_through():
    """max_turns-style end: no upstream status, no signature → pass through
    so platform-internal terminations keep their own handling."""
    assert safe_result_message("", api_status=None) is None
    assert safe_result_message("conversation ended normally", api_status=None) is None


def test_classify_upstream_error_stays_egress_only():
    """Regression pin: the probe-grade classifier must NOT start matching
    auth / quota bodies — the health probe reads its None as 'endpoint
    reachable'. Overloading it would make a real quota error misdiagnose as
    an egress block."""
    assert classify_upstream_error(_REPORTED) is None
    assert classify_upstream_error("You've reached your usage limit") is None
    assert classify_upstream_error("Failed to authenticate.") is None
