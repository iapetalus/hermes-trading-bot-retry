"""Build a small demo journal with a plausible run of decisions.

This is the "run it once" example: it records decisions, fills, a short, a
skip, a hold, lessons and daily equity marks, then writes the Markdown journal,
stats, status and an agent context pack into examples/demo/.

    python examples/demo.py
"""

from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent))

from decision_journal import Journal  # noqa: E402

DEMO = ROOT / "demo"
DB = DEMO / "journal.db"


PHOENIX = ZoneInfo("America/Phoenix")


def when(day: int, hour: int, minute: int = 0) -> datetime:
    """Demo times are written in the owner's local zone, stored as UTC."""
    return datetime(2026, 12, day, hour, minute, tzinfo=PHOENIX).astimezone(timezone.utc)


class Book:
    """Tiny cash-and-positions book, only to keep the demo snapshots honest."""

    def __init__(self, journal: Journal, starting: str = "1000") -> None:
        self.journal = journal
        self.cash = Decimal(starting)
        self.positions: dict[str, dict[str, Decimal]] = {}

    def buy(self, symbol: str, qty: str, price: str, fee: str) -> None:
        quantity = Decimal(qty)
        cost = quantity * Decimal(price)
        self.cash -= cost + Decimal(fee)
        held = self.positions.setdefault(
            symbol, {"qty": Decimal("0"), "cost": Decimal("0")}
        )
        held["qty"] += quantity
        held["cost"] += cost

    def sell(self, symbol: str, qty: str, price: str, fee: str) -> None:
        quantity = Decimal(qty)
        self.cash += quantity * Decimal(price) - Decimal(fee)
        held = self.positions[symbol]
        average = held["cost"] / held["qty"]
        held["qty"] -= quantity
        held["cost"] = average * held["qty"]
        if held["qty"] == 0:
            del self.positions[symbol]

    def short(self, symbol: str, qty: str, price: str, fee: str) -> None:
        quantity = Decimal(qty)
        proceeds = quantity * Decimal(price)
        self.cash += proceeds - Decimal(fee)
        held = self.positions.setdefault(
            symbol, {"qty": Decimal("0"), "cost": Decimal("0")}
        )
        held["qty"] -= quantity
        held["cost"] -= proceeds

    def cover(self, symbol: str, qty: str, price: str, fee: str) -> None:
        quantity = Decimal(qty)
        self.cash -= quantity * Decimal(price) + Decimal(fee)
        held = self.positions[symbol]
        average = held["cost"] / held["qty"]
        held["qty"] += quantity
        held["cost"] = average * held["qty"]
        if held["qty"] == 0:
            del self.positions[symbol]

    def marks(self, prices: dict[str, str]) -> list[dict[str, str]]:
        rows = []
        for symbol, held in sorted(self.positions.items()):
            last = Decimal(prices[symbol])
            rows.append(
                {
                    "symbol": symbol,
                    "quantity": str(held["qty"]),
                    "avg_cost": str(held["cost"] / held["qty"]),
                    "last_price": str(last),
                }
            )
        return rows

    def snapshot(self, journal: Journal, at: datetime, prices: dict[str, str]) -> None:
        journal.snapshot(self.cash, self.marks(prices), as_of=at, source="demo-ledger")


