"""Command line interface.

Human first: no flags prints readable text.  Add ``--json`` for machine output,
which is what a shell-based agent should use.
"""

from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

from .core import Journal, JournalError, dstr, parse_time, utcnow


def _json(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, default=str)


def _load_context(raw: str | None) -> dict[str, Any] | None:
    if raw is None:
        return None
    text = raw
    if raw.startswith("@"):
        try:
            text = Path(raw[1:]).read_text(encoding="utf-8")
        except OSError as exc:
            raise JournalError("INVALID_CONTEXT", f"cannot read {raw[1:]}: {exc}") from exc
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise JournalError("INVALID_CONTEXT", f"context is not valid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise JournalError("INVALID_CONTEXT", "context must be a JSON object")
    return value


def _parse_position(raw: str) -> dict[str, Any]:
    parts = raw.split(":")
    if len(parts) < 2 or len(parts) > 4:
        raise JournalError(
            "INVALID_POSITION", "position must be SYMBOL:QTY[:AVG_COST[:LAST_PRICE]]"
        )
    item: dict[str, Any] = {"symbol": parts[0], "quantity": parts[1]}
    if len(parts) >= 3 and parts[2]:
        item["avg_cost"] = parts[2]
    if len(parts) == 4 and parts[3]:
        item["last_price"] = parts[3]
    elif "avg_cost" in item:
        item["last_price"] = item["avg_cost"]
    return item


def _build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", default="journal.db", help="journal database path")
    common.add_argument("--json", action="store_true", help="print JSON")

    parser = argparse.ArgumentParser(
        prog="python -m decision_journal",
        description="Decision journal for an AI trading agent.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    init = sub.add_parser("init", parents=[common], help="create a new journal")
    init.add_argument("--name", default="main")
    init.add_argument("--starting-cash", default="1000")
    init.add_argument("--currency", default="USD")
    init.add_argument("--force", action="store_true", help="replace an existing file")

    decide = sub.add_parser("decide", parents=[common], help="record a decision")
    decide.add_argument("symbol")
    decide.add_argument("action")
    decide.add_argument("--thesis", required=True)
    decide.add_argument("--qty")
    decide.add_argument("--order-type", choices=["MARKET", "LIMIT", "market", "limit"])
    decide.add_argument("--limit")
    decide.add_argument("--stop")
    decide.add_argument("--target")
    decide.add_argument("--confidence", type=int)
    decide.add_argument("--horizon", type=int)
    decide.add_argument("--invalidation")
    decide.add_argument("--setup")
    decide.add_argument("--tag", action="append", default=[])
    decide.add_argument("--context", help="JSON object or @file.json")
    decide.add_argument("--at", help="ISO timestamp (default: now)")
    decide.add_argument("--revises", type=int)

    fill = sub.add_parser("fill", parents=[common], help="attach an execution fill")
    fill.add_argument("decision_id", type=int)
    fill.add_argument("side")
    fill.add_argument("quantity")
    fill.add_argument("price")
    fill.add_argument("--fee", default="0")
    fill.add_argument("--at")
    fill.add_argument("--external-id")

    close = sub.add_parser("close", parents=[common], help="settle a decision")
    close.add_argument("decision_id", type=int)
    close.add_argument("--exit-price")
    close.add_argument("--entry-price")
    close.add_argument("--pnl")
    close.add_argument("--fees", default="0")
    close.add_argument("--at")
    close.add_argument("--note")
    close.add_argument("--quality", choices=["good", "bad", "neutral"])
    close.add_argument("--r", dest="r_multiple")

    void = sub.add_parser("void", parents=[common], help="void an open decision")
    void.add_argument("decision_id", type=int)
    void.add_argument("--reason", required=True)
    void.add_argument("--at")

    review = sub.add_parser("review", parents=[common], help="review a decision")
    review.add_argument("decision_id", type=int)
    review.add_argument("--quality", choices=["good", "bad", "neutral"])
    review.add_argument("--note")

    snapshot = sub.add_parser("snapshot", parents=[common], help="record cash and holdings")
    snapshot.add_argument("--cash", required=True)
    snapshot.add_argument(
        "--position",
        action="append",
        default=[],
        help="SYMBOL:QTY[:AVG_COST[:LAST_PRICE]]; repeatable",
    )
    snapshot.add_argument("--at")
    snapshot.add_argument("--source", default="manual")
    snapshot.add_argument("--note")

    note = sub.add_parser("note", parents=[common], help="add a note or lesson")
    note.add_argument("body")
    note.add_argument("--kind", choices=["note", "lesson", "review", "market"], default="note")
    note.add_argument("--decision", type=int)
    note.add_argument("--tag", action="append", default=[])
    note.add_argument("--at")

    status = sub.add_parser("status", parents=[common], help="account status")

    get = sub.add_parser("get", parents=[common], help="show one decision")
    get.add_argument("decision_id", type=int)

    query = sub.add_parser("query", parents=[common], help="filter decisions")
    query.add_argument("--symbol")
    query.add_argument("--action")
    query.add_argument("--status", choices=["open", "closed", "void"])
    query.add_argument("--outcome", choices=["win", "loss", "flat"])
    query.add_argument("--setup")
    query.add_argument("--tag")
    query.add_argument("--text")
    query.add_argument("--since")
    query.add_argument("--until")
    query.add_argument("--min-confidence", type=int)
    query.add_argument("--max-confidence", type=int)
    query.add_argument("--limit", type=int, default=20)
    query.add_argument("--offset", type=int, default=0)
    query.add_argument("--order", choices=["newest", "oldest"], default="newest")

    stats = sub.add_parser("stats", parents=[common], help="performance scorecard")
    stats.add_argument("--since")
    stats.add_argument("--until")

    context = sub.add_parser("context", parents=[common], help="prompt-ready summary")
    context.add_argument("--max-chars", type=int, default=6000)
    context.add_argument("--recent", type=int, default=8)

    render = sub.add_parser("render", parents=[common], help="rebuild journal.md")
    render.add_argument("--out", help="output path (default: alongside the database)")
    render.add_argument("--timezone", default="UTC")

    return parser


def _print_status(data: dict[str, Any]) -> None:
    equity = data.get("equity")
    score = data.get("scorecard") or {}
    starting = Decimal(data["starting_cash"])
    symbol = "$" if data["currency"] == "USD" else ""
    suffix = "" if data["currency"] == "USD" else f" {data['currency']}"
    print(f"{data['name']} · starting {symbol}{starting:,.2f}{suffix}")
    if equity:
        print(
            f"Equity {symbol}{Decimal(equity['total_equity']):,.2f}{suffix} "
            f"({equity['return_pct']:+.2f}%) · cash {symbol}{Decimal(equity['cash']):,.2f} · "
            f"drawdown {equity['drawdown_pct']:.2f}%"
        )
        positions = equity.get("positions") or []
        for item in positions:
            print(
                f"  {item['symbol']}  {item['quantity']} @ {item.get('avg_cost') or 'n/a'}"
                f"  last {item['last_price']}  value {item['value']}"
            )
    else:
        print("No equity snapshot yet.")
    if score.get("closed"):
        win = (
            f"{score['win_rate_pct']:.1f}%"
            if score.get("win_rate_pct") is not None
            else "n/a"
        )
        print(
            f"Closed {score['closed']} · win {win} · "
            f"expectancy {symbol}{Decimal(score['expectancy']):,.2f} · "
            f"total P&L {symbol}{Decimal(score['total_pnl']):,.2f}"
        )
    else:
        print("No closed decisions yet.")
    print(f"Open decisions: {data['counts']['open']}")
    for item in data.get("open_decisions") or []:
        size = f" {item['quantity']}" if item.get("quantity") else ""
        print(f"  #{item['id']} {item['action']}{size} {item['symbol']} · {item['thesis'][:100]}")


def _print_query(data: dict[str, Any]) -> None:
    print(f"{data['total_matches']} match(es), showing {data['count']}")
    for item in data["decisions"]:
        result = item["status"]
        if item["status"] == "closed":
            result = (
                f"{item['outcome']} {item['realized_pnl']} ({item['r_multiple'] or 'n/a'}R)"
            )
        confidence = f"{item['confidence']}%" if item["confidence"] else "unrated"
        print(
            f"  #{item['id']} {item['decided_at'][:10]} {item['action']} {item['symbol']} "
            f"{item['quantity'] or ''} · {confidence} · {result}"
        )
        print(f"     {item['thesis'].splitlines()[0][:150]}")


def _print_stats(data: dict[str, Any]) -> None:
    overall = data["overall"]
    if not overall["closed"]:
        print("No closed decisions yet.")
        return
    print(
        f"Overall: {overall['closed']} closed · {overall['win_rate_pct']:.1f}% win · "
        f"total {overall['total_pnl']} · expectancy {overall['expectancy']} · "
        f"avg R {overall['avg_r'] if overall['avg_r'] is not None else 'n/a'}"
    )
    equity = data.get("equity")
    if equity:
        print(
            f"Equity {equity['latest_equity']} ({equity['return_pct']:+.2f}%) · "
            f"max drawdown {equity['max_drawdown_pct']:.2f}%"
        )
    groups = (
        ("By setup", "by_setup", "setup"),
        ("By symbol", "by_symbol", "symbol"),
        ("By confidence", "by_confidence", "confidence"),
    )
    for label, key, field in groups:
        rows = data[key][:8]
        if not rows:
            continue
        print(f"\n{label}:")
        for item in rows:
            avg_r = f"{item['avg_r']:+.2f}R" if item["avg_r"] is not None else "n/a"
            win = (
                f"{item['win_rate_pct']:.1f}% win"
                if item.get("win_rate_pct") is not None
                else "no decisive trades"
            )
            print(
                f"  {item[field]}: {item['closed']} closed · {win} · "
                f"{item['total_pnl']} · avg {avg_r}"
            )


def _run(args: argparse.Namespace) -> dict[str, Any]:
    if args.command == "init":
        Journal.create(
            args.db,
            name=args.name,
            starting_cash=args.starting_cash,
            currency=args.currency,
            overwrite=args.force,
        )
        return {
            "ok": True,
            "path": args.db,
            "name": args.name,
            "starting_cash": args.starting_cash,
            "currency": args.currency.upper(),
        }

    journal = Journal(args.db)
    try:
        if args.command == "decide":
            return journal.decide(
                args.symbol,
                args.action,
                args.thesis,
                quantity=args.qty,
                order_type=args.order_type,
                limit_price=args.limit,
                stop_price=args.stop,
                target_price=args.target,
                confidence=args.confidence,
                horizon_days=args.horizon,
                invalidation=args.invalidation,
                setup=args.setup,
                tags=args.tag,
                context=_load_context(args.context),
                decided_at=parse_time(args.at, "at") if args.at else None,
                revises_id=args.revises,
            )
        if args.command == "fill":
            return journal.record_fill(
                args.decision_id,
                args.side,
                args.quantity,
                args.price,
                fee=args.fee,
                filled_at=parse_time(args.at, "at") if args.at else None,
                external_id=args.external_id,
            )
        if args.command == "close":
            return journal.close_decision(
                args.decision_id,
                exit_price=args.exit_price,
                entry_price=args.entry_price,
                pnl=args.pnl,
                fees=args.fees,
                closed_at=parse_time(args.at, "at") if args.at else None,
                note=args.note,
                quality=args.quality,
                r_multiple=args.r_multiple,
            )
        if args.command == "void":
            return journal.void_decision(
                args.decision_id, args.reason, at=parse_time(args.at, "at") if args.at else None
            )
        if args.command == "review":
            return journal.review_decision(
                args.decision_id, quality=args.quality, note=args.note
            )
        if args.command == "snapshot":
            return journal.snapshot(
                args.cash,
                [_parse_position(item) for item in args.position],
                as_of=parse_time(args.at, "at") if args.at else None,
                source=args.source,
                note=args.note,
            )
        if args.command == "note":
            return journal.add_note(
                args.body,
                kind=args.kind,
                decision_id=args.decision,
                tags=args.tag,
                created_at=parse_time(args.at, "at") if args.at else None,
            )
        if args.command == "status":
            return journal.status()
        if args.command == "get":
            return {"ok": True, "decision": journal.get(args.decision_id)}
        if args.command == "query":
            return journal.query(
                symbol=args.symbol,
                action=args.action,
                status=args.status,
                outcome=args.outcome,
                setup=args.setup,
                tag=args.tag,
                text=args.text,
                since=args.since,
                until=args.until,
                min_confidence=args.min_confidence,
                max_confidence=args.max_confidence,
                limit=args.limit,
                offset=args.offset,
                order=args.order,
            )
        if args.command == "stats":
            return journal.stats(since=args.since, until=args.until)
        if args.command == "context":
            text = journal.context_pack(
                max_chars=args.max_chars, recent=args.recent, timezone_name="UTC"
            )
            return {"ok": True, "chars": len(text), "text": text}
        if args.command == "render":
            path = journal.render_markdown(
                args.out, timezone_name=args.timezone
            )
            return {"ok": True, "path": path}
        raise JournalError("UNKNOWN_COMMAND", f"unknown command {args.command}")
    finally:
        journal.close()


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    json_mode = bool(getattr(args, "json", False))
    try:
        result = _run(args)
    except JournalError as exc:
        if json_mode:
            print(_json({"ok": False, "error": exc.code, "message": exc.message}))
        else:
            print(f"error [{exc.code}]: {exc.message}", file=sys.stderr)
        return 2

    if json_mode:
        print(_json(result))
        return 0
    if args.command == "status":
        _print_status(result)
    elif args.command == "query":
        _print_query(result)
    elif args.command == "stats":
        _print_stats(result)
    elif args.command == "context":
        print(result["text"])
    elif args.command == "get":
        print(_json(result["decision"]))
    elif args.command == "render":
        print(f"wrote {result['path']}")
    else:
        print(_json(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
