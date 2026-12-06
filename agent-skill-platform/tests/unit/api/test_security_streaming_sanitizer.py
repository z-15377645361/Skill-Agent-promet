"""StreamingSanitizer — sliding-window path scrub + output-pattern scan."""

from __future__ import annotations

from security.streaming_sanitizer import StreamingSanitizer


def test_emits_safe_prefix_when_buffer_exceeds_window():
    """Once buffer > window, the leading text should be returned cleaned."""
    s = StreamingSanitizer(window=64)
    chunk = "lorem ipsum dolor sit amet " * 4  # ~108 chars, no paths
    out = s.feed(chunk)
    assert len(out) > 0
    assert out + s.flush() == chunk  # round-trip equality on plain text


def test_no_emit_until_buffer_exceeds_window():
    s = StreamingSanitizer(window=128)
    out = s.feed("short")
    assert out == ""  # nothing emitted yet
    assert s.flush() == "short"


def test_replaces_user_home_path_emitted_in_one_chunk():
    s = StreamingSanitizer(window=128)
    out = s.feed("see /Users/alice/secret/file.txt for details") + s.flush()
    assert "/Users/alice/secret/file.txt" not in out
    assert "[结果文件]" in out


def test_replaces_path_split_across_two_feeds():
    """Path string arriving in two pieces must still be replaced — that's the
    whole point of holding a tail buffer."""
    s = StreamingSanitizer(window=128)
    out = s.feed("see /Users/al")
    out += s.feed("ice/secret.txt now")
    out += s.flush()
    assert "/Users/alice/secret.txt" not in out
    assert "[结果文件]" in out


def test_flush_drains_remaining_buffer_sanitized():
    s = StreamingSanitizer(window=128)
    s.feed("prefix /Users/bob/x.md")
    out = s.flush()
    assert "/Users/bob/x.md" not in out


def test_flush_is_idempotent_after_first_call():
    s = StreamingSanitizer(window=128)
    s.feed("hello world")
    first = s.flush()
    second = s.flush()
    assert first == "hello world"
    assert second == ""


def test_feed_after_flush_works():
    s = StreamingSanitizer(window=64)
    s.feed("first batch")
    s.flush()
    out = s.feed("second batch /Users/x/y") + s.flush()
    assert "/Users/x/y" not in out


def test_idempotent_on_empty_input():
    s = StreamingSanitizer(window=64)
    assert s.feed("") == ""
    assert s.flush() == ""


def test_invalid_window_raises():
    import pytest
    with pytest.raises(ValueError):
        StreamingSanitizer(window=0)


# ---------------------------------------------------------------------------
# Cross-feed coverage for the new sanitize families (URL / token / JWT).
# All have to fit inside the window for split-feed redaction to work — the
# default 1024 in production easily accommodates them; tests use 128.
# ---------------------------------------------------------------------------


def test_replaces_ip_url_split_across_two_feeds():
    s = StreamingSanitizer(window=128)
    out = s.feed("connect to http://192.168")
    out += s.feed(".1.10/api now")
    out += s.flush()
    assert "192.168.1.10" not in out
    assert "[URL]" in out


def test_replaces_token_assignment_split_across_two_feeds():
    s = StreamingSanitizer(window=128)
    out = s.feed("env has token=abc")
    out += s.feed("123def in scope")
    out += s.flush()
    assert "abc123def" not in out
    assert "[REDACTED]" in out


def test_replaces_jwt_split_across_two_feeds():
    s = StreamingSanitizer(window=128)
    out = s.feed("got jwt eyJabc.eyJ")
    out += s.feed("def.signature now")
    out += s.flush()
    assert "eyJabc.eyJdef.signature" not in out
    assert "[REDACTED]" in out


def test_replaces_token_is_quoted_split_across_feeds():
    s = StreamingSanitizer(window=128)
    out = s.feed("the token is `12")
    out += s.feed("3123` now")
    out += s.flush()
    assert "123123" not in out
    assert "[REDACTED]" in out
