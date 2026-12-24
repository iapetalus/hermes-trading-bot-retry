# Install and use the trading decision journal

This is a standalone journal for Hermes. It records what the trading agent
decided and why, then turns those records into a human log and a database the
agent can query. It does not place orders or fetch prices, so it can sit next
to swingbot without touching its files.

## 1. Put the files on the ThinkPad

Unpack the tarball into your home directory:

```bash
mkdir -p ~/trading-journal
tar xzf decision-journal-1.0.0.tar.gz -C ~/trading-journal --strip-components=1
cd ~/trading-journal
```

Check Python:

```bash
python3 --version    # needs 3.11 or newer
```

## 2. Install the package and MCP support

A virtual environment keeps this separate from swingbot:

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[mcp]"
```

That installs the journal and the `mcp` package used by Hermes. It takes a
few seconds and needs no compiler.

Run the tests once:

```bash
.venv/bin/python -m unittest discover -s tests -v
```

Expected: `Ran 47 tests ... OK`. Then run the demo, which builds a complete
example journal in `examples/demo/`:

```bash
.venv/bin/python examples/demo.py
```

Open `examples/demo/journal.md` and `examples/demo/context.txt` to see the two
outputs.

## 3. Create the real journal

Use one database per virtual account. For the $1,000 stock test:

```bash
.venv/bin/python -m decision_journal init \
  --db ~/trading-journal/journal.db \
  --name main \
  --starting-cash 1000
```

For a separate $500 crypto test, use another file and name:

```bash
.venv/bin/python -m decision_journal init \
  --db ~/trading-journal/crypto.db \
  --name crypto \
  --starting-cash 500
```

Leave the database on local disk. Copying `journal.db` is a complete backup;
`journal.md` can always be rebuilt.

## 4. Connect it to Hermes

Open `~/.hermes/config.yaml`. If the file already has an `mcp_servers:` block
for swingbot, add `journal:` underneath that same block. Do not add a second
top-level `mcp_servers:` key.

```yaml
mcp_servers:
  journal:
    command: "/home/USER/trading-journal/.venv/bin/python"
    args:
      - "-m"
      - "decision_journal.mcp_server"
      - "--db"
      - "/home/USER/trading-journal/journal.db"
    env:
      PYTHONPATH: "/home/USER/trading-journal"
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
        - journal_render
      resources: false
      prompts: false
```

Replace `USER` with your ThinkPad username, and use absolute paths only.

Restart Hermes. The tools appear with the server prefix, for example
`mcp_journal_journal_status`. If you see them, the connection is working.

## 5. What the agent should do each session

The journal only works if the decision is written before the trade. The loop
is:

1. Call `mcp_journal_journal_context` and put the returned text in the prompt.
2. Call `mcp_journal_journal_record_decision` with the symbol, action, thesis,
   invalidation, size, confidence and the signals used. Keep the returned ID.
3. Send the order through swingbot or the broker.
4. Call `mcp_journal_journal_record_fill` with the actual fill, fees and the
   broker's order ID as `external_id`.
5. At the end of the session, call `mcp_journal_journal_record_snapshot` with
   cash and positions.
6. When the position closes, call `mcp_journal_journal_close_decision` with the
   exit price, fees and a short review. Add `quality` to separate a good
   decision from a lucky win.
7. Call `mcp_journal_journal_render` to rebuild `journal.md`.

For a `HOLD` or `SKIP`, steps 3 to 5 are optional. Record the decision, then
close it later with the quality and a note about what happened.

If Hermes does not have a saved prompt yet, the shortest useful instruction is:

> Before any trade, read the journal context and record your decision with
> thesis, invalidation, size and confidence. Record the fill after the order.
> Close the decision with the result and a review. Never edit a past thesis;
> void it and record a replacement.

## 6. Useful commands

```bash
# What is the account doing?
.venv/bin/python -m decision_journal status --db journal.db

# What did the agent learn?
.venv/bin/python -m decision_journal context --db journal.db

# Show the last 10 closed crypto decisions
.venv/bin/python -m decision_journal query --db journal.db \
  --tag crypto --status closed --limit 10

# Scorecard
.venv/bin/python -m decision_journal stats --db journal.db

# Rebuild the readable log in Phoenix time
.venv/bin/python -m decision_journal render --db journal.db \
  --timezone America/Phoenix
```

Add `--json` to any command for output an agent can parse.

The Markdown log is rebuilt, so do not edit `journal.md` by hand. Put
commentary in a note instead:

```bash
.venv/bin/python -m decision_journal note --db journal.db \
  --kind lesson "Crypto breakouts work better when funding is neutral."
```

## 7. Hooks for the later tools

The journal is deliberately only the memory layer. When the decision tool and
statistics tool are added, they should use these entry points and nothing
private:

- Before thinking: `journal.context_pack(max_chars=6000)`.
- Before ordering: `journal.decide(...)`.
- After a fill: `journal.record_fill(...)`.
- Once a session: `journal.snapshot(...)`.
- On exit: `journal.close_decision(...)`.
- For reports: `journal.stats()`, `journal.query(...)`.

The same methods are exposed as `journal_*` MCP tools. If you write a Python
decision loop later, `from decision_journal import Journal, call_tool` is
enough; there is no separate service to run.

## 8. Safety notes

- The journal never places orders. It cannot spend money by itself.
- It does not verify fills against a broker. Pass the real fill prices and
  fees, otherwise the scorecard will be wrong.
- The `external_id` field prevents the same broker fill from being recorded
  twice. Use the broker's order or execution ID.
- A thesis cannot be edited. Use `void` for a mistake and record a new decision
  with `revises_id` pointing at the old one.
- Back up `journal.db` before experimenting with `init --force`; that flag
  deletes the existing database.
