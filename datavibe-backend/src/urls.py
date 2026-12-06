"""URL builders shared between modules.

Lives in its own file because both ``streaming.py`` (per-frame resource
annotation in the SSE warnings event) and ``api/resources.py`` (lazy
list endpoint) need the same builder, and putting it in either of them
would create a circular dependency or an awkward "wrong way" import.
Tiny module — single function — but the single source of truth keeps
the same-origin invariant from drifting.
"""

from __future__ import annotations


def resource_download_url(session_id: str, resource_id: str) -> str:
    """Same-origin reverse-proxy path for a session resource.

    Returns a relative URL so the browser hits THIS backend (which
    enforces user ownership via Depends(current_user)) instead of the
    platform directly. The frontend prefixes its API base URL when
    issuing the fetch.

    Architecture invariant: the browser MUST NOT see a platform URL.
    All user-scoped data flows through datavibe-backend so SSO auth
    and per-user authorization stay enforceable in one place.
    """
    return f"/api/sessions/{session_id}/resources/{resource_id}"
