"""Tests for the decision journal.  Run: python -m unittest discover -s tests"""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from decision_journal import Journal, JournalError, call_tool
from decision_journal import cli

T0 = datetime(2026, 1, 5, 14, 30, tzinfo=timezone.utc)


def at(minutes: int = 0) -> datetime:
    return T0 + timedelta(minutes=minutes)


class JournalTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "journal.db")
        self.journal = Journal.create(
            self.path, name="test", starting_cash="10000", currency="USD"
        )

    def tearDown(self) -> None:
        self.journal.close()
        self.tmp.cleanup()

    def buy(self, **kwargs):
        symbol = kwargs.pop("symbol", "AAPL")
        action = kwargs.pop("action", "BUY")
        thesis = kwargs.pop("thesis", "Breakout above the range")
        defaults = dict(
            quantity="10",
            stop_price="95",
            target_price="120",
            confidence=70,
            horizon_days=10,
            invalidation="close below 95",
            setup="breakout",
            tags=["test"],
            context={"rsi": 61},
            decided_at=at(0),
        )
        defaults.update(kwargs)
        return self.journal.decide(symbol, action, thesis, **defaults)


class CreationTests(JournalTestCase):
    def test_meta_and_reopen(self) -> None:
        self.assertEqual(self.journal.name, "test")
        self.assertEqual(self.journal.starting_cash, Decimal("10000"))
        self.assertEqual(self.journal.currency, "USD")
        self.journal.close()
        reopened = Journal(self.path)
        try:
            self.assertEqual(reopened.name, "test")
            self.assertEqual(reopened.status()["counts"]["decisions"], 0)
        finally:
            reopened.close()

    def test_create_refuses_existing(self) -> None:
        with self.assertRaises(JournalError) as ctx:
            Journal.create(self.path)
        self.assertEqual(ctx.exception.code, "EXISTS")

    def test_open_uninitialized(self) -> None:
        other = os.path.join(self.tmp.name, "other.db")
        with self.assertRaises(JournalError) as ctx:
            Journal(other)
        self.assertEqual(ctx.exception.code, "NOT_INITIALIZED")

    def test_missing_directory(self) -> None:
        missing = os.path.join(self.tmp.name, "does-not-exist", "journal.db")
        with self.assertRaises(JournalError) as ctx:
            Journal.create(missing)
        self.assertEqual(ctx.exception.code, "CANNOT_OPEN")

    def test_float_starting_cash(self) -> None:
        p = os.path.join(self.tmp.name, "float.db")
        j = Journal.create(p, starting_cash=1234.5)
        try:
            self.assertEqual(j.starting_cash, Decimal("1234.5"))
        finally:
            j.close()


class DecisionTests(JournalTestCase):
    def test_defaults_and_storage(self) -> None:
        result = self.buy()
        self.assertTrue(result["ok"])
        item = self.journal.get(result["id"])
        self.assertEqual(item["symbol"], "AAPL")
        self.assertEqual(item["order_type"], "MARKET")
        self.assertEqual(item["quantity"], "10")
        self.assertEqual(item["tags"], ["test"])
        self.assertEqual(item["context"], {"rsi": 61})
        self.assertEqual(item["status"], "open")
        self.assertIsNone(item["limit_price"])

    def test_buy_requires_quantity(self) -> None:
        with self.assertRaises(JournalError) as ctx:
            self.journal.decide("AAPL", "BUY", "no size", decided_at=at())
        self.assertEqual(ctx.exception.code, "MISSING_FIELD")

    def test_hold_needs_no_quantity(self) -> None:
        result = self.journal.decide(
            "AAPL", "hold", "Waiting for a better entry", decided_at=at()
        )
        self.assertEqual(self.journal.get(result["id"])["action"], "HOLD")

    def test_limit_requires_price(self) -> None:
        with self.assertRaises(JournalError) as ctx:
            self.buy(order_type="LIMIT")
        self.assertEqual(ctx.exception.code, "MISSING_FIELD")

    def test_market_rejects_limit_price(self) -> None:
        with self.assertRaises(JournalError) as ctx:
            self.buy(order_type="MARKET", limit_price="100")
        self.assertEqual(ctx.exception.code, "INVALID_FIELD")

    def test_confidence_bounds(self) -> None:
        for bad in (0, 101, True, 50.5):
            with self.assertRaises(JournalError):
                self.buy(confidence=bad)

    def test_tags_are_normalized_and_validated(self) -> None:
        result = self.buy(tags=["AI", "ai", "mean_reversion"])
        self.assertEqual(self.journal.get(result["id"])["tags"], ["ai", "mean_reversion"])
        with self.assertRaises(JournalError):
            self.buy(tags=["bad tag"])

    def test_context_must_be_json_object(self) -> None:
        with self.assertRaises(JournalError) as ctx:
            self.buy(context=["not", "an", "object"])
        self.assertEqual(ctx.exception.code, "INVALID_CONTEXT")
        with self.assertRaises(JournalError):
            self.buy(context={"bad": object()})

    def test_bad_symbol(self) -> None:
        with self.assertRaises(JournalError):
            self.journal.decide("bad symbol", "BUY", "x", quantity="1", decided_at=at())

    def test_naive_time_rejected(self) -> None:
        with self.assertRaises(JournalError) as ctx:
            self.journal.decide(
                "AAPL", "BUY", "x", quantity="1", decided_at=datetime(2026, 1, 5, 10, 0)
            )
        self.assertEqual(ctx.exception.code, "NAIVE_TIME")

    def test_revises_missing_parent(self) -> None:
        with self.assertRaises(JournalError) as ctx:
            self.buy(revises_id=999)
        self.assertEqual(ctx.exception.code, "NOT_FOUND")


