"""锁死:studio 与平台运行时工具身份一致(同源常量,不应漂移)。"""
from skill_report_validators import html as pkg_html
from skill_report_validators import pptx as pkg_pptx

from mcp_servers import html_check
from mcp_servers import pptx as plat_pptx


def test_html_tool_identity_shared():
    assert (f"mcp__{pkg_html.SERVER_NAME}__{pkg_html.TOOL_NAME}",) == html_check.TOOL_NAMES
    assert html_check._TOOL_NAME == pkg_html.TOOL_NAME
    assert html_check._SERVER_NAME == pkg_html.SERVER_NAME


def test_pptx_tool_identity_shared():
    assert (f"mcp__{pkg_pptx.SERVER_NAME}__{pkg_pptx.TOOL_NAME}",) == plat_pptx.TOOL_NAMES
    assert plat_pptx._TOOL_NAME == pkg_pptx.TOOL_NAME
    assert plat_pptx._SERVER_NAME == pkg_pptx.SERVER_NAME


def test_html_pptx_not_on_gateway():
    from mcp_servers import GATEWAY_SERVER_BUILDERS
    assert "html" not in GATEWAY_SERVER_BUILDERS
    assert "pptx" not in GATEWAY_SERVER_BUILDERS


def test_tool_names_still_in_denylist_source():
    from mcp_servers import ALL_MCP_TOOL_NAMES
    assert f"mcp__{pkg_html.SERVER_NAME}__{pkg_html.TOOL_NAME}" in ALL_MCP_TOOL_NAMES
    assert f"mcp__{pkg_pptx.SERVER_NAME}__{pkg_pptx.TOOL_NAME}" in ALL_MCP_TOOL_NAMES
