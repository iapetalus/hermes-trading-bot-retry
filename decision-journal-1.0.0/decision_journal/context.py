"""Prompt-ready experience summary built from the journal.

This is the bridge between the database and the model's next decision: recent
reasoning, what happened, and which setups have actually worked.  It is bounded
by a character budget so it can be pasted into a system or user prompt.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from .core import Journal, parse_time

_MAX_CHARS = 20000
_MIN_CHARS = 400


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("UTC")


def _when(value: str, zone: ZoneInfo) -> str:
    dt = datetime.fromisoformat(value).astimezone(zone)
    return f"{dt:%Y-%m-%d %H:%M} {dt.tzname()}"


def _money(value: str | None, currency: str) -> str:
    if value is None:
        return "n/a"
    number = Decimal(value)
    sign = "-" if number < 0 else ""
    text = f"{abs(number):,.2f}"
    return f"{sign}${text}" if currency == "USD" else f"{sign}{text} {currency}"


def _signed(value: str | None, currency: str) -> str:
    if value is None:
        return "n/a"
    number = Decimal(value)
    prefix = "+" if number > 0 else ""
    return f"{prefix}{_money(value, currency)}"


def _clip(text: str | None, limit: int) -> str:
    if not text:
        return ""
    single = " ".join(text.split())
    return single if len(single) <= limit else single[: limit - 3] + "..."


def build_context(
    journal: Journal,
    *,
    max_chars: int = 6000,
    recent: int = 8,
    timezone_name: str = "UTC",
) -> str:
    if not isinstance(max_chars, int) or isinstance(max_chars, bool):
        raise ValueError("max_chars must be an integer")
    if not _MIN_CHARS <= max_chars <= _MAX_CHARS:
        raise ValueError(f"max_chars must be {_MIN_CHARS}-{_MAX_CHARS}")
    recent = max(1, min(int(recent), 30))
    zone = _zone(timezone_name)
    status = journal.status()
    stats = journal.stats()
    overall = stats["overall"]
    currency = journal.currency

    header = [f"# Trading journal context · {journal.name}"]
    equity = status.get("equity")
    if equity:
        header.append(
            f"{_when(equity['as_of'], zone)} · starting {_money(status['starting_cash'], currency)} · "
            f"equity {_money(equity['total_equity'], currency)} "
            f"({equity['return_pct']:+.2f}%) · drawdown {equity['drawdown_pct']:.2f}%"
        )
    else:
        header.append(f"starting {_money(status['starting_cash'], currency)} · no equity snapshot yet")

    if overall["closed"]:
        win = (
            f"{overall['win_rate_pct']:.1f}%"
            if overall.get("win_rate_pct") is not None
            else "n/a"
        )
        line = (
            f"Closed {overall['closed']} · win {win} · "
            f"expectancy {_signed(overall['expectancy'], currency)} · "
            f"total {_signed(overall['total_pnl'], currency)}"
        )
        if overall.get("avg_r") is not None:
            line += f" · avg {overall['avg_r']:+.2f}R"
        if overall.get("profit_factor") is not None:
            line += f" · PF {overall['profit_factor']:.2f}"
        header.append(line)
    else:
        header.append("No closed decisions yet.")

    lines = list(header)

    open_rows = journal.query(status="open", limit=20, order="oldest")["decisions"]
    if open_rows:
        lines.extend(["", f"## Open decisions ({len(open_rows)})"])
        for item in open_rows:
            size = f" {item['quantity']}" if item.get("quantity") else ""
            plan = item["order_type"].lower() if item.get("order_type") else ""
            if item.get("limit_price"):
                plan += f" {item['limit_price']}"
            head = f"- #{item['id']} {item['action']}{size} {item['symbol']}"
            if plan:
                head += f" {plan}"
            if item.get("stop_price"):
                head += f" · stop {item['stop_price']}"
            if item.get("confidence"):
                head += f" · {item['confidence']}%"
            lines.append(head + f" · {_when(item['decided_at'], zone)}")
            lines.append(f"  thesis: {_clip(item['thesis'], 260)}")
            if item.get("invalidation"):
                lines.append(f"  invalidation: {_clip(item['invalidation'], 160)}")

    rows = journal._conn.execute(
        "SELECT * FROM decisions WHERE status = 'closed' "
        "ORDER BY closed_at DESC, id DESC LIMIT ?",
        (recent,),
    ).fetchall()
    if rows:
        lines.extend(["", f"## Recent closed ({len(rows)})"])
        for row in rows:
            result = row["outcome"].upper() if row["outcome"] else "CLOSED"
            facts = [result]
            if row["realized_pnl"] is not None:
                facts.append(_signed(row["realized_pnl"], currency))
            if row["return_pct"] is not None:
                facts.append(f"{float(row['return_pct']):+.1f}%")
            if row["r_multiple"] is not None:
                facts.append(f"{float(row['r_multiple']):+.2f}R")
            if row["quality"]:
                facts.append(f"quality {row['quality']}")
            size = f" {row['quantity']}" if row["quantity"] else ""
            lines.append(
                f"- #{row['id']} {row['action']}{size} {row['symbol']} · "
                f"{' · '.join(facts)} · {_when(row['closed_at'], zone)}"
            )
            lines.append(f"  thesis: {_clip(row['thesis'], 220)}")
            if row["close_note"]:
                lines.append(f"  review: {_clip(row['close_note'], 200)}")

    patterns = [item for item in stats["by_setup"] if item["closed"] >= 1][:5]
    if patterns:
        lines.extend(["", "## Patterns by setup"])
        for item in patterns:
            win = (
                f"{item['win_rate_pct']:.0f}% win"
                if item.get("win_rate_pct") is not None
                else "no decisive trades"
            )
            line = (
                f"- {item['setup']}: {item['closed']} closed · {win} · "
                f"{_signed(item['total_pnl'], currency)}"
            )
            if item.get("avg_r") is not None:
                line += f" · avg {item['avg_r']:+.2f}R"
            lines.append(line)

    lessons = journal.list_notes(kind="lesson", limit=5)["notes"]
    if lessons:
        lines.extend(["", "## Lessons"])
        for note in lessons:
            lines.append(f"- {_clip(note['body'], 240)}")

    text = "\n".join(lines).strip() + "\n"
    if len(text) > max_chars:
        cut = text.rfind("\n", 0, max_chars - 20)
        if cut < 0:
            cut = max_chars - 20
        text = text[:cut].rstrip() + "\n[context truncated]\n"
    return text