class FillTests(JournalTestCase):
    def test_fill_and_duplicate_external_id(self) -> None:
        decision = self.buy()
        fill = self.journal.record_fill(
            decision["id"], "BUY", "10", "100", fee="1", filled_at=at(1), external_id="o-1"
        )
        self.assertTrue(fill["ok"])
        with self.assertRaises(JournalError) as ctx:
            self.journal.record_fill(
                decision["id"], "BUY", "10", "100", filled_at=at(2), external_id="o-1"
            )
        self.assertEqual(ctx.exception.code, "DUPLICATE_FILL")

    def test_fill_missing_decision(self) -> None:
        with self.assertRaises(JournalError) as ctx:
            self.journal.record_fill(99, "BUY", "1", "100")
        self.assertEqual(ctx.exception.code, "NOT_FOUND")

    def test_fill_after_close_rejected(self) -> None:
        decision = self.buy()
        self.journal.close_decision(decision["id"], pnl="1", closed_at=at(2))
        with self.assertRaises(JournalError) as ctx:
            self.journal.record_fill(decision["id"], "SELL", "10", "110", filled_at=at(3))
        self.assertEqual(ctx.exception.code, "NOT_OPEN")

    def test_fill_bad_side_and_numbers(self) -> None:
        decision = self.buy()
        with self.assertRaises(JournalError):
            self.journal.record_fill(decision["id"], "HOLD", "1", "100")
        with self.assertRaises(JournalError):
            self.journal.record_fill(decision["id"], "BUY", "-1", "100")
        with self.assertRaises(JournalError):
            self.journal.record_fill(decision["id"], "BUY", "1", "nan")


