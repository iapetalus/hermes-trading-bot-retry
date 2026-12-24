"""SQLite-backed decision journal for an AI trading agent.

The database is the source of truth.  A human-readable Markdown journal is
rendered from it (never edited by hand), and the same records are exposed as
JSON-friendly dicts for an agent to query.

Design rules:
- Append-only decisions: a thesis is never edited.  A mistake is voided and a
  new decision is recorded.
- Money and quantities are Decimal values stored as TEXT, never floats.
- Every write takes an explicit timezone-aware timestamp or stamps UTC now.
- All public writes return plain dicts; bad agent input raises JournalError
  with a stable ``code`` rather than corrupting the file.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

SCHEMA_VERSION = "1"

ACTIONS = ("BUY", "SELL", "SHORT", "COVER", "HOLD", "SKIP")
TRADE_ACTIONS = ("BUY", "SELL", "SHORT", "COVER")
ORDER_TYPES = ("MARKET", "LIMIT")
NOTE_KINDS = ("note", "lesson", "review", "market")
QUALITIES = ("good", "bad", "neutral")

_SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9._=\-]{0,23}$")
_LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

_MAX_THESIS = 8000
_MAX_NOTE = 8000
_MAX_CONTEXT_BYTES = 32768
_MAX_TAGS = 10
_QUANT = Decimal("0.00000001")


class JournalError(Exception):
    """A refused operation, with a stable machine-readable code."""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        self.message = message or code
        super().__init__(self.message)


# ---------------------------------------------------------------------------
# primitive helpers
# ---------------------------------------------------------------------------


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    if not isinstance(value, datetime):
        raise JournalError("INVALID_TIME", "timestamp must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise JournalError("NAIVE_TIME", "timestamps must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat()


def parse_time(value: str | datetime, name: str = "time") -> datetime:
    """Parse an ISO-8601 timestamp or accept an aware datetime."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError as exc:
            raise JournalError("INVALID_TIME", f"{name}: {value!r}") from exc
    else:
        raise JournalError("INVALID_TIME", f"{name} must be a datetime or ISO string")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise JournalError("NAIVE_TIME", f"{name} must include a timezone offset")
    return dt.astimezone(timezone.utc)


def _dec(value: Any, name: str, *, positive: bool = False, nonnegative: bool = False) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise JournalError("INVALID_NUMBER", f"{name} must be a number")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, (int, float, str)):
        try:
            result = Decimal(str(value).strip())
        except (InvalidOperation, ValueError) as exc:
            raise JournalError("INVALID_NUMBER", f"{name}: {value!r}") from exc
    else:
        raise JournalError("INVALID_NUMBER", f"{name} must be a number")
    if not result.is_finite():
        raise JournalError("INVALID_NUMBER", f"{name} must be finite")
    if positive and result <= 0:
        raise JournalError("INVALID_NUMBER", f"{name} must be greater than zero")
    if nonnegative and result < 0:
        raise JournalError("INVALID_NUMBER", f"{name} must not be negative")
    return result


def _q(value: Decimal) -> Decimal:
    return value.quantize(_QUANT, rounding=ROUND_HALF_UP)


