"""作者侧本地 studio:把 html/pptx 校验器经 stdio 暴露为 MCP server。

平台运行时按 workspace 路径读文件;studio 在作者机器上按本地 path 读文件 ——
工具名(mcp__html__check / mcp__pptx__validate_deck)与平台逐字一致,校验核同源。
无网络、无 secret。
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from claude_agent_sdk import create_sdk_mcp_server, tool

from . import html as html_mod
from . import pptx as pptx_mod


def _wrap(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "content": [
            {"type": "text", "text": json.dumps(result, ensure_ascii=False, indent=2)}
        ]
    }


def _build_html() -> Any:
    @tool(html_mod.TOOL_NAME, html_mod.TOOL_DESCRIPTION, html_mod.PATH_INPUT_SCHEMA)
    async def check(args: dict[str, Any]) -> dict[str, Any]:
        rel = (args.get("path") or "").strip()
        if not rel:
            return html_mod.err("pass `path`: the report HTML file path")
        target = Path(rel).expanduser()
        if not target.is_file():
            return html_mod.err(f"report not found at {rel!r}")
        text = target.read_text(encoding="utf-8", errors="replace")
        return _wrap(await html_mod.validate_html(text))

    return create_sdk_mcp_server(name=html_mod.SERVER_NAME, tools=[check])


def _build_pptx() -> Any:
    @tool(pptx_mod.TOOL_NAME, pptx_mod.TOOL_DESCRIPTION, pptx_mod.PATH_INPUT_SCHEMA)
    async def validate_deck(args: dict[str, Any]) -> dict[str, Any]:
        rel = (args.get("path") or pptx_mod.DEFAULT_DECK).strip()
        target = Path(rel).expanduser()
        if not target.is_file():
            return pptx_mod.err(f"deck not found at {rel!r} — compile it first")
        return _wrap(pptx_mod.validate_deck_file(target))

    return create_sdk_mcp_server(name=pptx_mod.SERVER_NAME, tools=[validate_deck])


_BUILDERS = {"html": _build_html, "pptx": _build_pptx}


def build_studio_server(name: str) -> Any:
    if name not in _BUILDERS:
        raise SystemExit(
            f"unknown server {name!r}; expected one of {sorted(_BUILDERS)}"
        )
    return _BUILDERS[name]()


async def _run(name: str) -> None:
    from mcp.server.stdio import stdio_server

    server = build_studio_server(name)["instance"]
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or args[0] not in _BUILDERS:
        raise SystemExit("usage: python -m skill_report_validators.studio <html|pptx>")
    asyncio.run(_run(args[0]))


if __name__ == "__main__":
    main()
