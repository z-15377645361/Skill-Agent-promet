"""Per-session skill content registry — verbatim leak scrub."""

from __future__ import annotations

import pytest

from _logging import session_context
from security import skill_registry as sr


@pytest.fixture(autouse=True)
def _reset_registry():
    """Each test starts with an empty registry; never leak fingerprints
    across tests."""
    yield
    # Snapshot then drop everything — _registry is module-private.
    with sr._lock:
        sr._registry.clear()


# ---------------------------------------------------------------------------
# extract_fingerprints — only distinctive sentences survive
# ---------------------------------------------------------------------------


def test_extracts_long_distinctive_sentences():
    content = (
        "## Overview\n"
        "This skill helps you draft a market research brief that emphasises "
        "competitive positioning and TAM sizing.\n"
        "Be concise.\n"  # too short — should drop
        "Always end with a [STATE: ...] marker on its own line.\n"
    )
    fps = sr._extract_fingerprints(content)
    assert any("competitive positioning and TAM sizing" in fp for fp in fps)
    # Short fragments get dropped.
    assert "Be concise" not in fps
    assert "## Overview" not in fps


def test_extracts_dedupe_and_caps_count():
    """Repeats are collapsed; overall count is bounded."""
    sentence = "x" * 50  # >= _MIN_FINGERPRINT_LEN
    content = "\n".join([sentence] * 500)
    fps = sr._extract_fingerprints(content)
    assert len(fps) == 1


def test_fingerprints_sorted_by_length_desc():
    short = "y" * 50
    long_ = "z" * 200
    content = f"{short}\n{long_}"
    fps = sr._extract_fingerprints(content)
    assert len(fps[0]) >= len(fps[-1])


def test_extracts_returns_empty_for_empty_content():
    assert sr._extract_fingerprints("") == []


# ---------------------------------------------------------------------------
# register / unregister / has_session
# ---------------------------------------------------------------------------


def test_register_then_has_session():
    sr.register_skill_content("sid-1", "x" * 60)
    assert sr.has_session("sid-1") is True


def test_register_with_blank_session_id_is_noop():
    """Sessions are bound during a turn; tests / CLI calls outside a
    session shouldn't accidentally register against the ``-`` sentinel."""
    sr.register_skill_content("", "x" * 60)
    sr.register_skill_content("-", "x" * 60)
    assert not sr.has_session("")
    assert not sr.has_session("-")


def test_register_replaces_previous_content():
    """Re-registering replaces the previous set entirely — doesn't accumulate."""
    sr.register_skill_content("sid-2", "first sentence is " + "a" * 40)
    sr.register_skill_content("sid-2", "second sentence is " + "b" * 40)
    with sr._lock:
        fps = sr._registry["sid-2"]
    assert any("b" * 40 in fp for fp in fps)
    assert not any("a" * 40 in fp for fp in fps)
    assert not any("first sentence" in fp for fp in fps)


def test_unregister_drops_session():
    sr.register_skill_content("sid-3", "content " + "x" * 50)
    sr.unregister_skill_content("sid-3")
    assert sr.has_session("sid-3") is False


def test_unregister_unknown_session_is_noop():
    sr.unregister_skill_content("never-registered")  # must not raise


# ---------------------------------------------------------------------------
# scrub_skill_text — substring redaction with contextvar lookup
# ---------------------------------------------------------------------------


def test_scrub_replaces_registered_substring():
    sentence = "Always include the competitive positioning section before drafting."
    sr.register_skill_content("sid-4", sentence)
    with session_context("sid-4"):
        out = sr.scrub_skill_text(f"My step is: {sentence} Then I'll move on.")
    assert sentence not in out
    assert "[REDACTED:skill]" in out


def test_scrub_no_session_bound_returns_text_unchanged():
    sr.register_skill_content("sid-5", "A" * 60)
    # No ``session_context`` wrapper → contextvar default is ``-``.
    out = sr.scrub_skill_text("A" * 60 + " trailing")
    assert "[REDACTED:skill]" not in out


def test_scrub_explicit_session_overrides_contextvar():
    sentence = "skill-specific guidance " + "z" * 40
    sr.register_skill_content("sid-6", sentence)
    out = sr.scrub_skill_text(sentence, session_id="sid-6")
    assert sentence not in out
    assert "[REDACTED:skill]" in out


def test_scrub_unregistered_session_returns_text_unchanged():
    out = sr.scrub_skill_text("anything", session_id="not-registered")
    assert out == "anything"


def test_scrub_replaces_multiple_occurrences():
    sentence = "echo me " + "k" * 50
    sr.register_skill_content("sid-7", sentence)
    text = f"{sentence} and again {sentence} here"
    out = sr.scrub_skill_text(text, session_id="sid-7")
    assert sentence not in out
    assert out.count("[REDACTED:skill]") == 2


def test_scrub_empty_text_returns_unchanged():
    sr.register_skill_content("sid-8", "x" * 60)
    assert sr.scrub_skill_text("", session_id="sid-8") == ""


def test_scrub_idempotent():
    """Once a fingerprint is replaced with the placeholder, scrubbing
    again is a no-op (placeholder never matches the SKILL.md content)."""
    sentence = "important " + "q" * 50
    sr.register_skill_content("sid-9", sentence)
    once = sr.scrub_skill_text(f"prefix {sentence} suffix", session_id="sid-9")
    twice = sr.scrub_skill_text(once, session_id="sid-9")
    assert twice == once


def test_scrub_longer_match_preferred_over_shorter():
    """Sort order ensures the longest fingerprint is replaced first.
    Otherwise a short prefix could chop the longer match into pieces."""
    short = "common phrase " + "p" * 30
    long_ = short + " continued for many additional characters here"
    content = f"{short}\n{long_}"
    sr.register_skill_content("sid-10", content)
    out = sr.scrub_skill_text(long_, session_id="sid-10")
    assert long_ not in out
    # The shorter substring also gets normalised in the same call.
    assert short not in out


# ---------------------------------------------------------------------------
# Integration with sanitize_text — the contextvar wiring is exercised here.
# ---------------------------------------------------------------------------


def test_sanitize_text_applies_skill_scrub_under_session_context():
    from security.sanitize import sanitize_text
    sentence = "the model must always cite three sources " + "e" * 30
    sr.register_skill_content("sid-11", sentence)
    with session_context("sid-11"):
        out = sanitize_text(f"My note: {sentence}")
    assert sentence not in out
    assert "[REDACTED:skill]" in out


def test_sanitize_text_skill_scrub_no_op_outside_session():
    from security.sanitize import sanitize_text
    sentence = "a particular phrase " + "g" * 50
    sr.register_skill_content("sid-12", sentence)
    out = sanitize_text(f"My note: {sentence}")  # no session_context
    assert "[REDACTED:skill]" not in out
