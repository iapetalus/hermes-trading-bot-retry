# Wiring the trial feed into Hermes and the journal

Written 2026-12-24. Assumes the decision journal from Arlo is installed at
`~/trading-journal` with a venv, and the collector is at `~/ct-watch/collect.py`.

## 1. Confirm the journal tools are live

In a Hermes session, ask for the tools. You should see names like
`mcp_journal_journal_status` and `mcp_journal_journal_record_decision`.
If they are missing, the MCP block in `~/.hermes/config.yaml` is wrong: the
`command` must be the absolute venv python, `args` must end with the absolute
`--db` path, and `PYTHONPATH` must point at the package directory.

Then confirm the account:

```bash
cd ~/trading-journal
.venv/bin/python -m decision_journal status --db journal.db
```

If `journal.db` does not exist yet:

```bash
.venv/bin/python -m decision_journal init --db journal.db --name main --starting-cash 1000
```

## 2. Put the collector on a daily timer

```bash
mkdir -p ~/ct-watch && cd ~/ct-watch
# copy collect.py here
python3 collect.py --today
python3 collect.py --events events-$(date +%F).json
```

Nightly at 07:10 local, because the feed runs about two days behind and
posting is quiet at weekends:

```cron
10 7 * * * cd /home/USER/ct-watch && /usr/bin/python3 collect.py --today && /usr/bin/python3 collect.py --events /home/USER/ct-watch/events-latest.json
```

Keep snapshots. They are the only way to see a change that the record's own
timestamps cannot show you.

## 3. The decision policy, written down before the first trade

Without this, the journal records opinions and the scoreboard means nothing.

**Gate (code, not the model).** An event becomes a candidate only if all hold:

- sponsor class is INDUSTRY and study type is INTERVENTIONAL
- phase is PHASE2 or PHASE3
- status is TERMINATED or SUSPENDED, not WITHDRAWN
- enrollment is at least 100
- the sponsor maps to a listed ticker, and market cap is under $2B
- the company's last two filings do not already name the trial, its drug, or
  its condition in a termination context

**Size.** Fixed fractional risk, for example 0.5% of equity per event, no more
than one open position per sponsor. Never average into a losing thesis.

**Exit.** Time stop of 10 trading days or at the next earnings date,
whichever comes first, plus a hard stop at 1R.

**What the model may do.** Given the gate output, the journal context and the
event JSON, it writes thesis, invalidation, size and confidence, then chooses
enter or skip. It may not invent a ticker, a market cap or a date.

## 4. The loop, per session

1. `mcp_journal_journal_context` and paste the text into the prompt.
2. For each candidate: `mcp_journal_journal_record_decision` with
   `symbol`, `action`, `thesis`, `invalidation`, `size_pct`, `confidence`,
   `setup="ct_trial_terminated"`, and the event JSON in `context_json`.
3. `mcp_journal_journal_record_fill` with the real fill, fees, `external_id`.
4. `mcp_journal_journal_record_snapshot` with cash and positions.
5. On exit: `mcp_journal_journal_close_decision` with result, `quality` and a
   one-line review.
6. `mcp_journal_journal_render` to rebuild `journal.md`.

Record the skips too. A skip with a thesis is the control group, and it is the
only way to tell a real edge from a filter that throws away the winners.

## 5. Known gaps, as of today

- The sponsor-to-ticker map is a name match. Merck files as "Merck Sharp &
  Dohme LLC", which does not match "MERCK & CO., INC.". Subsidiary aliases are
  the single biggest source of missed events.
- The feed lags about two days and posts nothing at weekends.
- Whether a company disclosed an event cannot be settled by keyword matching.
  In a test of nine events, two keyword hits were ordinary financial language
  ("impairment", "treatment discontinuation") and only two were real
  disclosures, both in 10-Qs filed weeks earlier.
- Some 10-Qs carry a table of trials with NCT ids and statuses. That table is
  a better disclosure record than the trial registry itself, and it is worth
  mining directly.
