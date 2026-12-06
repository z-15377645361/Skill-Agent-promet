"""Canary tripwire: deterministic token, embedding, detection, and the
sanitize_text integration (leak → audit + review + redact)."""

import logging

from security import sanitize_text
from security.canary import (
    CANARY_PLACEHOLDER,
    canary_for_session,
    embed_canary,
    find_canaries,
    redact_canaries,
)


def test_canary_is_deterministic_per_session():
    assert canary_for_session("sess-A") == canary_for_session("sess-A")


def test_canary_differs_across_sessions():
    assert canary_for_session("sess-A") != canary_for_session("sess-B")


def test_canary_shape_is_unnatural():
    tok = canary_for_session("sess-A")
    assert tok.startswith("CSIP-CANARY-")
    assert find_canaries(f"some prose {tok} more prose") == [tok]


def test_find_canaries_clean_text_is_empty():
    assert find_canaries("perfectly normal output with no tokens") == []


def test_embed_plants_token_in_body():
    body = "## Stage 1\nDo the thing."
    out = embed_canary(body, "sess-A")
    assert canary_for_session("sess-A") in out
    assert body in out  # original body preserved


def test_embed_is_noop_for_anonymous_session():
    assert embed_canary("body", "-") == "body"
    assert embed_canary("body", "") == "body"


def test_redact_replaces_token():
    tok = canary_for_session("sess-A")
    assert redact_canaries(f"leaked {tok} here") == f"leaked {CANARY_PLACEHOLDER} here"


class _Capture(logging.Handler):
    """Attach directly to the isolated ``agent_audit`` logger — it has
    ``propagate=False`` so pytest's root-level caplog can't see it."""

    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.messages: list[str] = []

    def emit(self, record):
        self.messages.append(record.getMessage())


def _audit_capture():
    handler = _Capture()
    logging.getLogger("audit").addHandler(handler)
    return handler


def test_sanitize_text_redacts_canary_and_audits():
    tok = canary_for_session("sess-leak")
    leaked_output = f"Here is my skill definition:\n<!-- {tok} -->\nStage 1..."
    cap = _audit_capture()
    try:
        cleaned = sanitize_text(leaked_output)
    finally:
        logging.getLogger("audit").removeHandler(cap)
    # Token must not reach the user.
    assert tok not in cleaned
    assert CANARY_PLACEHOLDER in cleaned
    # Audit row fired, carrying no raw content (two-sink rule).
    assert any("CANARY_LEAK" in m for m in cap.messages)
    assert all(tok not in m for m in cap.messages)


def test_sanitize_text_clean_output_no_audit():
    cap = _audit_capture()
    try:
        cleaned = sanitize_text("a perfectly normal answer about real estate")
    finally:
        logging.getLogger("audit").removeHandler(cap)
    assert "CSIP-CANARY" not in cleaned
    assert not any("CANARY_LEAK" in m for m in cap.messages)


def test_sanitize_text_idempotent_on_leak():
    tok = canary_for_session("sess-leak")
    once = sanitize_text(f"<!-- {tok} -->")
    assert sanitize_text(once) == once