def main() -> int:
    if DEMO.exists():
        shutil.rmtree(DEMO)
    DEMO.mkdir(parents=True)
    journal = Journal.create(DB, name="demo", starting_cash="1000")
    book = Book(journal)

    # 1. A winning crypto long.
    btc = journal.decide(
        "BTC-USD",
        "BUY",
        "Spot ETF inflows are positive and price is breaking the 20-day range "
        "on rising volume. Funding is neutral, so the move is spot-led.",
        quantity="0.008",
        stop_price="42000",
        target_price="50000",
        confidence=65,
        horizon_days=10,
        invalidation="Daily close below 42,000 or ETF flows turn negative",
        setup="breakout",
        tags=["crypto", "momentum"],
        context={"rsi_14": 61, "volume_vs_20d": 1.8, "funding": "neutral"},
        decided_at=when(8, 9, 35),
    )
    journal.record_fill(
        btc["id"], "BUY", "0.008", "43500", fee="1.20", filled_at=when(8, 9, 36)
    )
    book.buy("BTC-USD", "0.008", "43500", "1.20")
    book.snapshot(journal, when(8, 16, 0), {"BTC-USD": "44100"})
    book.sell("BTC-USD", "0.008", "46800", "1.30")
    journal.close_decision(
        btc["id"],
        exit_price="46800",
        fees="1.30",
        closed_at=when(12, 10, 5),
        note="Target zone reached; sold into strength instead of waiting for 50k.",
        quality="good",
    )

    # 2. A losing index long, exited on the stop.
    spy = journal.decide(
        "SPY",
        "BUY",
        "Index pulled back to the 50-day average while breadth improved. "
        "Small starter position ahead of CPI.",
        quantity="0.7",
        stop_price="585",
        target_price="620",
        confidence=55,
        horizon_days=7,
        invalidation="Close below the 50-day average",
        setup="pullback",
        tags=["index", "swing"],
        context={"cpi_days": 2, "breadth": "improving"},
        decided_at=when(12, 10, 10),
    )
    journal.record_fill(spy["id"], "BUY", "0.7", "602.40", fee="1.00", filled_at=when(12, 10, 11))
    book.buy("SPY", "0.7", "602.40", "1.00")
    journal.close_decision(
        spy["id"],
        exit_price="598.10",
        fees="1.00",
        closed_at=when(15, 15, 55),
        note="CPI came in hot and the setup failed. Exit was mechanical, which was right.",
        quality="neutral",
    )
    book.sell("SPY", "0.7", "598.10", "1.00")
    book.snapshot(journal, when(15, 16, 0), {})

    # 3. A deliberate skip, reviewed later.
    skip = journal.decide(
        "NVDA",
        "SKIP",
        "Earnings in two days and implied move is 9%. No edge in paying that "
        "volatility; wait for the reaction.",
        confidence=70,
        horizon_days=3,
        invalidation="A clean breakout after earnings on strong guidance",
        setup="event-avoidance",
        tags=["earnings", "semis"],
        context={"iv_rank": 88, "days_to_earnings": 2},
        decided_at=when(16, 11, 0),
    )
    journal.close_decision(
        skip["id"],
        closed_at=when(18, 16, 0),
        note="Earnings sold off 6%; staying out avoided a bad entry.",
        quality="good",
    )

    # 4. A short that worked.
    eth = journal.decide(
        "ETH-USD",
        "SHORT",
        "Lower highs after the failed breakout, and perp funding is crowded "
        "long. Targeting the prior range low.",
        quantity="0.15",
        stop_price="3400",
        target_price="2900",
        confidence=60,
        horizon_days=5,
        invalidation="Reclaim of 3,400 with funding reset",
        setup="failed-breakout",
        tags=["crypto", "mean-reversion"],
        context={"funding_8h_pct": 0.031, "open_interest": "high"},
        decided_at=when(18, 11, 20),
    )
    journal.record_fill(eth["id"], "SELL", "0.15", "3210", fee="1.00", filled_at=when(18, 11, 21))
    book.short("ETH-USD", "0.15", "3210", "1.00")
    journal.close_decision(
        eth["id"],
        exit_price="3080",
        fees="1.00",
        closed_at=when(22, 14, 0),
        note="Covered near the range low; funding normalized.",
        quality="good",
    )
    book.cover("ETH-USD", "0.15", "3080", "1.00")
    book.snapshot(journal, when(22, 16, 0), {})

    # 5. An open position and an open hold.
    sol = journal.decide(
        "SOL-USD",
        "BUY",
        "Relative strength versus BTC and a tight consolidation above the "
        "breakout level. Half-size because liquidity is thinner.",
        quantity="4",
        stop_price="115",
        target_price="160",
        confidence=72,
        horizon_days=14,
        invalidation="Close below 115 or BTC loses its range low",
        setup="breakout",
        tags=["crypto", "momentum"],
        context={"rs_vs_btc": 1.12, "atr_pct": 4.2},
        decided_at=when(23, 9, 40),
    )
    journal.record_fill(sol["id"], "BUY", "4", "128.50", fee="2.00", filled_at=when(23, 9, 41))
    book.buy("SOL-USD", "4", "128.50", "2.00")
    journal.decide(
        "SPY",
        "HOLD",
        "Choppy pre-holiday tape; no setup. Holding cash and waiting for a "
        "proper pullback.",
        confidence=50,
        horizon_days=2,
        invalidation="A close above the recent high on strong breadth",
        setup="no-trade",
        tags=["index"],
        context={"vix": 15.8, "volume": "thin"},
        decided_at=when(24, 10, 15),
    )
    book.snapshot(journal, when(24, 12, 0), {"SOL-USD": "132.10"})

    journal.add_note(
        "Crypto breakout entries have worked better when funding is neutral; "
        "check funding before sizing up.",
        kind="lesson",
        tags=["crypto", "risk"],
        created_at=when(12, 10, 30),
    )
    journal.add_note(
        "Earnings-week skips are cheap. Paying 9% implied move for a directional "
        "guess is not an edge.",
        kind="lesson",
        tags=["events"],
        created_at=when(18, 16, 5),
    )

    markdown = journal.render_markdown(DEMO / "journal.md", timezone_name="America/Phoenix")
    status = journal.status()
    stats = journal.stats()
    context = journal.context_pack(max_chars=6000, timezone_name="America/Phoenix")
    (DEMO / "status.json").write_text(json.dumps(status, indent=2), encoding="utf-8")
    (DEMO / "stats.json").write_text(json.dumps(stats, indent=2), encoding="utf-8")
    (DEMO / "context.txt").write_text(context, encoding="utf-8")
    journal.close()

    print(f"journal: {markdown}")
    print(f"equity: {status['equity']['total_equity']} ({status['equity']['return_pct']:+.2f}%)")
    print(
        f"closed: {stats['overall']['closed']} · win {stats['overall']['win_rate_pct']:.1f}% · "
        f"total {stats['overall']['total_pnl']} · avg R {stats['overall']['avg_r']}"
    )
    print(f"context: {len(context)} chars")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