class CloseTests(JournalTestCase):
    def test_pnl_from_fill_and_exit(self) -> None:
        decision = self.buy()
        self.journal.record_fill(
            decision["id"], "BUY", "10", "100", fee="1", filled_at=at(1)
        )
        result = self.journal.close_decision(
            decision["id"], exit_price="110", fees="1", closed_at=at(60),
            note="target hit", quality="good",
        )
        self.assertEqual(result["outcome"], "win")
        self.assertEqual(result["realized_pnl"], "98")
        self.assertEqual(result["return_pct"], "9.79020979")
        self.assertEqual(result["r_multiple"], "1.92156863")
        item = self.journal.get(decision["id"])
        self.assertEqual(item["status"], "closed")
        self.assertEqual(item["quality"], "good")
        self.assertEqual(item["close_note"], "target hit")

    def test_explicit_pnl_and_entry(self) -> None:
        decision = self.buy(quantity="2", stop_price="90")
        result = self.journal.close_decision(
            decision["id"], pnl="-20", entry_price="100", exit_price="90", closed_at=at(30)
        )
        self.assertEqual(result["outcome"], "loss")
        self.assertEqual(result["r_multiple"], "-1")

    def test_round_trip_from_fills(self) -> None:
        decision = self.buy(quantity="10", stop_price=None)
        self.journal.record_fill(decision["id"], "BUY", "10", "100", fee="1", filled_at=at(1))
        self.journal.record_fill(decision["id"], "SELL", "10", "105", fee="1", filled_at=at(2))
        result = self.journal.close_decision(decision["id"], closed_at=at(3))
        self.assertEqual(result["realized_pnl"], "48")

    def test_pnl_unavailable(self) -> None:
        decision = self.journal.decide(
            "AAPL", "BUY", "x", quantity="1", decided_at=at()
        )
        with self.assertRaises(JournalError) as ctx:
            self.journal.close_decision(decision["id"], closed_at=at(1))
        self.assertEqual(ctx.exception.code, "PNL_UNAVAILABLE")

    def test_close_twice(self) -> None:
        decision = self.buy()
        self.journal.close_decision(decision["id"], pnl="5", closed_at=at(1))
        with self.assertRaises(JournalError) as ctx:
            self.journal.close_decision(decision["id"], pnl="5", closed_at=at(2))
        self.assertEqual(ctx.exception.code, "NOT_OPEN")

    def test_hold_closes_flat(self) -> None:
        decision = self.journal.decide("AAPL", "HOLD", "Sit out", decided_at=at())
        result = self.journal.close_decision(
            decision["id"], quality="good", note="stayed out before the drop", closed_at=at(60)
        )
        self.assertEqual(result["outcome"], "flat")
        self.assertEqual(result["realized_pnl"], "0")

    def test_void(self) -> None:
        decision = self.buy()
        self.journal.void_decision(decision["id"], "duplicate entry", at=at(1))
        item = self.journal.get(decision["id"])
        self.assertEqual(item["status"], "void")
        self.assertEqual(item["close_note"], "duplicate entry")
        with self.assertRaises(JournalError) as ctx:
            self.journal.close_decision(decision["id"], pnl="1")
        self.assertEqual(ctx.exception.code, "NOT_OPEN")

    def test_review_requires_closed(self) -> None:
        decision = self.buy()
        with self.assertRaises(JournalError) as ctx:
            self.journal.review_decision(decision["id"], quality="good")
        self.assertEqual(ctx.exception.code, "NOT_CLOSED")


class SnapshotTests(JournalTestCase):
    def test_snapshot_status_and_drawdown(self) -> None:
        self.journal.snapshot(
            "10000", [], as_of=at(0), source="test"
        )
        self.journal.snapshot(
            "5000",
            [
                {"symbol": "AAPL", "quantity": "50", "avg_cost": "100", "last_price": "110"}
            ],
            as_of=at(60),
        )
        status = self.journal.status()
        equity = status["equity"]
        self.assertEqual(equity["total_equity"], "10500")
        self.assertEqual(equity["return_pct"], 5.0)
        self.assertEqual(equity["drawdown_pct"], 0.0)
        self.assertEqual(equity["positions"][0]["weight_pct"], 52.381)

    def test_same_timestamp_replaces(self) -> None:
        self.journal.snapshot("100", [], as_of=at(0))
        self.journal.snapshot("200", [], as_of=at(0))
        self.assertEqual(len(self.journal.snapshots()), 1)
        self.assertEqual(self.journal.latest_snapshot()["cash"], "200")

    def test_drawdown(self) -> None:
        self.journal.snapshot("1000", [], as_of=at(0))
        self.journal.snapshot("1200", [], as_of=at(1))
        self.journal.snapshot("900", [], as_of=at(2))
        stats = self.journal.stats()
        self.assertEqual(stats["equity"]["max_drawdown_pct"], -25.0)
        self.assertEqual(stats["equity"]["latest_equity"], "900")


