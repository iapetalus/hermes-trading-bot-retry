# Decision journal for a trading agent

A small, dependency-free journal that records what an AI trading agent decided,
why, what it actually did, and how it turned out.

It writes the same records in two forms:

- **`journal.md`**: a human-readable log for skimming: money, open positions,
  scorecard, then every decision with its thesis, invalidation, fills and result.
- **`journal.db`**: SQLite, for the agent to query and learn from. Decisions,
  fills, notes and equity snapshots live in normal tables, so SQL works and so
  does the Python API.

The Markdown file is rebuilt from SQLite, so the two can never disagree.
Nothing is deleted: a mistake is voided and a new decision is recorded.

```
decision_journal/
  core.py        SQLite store and decision lifecycle
  stats.py       win rate, expectancy, R multiples, drawdown, breakdowns
  context.py     prompt-sized experience summary for the next decision
  render.py      Markdown journal
  tools.py       13 JSON tools for an LLM
  mcp_server.py  optional stdio MCP server
  cli.py         human and --json command line
tests/           47 unit tests, standard library only
examples/        demo run and MCP smoke test
```

Requires Python 3.11+. No third-party packages unless you want MCP.

## Install

Copy the `decision_journal/` folder anywhere Hermes can import it, for example:

```bash
scp -r decision_journal user@thinkpad:~/trading-journal/
```

Or install it as a small package (adds a `decision-journal` command):

```bash
cd trading-journal
python3 -m venv .venv
.venv/bin/pip install -e .
```

For the MCP server only:

```bash
.venv/bin/pip install "mcp>=2.3"
```

## First run

```bash
python -m decision_journal init --db journal.db --name main --starting-cash 1000
python -m decision_journal status --db journal.db
```

Record a decision before the order goes in:

```bash
python -m decision_journal decide --db journal.db BTC-USD BUY \
  --thesis "Spot ETF inflows positive; breaking the 20-day range on rising volume." \
  --qty 0.008 --stop 42000 --target 50000 --confidence 65 --horizon 10 \
  --invalidation "Daily close below 42,000" --setup breakout \
  --tag crypto --tag momentum \
  --context '{"rsi_14":61,"volume_vs_20d":1.8}'
```

Attach what actually filled, mark the account, and settle the decision:

```bash
python -m decision_journal fill --db journal.db 1 BUY 0.008 43500 --fee 1.20
python -m decision_journal snapshot --db journal.db --cash 650.80 \
  --position BTC-USD:0.008:43500:44100
python -m decision_journal close --db journal.db 1 --exit-price 46800 --fees 1.30 \
  --quality good --note "Sold into strength at the target zone."
python -m decision_journal render --db journal.db --timezone America/Phoenix
```

`render` is the only step that writes `journal.md`; call it after each decision
or at the end of a session. `status`, `query`, `stats`, `context` and `get` only
read.

Add `--json` to any command for machine output.

## What the agent sees

`journal.context_pack()` is the piece that makes experience accumulate. It is a
compact prompt block with money, open decisions, recent closed decisions and
reviews, per-setup win rates, and saved lessons. It has a hard character budget,
so it can go straight into the system or user message before a decision.

```text
# Trading journal context · main
2026-12-24 12:00 MST · starting $1,000.00 · equity $1,048.79 (+4.88%) · drawdown 0.00%
Closed 4 · win 66.7% · expectancy +$9.10 · total +$36.39 · avg +0.68R · PF 8.26

## Open decisions (2)
- #5 BUY 4 SOL-USD market · stop 115 · 72% · 2026-12-23 09:40 MST
  thesis: Relative strength versus BTC and a tight consolidation above the breakout level.
...
## Recent closed (4)
- #4 SHORT 0.15 ETH-USD · WIN · +$17.50 · +3.6% · +0.59R · quality good · 2026-12-22 14:00 MST
...
## Patterns by setup
- breakout: 1 closed · 100% win · +$23.90 · avg +1.81R
...
## Lessons
- Crypto breakout entries have worked better when funding is neutral; check funding before sizing up.
```

