"""In-process MCP servers mounted by the platform runtime.

The MCP descriptor module is the source of truth for tool names and gateway
exposure. Compatibility exports remain here because runtime, tests, and startup
redaction import this package-level surface.
"""

from .descriptors import all_tool_names, gateway_server_builders

ALL_MCP_TOOL_NAMES: tuple[str, ...] = all_tool_names()
GATEWAY_SERVER_BUILDERS = gateway_server_builders()

__all__ = ["ALL_MCP_TOOL_NAMES", "GATEWAY_SERVER_BUILDERS"]