class QueryTests(JournalTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.a = self.buy(symbol="AAPL", tags=["ai"], confidence=80)
        self.journal.close_decision(self.a["id"], pnl="10", closed_at=at(10))
        self.b = self.journal.decide(
            "MSFT", "SKIP", "No setup", tags=["software"], confidence=30, decided_at=at(20)
        )
        self.c = self.journal.decide(
            "BTC-USD", "SHORT", "Failed breakout", quantity="0.1", tags=["crypto"],
            confidence=60, decided_at=at(30),
        )

    def test_filters(self) -> None:
        self.assertEqual(self.journal.query(symbol="AAPL")["total_matches"], 1)
        self.assertEqual(self.journal.query(status="open")["total_matches"], 2)
        self.assertEqual(self.journal.query(tag="crypto")["total_matches"], 1)
        self.assertEqual(self.journal.query(text="breakout")["total_matches"], 2)
        self.assertEqual(self.journal.query(min_confidence=70)["total_matches"], 1)
        self.assertEqual(
            self.journal.query(since=at(15), until=at(25))["total_matches"], 1
        )

    def test_pagination(self) -> None:
        page = self.journal.query(limit=2, offset=0, order="oldest")
        self.assertEqual(page["count"], 2)
        self.assertEqual(page["total_matches"], 3)
        self.assertTrue(page["truncated"])
        second = self.journal.query(limit=2, offset=2, order="oldest")
        self.assertEqual(second["count"], 1)
        self.assertFalse(second["truncated"])

    def test_notes(self) -> None:
        self.journal.add_note("learned to wait", kind="lesson", created_at=at(40))
        notes = self.journal.list_notes(kind="lesson")
        self.assertEqual(notes["count"], 1)
        self.assertEqual(notes["notes"][0]["body"], "learned to wait")


class StatsTests(JournalTestCase):
    def test_scorecard(self) -> None:
        entries = [
            ("20", "1", at(10)),
            ("-10", None, at(20)),
            ("30", None, at(30)),
            ("-5", None, at(40)),
        ]
        for pnl, r, when in entries:
            decision = self.buy()
            self.journal.close_decision(
                decision["id"], pnl=pnl, r_multiple=r, closed_at=when
            )
        stats = self.journal.stats()
        overall = stats["overall"]
        self.assertEqual(overall["closed"], 4)
        self.assertEqual(overall["wins"], 2)
        self.assertEqual(overall["losses"], 2)
        self.assertEqual(overall["win_rate_pct"], 50.0)
        self.assertEqual(overall["total_pnl"], "35")
        self.assertEqual(overall["expectancy"], "8.75")
        self.assertEqual(overall["avg_win"], "25")
        self.assertEqual(overall["avg_loss"], "-7.5")
        self.assertEqual(overall["profit_factor"], 3.33)
        self.assertEqual(overall["max_win_streak"], 1)
        self.assertEqual(overall["max_loss_streak"], 1)
        self.assertEqual(overall["current_streak"], -1)

    def test_empty_stats(self) -> None:
        stats = self.journal.stats()
        self.assertEqual(stats["overall"]["closed"], 0)
        self.assertIsNone(stats["overall"]["win_rate_pct"])
        self.assertIsNone(stats["equity"])


class RenderTests(JournalTestCase):
    def test_markdown_contains_the_story(self) -> None:
        decision = self.buy(thesis="Breakout above 100 with volume")
        self.journal.record_fill(decision["id"], "BUY", "10", "100", fee="1", filled_at=at(1))
        self.journal.snapshot(
            "9000",
            [{"symbol": "AAPL", "quantity": "10", "avg_cost": "100", "last_price": "105"}],
            as_of=at(2),
        )
        self.journal.close_decision(
            decision["id"], pnl="48", closed_at=at(3), note="Took profit"
        )
        self.journal.add_note("Size down when volatility is high", kind="lesson", created_at=at(4))
        text = Path(self.journal.render_markdown(timezone_name="America/Phoenix")).read_text()
        for needle in (
            "# Trading journal · test",
            "Starting cash:** $10,000.00",
            "Equity:** $10,050.00",
            "#1 · BUY 10 AAPL",
            "Breakout above 100 with volume",
            "WIN",
            "+$48.00",
            "Took profit",
            "Size down when volatility is high",
            "equity $10,050.00",
        ):
            self.assertIn(needle, text)

    def test_negative_money_not_double_signed(self) -> None:
        decision = self.buy()
        self.journal.close_decision(decision["id"], pnl="-25", closed_at=at(1))
        text = Path(self.journal.render_markdown()).read_text()
        self.assertIn("$-25.00", text) if False else None
        self.assertIn("-$25.00", text)
        self.assertNotIn("-$-", text)


class ContextTests(JournalTestCase):
    def test_context_budget_and_content(self) -> None:
        decision = self.buy(thesis="Breakout with rising volume")
        self.journal.close_decision(
            decision["id"], pnl="30", closed_at=at(1), note="Followed the plan"
        )
        self.journal.add_note("Only take setups with volume confirmation", kind="lesson")
        text = self.journal.context_pack(max_chars=1200)
        self.assertLessEqual(len(text), 1200)
        self.assertIn("Breakout with rising volume", text)
        self.assertIn("Patterns by setup", text)
        self.assertIn("Only take setups", text)

    def test_context_truncates(self) -> None:
        for i in range(20):
            self.buy(thesis="A long thesis " * 30, decided_at=at(i))
        text = self.journal.context_pack(max_chars=800)
        self.assertLessEqual(len(text), 800)
        self.assertIn("context truncated", text)


class ToolTests(JournalTestCase):
    def test_decision_tool_roundtrip(self) -> None:
        result = call_tool(
            self.journal,
            "journal_record_decision",
            {
                "symbol": "aapl",
                "action": "buy",
                "thesis": "Breakout",
                "quantity": 10,
                "stop_price": 95,
                "confidence": 70,
                "tags": ["ai"],
                "context": {"rsi": 61},
            },
        )
        self.assertTrue(result["ok"])
        decision_id = result["id"]
        self.assertTrue(call_tool(self.journal, "journal_status", {})["ok"])
        queried = call_tool(self.journal, "journal_query", {"symbol": "AAPL"})
        self.assertEqual(queried["total_matches"], 1)
        got = call_tool(self.journal, "journal_get_decision", {"decision_id": decision_id})
        self.assertEqual(got["decision"]["thesis"], "Breakout")
        closed = call_tool(
            self.journal,
            "journal_close_decision",
            {"decision_id": decision_id, "pnl": 25, "quality": "good"},
        )
        self.assertEqual(closed["outcome"], "win")
        context = call_tool(self.journal, "journal_context", {"max_chars": 1000})
        self.assertIn("Breakout", context["text"])

    def test_tool_errors(self) -> None:
        missing = call_tool(self.journal, "journal_get_decision", {})
        self.assertEqual(missing["error"], "MISSING_FIELD")
        unknown = call_tool(self.journal, "nope", {})
        self.assertEqual(unknown["error"], "UNKNOWN_TOOL")
        bad = call_tool(
            self.journal,
            "journal_record_decision",
            {"symbol": "AAPL", "action": "BUY", "thesis": "x"},
        )
        self.assertEqual(bad["error"], "MISSING_FIELD")


class CliTests(JournalTestCase):
    def run_cli(self, *args: str) -> tuple[int, str]:
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = cli.main(list(args))
        return code, buffer.getvalue()

    def test_status_and_json(self) -> None:
        code, output = self.run_cli("status", "--db", self.path)
        self.assertEqual(code, 0)
        self.assertIn("No equity snapshot yet", output)

        code, output = self.run_cli("status", "--db", self.path, "--json")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(output)["ok"])

    def test_decide_query_close_render(self) -> None:
        code, output = self.run_cli(
            "decide", "--db", self.path, "AAPL", "BUY",
            "--thesis", "Breakout", "--qty", "10", "--stop", "95", "--json",
        )
        self.assertEqual(code, 0)
        decision_id = json.loads(output)["id"]

        code, output = self.run_cli("query", "--db", self.path, "--json")
        self.assertEqual(json.loads(output)["total_matches"], 1)

        code, output = self.run_cli(
            "close", "--db", self.path, str(decision_id), "--pnl", "30", "--json"
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output)["outcome"], "win")

        out = os.path.join(self.tmp.name, "journal.md")
        code, output = self.run_cli("render", "--db", self.path, "--out", out)
        self.assertEqual(code, 0)
        self.assertTrue(Path(out).read_text().startswith("# Trading journal"))

    def test_stats_output(self) -> None:
        decision = self.buy()
        self.run_cli("close", "--db", self.path, str(decision["id"]), "--pnl", "30")
        code, output = self.run_cli("stats", "--db", self.path)
        self.assertEqual(code, 0)
        self.assertIn("Overall: 1 closed", output)
        self.assertIn("By setup:", output)
        self.assertIn("breakout:", output)

    def test_error_exit_and_json(self) -> None:
        code, output = self.run_cli("get", "--db", self.path, "99", "--json")
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output)["error"], "NOT_FOUND")

    def test_init(self) -> None:
        path = os.path.join(self.tmp.name, "new.db")
        code, output = self.run_cli("init", "--db", path, "--starting-cash", "500")
        self.assertEqual(code, 0)
        j = Journal(path)
        try:
            self.assertEqual(j.starting_cash, Decimal("500"))
        finally:
            j.close()


if __name__ == "__main__":
    unittest.main()
