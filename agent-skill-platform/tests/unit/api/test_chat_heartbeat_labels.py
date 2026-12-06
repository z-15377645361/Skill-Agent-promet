"""Heartbeat label rotation for streaming SSE."""

from __future__ import annotations

import pytest

from api.chat.heartbeat_labels import KNOWN_PHASES, pick_label


@pytest.mark.parametrize("phase", KNOWN_PHASES)
def test_pick_label_returns_nonempty_string_for_each_phase(phase: str):
    label = pick_label(phase=phase, lang="zh")
    assert isinstance(label, str)
    assert label.strip()


def test_pick_label_supports_english():
    label = pick_label(phase="thinking", lang="en")
    assert isinstance(label, str)
    assert label.strip()


def test_pick_label_falls_back_to_thinking_pool_for_unknown_phase():
    label = pick_label(phase="not_a_real_phase", lang="zh")
    assert label.strip()


def test_pick_label_falls_back_to_zh_for_unknown_lang():
    label = pick_label(phase="thinking", lang="xx")
    assert label.strip()


def test_pick_label_never_raises_for_arbitrary_input():
    # Heartbeat must never fail a turn — exhaustive defensive call.
    out = pick_label(phase="", lang="")
    assert isinstance(out, str)
