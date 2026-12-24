"""JSON tool surface for an LLM agent.

``TOOLS`` holds JSON-Schema definitions; ``call_tool`` dispatches one call and
always returns a JSON-serialisable dict.  The same functions back the optional
MCP server, so Hermes sees identical behaviour whichever way it connects.
"""

from __future__ import annotations

import json
from typing import Any, Callable

from .core import Journal, JournalError, parse_time

TOOLS: list[dict[str, Any]] = [
    {
        "name": "journal_status",
        "description": (
            "Account snapshot: cash, positions, equity, open decisions and the "
            "closed-decision scorecard."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "journal_context",
        "description": (
            "Compact prompt-ready summary of the journal: money, open decisions, "
            "recent outcomes, per-setup win rates and lessons. Call this before "
            "making a new decision."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "max_chars": {"type": "integer", "minimum": 400, "maximum": 20000},
                "recent": {"type": "integer", "minimum": 1, "maximum": 30},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "journal_record_decision",
        "description": (
            "Record a trading decision before acting. Thesis and invalidation are "
            "what make the journal useful later; include the signals you used in "
            "context."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "action": {
                    "type": "string",
                    "enum": ["BUY", "SELL", "SHORT", "COVER", "HOLD", "SKIP"],
                },
                "thesis": {"type": "string", "maxLength": 8000},
                "quantity": {"type": ["string", "number"]},
                "order_type": {"type": "string", "enum": ["MARKET", "LIMIT"]},
                "limit_price": {"type": ["string", "number"]},
                "stop_price": {"type": ["string", "number"]},
                "target_price": {"type": ["string", "number"]},
                "confidence": {"type": "integer", "minimum": 1, "maximum": 100},
                "horizon_days": {"type": "integer", "minimum": 1, "maximum": 3650},
                "invalidation": {"type": "string", "maxLength": 2000},
                "setup": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 10},
                "context": {"type": "object"},
                "decided_at": {"type": "string"},
                "revises_id": {"type": "integer"},
            },
            "required": ["symbol", "action", "thesis"],
            "additionalProperties": False,
        },
    },
    {
        "name": "journal_record_fill",
        "description": "Attach an execution fill (price and quantity actually traded) to a decision.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "decision_id": {"type": "integer"},
                "side": {"type": "string", "enum": ["BUY", "SELL"]},
                "quantity": {"type": ["string", "number"]},
                "price": {"type": ["string", "number"]},
                "fee": {"type": ["string", "number"]},
                "filled_at": {"type": "string"},
                "external_id": {"type": "string"},
            },
            "required": ["decision_id", "side", "quantity", "price"],
            "additionalProperties": False,
        },
    },
    {
        "name": "journal_close_decision",
        "description": (
            "Settle an open decision with its result. Give pnl directly, or an "
            "exit_price plus entry_price when fills were not recorded. HOLD/SKIP "
            "decisions can be closed with only a quality and note."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "decision_id": {"type": "integer"},
                "exit_price": {"type": ["string", "number"]},
                "entry_price": {"type": ["string", "number"]},
                "pnl": {"type": ["string", "number"]},
                "fees": {"type": ["string", "number"]},
                "closed_at": {"type": "string"},
                "note": {"type": "string", "maxLength": 4000},
                "quality": {"type": "string", "enum": ["good", "bad", "neutral"]},
                "r_multiple": {"type": ["string", "number"]},
            },
            "required": ["decision_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "journal_void_decision",
        "description": "Mark an open decision as recorded by mistake, with a reason. Nothing is deleted.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "decision_id": {"type": "integer"},
                "reason": {"type": "string", "maxLength": 1000},
            },
            "required": ["decision_id", "reason"],
            "additionalProperties": False,
        },
    },
    {
        "name": "journal_review_decision",
        "description": (
            "Add a retrospective quality judgement (good/bad/neutral) and notes "
            "to a decision. Decision quality is separate from whether it made money."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "decision_id": {"type": "integer"},
                "quality": {"type": "string", "enum": ["good", "bad", "neutral"]},
                "note": {"type": "string", "maxLength": 4000},
            },
            "required": ["decision_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "journal_record_snapshot",
        "description": (
            "Record cash and current holdings so the journal can show virtual "
            "money, returns and drawdown. Repeating the same timestamp replaces it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "cash": {"type": ["string", "number"]},
                "positions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "symbol": {"type": "string"},
                            "quantity": {"type": ["string", "number"]},
                            "avg_cost": {"type": ["string", "number"]},
                            "last_price": {"type": ["string", "number"]},
                        },
                        "required": ["symbol", "quantity", "last_price"],
                    },
                },
                "as_of": {"type": "string"},
                "source": {"type": "string"},
                "note": {"type": "string"},
            },
            "required": ["cash"],
            "additionalProperties": False,
        },
    },
    {
        "name": "journal_add_note",
        "description": (
            "Add a free-form note. Use kind='lesson' for a rule you want future "
            "decisions to see in the context pack."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "body": {"type": "string", "maxLength": 8000},
                "kind": {"type": "string", "enum": ["note", "lesson", "review", "market"]},
                "decision_id": {"type": "integer"},
                "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 10},
                "created_at": {"type": "string"},
            },
            "required": ["body"],
            "additionalProperties": False,
        },
    },
    {
        "name": "journal_query",
        "description": "Query decisions with filters; returns newest first with fill summaries.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string"},
                "action": {"type": "string"},
                "status": {"type": "string", "enum": ["open", "closed", "void"]},
                "outcome": {"type": "string", "enum": ["win", "loss", "flat"]},
                "setup": {"type": "string"},
                "tag": {"type": "string"},
                "text": {"type": "string"},
                "since": {"type": "string"},
                "until": {"type": "string"},
                "min_confidence": {"type": "integer"},
                "max_confidence": {"type": "integer"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 500},
                "offset": {"type": "integer", "minimum": 0},
                "include_fills": {"type": "boolean"},
                "order": {"type": "string", "enum": ["newest", "oldest"]},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "journal_get_decision",
        "description": "Read one decision in full, including its fills.",
        "inputSchema": {
            "type": "object",
            "properties": {"decision_id": {"type": "integer"}},
            "required": ["decision_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "journal_stats",
        "description": (
            "Aggregate performance: win rate, expectancy, R multiples, profit "
            "factor, streaks, equity drawdown, and breakdowns by setup, symbol and "
            "confidence."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "since": {"type": "string"},
                "until": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "journal_render",
        "description": "Rebuild the human-readable Markdown journal from the database.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "timezone": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
]


def _optional_time(args: dict[str, Any], key: str) -> Any:
    value = args.get(key)
    return None if value is None else parse_time(value, key)


def _dispatch(journal: Journal) -> dict[str, Callable[[dict[str, Any]], dict[str, Any]]]:
    def status(args: dict[str, Any]) -> dict[str, Any]:
        return journal.status()

    def context(args: dict[str, Any]) -> dict[str, Any]:
        max_chars = args.get("max_chars", 6000)
        recent = args.get("recent", 8)
        text = journal.context_pack(
            max_chars=int(max_chars), recent=int(recent), timezone_name="UTC"
        )
        return {"ok": True, "chars": len(text), "text": text}

    def decide(args: dict[str, Any]) -> dict[str, Any]:
        context_value = args.get("context")
        if isinstance(context_value, str):
            try:
                context_value = json.loads(context_value)
            except json.JSONDecodeError as exc:
                raise JournalError("INVALID_CONTEXT", f"context is not valid JSON: {exc}") from exc
        return journal.decide(
            args["symbol"],
            args["action"],
            args["thesis"],
            quantity=args.get("quantity"),
            order_type=args.get("order_type"),
            limit_price=args.get("limit_price"),
            stop_price=args.get("stop_price"),
            target_price=args.get("target_price"),
            confidence=args.get("confidence"),
            horizon_days=args.get("horizon_days"),
            invalidation=args.get("invalidation"),
            setup=args.get("setup"),
            tags=args.get("tags"),
            context=context_value,
            decided_at=_optional_time(args, "decided_at"),
            revises_id=args.get("revises_id"),
        )

    def fill(args: dict[str, Any]) -> dict[str, Any]:
        return journal.record_fill(
            args["decision_id"],
            args["side"],
            args["quantity"],
            args["price"],
            fee=args.get("fee", "0"),
            filled_at=_optional_time(args, "filled_at"),
            external_id=args.get("external_id"),
        )

    def close(args: dict[str, Any]) -> dict[str, Any]:
        return journal.close_decision(
            args["decision_id"],
            exit_price=args.get("exit_price"),
            entry_price=args.get("entry_price"),
            pnl=args.get("pnl"),
            fees=args.get("fees", "0"),
            closed_at=_optional_time(args, "closed_at"),
            note=args.get("note"),
            quality=args.get("quality"),
            r_multiple=args.get("r_multiple"),
        )

    def void(args: dict[str, Any]) -> dict[str, Any]:
        return journal.void_decision(
            args["decision_id"], args["reason"], at=_optional_time(args, "at")
        )

    def review(args: dict[str, Any]) -> dict[str, Any]:
        return journal.review_decision(
            args["decision_id"], quality=args.get("quality"), note=args.get("note")
        )

    def snapshot(args: dict[str, Any]) -> dict[str, Any]:
        return journal.snapshot(
            args["cash"],
            args.get("positions"),
            as_of=_optional_time(args, "as_of"),
            source=args.get("source", "manual"),
            note=args.get("note"),
        )

    def note(args: dict[str, Any]) -> dict[str, Any]:
        return journal.add_note(
            args["body"],
            kind=args.get("kind", "note"),
            decision_id=args.get("decision_id"),
            tags=args.get("tags"),
            created_at=_optional_time(args, "created_at"),
        )

    def query(args: dict[str, Any]) -> dict[str, Any]:
        return journal.query(
            symbol=args.get("symbol"),
            action=args.get("action"),
            status=args.get("status"),
            outcome=args.get("outcome"),
            setup=args.get("setup"),
            tag=args.get("tag"),
            text=args.get("text"),
            since=_optional_time(args, "since"),
            until=_optional_time(args, "until"),
            min_confidence=args.get("min_confidence"),
            max_confidence=args.get("max_confidence"),
            limit=args.get("limit", 50),
            offset=args.get("offset", 0),
            include_fills=bool(args.get("include_fills", False)),
            order=args.get("order", "newest"),
        )

    def get(args: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "decision": journal.get(args["decision_id"])}

    def stats(args: dict[str, Any]) -> dict[str, Any]:
        return journal.stats(
            since=_optional_time(args, "since"), until=_optional_time(args, "until")
        )

    def render(args: dict[str, Any]) -> dict[str, Any]:
        path = journal.render_markdown(
            args.get("path"), timezone_name=args.get("timezone", "UTC")
        )
        return {"ok": True, "path": path}

    return {
        "journal_status": status,
        "journal_context": context,
        "journal_record_decision": decide,
        "journal_record_fill": fill,
        "journal_close_decision": close,
        "journal_void_decision": void,
        "journal_review_decision": review,
        "journal_record_snapshot": snapshot,
        "journal_add_note": note,
        "journal_query": query,
        "journal_get_decision": get,
        "journal_stats": stats,
        "journal_render": render,
    }


def call_tool(journal: Journal, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Run one tool call, converting refusals into JSON errors."""
    args = arguments or {}
    if not isinstance(args, dict):
        return {"ok": False, "error": "INVALID_ARGUMENTS", "message": "arguments must be an object"}
    handler = _dispatch(journal).get(name)
    if handler is None:
        return {
            "ok": False,
            "error": "UNKNOWN_TOOL",
            "message": f"unknown tool {name!r}",
        }
    try:
        return handler(args)
    except JournalError as exc:
        return {"ok": False, "error": exc.code, "message": exc.message}
    except KeyError as exc:
        return {
            "ok": False,
            "error": "MISSING_FIELD",
            "message": f"missing required argument {exc.args[0]!r}",
        }
    except (TypeError, ValueError, AttributeError) as exc:
        return {"ok": False, "error": "INVALID_ARGUMENTS", "message": str(exc)}
