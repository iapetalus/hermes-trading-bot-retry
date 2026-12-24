# Trading journal · demo

> Generated from `/workspace/fd9944da-ec31-4325-b90a-2c9c4d0ce5de/bots/f71c9127-af53-4355-80c9-130bb0c19d77/trading-journal/examples/demo/journal.db` on Thursday, December 24, 2026, 12:39 MST. This file is rebuilt from the database; record notes through the journal instead of editing it by hand.

## Money

- **Starting cash:** $1,000.00
- **Equity:** $1,048.79 (+4.88% since start)
- **Cash:** $520.39
- **Positions:** $528.40
- **Peak equity:** $1,048.79 (drawdown 0.00%)
- **Last marked:** Thursday, December 24, 2026, 12:00

## Scorecard

- **Closed decisions:** 4 (2W / 1L / 1 flat)
- **Win rate:** 66.67%
- **Total P&L:** +$36.39
- **Expectancy:** +$9.10 per decision
- **Average R:** +0.68R
- **Profit factor:** 8.26
- **Average hold:** 3.4 days

## Open positions

| Symbol | Quantity | Avg cost | Last | Value | Weight |
| --- | ---: | ---: | ---: | ---: | ---: |
| SOL-USD | 4 | 128.50 | 132.10 | $528.40 | 50.38% |

## Open decisions

- **#6 HOLD SPY** · 50% · Choppy pre-holiday tape; no setup. Holding cash and waiting for a proper pullback.
- **#5 BUY 4 SOL-USD** · 72% · stop 115.00 · Relative strength versus BTC and a tight consolidation above the breakout level. Half-size because liquidity is thinner.

## Log

### Tuesday, December 8, 2026

#### #1 · BUY 0.008 BTC-USD · 65% confidence

**Plan.** market · stop 42,000.00 · target 50,000.00 · horizon 10d · setup breakout · tags #crypto #momentum

**Thesis.** Spot ETF inflows are positive and price is breaking the 20-day range on rising volume. Funding is neutral, so the move is spot-led.

**Invalidation.** Daily close below 42,000 or ETF flows turn negative

**Context.** funding=neutral · rsi_14=61 · volume_vs_20d=1.8

- 09:36 · fill #1 · BUY 0.008 BTC-USD @ 43,500.00 · fee $1.20
- 16:00 · equity $1,003.60 (cash $650.80, positions $352.80)

### Saturday, December 12, 2026

#### #1 closed · WIN · +$23.90 · +6.84% · +1.81R

**Result.** exit 46,800.00 · decision quality good

**Review.** Target zone reached; sold into strength instead of waiting for 50k.

#### #2 · BUY 0.7 SPY · 55% confidence

**Plan.** market · stop 585.00 · target 620.00 · horizon 7d · setup pullback · tags #index #swing

**Thesis.** Index pulled back to the 50-day average while breadth improved. Small starter position ahead of CPI.

**Invalidation.** Close below the 50-day average

**Context.** breadth=improving · cpi_days=2

- 10:11 · fill #2 · BUY 0.7 SPY @ 602.40 · fee $1.00

> **Lesson #crypto #risk** · 10:30  Crypto breakout entries have worked better when funding is neutral; check funding before sizing up.

### Tuesday, December 15, 2026

#### #2 closed · LOSS · -$5.01 · -1.19% · -0.38R

**Result.** exit 598.10 · decision quality neutral

**Review.** CPI came in hot and the setup failed. Exit was mechanical, which was right.

- 16:00 · equity $1,018.89 (cash $1,018.89, positions $0.00)

### Wednesday, December 16, 2026

#### #3 · SKIP NVDA · 70% confidence

**Plan.** horizon 3d · setup event-avoidance · tags #earnings #semis

**Thesis.** Earnings in two days and implied move is 9%. No edge in paying that volatility; wait for the reaction.

**Invalidation.** A clean breakout after earnings on strong guidance

**Context.** days_to_earnings=2 · iv_rank=88

### Friday, December 18, 2026

#### #4 · SHORT 0.15 ETH-USD · 60% confidence

**Plan.** market · stop 3,400.00 · target 2,900.00 · horizon 5d · setup failed-breakout · tags #crypto #mean-reversion

**Thesis.** Lower highs after the failed breakout, and perp funding is crowded long. Targeting the prior range low.

**Invalidation.** Reclaim of 3,400 with funding reset

**Context.** funding_8h_pct=0.031 · open_interest=high

- 11:21 · fill #3 · SELL 0.15 ETH-USD @ 3,210.00 · fee $1.00

#### #3 closed · FLAT · $0.00

**Result.** decision quality good

**Review.** Earnings sold off 6%; staying out avoided a bad entry.

> **Lesson #events** · 16:05  Earnings-week skips are cheap. Paying 9% implied move for a directional guess is not an edge.

### Tuesday, December 22, 2026

#### #4 closed · WIN · +$17.50 · +3.64% · +0.59R

**Result.** exit 3,080.00 · decision quality good

**Review.** Covered near the range low; funding normalized.

- 16:00 · equity $1,036.39 (cash $1,036.39, positions $0.00)

### Wednesday, December 23, 2026

#### #5 · BUY 4 SOL-USD · 72% confidence

**Plan.** market · stop 115.00 · target 160.00 · horizon 14d · setup breakout · tags #crypto #momentum

**Thesis.** Relative strength versus BTC and a tight consolidation above the breakout level. Half-size because liquidity is thinner.

**Invalidation.** Close below 115 or BTC loses its range low

**Context.** atr_pct=4.2 · rs_vs_btc=1.12

**Status.** open

- 09:41 · fill #4 · BUY 4 SOL-USD @ 128.50 · fee $2.00

### Thursday, December 24, 2026

#### #6 · HOLD SPY · 50% confidence

**Plan.** horizon 2d · setup no-trade · tags #index

**Thesis.** Choppy pre-holiday tape; no setup. Holding cash and waiting for a proper pullback.

**Invalidation.** A close above the recent high on strong breadth

**Context.** vix=15.8 · volume=thin

**Status.** open

- 12:00 · equity $1,048.79 (cash $520.39, positions $528.40)
