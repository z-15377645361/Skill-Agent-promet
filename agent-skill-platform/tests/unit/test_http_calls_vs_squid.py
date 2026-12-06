"""P2.2 #4: literal ``http(s)://<host>`` URLs in ``src/`` must either be
in ``deploy/squid.conf`` ``public_whitelist`` OR appear in the
example/test exception list below.

Why: the deploy topology routes all outbound traffic from the app
container through squid (see ``docs/DEPLOY-topology.md``). A new MCP
server that hits ``api.newprovider.com`` without a matching
``acl public_whitelist dstdomain api.newprovider.com`` line in
``deploy/squid.conf`` will work fine in dev (direct egress) and fail
silently in production with a generic squid error page. This test
catches the drift at PR time.

What's checked:

- All ``https?://<hostname>`` literals under ``src/`` (string literals
  in code, docstrings, and comments are all scanned — this is greppable
  rather than AST so a "hint" in a comment about hitting a service still
  flags it).

What's excluded (``_EXAMPLE_HOSTS``):

- Example domains used in docs / fixtures (``example.com`` family,
  ``kb.example.com`` etc.).
- IP literals used in SSRF tests (``10.0.0.1``, ``1.2.3.4``, etc.).
- ``www.bing.com``: the ``ONLINE_SEARCH_BING_FALLBACK`` opt-in path in
  ``mcp_servers/online_search.py``. Default is ``false`` (see the env
  check at the top of the fallback function); production deploy is
  deliberately not whitelisted because DashScope is the primary path
  and the bing branch exists only for local dev / emergency triage.
  If a future deploy ever needs the fallback live in prod, both
  (a) un-comment the squid line AND (b) drop this entry — keeping them
  asymmetric is the bug this test is designed to catch.
"""

from __future__ import annotations

import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC = _REPO_ROOT / "src"
_SQUID_CONF = _REPO_ROOT / "deploy" / "squid.conf"

_URL_RE = re.compile(r"https?://([a-zA-Z0-9][a-zA-Z0-9.-]*)")
_SQUID_LINE_RE = re.compile(
    r"^\s*acl\s+public_whitelist\s+dstdomain\s+(\S+)\s*$"
)

# Hostnames legitimately appearing as literals but not needing squid
# coverage. See module docstring for each category's reason.
_EXAMPLE_HOSTS = frozenset({
    # Docstring / example placeholders
    "x",
    "example.com",
    "admin.example.com",
    "app.example.com",
    "kb.example.com",
    "localhost",        # skill_hub_pull.py docstring config example (SKILL_HUB_URL)
    # XML namespace URIs — identifiers, not network calls. The OOXML
    # (.pptx) schema namespaces appear as literals in mcp_servers/pptx.py for
    # ElementTree namespace matching; nothing ever fetches them.
    "schemas.openxmlformats.org",
    # SSRF / private-range test fixtures
    "1.2.3.4",
    "10.0.0.1",
    "8.166.112.153",
    # ONLINE_SEARCH_BING_FALLBACK is env-gated, defaults to ``false``;
    # production squid deliberately does NOT whitelist bing (DashScope is
    # the primary path, fallback is local-dev / emergency only). See
    # module docstring for the lift criteria if this ever ships to prod.
    "www.bing.com",
})


def _squid_public_whitelist() -> set[str]:
    """Parse ``acl public_whitelist dstdomain <host>`` lines from squid.conf.

    Comment lines (``# acl public_whitelist ...``) are ignored — the
    commented-out form is a *disabled* whitelist entry, not an active one,
    and the test should treat it the same as absent.
    """
    out: set[str] = set()
    for raw in _SQUID_CONF.read_text(encoding="utf-8").splitlines():
        # Skip commented-out ACL lines explicitly — the regex would also
        # match them since ``re`` doesn't anchor to start unless told.
        if raw.lstrip().startswith("#"):
            continue
        m = _SQUID_LINE_RE.match(raw)
        if m:
            out.add(m.group(1))
    # ``host.containers.internal`` is whitelisted via a separate ACL
    # (``acl host_internal dstdomain host.containers.internal``) earlier in
    # the file; add it manually because the line shape doesn't match the
    # ``public_whitelist`` parse pattern.
    out.add("host.containers.internal")
    return out


def test_src_literal_http_hosts_are_whitelisted() -> None:
    whitelist = _squid_public_whitelist()
    assert whitelist, (
        "Parsed zero public_whitelist entries from deploy/squid.conf — did "
        "the file format change? Update _SQUID_LINE_RE or rename this test."
    )

    offenders: list[str] = []
    for py in sorted(_SRC.rglob("*.py")):
        text = py.read_text(encoding="utf-8")
        for m in _URL_RE.finditer(text):
            host = m.group(1)
            if host in _EXAMPLE_HOSTS or host in whitelist:
                continue
            line_no = text.count("\n", 0, m.start()) + 1
            offenders.append(
                f"{py.relative_to(_REPO_ROOT)}:{line_no}  → {host}"
            )

    if offenders:
        raise AssertionError(
            f"Found {len(offenders)} hardcoded http(s) URL(s) in src/ whose host "
            f"is NOT in deploy/squid.conf 'public_whitelist' AND not in the "
            f"example/test exception list of this test. Pick one:\n"
            f"  (a) Add the host to deploy/squid.conf's public_whitelist (and "
            f"document the call site in docs/DEPLOY.md §1.1).\n"
            f"  (b) Add to _EXAMPLE_HOSTS in this test if it's docstring text "
            f"or a test fixture.\n"
            f"  (c) Remove the hardcoded URL from src/ (env-var-driven URLs "
            f"don't appear as literals here so they don't trip this test).\n"
            f"Offenders:\n  "
            + "\n  ".join(offenders)
        )
