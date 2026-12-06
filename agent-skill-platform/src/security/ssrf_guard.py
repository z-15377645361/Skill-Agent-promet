"""SSRF protection for URL-capable tools."""

from __future__ import annotations

import ipaddress
import re
import socket
from typing import Any
from urllib.parse import urlparse

from ._hook_wrappers import _deny, _safe_blocking
from .audit import get_audit_logger
from .constants import ALLOWED_URL_SCHEMES, BLOCKED_HOSTNAMES

_audit = get_audit_logger()


def _is_internal_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True if ``ip`` falls in any range we never want to reach outbound."""

    return (
        ip.is_loopback
        or ip.is_link_local
        or ip.is_private
        or ip.is_multicast
        or ip.is_unspecified
        or ip.is_reserved
    )


def _ipv4_from_any_encoding(host: str) -> ipaddress.IPv4Address | None:
    """Resolve an IPv4 literal written in any ``inet_aton``-accepted form."""

    try:
        packed = socket.inet_aton(host)
    except OSError:
        return None
    return ipaddress.IPv4Address(packed)


def _classify_ssrf_target(url: str) -> str | None:
    """Decide whether ``url`` resolves to an internal target. Fail-closed.

    Returns ``None`` when the URL is allowed; otherwise a short reason code
    used in audit logs. DNS rebinding is intentionally out of scope here and
    belongs to the mandatory L3 egress firewall.
    """

    try:
        parsed = urlparse(url)
    except Exception as exc:
        return f"unparseable url ({type(exc).__name__})"

    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_URL_SCHEMES:
        return f"non-http scheme: {scheme or '<empty>'}"

    host = parsed.hostname
    if not host:
        return "missing host"

    host_clean = host.split("%", 1)[0]
    host_lower = host_clean.lower()

    if host_lower in BLOCKED_HOSTNAMES:
        return f"blocked hostname: {host_lower}"

    try:
        ip: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(
            host_clean
        )
    except ValueError:
        ip4 = _ipv4_from_any_encoding(host_clean)
        if ip4 is None:
            return None
        ip = ip4

    if _is_internal_ip(ip):
        return f"internal IP: {ip.compressed}"
    return None


def _tool_can_initiate_fetch(tool_name: str) -> bool:
    if tool_name == "WebFetch":
        return True
    return tool_name.startswith("mcp__")


# Any URI scheme — ``scheme://...``. Non-http schemes still flow into
# ``_classify_ssrf_target`` so the scheme allowlist can reject them.
_URI_SHAPE = re.compile(r"^[a-z][a-z0-9+.\-]*://", re.IGNORECASE)


def _iter_url_values(node: Any):
    """Yield every value in ``node`` that looks like a URI."""

    if isinstance(node, str):
        value = node.strip()
        if _URI_SHAPE.match(value):
            yield value
        return
    if isinstance(node, dict):
        for value in node.values():
            yield from _iter_url_values(value)
        return
    if isinstance(node, (list, tuple)):
        for value in node:
            yield from _iter_url_values(value)


@_safe_blocking("hook_block_ssrf")
async def hook_block_ssrf(input_data, tool_use_id, context):
    """Deny tool input URLs that target loopback / link-local / private ranges."""

    tool_name = input_data.get("tool_name", "")
    if not _tool_can_initiate_fetch(tool_name):
        return {}
    tool_input = input_data.get("tool_input", {}) or {}
    for url in _iter_url_values(tool_input):
        reason = _classify_ssrf_target(url)
        if reason is None:
            continue
        _audit.warning(
            "SSRF_BLOCKED tool=%s url=%s reason=%s",
            tool_name,
            url,
            reason,
        )
        return _deny(input_data, None, f"拒绝访问内网/非公网地址 ({reason})")
    return {}
