# Paper trading

Simulated trades on live prices with no real money. No code here talks to a broker or places an
exchange order. This page fixes **how the swing rules will be judged**, before any result is known.

Approved by the owner on 2026-11-30: judge the locked out-of-sample period once, before paper
trading starts.

## Scope

- Strategy: `rules-v2`, long only, no leverage.
- Markets: BTC/USDT, ETH/USDT and PAXG/USDT, each on 1h and 1d (six series).
- Not included: scalping (no-go, `SCALPING_RESEARCH.md`) and the ML model (no-go, `ML_RESEARCH.md`).

## Part 1: the locked test (one time)

Written and committed before any locked result was seen.

**Configuration:** strategy code fingerprint `cfa6730bec65302f`; capital 1000 per series; fee 0.10%
per fill; slippage 5 bps; no added latency; the default risk limits in `BacktestConfig`. Each of the
six series is run separately with `python -m app.backtest run ... --judge-oos --yes`.

**Pass rules**, applied to each series on its own:

1. At least 30 closed trades. With fewer, the verdict is **too few trades to judge**: neither a pass
   nor a fail. (A position still open at the end is closed at the last close and counts.)
2. Total return above 0 after costs.
3. Profit factor of at least 1.2.
4. Total return above buy-and-hold over the same candles with the same costs.

**Pass** needs all four. With 30 or more trades, missing any of rules 2 to 4 is a **fail**.

**Reading six results:** six tries give six chances to be lucky. A single passing series is not
evidence that the rules work.

**One verdict:** the first judgement is the verdict. The code allows the same configuration to be run
again on longer data; such a run is extra information and never replaces the first verdict.

**Expected before running:** the 1d locked periods cover about 14 months. In tuning, 1d produced
24 to 36 trades over about 4.5 years, so the 1d series will probably have too few trades.

### Known limits of this test

- **1d was not completely unseen.** The first 1h and 1d locks were created a few minutes before the
  code started sharing one lock date between timeframes. So the 1h tuning runs (data up to
  2026-02-05) cover 2025-09-12 to 2026-02-05, the first part of the 1d locked period. Their results
  were totals over about three years, and the rules, stop/target and sizing code have not changed
  since before the first backtest. The 1h locked periods (from 2026-02-05 06:00 UTC) are not covered
  by any `rules-v2` run.
- **One later code change.** The daily trade cap and the pause after losses (AITP-79) were added
  after the first backtests, with fixed values chosen for scalping. They move some swing results by
  about 0.25 percentage points or less, which is why three older tuning runs no longer reproduce
  exactly. The test uses today's code, which matches what live signals do.
- Other simplifications are listed in `BACKTESTING.md`.

### Result (judged once on 2026-11-30)

**No series passed.** The three 1h series failed and the three 1d series had too few trades. Rules were
committed first (`1d5c487`). All six stored runs reproduce exactly (`python -m app.backtest rerun <id>`).
Run ids belong to the owner's local database.

| Series | Period from | Trades | Win rate | Return | Buy-and-hold | Profit factor | Worst fall (rules / hold) | Verdict | Run |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| BTC 1h | 2026-02-05 | 133 | 33% | -5.56% | -15.21% | 0.70 | 6.2% / 36.0% | **Fail** | 239 |
| ETH 1h | 2026-02-05 | 127 | 32% | -5.78% | -19.80% | 0.73 | 6.4% / 43.9% | **Fail** | 245 |
| PAXG 1h | 2026-02-05 | 129 | 20% | -7.96% | -25.92% | 0.42 | 9.0% / 37.7% | **Fail** | 251 |
| BTC 1d | 2025-09-12 | 8 | 13% | -2.34% | -48.40% | 0.29 | 2.8% / 52.9% | Too few trades | 242 |
| ETH 1d | 2025-09-12 | 6 | 17% | -1.54% | -64.93% | 0.38 | 2.7% / 66.8% | Too few trades | 248 |
| PAXG 1d | 2025-09-12 | 5 | 60% | +1.67% | +0.93% | 2.51 | 1.3% / 36.1% | Too few trades | 254 |

How to read it:

- **Beating buy-and-hold here is not an edge.** The 1h series lost money and met only the benchmark rule.
  Markets fell, and the rules were in the market only about 20% to 25% of the time with small positions,
  while buy-and-hold was fully invested.
- **The 1h loss is not only fees.** Before fees (slippage still included) all three were already below zero:
  about -4 (BTC), -8 (ETH) and -30 (PAXG) per 1000, plus about 50 in fees each.
- **PAXG 1d proves nothing:** five trades.
- This agrees with the tuning result: `rules-v2` has shown no edge. The locked periods are now used, so a
  changed set of rules cannot be judged on them.
- The paper test below therefore tests **rules that have not passed**.

## Part 2: the forward (paper) test

The locked test result does not stop this: paper trading risks no money. If the locked test did not
pass, the forward test is of rules that have not passed, and every report must say so.

**Frozen for the whole test:** the strategy fingerprint, a second fingerprint of the paper account and
live signal code (so even a bug fix there stops new trades until a new test is started), the costs (0.10% fee per fill, 5 bps
slippage on market fills), and the starting capital and risk limits (read from the local settings
when the test starts and stored with it; they are never committed here). While the running settings
or code differ from the frozen ones, no new trade opens (open ones are still managed to their exit).
A deliberate change means ending the test and starting a new one from zero. (Wording fixed before
any paper test existed.)

**Entry price (fixed before any paper trade):** a live signal is produced about 10 to 40 minutes after
a candle closes. The backtest's price, the next candle's open, is by then in the past, so using it
would flatter the results. A paper BUY (and a SELL exit) instead fills at the open of the first
1-minute candle that starts after the decision is recorded, plus slippage.