## Python API

```python
from datetime import datetime, timezone
from decimal import Decimal
from decision_journal import Journal

journal = Journal("journal.db")

decision = journal.decide(
    "AAPL", "BUY",
    "Breakout above 100 on volume, stop under the range low.",
    quantity="10",
    stop_price="95",
    target_price="120",
    confidence=70,
    horizon_days=10,
    invalidation="Close below 95",
    setup="breakout",
    tags=["swing"],
    context={"rsi": 61},
    decided_at=datetime(2026, 1, 5, 14, 30, tzinfo=timezone.utc),
)

journal.record_fill(decision["id"], "BUY", "10", "100", fee="1")
journal.snapshot("9000", [{"symbol": "AAPL", "quantity": "10",
                           "avg_cost": "100", "last_price": "105"}])
journal.close_decision(decision["id"], exit_price="110", fees="1",
                       note="Target hit.", quality="good")

print(journal.status())
print(journal.stats()["overall"])
print(journal.query(symbol="AAPL", status="closed")["decisions"])
print(journal.context_pack(max_chars=6000))
journal.render_markdown(timezone_name="America/Phoenix")
journal.close()
```

Every write can take an explicit aware timestamp. The journal never reads the
wall clock except when a timestamp is omitted.

## MCP for Hermes

The server exposes 13 tools and is tested against `mcp==2.3.0`:

`journal_status`, `journal_context`, `journal_record_decision`,
`journal_record_fill`, `journal_close_decision`, `journal_void_decision`,
`journal_review_decision`, `journal_record_snapshot`, `journal_add_note`,
`journal_query`, `journal_get_decision`, `journal_stats`, `journal_render`.

Add to `~/.hermes/config.yaml` (absolute paths only):

```yaml
mcp_servers:
  journal:
    command: "/home/user/trading-journal/.venv/bin/python"
    args:
      - "-m"
      - "decision_journal.mcp_server"
      - "--db"
      - "/home/user/trading-journal/journal.db"
    env:
      PYTHONPATH: "/home/user/trading-journal"
    timeout: 60
    tools:
      include:
        - journal_status
        - journal_context
        - journal_record_decision
        - journal_record_fill
        - journal_close_decision
        - journal_void_decision
        - journal_review_decision
        - journal_record_snapshot
        - journal_add_note
        - journal_query
        - journal_get_decision
        - journal_stats
      resources: false
      prompts: false
```

Restart Hermes and ask it to list tools. From Python, the same surface is
`decision_journal.call_tool(journal, name, arguments)`, which is useful if you
prefer direct function calling to MCP.

## Rules the journal enforces

- **Actions:** `BUY`, `SELL`, `SHORT`, `COVER`, `HOLD`, `SKIP`.
- **Size:** trade actions require a positive `quantity`. `HOLD` and `SKIP` do not.
- **Orders:** a `LIMIT` needs a limit price; a `MARKET` must not have one.
  `order_type` defaults to `MARKET` for trade actions.
- **Required reasoning:** every decision has a thesis. Invalidation, confidence,
  horizon, setup, tags and a JSON context object are optional but strongly
  recommended.
- **Append-only:** there is no edit or delete for a thesis. `void_decision`
  marks a mistake; `revises_id` links a replacement to the decision it revises.
- **P&L:** `close_decision` uses explicit `pnl` when given. Otherwise it computes
  from `exit_price` and the average linked fill or an explicit `entry_price`,
  including fees. `SHORT` reverses the sign. A long round trip can also be
  settled from its BUY and SELL fills alone.
- **R multiple:** `(exit - entry) * quantity / risk` for longs, reversed for
  shorts, where risk is the distance from entry to the stop. You can override
  `r_multiple`.
- **Outcome:** `win`, `loss` or `flat`, from the sign of P&L.
- **Quality:** `good`, `bad` or `neutral` is a separate retrospective judgement,
  so a losing trade can still be a good decision.
