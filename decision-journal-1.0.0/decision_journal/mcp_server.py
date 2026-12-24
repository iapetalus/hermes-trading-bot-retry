"""Optional stdio MCP server for Hermes or any MCP client.

The ``mcp`` package is imported only when the server starts, so the journal
itself stays dependency-free.  Tools and behaviour are identical to
``decision_journal.tools``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from typing import Any

from .core import Journal
from .tools import TOOLS, call_tool

logger = logging.getLogger("decision_journal.mcp")


def _make_server(journal: Journal) -> Any:
    from mcp import types
    from mcp.server import Server

    async def on_list_tools(ctx: Any, params: Any) -> Any:
        return types.ListToolsResult(tools=[types.Tool(**item) for item in TOOLS])

    async def on_call_tool(ctx: Any, params: Any) -> Any:
        result = call_tool(journal, params.name, params.arguments or {})
        return types.CallToolResult(
            content=[
                types.TextContent(
                    type="text",
                    text=json.dumps(result, ensure_ascii=False, separators=(",", ":")),
                )
            ],
            isError=result.get("ok") is False,
        )

    return Server(
        "decision-journal",
        version="1.0.0",
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
    )


def _serve(journal: Journal) -> None:
    from mcp.server.stdio import stdio_server

    server = _make_server(journal)

    async def run() -> None:
        async with stdio_server() as (read_stream, write_stream):
            await server.run(
                read_stream,
                write_stream,
                server.create_initialization_options(),
            )

    asyncio.run(run())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the decision journal MCP server.")
    parser.add_argument("--db", default="journal.db", help="path to journal.db")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        import mcp  # noqa: F401
    except ImportError:
        logger.error("the optional 'mcp' package is not installed (pip install mcp)")
        return 1

    journal: Journal | None = None
    try:
        journal = Journal(args.db)
        _serve(journal)
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception:
        logger.exception("MCP server failed")
        return 1
    finally:
        if journal is not None:
            journal.close()


if __name__ == "__main__":
    raise SystemExit(main())