**Account:** one shared paper account for all six series. At most one open position per series, and
`RISK_MAX_OPEN_POSITIONS` caps the total. This differs from backtests, where each series has its own
capital.

**Pass rules**, over the whole account:

1. At least 30 closed trades **and** at least 90 days since the start. Until both are true the
   verdict is **too early to say**.
2. Total return above 0 after costs, counting open positions at the latest price less exit costs.
3. Profit factor of closed trades at least 1.2.
4. Total return above the benchmark: the same capital split equally across BTC, ETH and PAXG, bought
   at the start with the same costs and held.

The verdict is recorded once, the first time rule 1 is met, and is not replaced by waiting for a
better day. Results per series are shown for information only.

**Honesty rules:** a signal produced too late is recorded as missed, never filled afterwards. Time
when the services were off is shown in the report. A passing paper test is not permission to trade
real money.

## How the verdict and report are worked out

Built in `app/execution/report.py` (AITP-98, before any paper test existed). The rules above are
unchanged; these are the details they left open.

- **Decision time:** the later of day 90 and the close of the candle that completed the 30th trade. The
  verdict uses only trades and prices known at that moment, so it does not matter when it is computed.
- **Recorded** 26 hours later at the earliest, by the `run_paper` job, and only if the candles up to
  the decision time were already stored before that run's paper step. A candle still missing then is
  treated as never published, like in the engine, and the last price before it is used. The verdict
  stores a fingerprint of the report code that applied the rules (that file is not frozen). One row per test in `paper_verdicts`, append-only. A test ended before its decision time is
  **not judged**.
- **Measures:** the backtest's own (`compute_metrics`) on an hourly equity curve. Open positions are
  valued at the last 1-hour close less exit costs. "Exposure" is the share of hours with any position.
- **Benchmark:** a third of the capital in each market at the open of its first 1-hour candle after
  the start, with the same fee and slippage, valued like the account.
- **No losing trade:** the profit factor is undefined; with a profit it counts as met.
- **Ended tests:** the current figures run on until the last open position has closed. Coverage stops
  at the end of the test.
- **Old prices:** if any market's last 1-hour price is over 3 hours old, the page and report say so.
- **Downtime:** for every candle close since the start, whether its signal was made within 60 minutes
  (on time), later (late) or never (missing). BUYs that did not become trades are listed with why.

See it with `python -m app.execution report`, `GET /paper/results` and `GET /paper/trades`. Amounts
reveal your capital: **do not commit a generated report** to this public repository. The `/paper` web
page has no login: **anyone with a `pnpm tunnel` link (or access to a deployed site) can see the paper
trades and amounts.**

## How the account trades

The `run_paper` job runs every 5 minutes, and once after each new signal (`app/execution/engine.py`).

| Step | Rule |
| --- | --- |
| New BUY | Only a risk-assessed BUY on the six series, made after the test started. One order per signal, ever. |
| Late | **Missed** if the signal was made over 60 minutes after its candle closed, or the account saw it over 15 minutes after it was made. |
| Not allowed | **Skipped** if the settings or code differ, the kill switch is on, the series already has a position, or the position limit is reached. |
| Entry | First 1-minute open within 15 minutes after the order. If that price is not stored within 2 hours, or the kill switch is on or the settings or code differ when it would fill, the order is **cancelled**. Stop, target and size are re-planned from the fill price. Cash cannot go below zero. |
| Stop and target | As in the backtest. From the entry it reads 1-minute candles to the next hour, then (for 1d) 1-hour candles to the next day, then the series' own candles. Prices from before the entry are never used. |
| SELL | Fills at the first 1-minute open after the SELL signal is made. If 1-minute data is missing for 2 hours, at the next 1-hour open. While the price is unknown, nothing after the SELL can close the position. |
| Downtime | Exits are worked out afterwards from stored candles. A missing candle makes it wait for the gap to be filled. |
| Never-published candle | If a candle is still missing 24 hours after it should have closed and later ones are stored, it is skipped, as a backtest does, and the skip is recorded on the exit. (BTC, ETH and PAXG 1h history has one such hole, in March 2023.) A very long outage that the update job has not refilled yet would be treated the same way. |
| Loss limits | A loss counts from when the market showed it: the close of the candle that hit the stop. |
| Ending a test | Orders still waiting are cancelled. Open positions are still followed to their exit. |

A backtest uses one separate account per series; here all six share cash and the position limit, and
sizing uses starting capital plus realised results (open positions are not marked to market for sizing).
Missing 1-minute candles (the price stream was down, or no trade happened in that minute):

- Entry hour: if the 1-hour candle reached the stop, no stored minute shows when, and minutes after the
  entry are missing, it counts as a stop (the cautious choice). A target seen only in missing minutes
  is not counted.
- The hour a SELL fills in: a stop or target touched only in missing minutes before the SELL is missed.

A 1d position's stop after its first day is seen only when the day's candle closes. Until then it still
uses a position slot and cash, and the loss limits cannot see the loss.

## Running a paper test

```bash
cd apps/api
uv run python -m app.execution status
uv run python -m app.execution report
uv run python -m app.execution start --yes                      # freezes capital and risk limits
uv run python -m app.execution end --reason "why it ended"
```

Nothing starts by itself. A test needs the worker, the scheduler and the live price stream running.

The record (`paper_tests`, `paper_orders`, `paper_fills`) is append-only in the database: only ending
a test is allowed. The database also refuses an accepted order without its own risk-approved BUY
signal. These guard against mistakes, not against the database owner.
