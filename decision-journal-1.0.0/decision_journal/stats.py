"""Scorecards over closed decisions and equity snapshots.

Everything here is read-only.  The statistics tool planned for later can build
on these functions, and the agent's context pack uses the same numbers.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from decimal import Decimal
from typing import Any, Iterable

from .core import Journal, dstr, parse_time, utcnow


def _rows(
    journal: Journal,
    *,
    since: datetime | str | None = None,
    until: datetime | str | None = None,
) -> list[sqlite3.Row]:
    clauses = ["status = 'closed'", "realized_pnl IS NOT NULL"]
    params: list[Any] = []
    if since is not None:
        clauses.append("closed_at >= ?")
        params.append(_iso(parse_time(since, "since")))
    if until is not None:
        clauses.append("closed_at <= ?")
        params.append(_iso(parse_time(until, "until")))
    return journal._conn.execute(
        "SELECT * FROM decisions WHERE " + " AND ".join(clauses) +
        " ORDER BY closed_at ASC, id ASC",
        params,
    ).fetchall()


def _iso(value: datetime) -> str:
    from .core import _iso as core_iso

    return core_iso(value)


def _metrics(rows: Iterable[sqlite3.Row]) -> dict[str, Any]:
    rows = list(rows)
    pnls = [Decimal(row["realized_pnl"]) for row in rows]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    flats = [p for p in pnls if p == 0]
    total = sum(pnls, Decimal("0"))
    gross_profit = sum(wins, Decimal("0"))
    gross_loss = sum(losses, Decimal("0"))
    r_values = [
        Decimal(row["r_multiple"]) for row in rows if row["r_multiple"] is not None
    ]
    hold_days: list[float] = []
    for row in rows:
        if row["decided_at"] and row["closed_at"]:
            start = datetime.fromisoformat(row["decided_at"])
            end = datetime.fromisoformat(row["closed_at"])
            hold_days.append((end - start).total_seconds() / 86400)

    closed = len(rows)
    decisive = len(wins) + len(losses)
    avg_pnl = total / closed if closed else Decimal("0")
    avg_win = gross_profit / len(wins) if wins else None
    avg_loss = gross_loss / len(losses) if losses else None
    payoff = (
        avg_win / abs(avg_loss)
        if avg_win is not None and avg_loss not in (None, 0)
        else None
    )
    profit_factor = (
        float(gross_profit / abs(gross_loss)) if gross_loss < 0 else None
    )

    max_win_streak = max_loss_streak = 0
    win_streak = loss_streak = 0
    for pnl in pnls:
        if pnl > 0:
            win_streak += 1
            loss_streak = 0
            max_win_streak = max(max_win_streak, win_streak)
        elif pnl < 0:
            loss_streak += 1
            win_streak = 0
            max_loss_streak = max(max_loss_streak, loss_streak)
        else:
            win_streak = loss_streak = 0
    current = 0
    for pnl in reversed(pnls):
        if pnl > 0 and current >= 0:
            current += 1
        elif pnl < 0 and current <= 0:
            current -= 1
        else:
            break

    return {
        "closed": closed,
        "wins": len(wins),
        "losses": len(losses),
        "flats": len(flats),
        "decisive": decisive,
        "win_rate_pct": round(len(wins) / decisive * 100, 2) if decisive else None,
        "total_pnl": dstr(total),
        "avg_pnl": dstr(avg_pnl) if closed else None,
        "expectancy": dstr(avg_pnl) if closed else None,
        "avg_win": dstr(avg_win),
        "avg_loss": dstr(avg_loss),
        "payoff_ratio": round(float(payoff), 2) if payoff is not None else None,
        "profit_factor": round(profit_factor, 2) if profit_factor is not None else None,
        "avg_r": round(float(sum(r_values, Decimal("0")) / len(r_values)), 3) if r_values else None,
        "total_r": dstr(sum(r_values, Decimal("0"))) if r_values else None,
        "rated_count": len(r_values),
        "avg_hold_days": round(sum(hold_days) / len(hold_days), 2) if hold_days else None,
        "max_win_streak": max_win_streak,
        "max_loss_streak": max_loss_streak,
        "current_streak": current,
    }


def _group(rows: list[sqlite3.Row], key: str) -> list[dict[str, Any]]:
    buckets: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        if key == "confidence":
            confidence = row["confidence"]
            if confidence is None:
                label = "unrated"
            elif confidence <= 40:
                label = "01-40"
            elif confidence <= 60:
                label = "41-60"
            elif confidence <= 80:
                label = "61-80"
            else:
                label = "81-100"
        else:
            label = row[key] or "untagged"
        buckets.setdefault(label, []).append(row)
    result = []
    for label in sorted(buckets):
        result.append({key: label, **_metrics(buckets[label])})
    result.sort(key=lambda item: (-item["closed"], item[key]))
    return result


def _equity(journal: Journal) -> dict[str, Any] | None:
    rows = journal._conn.execute(
        "SELECT as_of, total_equity FROM snapshots ORDER BY as_of ASC, id ASC"
    ).fetchall()
    if not rows:
        return None
    totals = [Decimal(row["total_equity"]) for row in rows]
    latest = totals[-1]
    starting = journal.starting_cash
    peak = totals[0]
    max_dd = Decimal("0")
    for value in totals:
        peak = max(peak, value)
        if peak > 0:
            dd = (value - peak) / peak * 100
            max_dd = min(max_dd, dd)
    return {
        "snapshots": len(totals),
        "first_as_of": rows[0]["as_of"],
        "last_as_of": rows[-1]["as_of"],
        "latest_equity": dstr(latest),
        "starting_cash": dstr(starting),
        "return_pct": round(float((latest - starting) / starting * 100), 2) if starting else None,
        "peak_equity": dstr(peak),
        "max_drawdown_pct": round(float(max_dd), 2),
    }


def summary(journal: Journal, *, include_equity: bool = True) -> dict[str, Any]:
    rows = _rows(journal)
    result = _metrics(rows)
    if include_equity:
        result["equity"] = _equity(journal)
    return result


def compute_stats(
    journal: Journal,
    *,
    since: datetime | str | None = None,
    until: datetime | str | None = None,
) -> dict[str, Any]:
    rows = _rows(journal, since=since, until=until)
    quality_rows = [row for row in rows if row["quality"] is not None]
    return {
        "ok": True,
        "generated_at": _iso(utcnow()),
        "window": {
            "since": _iso(parse_time(since, "since")) if since is not None else None,
            "until": _iso(parse_time(until, "until")) if until is not None else None,
        },
        "overall": _metrics(rows),
        "by_setup": _group(rows, "setup"),
        "by_symbol": _group(rows, "symbol")[:15],
        "by_confidence": _group(rows, "confidence"),
        "by_quality": _group(quality_rows, "quality"),
        "equity": _equity(journal),
    }