- **Win rate** counts decisive decisions only (wins and losses). Flats are shown
  separately.
- **Snapshots:** one row per timestamp. Repeating a timestamp replaces that
  snapshot, which makes an end-of-day mark idempotent.
- **Markdown:** regenerated, never hand-edited. Put commentary in a note.

## Database

Five tables plus one metadata table:

| Table | Holds |
| --- | --- |
| `meta` | schema version, account name, starting cash, currency |
| `decisions` | reasoning, plan, status, outcome, quality, P&L, R |
| `decision_tags` | normalized tags, one row per tag |
| `fills` | executions linked to a decision, with fees and an optional external ID |
| `notes` | free-form notes, reviews, lessons and market notes |
| `snapshots` | cash, holdings JSON, positions value and total equity |

Useful queries:

```sql
-- Every decision with its result, newest first
SELECT id, decided_at, symbol, action, confidence, setup, status,
       outcome, realized_pnl, r_multiple
FROM decisions
ORDER BY decided_at DESC;

-- Win rate and expectancy by setup
SELECT COALESCE(setup, 'untagged') AS setup,
       COUNT(*) AS closed,
       SUM(CASE WHEN outcome = 'win' THEN 1 ELSE 0 END) AS wins,
       ROUND(AVG(CAST(realized_pnl AS REAL)), 2) AS avg_pnl,
       ROUND(AVG(CAST(r_multiple AS REAL)), 2) AS avg_r
FROM decisions
WHERE status = 'closed' AND outcome IN ('win', 'loss')
GROUP BY setup
ORDER BY closed DESC;

-- Decisions tagged crypto, with their fills
SELECT d.id, d.symbol, d.action, d.status, f.side, f.quantity, f.price
FROM decisions d
LEFT JOIN fills f ON f.decision_id = d.id
WHERE EXISTS (SELECT 1 FROM decision_tags t
              WHERE t.decision_id = d.id AND t.tag = 'crypto')
ORDER BY d.decided_at DESC, f.id;

-- Equity curve
SELECT as_of, cash, positions_value, total_equity
FROM snapshots
ORDER BY as_of;
```

Money and quantities are stored as decimal text, not floats. When querying in
SQL, cast to `REAL` for arithmetic, or use the Python API for exact `Decimal`
results.

## Hooks for the next tools

The journal deliberately stops at recording. It has no market data feed and
places no orders. A later decision tool should call:

1. `journal.context_pack()` before thinking, and put the text in the prompt.
2. `journal.decide(...)` before sending an order. Keep the returned `id`.
3. `journal.record_fill(decision_id, ...)` for the actual execution, using the
   broker's fill ID as `external_id` so retries are rejected.
4. `journal.snapshot(cash, positions, ...)` after the session, or once a day.
5. `journal.close_decision(decision_id, exit_price=..., note=...)` when the
   position closes.

A statistics tool can start from `journal.stats()`, which already returns
breakdowns by setup, symbol, confidence bucket and decision quality, plus
drawdown and streaks. An execution tool only needs the five calls above; it does
not need to import anything else.

## Tests and demo

```bash
python -m unittest discover -s tests -v        # 47 tests, stdlib only
python examples/demo.py                        # builds examples/demo/
python examples/smoke_mcp.py                   # needs mcp installed
```

The demo writes a complete `journal.md`, `status.json`, `stats.json` and
`context.txt` from six decisions over two weeks. `smoke_mcp.py` starts the MCP
server over stdio, records a decision, fills it, closes it and reads the context.

## Limits

- One virtual account per database. Use one database per experiment, the same
  way the swingbot tools use one data directory per account.
- The journal trusts the caller's cash, holdings and fills. It does not
  reconcile against a broker or ledger.
- P&L is realized only. Open positions are marked through snapshots, not stored
  as a position ledger.
- The Markdown file includes the latest 500 snapshots as equity markers; all
  decisions and notes are always included.
- SQLite is suitable for one agent and one writer. Keep the file on local disk
  and back it up by copying `journal.db` while nothing is writing.
