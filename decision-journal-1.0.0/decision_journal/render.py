"""Markdown rendering of the journal.

The file is rebuilt from SQLite on every render, so it can never drift from the
database.  It is for humans: money first, scorecard second, then a chronological
log with the full reasoning behind every decision.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from .core import Journal, dstr, parse_time


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("UTC")


def _dt(value: str, zone: ZoneInfo) -> datetime:
    return datetime.fromisoformat(value).astimezone(zone)


def _day(value: str, zone: ZoneInfo) -> str:
    when = _dt(value, zone)
    return f"{when:%A, %B} {when.day}, {when.year}"


def _clock(value: str, zone: ZoneInfo) -> str:
    return f"{_dt(value, zone):%H:%M}"


def _grouped(value: str | None, places: int = 2) -> str:
    if value is None:
        return ""
    number = Decimal(value)
    text = f"{abs(number):,.{places}f}"
    return ("-" if number < 0 else "") + text


def _price(value: str | None) -> str:
    if value is None:
        return ""
    number = Decimal(value)
    if abs(number) >= 1:
        text = f"{abs(number):,.2f}"
    else:
        text = f"{abs(number):.8f}".rstrip("0")
        whole, _, fraction = text.partition(".")
        text = f"{whole}.{fraction.ljust(2, '0')}"
    return ("-" if number < 0 else "") + text


def _qty(value: str | None) -> str:
    if value is None:
        return ""
    number = Decimal(value)
    text = format(number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _money(value: str | None, currency: str = "USD") -> str:
    if value is None:
        return "n/a"
    sign = "-" if Decimal(value) < 0 else ""
    body = _grouped(value).lstrip("-")
    return f"{sign}${body}" if currency == "USD" else f"{sign}{body} {currency}"


def _signed_money(value: str | None, currency: str = "USD") -> str:
    if value is None:
        return "n/a"
    number = Decimal(value)
    prefix = "+" if number > 0 else ""
    body = _grouped(value).lstrip("-")
    sign = "-" if number < 0 else prefix
    return f"{sign}${body}" if currency == "USD" else f"{sign}{body} {currency}"


def _pct(value: float | str | None, signed: bool = False) -> str:
    if value is None:
        return "n/a"
    number = float(value)
    prefix = "+" if signed and number > 0 else ""
    return f"{prefix}{number:.2f}%"


def _r(value: str | None) -> str:
    if value is None:
        return ""
    number = Decimal(value)
    prefix = "+" if number > 0 else ""
    return f"{prefix}{number:.2f}R"


def _context(item: dict[str, Any], budget: int = 420) -> str:
    parts: list[str] = []
    for key in sorted(item):
        value = item[key]
        if isinstance(value, (str, int, float, bool)) or value is None:
            text = str(value)
        else:
            text = json.dumps(value, separators=(",", ":"), sort_keys=True)
        if len(text) > 120:
            text = text[:117] + "..."
        parts.append(f"{key}={text}")
    joined = " · ".join(parts)
    if len(joined) > budget:
        joined = joined[: budget - 3] + "..."
    return joined


def _decision_block(item: dict[str, Any], currency: str, zone: ZoneInfo) -> list[str]:
    action = item["action"]
    qty = _qty(item.get("quantity"))
    size = f" {qty}" if qty else ""
    confidence = f" · {item['confidence']}% confidence" if item.get("confidence") else ""
    lines = [f"#### #{item['id']} · {action}{size} {item['symbol']}{confidence}", ""]
    plan: list[str] = []
    if item.get("order_type"):
        if item["order_type"] == "LIMIT" and item.get("limit_price"):
            plan.append(f"{item['order_type'].lower()} {_price(item['limit_price'])}")
        else:
            plan.append(item["order_type"].lower())
    if item.get("stop_price"):
        plan.append(f"stop {_price(item['stop_price'])}")
    if item.get("target_price"):
        plan.append(f"target {_price(item['target_price'])}")
    if item.get("horizon_days"):
        plan.append(f"horizon {item['horizon_days']}d")
    if item.get("setup"):
        plan.append(f"setup {item['setup']}")
    if item.get("tags"):
        plan.append("tags " + " ".join(f"#{tag}" for tag in item["tags"]))
    if plan:
        lines.append("**Plan.** " + " · ".join(plan))
        lines.append("")
    lines.append("**Thesis.** " + item["thesis"])
    lines.append("")
    if item.get("invalidation"):
        lines.append("**Invalidation.** " + item["invalidation"])
        lines.append("")
    if item.get("context"):
        lines.append("**Context.** " + _context(item["context"]))
        lines.append("")
    status = item["status"]
    if status == "open":
        lines.append("**Status.** open")
    elif status == "void":
        lines.append("**Status.** void")
    if lines[-1] != "":
        lines.append("")
    return lines


def _close_block(item: dict[str, Any], currency: str, zone: ZoneInfo) -> list[str]:
    if item["status"] == "void":
        lines = [
            f"#### #{item['id']} voided · {item['symbol']} {item['action']}",
            "",
            "**Reason.** " + (item.get("close_note") or "no reason recorded"),
            "",
        ]
        return lines
    outcome = (item.get("outcome") or "closed").upper()
    pnl = item.get("realized_pnl")
    facts = [outcome]
    if pnl is not None:
        facts.append(_signed_money(pnl, currency))
    if item.get("return_pct") is not None:
        facts.append(_pct(item["return_pct"], signed=True))
    if item.get("r_multiple") is not None:
        facts.append(_r(item["r_multiple"]))
    lines = [
        f"#### #{item['id']} closed · {' · '.join(facts)}",
        "",
    ]
    detail: list[str] = []
    if item.get("exit_price"):
        detail.append(f"exit {_price(item['exit_price'])}")
    if item.get("quality"):
        detail.append(f"decision quality {item['quality']}")
    if detail:
        lines.append("**Result.** " + " · ".join(detail))
        lines.append("")
    if item.get("close_note"):
        lines.append("**Review.** " + item["close_note"])
        lines.append("")
    return lines


def render_markdown(journal: Journal, *, timezone_name: str = "UTC") -> str:
    zone = _zone(timezone_name)
    status = journal.status()
    stats = journal.stats()
    overall = stats["overall"]
    currency = journal.currency
    now = datetime.now(zone)

    lines: list[str] = [
        f"# Trading journal · {journal.name}",
        "",
        f"> Generated from `{journal.path}` on {now:%A, %B} {now.day}, {now.year}, "
        f"{now:%H:%M} {now.tzname()}. This file is rebuilt from the database; "
        "record notes through the journal instead of editing it by hand.",
        "",
        "## Money",
        "",
        f"- **Starting cash:** {_money(status['starting_cash'], currency)}",
    ]

    equity = status.get("equity")
    if equity:
        lines.extend(
            [
                f"- **Equity:** {_money(equity['total_equity'], currency)} "
                f"({_pct(equity['return_pct'], signed=True)} since start)",
                f"- **Cash:** {_money(equity['cash'], currency)}",
                f"- **Positions:** {_money(equity['positions_value'], currency)}",
                f"- **Peak equity:** {_money(equity['peak_equity'], currency)} "
                f"(drawdown {_pct(equity['drawdown_pct'])})",
                f"- **Last marked:** {_day(equity['as_of'], zone)}, {_clock(equity['as_of'], zone)}",
            ]
        )
    else:
        lines.append("- **Equity:** no snapshot recorded yet")

    lines.extend(["", "## Scorecard", ""])
    if overall["closed"]:
        lines.extend(
            [
                f"- **Closed decisions:** {overall['closed']} "
                f"({overall['wins']}W / {overall['losses']}L / {overall['flats']} flat)",
                f"- **Win rate:** {_pct(overall['win_rate_pct'])}",
                f"- **Total P&L:** {_signed_money(overall['total_pnl'], currency)}",
                f"- **Expectancy:** {_signed_money(overall['expectancy'], currency)} per decision",
            ]
        )
        if overall.get("avg_r") is not None:
            lines.append(f"- **Average R:** {overall['avg_r']:+.2f}R")
        if overall.get("profit_factor") is not None:
            lines.append(f"- **Profit factor:** {overall['profit_factor']:.2f}")
        if overall.get("avg_hold_days") is not None:
            lines.append(f"- **Average hold:** {overall['avg_hold_days']:.1f} days")
    else:
        lines.append("- No closed decisions yet.")

    positions = (equity or {}).get("positions") or []
    if positions:
        lines.extend(
            [
                "",
                "## Open positions",
                "",
                "| Symbol | Quantity | Avg cost | Last | Value | Weight |",
                "| --- | ---: | ---: | ---: | ---: | ---: |",
            ]
        )
        for item in positions:
            weight = item.get("weight_pct")
            lines.append(
                f"| {item['symbol']} | {_qty(item['quantity'])} | "
                f"{_price(item.get('avg_cost')) or 'n/a'} | {_price(item['last_price'])} | "
                f"{_money(item['value'], currency)} | {_pct(weight)} |"
            )

    open_decisions = status.get("open_decisions") or []
    if open_decisions:
        lines.extend(["", "## Open decisions", ""])
        for item in open_decisions:
            size = f" {_qty(item['quantity'])}" if item.get("quantity") else ""
            stop = f" · stop {_price(item['stop_price'])}" if item.get("stop_price") else ""
            confidence = f" · {item['confidence']}%" if item.get("confidence") else ""
            lines.append(
                f"- **#{item['id']} {item['action']}{size} {item['symbol']}**{confidence}{stop} · "
                f"{item['thesis'].splitlines()[0][:160]}"
            )

    lines.extend(["", "## Log", ""])
    events = journal.all_events()
    if not events:
        lines.append("_No decisions recorded yet._")
        lines.append("")

    current_day = None
    for event in events:
        day = _day(event["ts"], zone)
        if day != current_day:
            current_day = day
            if lines and lines[-1] != "":
                lines.append("")
            lines.extend([f"### {day}", ""])
        kind = event["type"]
        data = event["data"]
        if kind == "decision":
            if lines and lines[-1] != "":
                lines.append("")
            lines.extend(_decision_block(data, currency, zone))
        elif kind == "fill":
            lines.append(
                f"- {_clock(event['ts'], zone)} · fill #{data['id']} · "
                f"{data['side']} {_qty(data['quantity'])} {data['symbol']} "
                f"@ {_price(data['price'])} · fee {_money(data['fee'], currency)}"
            )
        elif kind == "close":
            if lines and lines[-1] != "":
                lines.append("")
            lines.extend(_close_block(data, currency, zone))
        elif kind == "note":
            if lines and lines[-1] != "":
                lines.append("")
            label = data["kind"].capitalize()
            tags = (" " + " ".join(f"#{t}" for t in data["tags"])) if data["tags"] else ""
            lines.append(
                f"> **{label}{tags}** · {_clock(event['ts'], zone)}  "
                + data["body"].replace("\n", "\n> ")
            )
            lines.append("")
        elif kind == "snapshot":
            lines.append(
                f"- {_clock(event['ts'], zone)} · equity "
                f"{_money(data['total_equity'], currency)} "
                f"(cash {_money(data['cash'], currency)}, "
                f"positions {_money(data['positions_value'], currency)})"
            )

    lines.append("")
    return "\n".join(lines)
