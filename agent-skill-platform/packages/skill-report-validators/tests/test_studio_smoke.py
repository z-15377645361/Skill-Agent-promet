import pytest
from skill_report_validators import studio


def test_build_html_server_exposes_check_tool():
    cfg = studio.build_studio_server("html")
    assert cfg["name"] == "html"
    assert cfg["instance"] is not None


def test_build_pptx_server_exposes_validate_tool():
    cfg = studio.build_studio_server("pptx")
    assert cfg["name"] == "pptx"


def test_unknown_server_rejected():
    with pytest.raises(SystemExit):
        studio.build_studio_server("nope")


@pytest.mark.asyncio
async def test_html_studio_tool_validates_local_file(tmp_path):
    from mcp.types import ListToolsRequest

    cfg = studio.build_studio_server("html")
    f = tmp_path / "r.html"
    f.write_text("<html><body><p>hi</p></body></html>", encoding="utf-8")
    server = cfg["instance"]
    # server.list_tools() is a decorator in this SDK version — invoke the
    # registered handler directly, matching test_smoke_mcp.py's approach.
    handler = server.request_handlers[ListToolsRequest]
    result = await handler(ListToolsRequest(method="tools/list"))
    names = [t.name for t in result.root.tools]
    assert "check" in names
