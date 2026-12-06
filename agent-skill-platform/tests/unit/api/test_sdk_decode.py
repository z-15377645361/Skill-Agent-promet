from types import SimpleNamespace

from api.chat.sdk_decode import (
    block_input_preview,
    result_api_error_status,
    result_summary,
    thinking_text,
    tool_result_text,
)


def test_tool_result_text_joins_text_blocks():
    content = [
        SimpleNamespace(text="first"),
        SimpleNamespace(text="second"),
        SimpleNamespace(other="ignored"),
    ]

    assert tool_result_text(SimpleNamespace(content=content)) == "first second "


def test_tool_result_text_stringifies_non_list_content():
    assert tool_result_text(SimpleNamespace(content={"ok": True})) == "{'ok': True}"
    assert tool_result_text(SimpleNamespace(content=None)) == ""


def test_thinking_text_accepts_thinking_or_text_attribute():
    assert thinking_text(SimpleNamespace(thinking="deep", text="fallback")) == "deep"
    assert thinking_text(SimpleNamespace(text="fallback")) == "fallback"
    assert thinking_text(SimpleNamespace()) == ""


def test_block_input_preview_truncates_repr():
    preview = block_input_preview(SimpleNamespace(input={"q": "x" * 300}), limit=20)
    assert preview == "{'q': 'xxxxxxxxxxxxx"


def test_result_api_error_status_handles_missing_sdk_attribute():
    assert result_api_error_status(SimpleNamespace(api_error_status=429)) == 429
    assert result_api_error_status(SimpleNamespace()) is None


def test_result_summary_hides_optional_sdk_fields():
    msg = SimpleNamespace(
        result="body",
        api_error_status=529,
        is_error=True,
        subtype="upstream_error",
        session_id="sdk-1",
        duration_ms=123,
        total_cost_usd=0.02,
        usage={"model": "claude-x", "input_tokens": 1},
        model_usage={"claude-x": {"input_tokens": 1}},
        stop_reason="end_turn",
        num_turns=3,
    )

    summary = result_summary(msg)

    assert summary.result_text == "body"
    assert summary.api_error_status == 529
    assert summary.is_error is True
    assert summary.subtype == "upstream_error"
    assert summary.session_id == "sdk-1"
    assert summary.duration_ms == 123
    assert summary.cost_usd == 0.02
    assert summary.usage == {"model": "claude-x", "input_tokens": 1}
    assert summary.model_usage == {"claude-x": {"input_tokens": 1}}
    assert summary.model_name == "claude-x"
    assert summary.stop_reason == "end_turn"
    assert summary.num_turns == 3


def test_result_summary_defaults_missing_fields():
    summary = result_summary(SimpleNamespace())

    assert summary.result_text == ""
    assert summary.api_error_status is None
    assert summary.is_error is False
    assert summary.subtype is None
    assert summary.session_id is None
    assert summary.duration_ms is None
    assert summary.cost_usd is None
    assert summary.usage is None
    assert summary.model_usage is None
    assert summary.model_name is None
    assert summary.stop_reason is None
    assert summary.num_turns is None
