"""Classify upstream API failures into user-safe messages.

The model SDK exposes ``ResultMessage.result`` containing whatever body the
upstream returned. Two distinct failure families must never reach the end
user verbatim:

1. **Egress / network** — squid denies a non-whitelisted host, or DNS / TCP
   fails. The body is internal infrastructure detail: proxy signatures
   disclose the gateway's existence and that it's misconfigured.
2. **Upstream API rejection** — the LLM gateway refuses the call (auth
   failure, quota / usage-limit / billing exhaustion, rate limit, 5xx).
   These bodies routinely embed the *provider's identity*, billing URLs,
   and "upgrade to get more" upsells. Surfacing them is both a data leak
   (which provider we proxy to) and plainly unprofessional.

Two entry points with deliberately different scope:

- :func:`classify_upstream_error` — **egress / network only**. Used by the
  startup / health probes, which must distinguish "egress proxy intercepted
  the call" (a deploy misconfig to raise on) from "the LLM endpoint is
  reachable but rejected us" (auth / quota — out of scope for a reachability
  probe). Conservative: a clean 401 / 429 / 5xx passes through.
- :func:`safe_result_message` — the **response-boundary policy**. Hides both
  families, including upstream API rejections, because none of those bodies
  belong in an end-user response. Called only on ``is_error`` results.

The remaining safety nets are ``sanitize_text`` (path / token redaction) and
``scan_output_patterns`` (audit-only tripwires).
"""

from __future__ import annotations

import re

EGRESS_BLOCKED = "egress_blocked"
UPSTREAM_AUTH = "upstream_auth"
UPSTREAM_QUOTA = "upstream_quota"
UPSTREAM_CONTENT_POLICY = "upstream_content_policy"
UPSTREAM_REJECTED = "upstream_rejected"


# Egress family keeps its own wording (it's a connectivity problem, not an
# API rejection). Per-category wording within a family would let attackers
# fingerprint topology, so we collapse to one message per family.
_USER_SAFE_MESSAGE = "服务暂时不可用：上游连接受限，请稍后重试或联系管理员。"
# Upstream-rejection family (auth / quota / billing / hard status). Generic
# on purpose — no provider name, no quota/billing wording, no URL.
_UPSTREAM_MESSAGE = "服务暂时不可用，请稍后重试；如持续失败请联系管理员。"


# Squid error-page signatures. Anchored on phrases unique to Squid's stock
# templates so a real upstream that happens to say "url" or "denied"
# doesn't false-positive. ``X-Squid-Error`` is the response header Squid
# sets on its own error pages — sometimes echoed back into bodies by
# clients that copy headers into prose.
_SQUID_RE = re.compile(
    r"(The requested URL could not be retrieved"
    r"|Access Denied\.\s+Access control configuration prevents"
    r"|Generated\s+\S.*?\s+by\s+\S+\s*\(squid"
    r"|X-Squid-Error:)",
    re.IGNORECASE,
)


# Network / TCP / DNS failure signatures — distinct from upstream HTTP
# errors. ``proxyconnect`` is Go's net/http proxy-dial error wrapper,
# common when an HTTPS tunnel can't be established. ``nodename nor
# servname`` is macOS getaddrinfo, ``Name or service not known`` is the
# Linux equivalent.
_NETWORK_RE = re.compile(
    r"(?i)("
    r"connection\s+refused"
    r"|connection\s+reset\s+by\s+peer"
    r"|name\s+(?:or\s+service\s+)?not\s+known"
    r"|nodename\s+nor\s+servname\s+provided"
    r"|temporary\s+failure\s+in\s+name\s+resolution"
    r"|network\s+is\s+unreachable"
    r"|proxyconnect\s+tcp"
    r"|no\s+route\s+to\s+host"
    r")"
)


# Upstream auth / key failure signatures. ``permission_error`` is
# Anthropic's 403 error type; the rest cover gateway / SDK-CLI wrappers.
_AUTH_RE = re.compile(
    r"(?i)("
    r"failed\s+to\s+authenticate"
    r"|authentication\s+failed"
    r"|could\s+not\s+authenticate"
    r"|authentication_error"
    r"|invalid\s+(?:x-)?api[\s_-]?key"
    r"|incorrect\s+api[\s_-]?key"
    r"|invalid\s+bearer\s+token"
    r"|permission[\s_-]?error"
    r")"
)


# Quota / usage-limit / billing signatures — the reported leak class. These
# bodies carry the provider's billing URL + "upgrade" upsell.
_QUOTA_RE = re.compile(
    r"(?i)("
    r"usage\s+limit"
    r"|billing"
    r"|\bquota\b"
    r"|upgrade\s+to\s+get\s+more"
    r"|insufficient\s+(?:balance|credits?|quota|funds)"
    r"|out\s+of\s+credits?"
    r"|credit\s+balance\s+is\s+too\s+low"
    r"|exceeded\s+your\s+(?:current\s+)?(?:quota|usage|limit)"
    r"|reached\s+your\s+[^.\n]{0,40}\blimit"
    r")"
)


