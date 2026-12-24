"""End-to-end MCP smoke test.

Starts the stdio server, lists its tools, records a decision, reads status and
closes the decision.  Run from the project root with the mcp package installed:

    python examples/smoke_mcp.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mcp import ClientSession  # noqa: E402
from mcp.client.stdio import StdioServerParameters, stdio_client  # noqa: E402

from decision_journal import Journal  # noqa: E402


def payload(result) -> dict:
    text = result.content[0].text
    return json.loads(text)


async def run(db_path: str) -> int:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "decision_journal.mcp_server", "--db", db_path],
        cwd=str(ROOT),
        env={**os.environ, "PYTHONPATH": str(ROOT)},
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            listed = await session.list_tools()
            names = [tool.name for tool in listed.tools]
            assert "journal_record_decision" in names, names
            assert "journal_context" in names, names
            print(f"tools: {len(names)}")

            decided = payload(
                await session.call_tool(
                    "journal_record_decision",
                    {
                        "symbol": "AAPL",
                        "action": "BUY",
                        "thesis": "MCP smoke test breakout",
                        "quantity": "10",
                        "stop_price": "95",
                        "confidence": 65,
                    },
                )
            )
            assert decided["ok"], decided
            decision_id = decided["id"]

            filled = payload(
                await session.call_tool(
                    "journal_record_fill",
                    {
                        "decision_id": decision_id,
                        "side": "BUY",
                        "quantity": "10",
                        "price": "100",
                        "fee": "1",
                    },
                )
            )
            assert filled["ok"], filled

            closed = payload(
                await session.call_tool(
                    "journal_close_decision",
                    {
                        "decision_id": decision_id,
                        "exit_price": "110",
                        "fees": "1",
                        "note": "smoke test exit",
                    },
                )
            )
            assert closed["outcome"] == "win", closed
            print(f"closed decision {decision_id}: {closed['realized_pnl']}")

            status = payload(await session.call_tool("journal_status", {}))
            assert status["counts"]["closed"] == 1, status
            context = payload(
                await session.call_tool("journal_context", {"max_chars": 1500})
            )
            assert "MCP smoke test breakout" in context["text"], context
            print(f"context chars: {context['chars']}")
    return 0


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = os.path.join(tmp, "mcp-smoke.db")
        Journal.create(db_path, name="mcp-smoke", starting_cash="1000").close()
        return asyncio.run(run(db_path))


if __name__ == "__main__":
    raise SystemExit(main())