def dstr(value: Decimal | None) -> str | None:
    """Canonical decimal text: no exponent, no trailing zeros."""
    if value is None:
        return None
    text = format(_q(value), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("", "-0"):
        text = "0"
    return text


def _d(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


def _pct(numerator: Decimal, denominator: Decimal) -> float | None:
    if denominator == 0:
        return None
    return round(float(numerator / denominator * 100), 4)


def _ratio(numerator: Decimal, denominator: Decimal) -> float | None:
    if denominator == 0:
        return None
    return round(float(numerator / denominator), 4)


def _clean_symbol(value: Any) -> str:
    if not isinstance(value, str):
        raise JournalError("INVALID_SYMBOL", "symbol must be a string")
    symbol = value.strip().upper()
    if not _SYMBOL_RE.match(symbol):
        raise JournalError("INVALID_SYMBOL", f"bad symbol: {value!r}")
    return symbol


def _clean_action(value: Any) -> str:
    if not isinstance(value, str):
        raise JournalError("INVALID_ACTION", "action must be a string")
    action = value.strip().upper()
    if action not in ACTIONS:
        raise JournalError("INVALID_ACTION", f"action must be one of {', '.join(ACTIONS)}")
    return action


def _clean_text(value: Any, name: str, *, max_len: int, required: bool = True) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise JournalError("INVALID_TEXT", f"{name} must be a string")
    text = value.strip()
    if required and not text:
        raise JournalError("MISSING_FIELD", f"{name} is required")
    if len(text) > max_len:
        raise JournalError("TOO_LONG", f"{name} is longer than {max_len} characters")
    return text


def _clean_tags(tags: Any) -> list[str]:
    if tags is None:
        return []
    if isinstance(tags, str) or not isinstance(tags, (list, tuple)):
        raise JournalError("INVALID_TAGS", "tags must be a list of strings")
    if len(tags) > _MAX_TAGS:
        raise JournalError("INVALID_TAGS", f"at most {_MAX_TAGS} tags")
    cleaned: list[str] = []
    for tag in tags:
        if not isinstance(tag, str):
            raise JournalError("INVALID_TAGS", "tags must be strings")
        label = tag.strip().lower()
        if not _LABEL_RE.match(label):
            raise JournalError(
                "INVALID_TAGS", f"tag {tag!r} must match lowercase letters, digits, _ or -"
            )
        if label not in cleaned:
            cleaned.append(label)
    return cleaned


def _clean_label(value: Any, name: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise JournalError("INVALID_FIELD", f"{name} must be a string")
    label = value.strip().lower()
    if not _LABEL_RE.match(label):
        raise JournalError(
            "INVALID_FIELD",
            f"{name} must match lowercase letters, digits, _ or -",
        )
    return label


def _clean_context(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise JournalError("INVALID_CONTEXT", "context must be a JSON object")
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise JournalError("INVALID_CONTEXT", f"context is not JSON-serializable: {exc}") from exc
    if len(encoded.encode("utf-8")) > _MAX_CONTEXT_BYTES:
        raise JournalError("TOO_LONG", f"context is larger than {_MAX_CONTEXT_BYTES} bytes")
    return value


def _clean_confidence(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise JournalError("INVALID_CONFIDENCE", "confidence must be an integer 1-100")
    try:
        confidence = int(value)
    except (TypeError, ValueError) as exc:
        raise JournalError("INVALID_CONFIDENCE", "confidence must be an integer 1-100") from exc
    if isinstance(value, float) and value != confidence:
        raise JournalError("INVALID_CONFIDENCE", "confidence must be a whole number")
    if not 1 <= confidence <= 100:
        raise JournalError("INVALID_CONFIDENCE", "confidence must be 1-100")
    return confidence


def _clean_horizon(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise JournalError("INVALID_HORIZON", "horizon_days must be an integer")
    try:
        horizon = int(value)
    except (TypeError, ValueError) as exc:
        raise JournalError("INVALID_HORIZON", "horizon_days must be an integer") from exc
    if isinstance(value, float) and value != horizon:
        raise JournalError("INVALID_HORIZON", "horizon_days must be a whole number")
    if not 1 <= horizon <= 3650:
        raise JournalError("INVALID_HORIZON", "horizon_days must be 1-3650")
    return horizon


def _clean_limit(value: Any) -> int:
    if value is None:
        return 50
    if isinstance(value, bool):
        raise JournalError("INVALID_LIMIT", "limit must be an integer")
    try:
        limit = int(value)
    except (TypeError, ValueError) as exc:
        raise JournalError("INVALID_LIMIT", "limit must be an integer") from exc
    if not 1 <= limit <= 500:
        raise JournalError("INVALID_LIMIT", "limit must be 1-500")
    return limit


# ---------------------------------------------------------------------------
# schema
# ---------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS decisions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at   TEXT NOT NULL,
    decided_at    TEXT NOT NULL,
    symbol        TEXT NOT NULL,
    action        TEXT NOT NULL,
    quantity      TEXT,
    order_type    TEXT,
    limit_price   TEXT,
    stop_price    TEXT,
    target_price  TEXT,
    thesis        TEXT NOT NULL,
    confidence    INTEGER,
    horizon_days  INTEGER,
    invalidation  TEXT,
    setup         TEXT,
    context_json  TEXT NOT NULL DEFAULT '{}',
    status        TEXT NOT NULL DEFAULT 'open',
    outcome       TEXT,
    quality       TEXT,
    realized_pnl  TEXT,
    return_pct    TEXT,
    r_multiple    TEXT,
    exit_price    TEXT,
    closed_at     TEXT,
    close_note    TEXT,
    revises_id    INTEGER REFERENCES decisions(id)
);

CREATE TABLE IF NOT EXISTS decision_tags (
    decision_id INTEGER NOT NULL REFERENCES decisions(id) ON DELETE CASCADE,
    tag         TEXT NOT NULL,
    PRIMARY KEY (decision_id, tag)
);

CREATE TABLE IF NOT EXISTS fills (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    decision_id INTEGER NOT NULL REFERENCES decisions(id) ON DELETE CASCADE,
    filled_at   TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    side        TEXT NOT NULL,
    quantity    TEXT NOT NULL,
    price       TEXT NOT NULL,
    fee         TEXT NOT NULL DEFAULT '0',
    external_id TEXT
);

CREATE TABLE IF NOT EXISTS notes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    decision_id INTEGER REFERENCES decisions(id) ON DELETE SET NULL,
    created_at  TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'note',
    body        TEXT NOT NULL,
    tags_json   TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    as_of           TEXT NOT NULL,
    cash            TEXT NOT NULL,
    positions_json  TEXT NOT NULL,
    positions_value TEXT NOT NULL,
    total_equity    TEXT NOT NULL,
    source          TEXT NOT NULL DEFAULT 'manual',
    note            TEXT,
    UNIQUE (as_of)
);

CREATE INDEX IF NOT EXISTS idx_decisions_symbol ON decisions(symbol);
CREATE INDEX IF NOT EXISTS idx_decisions_status ON decisions(status);
CREATE INDEX IF NOT EXISTS idx_decisions_decided ON decisions(decided_at);
CREATE INDEX IF NOT EXISTS idx_fills_decision ON fills(decision_id);
CREATE INDEX IF NOT EXISTS idx_fills_time ON fills(filled_at);
CREATE INDEX IF NOT EXISTS idx_notes_created ON notes(created_at);
CREATE INDEX IF NOT EXISTS idx_snapshots_time ON snapshots(as_of);
"""


# ---------------------------------------------------------------------------
# journal
# ---------------------------------------------------------------------------


class Journal:
    """One journal database, one virtual account."""

    def __init__(self, path: str | os.PathLike[str] = "journal.db") -> None:
        self.path = str(path)
        try:
            self._conn = sqlite3.connect(self.path, isolation_level=None)
        except sqlite3.Error as exc:
            raise JournalError("CANNOT_OPEN", f"cannot open {self.path}: {exc}") from exc
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        if self.path != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        self._meta = self._read_meta()
        if not self._meta:
            self._conn.close()
            raise JournalError(
                "NOT_INITIALIZED",
                f"{self.path} is not a journal; run create() or `python -m decision_journal init`",
            )
        if self._meta.get("schema_version") != SCHEMA_VERSION:
            self._conn.close()
            raise JournalError(
                "SCHEMA_MISMATCH",
                f"schema {self._meta.get('schema_version')} != {SCHEMA_VERSION}",
            )

    @classmethod
    def create(
        cls,
        path: str | os.PathLike[str] = "journal.db",
        *,
        name: str = "main",
        starting_cash: Any = "1000",
        currency: str = "USD",
        overwrite: bool = False,
    ) -> "Journal":
        target = Path(path)
        if target.exists() and target.stat().st_size > 0 and not overwrite:
            raise JournalError("EXISTS", f"{target} already exists")
        if overwrite and target.exists():
            for suffix in ("", "-wal", "-shm"):
                try:
                    Path(str(target) + suffix).unlink()
                except FileNotFoundError:
                    pass
        starting = _dec(starting_cash, "starting_cash", positive=True)
        account_name = _clean_text(name, "name", max_len=60)
        code = _clean_text(currency, "currency", max_len=8).upper()

        try:
            conn = sqlite3.connect(str(target), isolation_level=None)
        except sqlite3.Error as exc:
            raise JournalError("CANNOT_OPEN", f"cannot open {target}: {exc}") from exc
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            if str(target) != ":memory:":
                conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(_SCHEMA)
            now = _iso(utcnow())
            meta = {
                "schema_version": SCHEMA_VERSION,
                "name": account_name,
                "starting_cash": dstr(starting),
                "currency": code,
                "created_at": now,
            }
            conn.execute("BEGIN IMMEDIATE")
            conn.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?)", list(meta.items())
            )
            conn.execute("COMMIT")
        except BaseException:
            conn.close()
            raise

        if str(target) == ":memory:":
            journal = cls.__new__(cls)
            journal.path = ":memory:"
            journal._conn = conn
            journal._conn.row_factory = sqlite3.Row
            journal._meta = meta
            return journal
        conn.close()
        return cls(target)

    # ------------------------------------------------------------------
    # plumbing
    # ------------------------------------------------------------------
    @property
    def name(self) -> str:
        return self._meta["name"]

    @property
    def starting_cash(self) -> Decimal:
        return Decimal(self._meta["starting_cash"])

    @property
    def currency(self) -> str:
        return self._meta["currency"]

    @property
    def created_at(self) -> str:
        return self._meta["created_at"]

    def _read_meta(self) -> dict[str, str]:
        try:
            rows = self._conn.execute("SELECT key, value FROM meta").fetchall()
        except sqlite3.OperationalError:
            return {}
        return {row["key"]: row["value"] for row in rows}

    @contextmanager
    def _txn(self) -> Iterator[None]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._conn.execute("ROLLBACK")
            raise
        else:
            self._conn.execute("COMMIT")

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "Journal":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------
    # decisions
    # ------------------------------------------------------------------
    def decide(
        self,
        symbol: str,
        action: str,
        thesis: str,
        *,
        quantity: Any = None,
        order_type: str | None = None,
        limit_price: Any = None,
        stop_price: Any = None,
        target_price: Any = None,
        confidence: Any = None,
        horizon_days: Any = None,
        invalidation: str | None = None,
        setup: str | None = None,
        tags: Sequence[str] | None = None,
        context: dict[str, Any] | None = None,
        decided_at: datetime | str | None = None,
        revises_id: int | None = None,
    ) -> dict[str, Any]:
        """Record one trading decision.  Returns ``{"ok": True, "id": n}``."""
        symbol = _clean_symbol(symbol)
        action = _clean_action(action)
        body = _clean_text(thesis, "thesis", max_len=_MAX_THESIS)

        qty: Decimal | None = None
        if quantity is not None:
            qty = _dec(quantity, "quantity", positive=True)
        if action in TRADE_ACTIONS and qty is None:
            raise JournalError("MISSING_FIELD", f"quantity is required for {action}")

        otype: str | None = None
        if order_type is not None:
            if not isinstance(order_type, str):
                raise JournalError("INVALID_ORDER_TYPE", "order_type must be a string")
            otype = order_type.strip().upper()
            if otype not in ORDER_TYPES:
                raise JournalError("INVALID_ORDER_TYPE", "order_type must be MARKET or LIMIT")
        elif action in TRADE_ACTIONS:
            otype = "MARKET"

        limit = None if limit_price is None else _dec(limit_price, "limit_price", positive=True)
        stop = None if stop_price is None else _dec(stop_price, "stop_price", positive=True)
        target = None if target_price is None else _dec(target_price, "target_price", positive=True)
        if otype == "LIMIT" and limit is None:
            raise JournalError("MISSING_FIELD", "limit_price is required for a LIMIT order")
        if otype == "MARKET" and limit is not None:
            raise JournalError("INVALID_FIELD", "limit_price is only valid for LIMIT orders")

        conf = _clean_confidence(confidence)
        horizon = _clean_horizon(horizon_days)
        invalidation_text = (
            None if invalidation is None else _clean_text(invalidation, "invalidation", max_len=2000)
        )
        setup_label = _clean_label(setup, "setup")
        tag_list = _clean_tags(tags)
        ctx = _clean_context(context)
        when = parse_time(decided_at, "decided_at") if decided_at is not None else utcnow()

        if revises_id is not None:
            if isinstance(revises_id, bool) or not isinstance(revises_id, int):
                raise JournalError("INVALID_FIELD", "revises_id must be an integer")
            row = self._conn.execute(
                "SELECT id FROM decisions WHERE id = ?", (revises_id,)
            ).fetchone()
            if row is None:
                raise JournalError("NOT_FOUND", f"decision {revises_id} does not exist")

        with self._txn():
            cursor = self._conn.execute(
                """
                INSERT INTO decisions
                    (recorded_at, decided_at, symbol, action, quantity, order_type,
                     limit_price, stop_price, target_price, thesis, confidence,
                     horizon_days, invalidation, setup, context_json, status, revises_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
                """,
                (
                    _iso(utcnow()),
                    _iso(when),
                    symbol,
                    action,
                    dstr(qty),
                    otype,
                    dstr(limit),
                    dstr(stop),
                    dstr(target),
                    body,
                    conf,
                    horizon,
                    invalidation_text,
                    setup_label,
                    json.dumps(ctx, sort_keys=True, separators=(",", ":")),
                    revises_id,
                ),
            )
            decision_id = int(cursor.lastrowid)
            if tag_list:
                self._conn.executemany(
                    "INSERT INTO decision_tags (decision_id, tag) VALUES (?, ?)",
                    [(decision_id, tag) for tag in tag_list],
                )
        return {
            "ok": True,
            "id": decision_id,
            "symbol": symbol,
            "action": action,
            "status": "open",
            "decided_at": _iso(when),
        }

    def record_fill(
        self,
        decision_id: int,
        side: str,
        quantity: Any,
        price: Any,
        *,
        fee: Any = "0",
        filled_at: datetime | str | None = None,
        external_id: str | None = None,
    ) -> dict[str, Any]:
        """Attach an execution fill to a decision."""
        if isinstance(decision_id, bool) or not isinstance(decision_id, int):
            raise JournalError("INVALID_FIELD", "decision_id must be an integer")
        decision = self._row(decision_id)
        if decision is None:
            raise JournalError("NOT_FOUND", f"decision {decision_id} does not exist")
        if decision["status"] != "open":
            raise JournalError(
                "NOT_OPEN", f"decision {decision_id} is already {decision['status']}"
            )
        if not isinstance(side, str):
            raise JournalError("INVALID_SIDE", "side must be BUY or SELL")
        clean_side = side.strip().upper()
        if clean_side not in ("BUY", "SELL"):
            raise JournalError("INVALID_SIDE", "side must be BUY or SELL")
        qty = _dec(quantity, "quantity", positive=True)
        fill_price = _dec(price, "price", positive=True)
        fees = _dec(fee, "fee", nonnegative=True)
        when = parse_time(filled_at, "filled_at") if filled_at is not None else utcnow()
        if external_id is not None:
            external_id = _clean_text(external_id, "external_id", max_len=120)

        with self._txn():
            if external_id is not None:
                clash = self._conn.execute(
                    "SELECT id, decision_id FROM fills WHERE external_id = ?",
                    (external_id,),
                ).fetchone()
                if clash is not None:
                    raise JournalError(
                        "DUPLICATE_FILL",
                        f"external_id {external_id!r} is already on fill {clash['id']}",
                    )
            cursor = self._conn.execute(
                """
                INSERT INTO fills
                    (decision_id, filled_at, symbol, side, quantity, price, fee, external_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    decision_id,
                    _iso(when),
                    decision["symbol"],
                    clean_side,
                    dstr(qty),
                    dstr(fill_price),
                    dstr(fees),
                    external_id,
                ),
            )
            fill_id = int(cursor.lastrowid)
        return {
            "ok": True,
            "id": fill_id,
            "decision_id": decision_id,
            "side": clean_side,
            "quantity": dstr(qty),
            "price": dstr(fill_price),
            "fee": dstr(fees),
            "filled_at": _iso(when),
        }

    def close_decision(
        self,
        decision_id: int,
        *,
        exit_price: Any = None,
        entry_price: Any = None,
        pnl: Any = None,
        fees: Any = "0",
        closed_at: datetime | str | None = None,
        note: str | None = None,
        quality: str | None = None,
        r_multiple: Any = None,
    ) -> dict[str, Any]:
        """Settle a decision with its result.

        P&L is taken from ``pnl`` when supplied.  Otherwise it is computed from
        ``exit_price`` and either the average fill price or ``entry_price``.
        HOLD and SKIP decisions may be closed with no P&L; their quality flag
        records whether the non-trade was a good call.
        """
        if isinstance(decision_id, bool) or not isinstance(decision_id, int):
            raise JournalError("INVALID_FIELD", "decision_id must be an integer")
        row = self._row(decision_id)
        if row is None:
            raise JournalError("NOT_FOUND", f"decision {decision_id} does not exist")
        if row["status"] != "open":
            raise JournalError("NOT_OPEN", f"decision {decision_id} is already {row['status']}")

        action = row["action"]
        qty = _d(row["quantity"])
        exit_value = None if exit_price is None else _dec(exit_price, "exit_price", positive=True)
        explicit_entry = None if entry_price is None else _dec(entry_price, "entry_price", positive=True)
        fee_value = _dec(fees, "fee", nonnegative=True)
        when = parse_time(closed_at, "closed_at") if closed_at is not None else utcnow()
        close_note = None if note is None else _clean_text(note, "note", max_len=4000)
        quality_value = None
        if quality is not None:
            if not isinstance(quality, str) or quality.strip().lower() not in QUALITIES:
                raise JournalError("INVALID_QUALITY", "quality must be good, bad or neutral")
            quality_value = quality.strip().lower()

        fills = self._fills(decision_id)
        fill_stats = self._fill_stats(fills)
        entry = explicit_entry or fill_stats["avg_buy"] or fill_stats["avg_sell"]
        realized: Decimal | None = None

        if pnl is not None:
            realized = _dec(pnl, "pnl")
        elif action in ("HOLD", "SKIP") and exit_value is None:
            realized = Decimal("0")
        elif exit_value is not None:
            if qty is None:
                raise JournalError("MISSING_FIELD", "quantity is needed to compute P&L")
            if entry is None:
                raise JournalError(
                    "MISSING_FIELD",
                    "entry_price or a linked BUY fill is needed to compute P&L",
                )
            if action in ("SHORT",):
                gross = (entry - exit_value) * qty
            else:
                gross = (exit_value - entry) * qty
            realized = gross - fee_value
        elif fill_stats["buy_qty"] > 0 and fill_stats["sell_qty"] > 0:
            # Long round trip from recorded fills, fees already in the sums.
            realized = fill_stats["sell_proceeds"] - fill_stats["buy_cost"]
        else:
            raise JournalError(
                "PNL_UNAVAILABLE",
                "provide pnl, or exit_price plus an entry price or linked fill",
            )

        assert realized is not None
        outcome = "win" if realized > 0 else "loss" if realized < 0 else "flat"

        cost_basis = fill_stats["buy_cost"]
        if cost_basis == 0 and entry is not None and qty is not None:
            cost_basis = entry * qty
        return_pct = None
        if cost_basis:
            return_pct = realized / cost_basis * 100

        r_value: Decimal | None = None
        if r_multiple is not None:
            r_value = _dec(r_multiple, "r_multiple")
        elif entry is not None and qty is not None and row["stop_price"]:
            stop = Decimal(row["stop_price"])
            risk_per_unit = (entry - stop) if action != "SHORT" else (stop - entry)
            risk = risk_per_unit * qty
            if risk > 0:
                r_value = realized / risk

        with self._txn():
            self._conn.execute(
                """
                UPDATE decisions
                   SET status = 'closed', outcome = ?, quality = ?, realized_pnl = ?,
                       return_pct = ?, r_multiple = ?, exit_price = ?, closed_at = ?,
                       close_note = ?
                 WHERE id = ? AND status = 'open'
                """,
                (
                    outcome,
                    quality_value,
                    dstr(realized),
                    dstr(return_pct),
                    dstr(r_value),
                    dstr(exit_value),
                    _iso(when),
                    close_note,
                    decision_id,
                ),
            )
        return {
            "ok": True,
            "id": decision_id,
            "status": "closed",
            "outcome": outcome,
            "realized_pnl": dstr(realized),
            "return_pct": dstr(return_pct),
            "r_multiple": dstr(r_value),
            "closed_at": _iso(when),
        }

    def void_decision(
        self,
        decision_id: int,
        reason: str,
        *,
        at: datetime | str | None = None,
    ) -> dict[str, Any]:
        """Mark a decision as void (recorded by mistake) without deleting it."""
        if isinstance(decision_id, bool) or not isinstance(decision_id, int):
            raise JournalError("INVALID_FIELD", "decision_id must be an integer")
        row = self._row(decision_id)
        if row is None:
            raise JournalError("NOT_FOUND", f"decision {decision_id} does not exist")
        if row["status"] != "open":
            raise JournalError("NOT_OPEN", f"decision {decision_id} is already {row['status']}")
        text = _clean_text(reason, "reason", max_len=1000)
        when = parse_time(at, "at") if at is not None else utcnow()
        with self._txn():
            self._conn.execute(
                "UPDATE decisions SET status = 'void', closed_at = ?, close_note = ? "
                "WHERE id = ? AND status = 'open'",
                (_iso(when), text, decision_id),
            )
        return {"ok": True, "id": decision_id, "status": "void"}

    def review_decision(
        self,
        decision_id: int,
        *,
        quality: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        """Attach a retrospective quality judgement to a closed decision."""
        if isinstance(decision_id, bool) or not isinstance(decision_id, int):
            raise JournalError("INVALID_FIELD", "decision_id must be an integer")
        row = self._row(decision_id)
        if row is None:
            raise JournalError("NOT_FOUND", f"decision {decision_id} does not exist")
        if row["status"] != "closed":
            raise JournalError("NOT_CLOSED", "only closed decisions can be reviewed")
        if quality is None and note is None:
            raise JournalError("MISSING_FIELD", "quality or note is required")
        quality_value = None
        if quality is not None:
            if not isinstance(quality, str) or quality.strip().lower() not in QUALITIES:
                raise JournalError("INVALID_QUALITY", "quality must be good, bad or neutral")
            quality_value = quality.strip().lower()
        note_value = None if note is None else _clean_text(note, "note", max_len=4000)
        with self._txn():
            self._conn.execute(
                """
                UPDATE decisions
                   SET quality = COALESCE(?, quality),
                       close_note = CASE WHEN ? IS NULL THEN close_note
                                         WHEN close_note IS NULL OR close_note = '' THEN ?
                                         ELSE close_note || char(10) || ? END
                 WHERE id = ?
                """,
                (quality_value, note_value, note_value, note_value, decision_id),
            )
        return {"ok": True, "id": decision_id}

    # ------------------------------------------------------------------
    # notes and snapshots
    # ------------------------------------------------------------------
    def add_note(
        self,
        body: str,
        *,
        kind: str = "note",
        decision_id: int | None = None,
        tags: Sequence[str] | None = None,
        created_at: datetime | str | None = None,
    ) -> dict[str, Any]:
        text = _clean_text(body, "body", max_len=_MAX_NOTE)
        if not isinstance(kind, str) or kind.strip().lower() not in NOTE_KINDS:
            raise JournalError("INVALID_KIND", f"kind must be one of {', '.join(NOTE_KINDS)}")
        clean_kind = kind.strip().lower()
        if decision_id is not None:
            if isinstance(decision_id, bool) or not isinstance(decision_id, int):
                raise JournalError("INVALID_FIELD", "decision_id must be an integer")
            if self._row(decision_id) is None:
                raise JournalError("NOT_FOUND", f"decision {decision_id} does not exist")
        tag_list = _clean_tags(tags)
        when = parse_time(created_at, "created_at") if created_at is not None else utcnow()
        with self._txn():
            cursor = self._conn.execute(
                "INSERT INTO notes (decision_id, created_at, kind, body, tags_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    decision_id,
                    _iso(when),
                    clean_kind,
                    text,
                    json.dumps(tag_list, separators=(",", ":")),
                ),
            )
            note_id = int(cursor.lastrowid)
        return {"ok": True, "id": note_id, "kind": clean_kind, "created_at": _iso(when)}

    def snapshot(
        self,
        cash: Any,
        positions: Iterable[dict[str, Any]] | None = None,
        *,
        as_of: datetime | str | None = None,
        source: str = "manual",
        note: str | None = None,
    ) -> dict[str, Any]:
        """Record cash and holdings at a point in time (one row per timestamp)."""
        cash_value = _dec(cash, "cash")
        when = parse_time(as_of, "as_of") if as_of is not None else utcnow()
        clean_source = _clean_text(source, "source", max_len=40) if source else "manual"
        clean_note = None if note is None else _clean_text(note, "note", max_len=1000)

        rows: list[dict[str, str]] = []
        total_value = Decimal("0")
        for item in positions or []:
            if not isinstance(item, dict):
                raise JournalError("INVALID_POSITION", "each position must be an object")
            symbol = _clean_symbol(item.get("symbol"))
            qty = _dec(item.get("quantity"), f"{symbol} quantity")
            if qty == 0:
                continue
            last = item.get("last_price", item.get("price"))
            if last is None:
                raise JournalError("INVALID_POSITION", f"{symbol} needs last_price")
            last_value = _dec(last, f"{symbol} last_price", positive=True)
            avg_cost = item.get("avg_cost")
            avg_value = None if avg_cost is None else _dec(avg_cost, f"{symbol} avg_cost", positive=True)
            value = qty * last_value
            total_value += value
            rows.append(
                {
                    "symbol": symbol,
                    "quantity": dstr(qty) or "0",
                    "avg_cost": dstr(avg_value),
                    "last_price": dstr(last_value) or "0",
                    "value": dstr(value) or "0",
                }
            )
        total = cash_value + total_value
        payload = json.dumps(rows, sort_keys=True, separators=(",", ":"))
        with self._txn():
            self._conn.execute(
                """
                INSERT INTO snapshots
                    (as_of, cash, positions_json, positions_value, total_equity, source, note)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(as_of) DO UPDATE SET
                    cash = excluded.cash,
                    positions_json = excluded.positions_json,
                    positions_value = excluded.positions_value,
                    total_equity = excluded.total_equity,
                    source = excluded.source,
                    note = excluded.note
                """,
                (
                    _iso(when),
                    dstr(cash_value),
                    payload,
                    dstr(total_value),
                    dstr(total),
                    clean_source,
                    clean_note,
                ),
            )
        return {
            "ok": True,
            "as_of": _iso(when),
            "cash": dstr(cash_value),
            "positions_value": dstr(total_value),
            "total_equity": dstr(total),
        }

    # ------------------------------------------------------------------
    # reads
    # ------------------------------------------------------------------
    def _row(self, decision_id: int) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM decisions WHERE id = ?", (decision_id,)
        ).fetchone()

    def _fills(self, decision_id: int) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM fills WHERE decision_id = ? ORDER BY filled_at, id",
            (decision_id,),
        ).fetchall()
        return [
            {
                "id": row["id"],
                "decision_id": row["decision_id"],
                "filled_at": row["filled_at"],
                "symbol": row["symbol"],
                "side": row["side"],
                "quantity": row["quantity"],
                "price": row["price"],
                "fee": row["fee"],
                "external_id": row["external_id"],
            }
            for row in rows
        ]

    @staticmethod
    def _fill_stats(fills: list[dict[str, Any]]) -> dict[str, Any]:
        buy_qty = sell_qty = Decimal("0")
        buy_cost = sell_proceeds = fees = Decimal("0")
        for fill in fills:
            qty = Decimal(fill["quantity"])
            price = Decimal(fill["price"])
            fee = Decimal(fill["fee"])
            fees += fee
            if fill["side"] == "BUY":
                buy_qty += qty
                buy_cost += qty * price + fee
            else:
                sell_qty += qty
                sell_proceeds += qty * price - fee
        return {
            "count": len(fills),
            "buy_qty": buy_qty,
            "sell_qty": sell_qty,
            "buy_cost": buy_cost,
            "sell_proceeds": sell_proceeds,
            "fees": fees,
            "avg_buy": (buy_cost / buy_qty) if buy_qty else None,
            "avg_sell": (sell_proceeds / sell_qty) if sell_qty else None,
        }

    def _decision_dict(
        self,
        row: sqlite3.Row,
        tags: list[str],
        fills: list[dict[str, Any]] | None = None,
        *,
        include_fills: bool = False,
    ) -> dict[str, Any]:
        fill_list = fills or []
        stats = self._fill_stats(fill_list)
        result: dict[str, Any] = {
            "id": row["id"],
            "recorded_at": row["recorded_at"],
            "decided_at": row["decided_at"],
            "symbol": row["symbol"],
            "action": row["action"],
            "quantity": row["quantity"],
            "order_type": row["order_type"],
            "limit_price": row["limit_price"],
            "stop_price": row["stop_price"],
            "target_price": row["target_price"],
            "thesis": row["thesis"],
            "confidence": row["confidence"],
            "horizon_days": row["horizon_days"],
            "invalidation": row["invalidation"],
            "setup": row["setup"],
            "context": json.loads(row["context_json"] or "{}"),
            "tags": tags,
            "status": row["status"],
            "outcome": row["outcome"],
            "quality": row["quality"],
            "realized_pnl": row["realized_pnl"],
            "return_pct": row["return_pct"],
            "r_multiple": row["r_multiple"],
            "exit_price": row["exit_price"],
            "closed_at": row["closed_at"],
            "close_note": row["close_note"],
            "revises_id": row["revises_id"],
            "fill_summary": {
                "count": stats["count"],
                "buy_qty": dstr(stats["buy_qty"]),
                "sell_qty": dstr(stats["sell_qty"]),
                "avg_buy": dstr(stats["avg_buy"]),
                "avg_sell": dstr(stats["avg_sell"]),
                "fees": dstr(stats["fees"]),
            },
        }
        if include_fills:
            result["fills"] = fill_list
        return result

    def get(self, decision_id: int, *, include_fills: bool = True) -> dict[str, Any]:
        if isinstance(decision_id, bool) or not isinstance(decision_id, int):
            raise JournalError("INVALID_FIELD", "decision_id must be an integer")
        row = self._row(decision_id)
        if row is None:
            raise JournalError("NOT_FOUND", f"decision {decision_id} does not exist")
        tags = [
            item["tag"]
            for item in self._conn.execute(
                "SELECT tag FROM decision_tags WHERE decision_id = ? ORDER BY tag",
                (decision_id,),
            ).fetchall()
        ]
        return self._decision_dict(
            row, tags, self._fills(decision_id), include_fills=include_fills
        )

    def query(
        self,
        *,
        symbol: str | None = None,
        action: str | None = None,
        status: str | None = None,
        outcome: str | None = None,
        setup: str | None = None,
        tag: str | None = None,
        text: str | None = None,
        since: datetime | str | None = None,
        until: datetime | str | None = None,
        min_confidence: int | None = None,
        max_confidence: int | None = None,
        limit: int = 50,
        offset: int = 0,
        include_fills: bool = False,
        order: str = "newest",
    ) -> dict[str, Any]:
        """Filtered list of decisions, newest or oldest first."""
        limit_value = _clean_limit(limit)
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise JournalError("INVALID_OFFSET", "offset must be a non-negative integer")
        clauses: list[str] = []
        params: list[Any] = []
        if symbol:
            clauses.append("symbol = ?")
            params.append(_clean_symbol(symbol))
        if action:
            clauses.append("action = ?")
            params.append(_clean_action(action))
        if status:
            if status.strip().lower() not in ("open", "closed", "void"):
                raise JournalError("INVALID_STATUS", "status must be open, closed or void")
            clauses.append("status = ?")
            params.append(status.strip().lower())
        if outcome:
            if outcome.strip().lower() not in ("win", "loss", "flat"):
                raise JournalError("INVALID_OUTCOME", "outcome must be win, loss or flat")
            clauses.append("outcome = ?")
            params.append(outcome.strip().lower())
        if setup:
            clauses.append("setup = ?")
            params.append(_clean_label(setup, "setup"))
        if tag:
            clauses.append(
                "EXISTS (SELECT 1 FROM decision_tags t WHERE t.decision_id = decisions.id AND t.tag = ?)"
            )
            params.append(_clean_label(tag, "tag"))
        if text:
            needle = f"%{text.strip()}%"
            clauses.append(
                "(thesis LIKE ? OR invalidation LIKE ? OR close_note LIKE ? OR symbol LIKE ?)"
            )
            params.extend([needle, needle, needle, needle])
        if since is not None:
            clauses.append("decided_at >= ?")
            params.append(_iso(parse_time(since, "since")))
        if until is not None:
            clauses.append("decided_at <= ?")
            params.append(_iso(parse_time(until, "until")))
        if min_confidence is not None:
            clauses.append("confidence >= ?")
            params.append(_clean_confidence(min_confidence))
        if max_confidence is not None:
            clauses.append("confidence <= ?")
            params.append(_clean_confidence(max_confidence))

        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        direction = "ASC" if str(order).lower() == "oldest" else "DESC"
        total = self._conn.execute(
            f"SELECT COUNT(*) AS n FROM decisions{where}", params
        ).fetchone()["n"]
        rows = self._conn.execute(
            f"SELECT * FROM decisions{where} ORDER BY decided_at {direction}, id {direction} "
            "LIMIT ? OFFSET ?",
            [*params, limit_value, offset],
        ).fetchall()
        ids = [row["id"] for row in rows]
        tags_by_id: dict[int, list[str]] = {i: [] for i in ids}
        fills_by_id: dict[int, list[dict[str, Any]]] = {i: [] for i in ids}
        if ids:
            placeholders = ",".join("?" for _ in ids)
            for tag_row in self._conn.execute(
                f"SELECT decision_id, tag FROM decision_tags WHERE decision_id IN ({placeholders}) "
                "ORDER BY tag",
                ids,
            ):
                tags_by_id[tag_row["decision_id"]].append(tag_row["tag"])
            for fill_row in self._conn.execute(
                f"SELECT * FROM fills WHERE decision_id IN ({placeholders}) ORDER BY filled_at, id",
                ids,
            ):
                fills_by_id[fill_row["decision_id"]].append(
                    {
                        "id": fill_row["id"],
                        "decision_id": fill_row["decision_id"],
                        "filled_at": fill_row["filled_at"],
                        "symbol": fill_row["symbol"],
                        "side": fill_row["side"],
                        "quantity": fill_row["quantity"],
                        "price": fill_row["price"],
                        "fee": fill_row["fee"],
                        "external_id": fill_row["external_id"],
                    }
                )
        decisions = [
            self._decision_dict(
                row,
                tags_by_id[row["id"]],
                fills_by_id[row["id"]],
                include_fills=include_fills,
            )
            for row in rows
        ]
        return {
            "ok": True,
            "count": len(decisions),
            "total_matches": total,
            "truncated": offset + len(decisions) < total,
            "decisions": decisions,
        }

    def list_notes(
        self,
        *,
        kind: str | None = None,
        decision_id: int | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        limit_value = _clean_limit(limit)
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise JournalError("INVALID_OFFSET", "offset must be a non-negative integer")
        clauses: list[str] = []
        params: list[Any] = []
        if kind is not None:
            if not isinstance(kind, str) or kind.strip().lower() not in NOTE_KINDS:
                raise JournalError("INVALID_KIND", f"kind must be one of {', '.join(NOTE_KINDS)}")
            clauses.append("kind = ?")
            params.append(kind.strip().lower())
        if decision_id is not None:
            clauses.append("decision_id = ?")
            params.append(decision_id)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM notes{where} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            [*params, limit_value, offset],
        ).fetchall()
        return {
            "ok": True,
            "count": len(rows),
            "notes": [
                {
                    "id": row["id"],
                    "decision_id": row["decision_id"],
                    "created_at": row["created_at"],
                    "kind": row["kind"],
                    "body": row["body"],
                    "tags": json.loads(row["tags_json"] or "[]"),
                }
                for row in rows
            ],
        }

    def snapshots(self, *, limit: int = 500) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM snapshots ORDER BY as_of DESC, id DESC LIMIT ?",
            (_clean_limit(limit),),
        ).fetchall()[::-1]
        return [
            {
                "id": row["id"],
                "as_of": row["as_of"],
                "cash": row["cash"],
                "positions": json.loads(row["positions_json"] or "[]"),
                "positions_value": row["positions_value"],
                "total_equity": row["total_equity"],
                "source": row["source"],
                "note": row["note"],
            }
            for row in rows
        ]

    def latest_snapshot(self) -> dict[str, Any] | None:
        rows = self._conn.execute(
            "SELECT * FROM snapshots ORDER BY as_of DESC, id DESC LIMIT 1"
        ).fetchall()
        if not rows:
            return None
        row = rows[0]
        return {
            "as_of": row["as_of"],
            "cash": row["cash"],
            "positions": json.loads(row["positions_json"] or "[]"),
            "positions_value": row["positions_value"],
            "total_equity": row["total_equity"],
            "source": row["source"],
            "note": row["note"],
        }

    def status(self) -> dict[str, Any]:
        latest = self.latest_snapshot()
        starting = self.starting_cash
        equity_block = None
        if latest:
            total = Decimal(latest["total_equity"])
            peak = max(
                (
                    Decimal(row["total_equity"])
                    for row in self._conn.execute("SELECT total_equity FROM snapshots")
                ),
                default=total,
            )
            drawdown = (total - peak) / peak * 100 if peak else None
            positions = []
            for item in latest["positions"]:
                value = Decimal(item["value"])
                positions.append(
                    {
                        **item,
                        "weight_pct": _pct(value, total) if total else None,
                    }
                )
            equity_block = {
                "as_of": latest["as_of"],
                "cash": latest["cash"],
                "positions_value": latest["positions_value"],
                "total_equity": latest["total_equity"],
                "starting_cash": dstr(starting),
                "return_pct": _pct(total - starting, starting),
                "peak_equity": dstr(peak),
                "drawdown_pct": None if drawdown is None else round(float(drawdown), 4),
                "source": latest["source"],
                "positions": positions,
            }

        open_rows = self._conn.execute(
            "SELECT id, decided_at, symbol, action, quantity, thesis, confidence, stop_price "
            "FROM decisions WHERE status = 'open' ORDER BY decided_at DESC, id DESC"
        ).fetchall()
        open_decisions = [
            {
                "id": row["id"],
                "decided_at": row["decided_at"],
                "symbol": row["symbol"],
                "action": row["action"],
                "quantity": row["quantity"],
                "confidence": row["confidence"],
                "stop_price": row["stop_price"],
                "thesis": row["thesis"][:240],
            }
            for row in open_rows
        ]
        counts = {
            "decisions": self._conn.execute("SELECT COUNT(*) AS n FROM decisions").fetchone()["n"],
            "open": self._conn.execute(
                "SELECT COUNT(*) AS n FROM decisions WHERE status = 'open'"
            ).fetchone()["n"],
            "closed": self._conn.execute(
                "SELECT COUNT(*) AS n FROM decisions WHERE status = 'closed'"
            ).fetchone()["n"],
            "void": self._conn.execute(
                "SELECT COUNT(*) AS n FROM decisions WHERE status = 'void'"
            ).fetchone()["n"],
            "notes": self._conn.execute("SELECT COUNT(*) AS n FROM notes").fetchone()["n"],
        }
        from .stats import summary

        return {
            "ok": True,
            "name": self.name,
            "currency": self.currency,
            "starting_cash": dstr(starting),
            "created_at": self.created_at,
            "equity": equity_block,
            "open_decisions": open_decisions,
            "counts": counts,
            "scorecard": summary(self, include_equity=False),
        }

    def all_events(self) -> list[dict[str, Any]]:
        """Every record as a time-ordered event, for rendering."""
        decisions: list[dict[str, Any]] = []
        offset = 0
        while True:
            page = self.query(
                limit=500, offset=offset, order="oldest", include_fills=True
            )
            decisions.extend(page["decisions"])
            if not page["decisions"] or len(decisions) >= page["total_matches"]:
                break
            offset += len(page["decisions"])
        events: list[dict[str, Any]] = []
        for item in decisions:
            events.append(
                {
                    "type": "decision",
                    "ts": item["decided_at"],
                    "id": item["id"],
                    "data": item,
                }
            )
            for fill in item["fills"]:
                events.append(
                    {"type": "fill", "ts": fill["filled_at"], "id": fill["id"], "data": fill}
                )
            if item["status"] in ("closed", "void") and item["closed_at"]:
                events.append(
                    {
                        "type": "close",
                        "ts": item["closed_at"],
                        "id": item["id"],
                        "data": item,
                    }
                )
        note_offset = 0
        while True:
            note_page = self.list_notes(limit=500, offset=note_offset)["notes"]
            for note in note_page:
                events.append(
                    {"type": "note", "ts": note["created_at"], "id": note["id"], "data": note}
                )
            if len(note_page) < 500:
                break
            note_offset += len(note_page)
        for snap in self.snapshots(limit=500):
            events.append(
                {"type": "snapshot", "ts": snap["as_of"], "id": snap["id"], "data": snap}
            )
        priority = {"decision": 0, "fill": 1, "close": 2, "note": 3, "snapshot": 4}
        events.sort(key=lambda e: (e["ts"], priority.get(e["type"], 9), e["id"]))
        return events

    # ------------------------------------------------------------------
    # human-readable output
    # ------------------------------------------------------------------
    def render_markdown(
        self,
        path: str | os.PathLike[str] | None = None,
        *,
        timezone_name: str = "UTC",
    ) -> str:
        """Rebuild the Markdown journal and return the path written."""
        from .render import render_markdown

        target = Path(path) if path is not None else Path(self.path).with_suffix(".md")
        text = render_markdown(self, timezone_name=timezone_name)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(target.name + ".tmp")
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, target)
        return str(target)

    def stats(
        self,
        *,
        since: datetime | str | None = None,
        until: datetime | str | None = None,
    ) -> dict[str, Any]:
        from .stats import compute_stats

        return compute_stats(self, since=since, until=until)

    def context_pack(
        self,
        *,
        max_chars: int = 6000,
        recent: int = 8,
        timezone_name: str = "UTC",
    ) -> str:
        """Compact, prompt-ready experience summary for the trading agent."""
        from .context import build_context

        return build_context(
            self, max_chars=max_chars, recent=recent, timezone_name=timezone_name
        )
