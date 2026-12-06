import pytest
from skill_report_validators import html


async def _no_node(_script: str):
    # js_checker 桩:跳过 node，单测不依赖 node 环境
    return None


@pytest.mark.asyncio
async def test_missing_render_call_flags_failure():
    bad = "<html><body><div data-fig-id='a'></div></body></html>"
    out = await html.validate_html(bad, js_checker=_no_node)
    assert out["ok"] is False
    assert out["failure_count"] >= 1


@pytest.mark.asyncio
async def test_clean_minimal_html_ok():
    out = await html.validate_html(
        "<html><body><p>hi</p></body></html>", js_checker=_no_node
    )
    assert out["ok"] is True


def test_constants_match_tool_identity():
    assert html.SERVER_NAME == "html"
    assert html.TOOL_NAME == "check"
    assert html.PATH_INPUT_SCHEMA["type"] == "object"
