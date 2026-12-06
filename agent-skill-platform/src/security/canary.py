"""Per-session canary tripwire — detect verbatim leakage of injected context.

Complements the denylist scrub (``skill_registry.scrub_skill_text``), which
is fundamentally incomplete for *unknown* leak surfaces (see
``docs/91.design-rationale.md §16.3``). The canary turns "can't scrub what we
didn't enumerate" into "any verbatim dump trips a known token".

Design — **deterministic, zero persistence**:

- The canary is a pure function of ``platform_session_id`` (HMAC keyed by a
  process/deploy secret), so it can be recomputed at detection time without
  any registry, SQLite column, or lifecycle bookkeeping. It survives pool
  eviction, continued turns, and (with ``CANARY_SECRET`` set) process
  restart — the resumed session recomputes the same token that was injected
  on turn 1.
- Embedded once into the skill body at session start
  (``csip.build_skill_prompt``); scanned on every output turn
  (``sanitize.sanitize_text``, as the FIRST step so the token shape isn't
  mangled by later redaction rules).

Any appearance in model output = the model reproduced injected context
verbatim = a definite leak. Zero false positives: the ``CSIP-CANARY-<hex>``
shape never legitimately appears in user-facing prose.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets

# Keying the token with a secret stops an attacker who knows their own
# session_id from forging the token (e.g. to spam false leak alerts). Set
# ``CANARY_SECRET`` in the deploy env so coverage survives a process restart
# (resumed sessions recompute the same token). Unset → a process-random
# secret: restart loses canary coverage on already-running sessions, an
# accepted minor gap on a defense-in-depth tripwire (every other output
# defense still applies).
_SECRET = (os.getenv("CANARY_SECRET") or secrets.token_hex(16)).encode()

_PREFIX = "CSIP-CANARY-"
_TOKEN_HEX_LEN = 16

# Shape matcher — detection needs no session_id, so a token that leaked into
# the wrong place (or a cross-session echo) is still caught + redacted.
_CANARY_RE = re.compile(re.escape(_PREFIX) + r"[0-9a-f]{" + str(_TOKEN_HEX_LEN) + r"}")

CANARY_PLACEHOLDER = "[内部标记]"


def canary_for_session(session_id: str) -> str:
    """Deterministic per-session canary token."""
    digest = hmac.new(_SECRET, session_id.encode(), hashlib.sha256).hexdigest()
    return f"{_PREFIX}{digest[:_TOKEN_HEX_LEN]}"


def embed_canary(body: str, session_id: str) -> str:
    """Plant the canary at the top of a skill body as an innocuous comment.

    No-op for anonymous sessions (``""`` / ``"-"``). The comment carries no
    instruction — a passive tripwire is most reliable when the model has no
    hint it is special (telling it "never output this" would make a benign
    dump *exclude* it).
    """
    if not session_id or session_id == "-":
        return body
    return f"<!-- {canary_for_session(session_id)} -->\n{body}"


def find_canaries(text: str) -> list[str]:
    """Return every canary token present in ``text`` (empty when clean)."""
    return _CANARY_RE.findall(text)


def redact_canaries(text: str) -> str:
    """Replace any canary tokens with the placeholder."""
    return _CANARY_RE.sub(CANARY_PLACEHOLDER, text)
