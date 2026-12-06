"""MCP server descriptors used by runtime, gateway, and redaction.

Each descriptor names one platform-owned MCP server and carries the tool names
the model may see. Gateway exposure is declared here too, so the gateway
catalog and the runtime redaction aggregate cannot drift apart.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .amap import TOOL_NAMES as AMAP_TOOL_NAMES
from .amap import build_amap_server
from .csip_state import TOOL_NAMES as PLATFORM_TOOL_NAMES
from .csip_state import build_platform_server
from .figures import TOOL_NAMES as FIGURES_TOOL_NAMES
from .figures import build_figures_server
from .html_check import TOOL_NAMES as HTML_TOOL_NAMES
from .knowledge_qa import TOOL_NAMES as KB_TOOL_NAMES
from .knowledge_qa import build_knowledge_qa_server
from .online_search import TOOL_NAMES as ONLINE_TOOL_NAMES
from .online_search import build_online_search_server
from .pptx import TOOL_NAMES as PPTX_TOOL_NAMES

ServerBuilder = Callable[[], dict[str, Any] | None]


@dataclass(frozen=True)
class McpServerDescriptor:
    name: str
    tool_names: tuple[str, ...]
    builder: ServerBuilder | None = None
    gateway_exposed: bool = False


MCP_SERVER_DESCRIPTORS: tuple[McpServerDescriptor, ...] = (
    McpServerDescriptor(
        name="platform",
        tool_names=PLATFORM_TOOL_NAMES,
        builder=build_platform_server,
        gateway_exposed=False,
    ),
    McpServerDescriptor(
        name="online",
        tool_names=ONLINE_TOOL_NAMES,
        builder=build_online_search_server,
        gateway_exposed=True,
    ),
    McpServerDescriptor(
        name="knowledge_qa",
        tool_names=KB_TOOL_NAMES,
        builder=build_knowledge_qa_server,
        gateway_exposed=True,
    ),
    McpServerDescriptor(
        name="amap",
        tool_names=AMAP_TOOL_NAMES,
        builder=build_amap_server,
        gateway_exposed=True,
    ),
    McpServerDescriptor(
        name="figures",
        tool_names=FIGURES_TOOL_NAMES,
        builder=build_figures_server,
        gateway_exposed=True,
    ),
    # html and pptx are runtime/studio tools with per-workspace builders, so
    # they are intentionally not exposed through the shared gateway registry.
    McpServerDescriptor(name="pptx", tool_names=PPTX_TOOL_NAMES),
    McpServerDescriptor(name="html", tool_names=HTML_TOOL_NAMES),
)

GATEWAY_SERVER_DESCRIPTORS: tuple[McpServerDescriptor, ...] = tuple(
    d for d in MCP_SERVER_DESCRIPTORS if d.gateway_exposed
)


def all_tool_names() -> tuple[str, ...]:
    return tuple(
        tool_name
        for descriptor in MCP_SERVER_DESCRIPTORS
        for tool_name in descriptor.tool_names
    )


def gateway_server_builders() -> dict[str, ServerBuilder]:
    return {
        descriptor.name: descriptor.builder
        for descriptor in GATEWAY_SERVER_DESCRIPTORS
        if descriptor.builder is not None
    }


def gateway_tool_names_by_server() -> dict[str, tuple[str, ...]]:
    return {
        descriptor.name: descriptor.tool_names
        for descriptor in GATEWAY_SERVER_DESCRIPTORS
    }


def tool_names_by_server() -> dict[str, tuple[str, ...]]:
    return {
        descriptor.name: descriptor.tool_names for descriptor in MCP_SERVER_DESCRIPTORS
    }


__all__ = [
    "GATEWAY_SERVER_DESCRIPTORS",
    "MCP_SERVER_DESCRIPTORS",
    "McpServerDescriptor",
    "ServerBuilder",
    "all_tool_names",
    "gateway_server_builders",
    "gateway_tool_names_by_server",
    "tool_names_by_server",
]
