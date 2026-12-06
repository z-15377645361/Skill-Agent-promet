import json

from mcp_servers._tool_result import (
    error_result,
    json_result,
    text_result,
    token_result,
)


def test_text_result_uses_standard_mcp_text_envelope():
    assert text_result("hello") == {"content": [{"type": "text", "text": "hello"}]}


def test_error_result_sets_is_error_flag():
    assert error_result("bad") == {
        "content": [{"type": "text", "text": "bad"}],
        "is_error": True,
    }


def test_json_result_serializes_as_pretty_utf8_json_text():
    result = json_result({"ok": True, "message": "中文"})
    assert "is_error" not in result
    payload = result["content"][0]["text"]
    assert json.loads(payload) == {"ok": True, "message": "中文"}
    assert "中文" in payload


def test_token_result_reuses_text_envelope_and_optional_error_flag():
    assert token_result("[ok]", "detail") == {
        "content": [{"type": "text", "text": "[ok] detail"}]
    }
    assert token_result("[err]", "detail", is_error=True)["is_error"] is True