# Content-policy / moderation rejection signatures. A provider's safety layer
# refused the request — Azure OpenAI's content management policy / Prompt Shield
# (the body embeds ``content_filter``, ``ResponsibleAIPolicyViolation``,
# ``jailbreak``), OpenAI's moderation, litellm's ``ContentPolicyViolationError``
# wrapper, or a generic moderation block. These bodies leak the gateway stack
# (``litellm``), the provider's identity, and model name verbatim, and read as a
# raw stack trace to the user — never appropriate at the response boundary. This
# family arrives as HTTP 400 (not in ``_HARD_UPSTREAM_STATUSES``), so a signature
# match is the only thing that catches it; status is not a reliable backstop here.
_CONTENT_POLICY_RE = re.compile(
    r"(?i)("
    r"content[\s_-]?management[\s_-]?policy"
    r"|content[\s_-]?policy[\s_-]?violation"
    r"|contentpolicyviolation"
    r"|responsible[\s_]?ai[\s_]?policy"
    r"|response\s+was\s+filtered"
    r"|prompt[\s_-]?shield"
    r"|\bcontent[\s_-]?filter(?:ing|_result)?\b"
    r"|rejected\s+as\s+a\s+result\s+of\s+our\s+safety\s+system"
    r"|flagged\s+by\s+(?:our\s+)?(?:content|moderation)"
    r"|\bmoderation[\s_-]?(?:policy|block|error|flag)"
    r")"
)


# HTTP statuses that mean "the upstream rejected the request" — the body is
# an upstream API error body, never appropriate for an end user. Backstops
# any phrasing the signature regexes don't recognise.
_HARD_UPSTREAM_STATUSES = frozenset({401, 402, 403, 429, 500, 502, 503, 504, 529})


def classify_upstream_error(text: str) -> tuple[str, str] | None:
    """Return ``(user_safe_message, audit_category)`` when ``text`` matches a
    known egress / network failure signature; ``None`` otherwise.

    **Egress / network only** — this is the probe-grade classifier. ``None``
    means "not an egress problem"; the health probe reads that as "the LLM
    endpoint is reachable" and a clean 401 / 429 / 5xx must therefore pass
    through here. The response boundary uses :func:`safe_result_message`,
    which is stricter.

    The SDK's ``api_error_status`` is deliberately not consulted: squid
    serves 403 for both real-block and whitelist-miss, so the status code
    is not informative without the body. Text signature is sufficient.
    """
    if not text:
        return None
    if _SQUID_RE.search(text) or _NETWORK_RE.search(text):
        return _USER_SAFE_MESSAGE, EGRESS_BLOCKED
    return None


def safe_result_message(
    text: str,
    *,
    api_status: int | None = None,
) -> tuple[str, str] | None:
    """Response-boundary policy for an **errored** ``ResultMessage``.

    Returns ``(user_safe_message, audit_category)`` when the raw upstream
    body must be hidden, ``None`` to pass it through. Call only when
    ``ResultMessage.is_error`` is True.

    Stricter than :func:`classify_upstream_error`: in addition to egress /
    network bodies, it hides upstream API rejections — auth failures, quota /
    usage-limit / billing bodies, content-policy / moderation rejections (Azure
    content filter / Prompt Shield, OpenAI moderation, litellm
    ``ContentPolicyViolationError``), and anything carrying a hard upstream-
    rejection HTTP status — because those embed the provider's identity, model
    name, billing URLs, and upgrade prompts that have no place in a user
    response. The content-policy family arrives as HTTP 400 (deliberately not in
    ``_HARD_UPSTREAM_STATUSES``), so only its text signature catches it.

    ``None`` is returned for error subtypes that aren't upstream rejections
    (e.g. ``error_max_turns`` with no status and no signature), preserving
    the existing pass-through for platform-internal terminations.
    """
    egress = classify_upstream_error(text)
    if egress is not None:
        return egress
    if text:
        if _AUTH_RE.search(text):
            return _UPSTREAM_MESSAGE, UPSTREAM_AUTH
        if _QUOTA_RE.search(text):
            return _UPSTREAM_MESSAGE, UPSTREAM_QUOTA
        if _CONTENT_POLICY_RE.search(text):
            return _UPSTREAM_MESSAGE, UPSTREAM_CONTENT_POLICY
    if api_status in _HARD_UPSTREAM_STATUSES:
        return _UPSTREAM_MESSAGE, UPSTREAM_REJECTED
    return None
