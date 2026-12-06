from gateway.app import _TOOL_NAMES_BY_SERVER
from mcp_servers import GATEWAY_SERVER_BUILDERS
from mcp_servers.descriptors import (
    GATEWAY_SERVER_DESCRIPTORS,
    MCP_SERVER_DESCRIPTORS,
    all_tool_names,
    tool_names_by_server,
)


def test_registry_has_stateless_servers():
    assert set(GATEWAY_SERVER_BUILDERS) == {"online", "amap", "knowledge_qa", "figures"}


def test_registry_excludes_platform_audit_server():
    assert "platform" not in GATEWAY_SERVER_BUILDERS


def test_registry_values_are_zero_arg_callables():
    import inspect

    for name, builder in GATEWAY_SERVER_BUILDERS.items():
        sig = inspect.signature(builder)
        assert len(sig.parameters) == 0, f"{name} builder must take no args"


def test_tool_names_by_server_matches_gateway_server_builders():
    """Catalog map and builder registry must cover the same servers (zero-drift guard)."""
    assert set(_TOOL_NAMES_BY_SERVER) == set(GATEWAY_SERVER_BUILDERS)


def test_gateway_registry_comes_from_server_descriptors():
    """Gateway exposure is declared once on the MCP server descriptor seam."""
    assert set(GATEWAY_SERVER_BUILDERS) == {
        d.name for d in GATEWAY_SERVER_DESCRIPTORS
    }
    assert {
        d.name: d.tool_names for d in GATEWAY_SERVER_DESCRIPTORS
    } == _TOOL_NAMES_BY_SERVER


def test_all_tool_names_come_from_server_descriptors():
    """The redaction aggregate should not have a parallel hand-maintained list."""
    expected = tuple(
        tool_name
        for descriptor in MCP_SERVER_DESCRIPTORS
        for tool_name in descriptor.tool_names
    )
    assert all_tool_names() == expected


def test_tool_names_by_server_covers_all_descriptors():
    """Runtime config should consume tool names from the descriptor catalog."""
    assert tool_names_by_server() == {
        descriptor.name: descriptor.tool_names
        for descriptor in MCP_SERVER_DESCRIPTORS
    }
