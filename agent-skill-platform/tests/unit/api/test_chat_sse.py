"""SSE event encoding."""

from __future__ import annotations

import json

from api.chat.sse import encode_event


def test_encodes_event_with_type_id_and_json_data():
    out = encode_event(event="text_chunk", id="42", data={"text": "hi"})
    assert out.startswith("event: text_chunk\n")
    assert "id: 42\n" in out
    payload_line = next(ln for ln in out.split("\n") if ln.startswith("data: "))
    assert json.loads(payload_line[len("data: "):]) == {"text": "hi"}
    assert out.endswith("\n\n")


def test_encodes_unicode_payload_without_escaping():
    out = encode_event(event="heartbeat", id="1", data={"label": "正在沉思"})
    assert "正在沉思" in out


def test_encodes_done_event_with_empty_data():
    out = encode_event(event="done", id="99", data={})
    assert "event: done\n" in out
    assert "data: {}\n" in out


def test_encodes_nested_dict_data():
    out = encode_event(event="state", id="1", data={"status": "completed", "stage_id": "s1"})
    payload = next(ln for ln in out.split("\n") if ln.startswith("data: "))[len("data: "):]
    assert json.loads(payload) == {"status": "completed", "stage_id": "s1"}
