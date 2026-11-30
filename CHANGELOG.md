# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project
uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Accounts: users with Argon2id password hashes, revocable server-side sessions (only token hashes stored), an append-only sign-in audit log (migration `0016`) and `python -m app.auth` commands. `pnpm db:migrate` creates the first super admin with a random one-time password if none exists (AITP-101).
- Sign-in API (`POST /auth/login`, `/auth/logout`, `/auth/change-password`, `GET /auth/me`): bearer session tokens, the same answer for every kind of failed sign-in, attempts throttled in Redis (refused if Redis is down), and a temporary password must be changed before anything else works (AITP-102).
- **Breaking:** every API route except health, version and sign-in now needs a session and a role that allows it (`super_admin`, `admin`, `viewer`). Viewers get no capital, position sizes or amounts, including inside signal reason texts and backtests. The kill switch records who used it, switching it off still needs the admin token (a wrong one now answers 403), open live streams end when the session does, and `/docs` and `/openapi.json` are not served in production (AITP-103).
- User management API for the super admin (`/users`): list, create, change role, enable or disable, and reset a password. Temporary passwords are returned once; changes sign the user out; you cannot change your own account there, and the last active super admin cannot be removed (AITP-104).
- Web sign-in: `/login`, forced and voluntary password change, sign out, and an HttpOnly `SameSite=Lax` session cookie (Secure over HTTPS). Signed-out visitors are sent to sign in and return only to a page of this site; every page checks access with the API. The dev server no longer logs server action arguments, which would have printed passwords (AITP-105).
- The web app shows each role only what it may use: navigation, a `/users` page for the super admin, signals and backtests without amounts for viewers, and `GET /risk/kill-switch` so viewers still see the kill switch warning (AITP-106).
- Sign-in documentation (`docs/AUTH.md`, ADR 0005); the tunnel warning and other notes no longer say there is no login (AITP-107).
- Fixes from the pre-release review: viewers now get only listed-safe backtest fields (the first version leaked money amounts and the run's capital); a crafted `next` link can no longer redirect to another site after sign-in; password changes, resets, disables and sign-ins lock the account so they cannot undo each other; one address can no longer use up a username's attempt limit; a failed sign-in records a name only if the account exists; and the tunnel's web server listens on this computer only (AITP-107).
- Fixes from the second review: viewers no longer get a backtest's configuration hash (the capital could be guessed back from it) and get percentages with two decimals; nothing typed at sign-in can block somebody's password change (AITP-107).
- Article text (title, summary, link, AI summary, embeddings and the headline copies in signal explanations) is removed 180 days after the article was first seen (`NEWS_TEXT_RETENTION_DAYS`, daily job, migration `0017`). This cannot be undone. Dates, source, ratings, assets and the duplicate-check key stay, so a removed article is not stored again; database backups are not changed (AITP-108).

## [0.2.0] - 2026-11-30

Market data, signals with a risk engine, research tools and paper trading. No real orders and no broker
connection. The trading rules have shown no edge.

### Added

- Optional send-only Telegram alerts (`docs/ALERTS.md`): new BUY signals, paper trades opening and closing, kill switch changes and stale prices, each sent at most once, with no sizes or amounts, in a job separate from trading (migration `0015`). Off without `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`; the bot token is redacted from logs (AITP-100).
- Paper trading web page (`/paper`), labelled as paper money: verdict or progress against the fixed rules, current results, open and closed trades, and downtime and missed trades. The navigation now uses the bottom bar below 768px so six links fit (AITP-99).
- Paper results: `python -m app.execution report`, `GET /paper/results` and `GET /paper/trades` show backtest-style measures, a same-cost benchmark, the fixed pass rules, missed signals and BUYs that did not open. The one verdict is computed as of the moment the minimums were first met and stored once (migration `0014`) (AITP-98).
- While a paper test runs, signals are checked against its open positions, daily loss, daily trade count and loss cooldown; `GET /risk/status` reports `portfolio_tracked` and the signals page says whether these limits are in force (AITP-97).
- Paper trading engine: a `run_paper` job (every 5 minutes and after each signal) takes fresh BUY signals, fills them at the first 1-minute price after the order, and closes them on stop, target or SELL with the backtest's costs and exit rules, including after downtime. Late signals are recorded as missed (AITP-96).
- Paper account: append-only tests, orders and fills (migration `0013`) that freeze capital, risk limits, costs and the strategy code, with `python -m app.execution status|start|end`. Simulated money only (AITP-95).
- Paper-trading pass rules for the one-time locked test and the forward test, fixed before any result (`docs/PAPER_TRADING.md`). The `rules-v2` locked test was judged once: no series passed (1h failed, 1d had too few trades) (AITP-94).
- News collection (`app/news`): RSS feeds (CoinDesk, Cointelegraph, Decrypt by default) and Finnhub's free crypto news when `FINNHUB_API_KEY` is set, fetched every 15 minutes by a Celery job into the new `news_items` table. Articles are deduplicated by link and never rewritten, so the first-seen time used to prevent look-ahead stays honest; markup is stripped, only http(s) links are kept, and one failing source does not stop the others. `feedparser` is now a runtime dependency (AITP-87).
- AI client with a hard spend cap (`app/ai`, `docs/AI_LAYER.md`): monthly and daily budgets and daily call limits, the worst-case cost reserved before each call in the new `ai_calls` ledger, a database lock against concurrent overspend, tokens and cost logged per call, no automatic retries, and AI off without a key. `anthropic` is now a runtime dependency. Tests use a fake transport and make no paid calls (AITP-88).
- News scoring with the bulk model (every 15 minutes, only with an API key): sentiment, relevance and affected assets as strictly validated JSON, stored with the model and prompt version in `news_scores`. Article text is treated as untrusted data, invalid or refused replies are stored as rejected, and `visible_news` only returns items first seen and scored before a given time (AITP-89).
- Optional news embeddings in pgvector with a similar-past-news lookup that cannot return later articles. Off without a Voyage key; calls count against the spend cap. Tested with a fake embedder only (AITP-90).
- AI explanations of fresh, risk-approved BUY signals (summary, case for, risks, and the news given to the model), stored apart from the signal, at most one each, returned by `GET /signals` and `/signals/latest` and shown on the signal card. The AI cannot change an action, size or level, position size and capital are never sent to it, and new tripwire tests enforce the boundary (AITP-91).
- "Does news help?" (`python -m app.ml news-report`, generated `docs/NEWS_RESEARCH.md`): causal news features, a same-rows comparison with and without news, and a minimum amount of data and pass rule fixed in advance. **Result: inconclusive.** News collection starts after the tuning region ends, so under the current lock rules it cannot be tested however long it is collected; the locked period was not opened and how to proceed is the owner's decision (AITP-92).
- Production Compose now passes every `RISK_*` setting (and four tuning settings) to the app. Before this, risk limits, capital and the kill-switch admin token set in `prod.env` were silently ignored, so production would have run on the defaults; local runs were not affected. A test now fails if any setting is neither passed through nor explicitly excluded (AITP-93).
- Phase 11 review fixes: a feed body can no longer make the parser open a local file; compressed responses are unpacked with a size bound; redirects are checked hop by hop (https and public addresses only, none for Finnhub, so its key cannot be forwarded); one bad entry or a slow server no longer affects a whole source or run. Billed but unusable AI replies are never paid for twice and one failing signal no longer blocks the others. Production Compose now passes every AI and news setting through. The news evaluation reports inconclusive when too few test folds exist, and treats unscored or interrupted collection as missing.
- ML dataset builder (`app/ml/dataset.py`): scale-free causal features and a label that mirrors the backtest (target 1.6 ATR before stop 1.0 ATR within 24 candles, filled at the next open, stop first when a candle touches both). Rows whose horizon is unknown are dropped, so no label reaches the locked out-of-sample period; tested for look-ahead (AITP-81).
- ML training (`app/ml/train.py`): LightGBM with parameters declared in advance, expanding-window walk-forward folds purged so no training label reaches into its test block, out-of-fold probabilities with AUC and Brier score per fold, and runs tracked in MLflow (SQLite store under the git-ignored `mlruns/`). The `ml` packages are imported lazily and their tests skip when the group is not installed (AITP-82).
- ML evaluation (`python -m app.ml evaluate`, `app/ml/evaluate.py`): out-of-fold AUC and Brier score against the training base rate and a coin flip, a reliability table with calibration error, Platt calibration fitted only on earlier purged folds, precision at probability thresholds against the cost-adjusted break-even win rate, and the rules-v2 BUY hit rate on the same rows. First result on the tuning region: AUC 0.50 to 0.56 and Brier worse than the base rate on BTC and ETH, 1h and 1d (AITP-83).
- The model as a backtest strategy `ml-lgbm-v1` (`app/ml/strategy.py`): BUY only when the model's win probability reaches the declared threshold (0.50); it never sizes, never sells and the risk veto is unchanged. A candle is scored by a model trained only on labels that finished before a fixed cutoff, so it passes the cut-history leakage check; after the tuning region one frozen model scores the locked period. `python -m app.ml backtest` runs tuning and walk-forward only (AITP-84).
- ML report and verdict (`python -m app.ml report`, generated `docs/ML_RESEARCH.md`). **Result: no-go.** The model does not beat the base rate and its hit rates stay under the cost-adjusted break-even. By the owner's decision the locked swing out-of-sample period was not spent on a model that fails on tuning data (AITP-85, AITP-86).
- Fee tiers and a maker/taker split (`app/backtest/costs.py`): named tiers with documented, illustrative rates (check the exchange's current schedule), and the backtest engine now charges a resting target exit the maker fee while entries, stops and signal exits pay the taker fee plus slippage. With no maker rate set, every fill pays the same fee as before (AITP-75).
- Backtest engine (`app/backtest/engine.py`, ADR 0004): replays candles through the real rule engine and the real risk engine (veto, plan, sizing, daily-loss limit), long-only, one position at a time. A decision after candle t fills at the open of a later candle (never at the signal's close), with a fee on every fill, slippage against you on market fills and an optional latency delay. Stops are checked inside candles (stop before target when both are touched; a gap below the stop fills at the open); a SELL exits at the next open; an open position is closed at the last close. `Decimal` money, no leverage, deterministic. Tested against hand-computed fills (AITP-68).
- Walk-forward and a locked out-of-sample period (`app/backtest/splits.py`, `walkforward.py`): rolling train/test windows over the tuning region, and the last fifth of history locked by START TIME (new data extends it). Tuning and walk-forward code only receive the tuning candles; the locked candles cannot be read without `unlock(config_hash)`, which refuses a second, different configuration (it would turn the period into tuning data) but allows re-running the same one. `rules-v2` has no fitted parameters, so walk-forward measures consistency over time (AITP-69).
- Backtest metrics (`app/backtest/metrics.py`): win rate, profit factor, expectancy (money and in R), average win and loss, payoff ratio, total return, max drawdown, Sharpe (annualised by timeframe), exposure, fees paid, gross vs net P&L and the longest losing streak, with a warning when fewer than 30 trades make the numbers mostly noise. Tested on series with known answers (AITP-70).
- Buy-and-hold benchmark (`app/backtest/benchmark.py`): same candles, period, fees and slippage as the strategy; the comparison reports the excess return, drawdown and Sharpe, and a plain-language verdict that never hides a small sample (AITP-73).
- Backtest leakage checks (`app/backtest/leakage.py`): runs the backtest on the full history and on cut-off histories and compares every decision and every settled trade; a strategy that peeks at the future decides differently when it is missing and is flagged (a deliberate oracle is caught, the real rules pass). Changing future candles provably leaves the past untouched. Metrics warn "too good to be true" for a profit factor above 5, a Sharpe above 5 or a win rate above 90% over at least 10 trades (AITP-72).
- Stored backtest runs (migration `0007`, `app/backtest/runner.py`): tuning run, walk-forward windows and the one allowed judgement of the locked period, each with its buy-and-hold comparison, stored append-only with the configuration, candle range, a fingerprint of the exact candles and the code version; a stored run can be re-run and checked for identical results. The out-of-sample lock lives in the database (`oos_locks`): set once, never changed. Command line `python -m app.backtest run|rerun` and a Celery task that can never spend the locked period. See `docs/BACKTESTING.md` (AITP-71).
- `GET /backtests` (filter by symbol, timeframe, segment) and `GET /backtests/{id}` (config, metrics, benchmark verdict, trades, downsampled equity curves, walk-forward windows), and web pages `/backtests` and `/backtests/{id}`: headline numbers next to buy-and-hold, an equity-vs-benchmark chart, walk-forward windows, the latest trades, and every warning; responsive. The bottom nav label "System status" is now "Status" to fit five tabs on a phone (AITP-74).
- Hardening from review: the out-of-sample lock identity now includes a fingerprint of the rules, risk and engine code (editing the rules and re-judging is refused); the locked period is spent only after the judging run succeeds, needs at least 100 candles, is shared by every timeframe of a symbol, and `--judge-oos` asks for `--yes` after printing the configuration; the first run needs 500 candles and re-reads the lock from the database; dropping the locks in a downgrade is refused; targets fill only when price trades through them; Sharpe and exposure ignore the indicator warm-up; breakeven trades are counted apart; the benchmark verdict says when the strategy never traded and how long it was in the market; the list endpoint no longer loads trades and curves, the detail endpoint returns at most the latest 200 trades with a count, and the web page labels in-sample results as optimistic.
- Risk engine, part 1 (`app/risk/plan.py`): ATR-based stop-loss, target and risk-to-reward for a long trade in exact `Decimal` maths. Stops round away from the entry and targets toward it, so rounding only makes a plan more cautious. Vetoes for a bad entry or ATR, a stop at or below zero, a stop too far away, and a risk-to-reward below the minimum. Adds `hypothesis` for property tests (AITP-62).
- Risk engine, part 2 (`app/risk/sizing.py`): fixed-fractional position size (risk a set percent of capital between entry and stop), limited by a maximum share of capital and rounded down to the instrument's lot size, so the real risk and exposure never exceed the limits. Property-tested (AITP-63).
- Risk limits (`app/risk/limits.py`, `docs/RISK_ENGINE.md`): per-trade risk, share of capital, daily loss, open positions, minimum risk-to-reward and ATR multiples, from `RISK_*` environment variables with conservative defaults. Hard ceilings reject unsafe values, and an inconsistent set (a target that can never meet the minimum), when the API starts. Your own values stay in the git-ignored env file (AITP-64).
- Kill switch (migration `0005`, `app/risk/killswitch.py`): state kept in an append-only audit log (who, when, why; survives restarts). Command line `python -m app.risk.killswitch status|on|off --reason ...`; `GET /risk/status` and `POST /risk/kill-switch`: switching ON needs nothing, switching OFF through the API needs `RISK_ADMIN_TOKEN` (compared in constant time) and is refused when no token is set. The web proxy does not forward `/risk` (AITP-66).
- Risk veto (`app/risk/veto.py`, migration `0006`): every rule decision is assessed before it is stored. A BUY needs a valid plan and size and must respect the open-position and daily-loss limits; refused BUYs become NO_TRADE with every reason; with the kill switch on, nothing is actionable. The signal stores the final action, what the rules said, the plan, size, vetoes and a snapshot of the limits. Nothing else can store a signal: `assess()` is the only source of a `RiskAssessment`, `record_signal` refuses unassessed signals, the database refuses a BUY without plan and size, and tests fail if any other code path touches the signals table (AITP-65).
- Signals API and web show the risk verdict: each signal carries `risk` (what the rules said, vetoes, and for a BUY the plan with entry, stop, target, size, risk amount and risk-to-reward as exact decimal strings) and `actionable` (BUY or SELL that passed the veto and is not stale). The Signals page shows the risk plan on an actionable BUY, why a BUY was vetoed, a clear kill-switch banner, a note on older signals that were never risk-assessed, and the active limits. The rule version is now `rules-v2` (same rules; every decision is risk-assessed) so the current candle can be signalled again under the risk engine (AITP-67).
- Hardening from review: the signals API reads the kill switch live (a BUY stored before the switch went on stops being actionable and loses its plan at once); the BUY rule in the database no longer lets a NULL slip through and is added NOT VALID so a database with an older BUY can still migrate; kill switch changes are serialised with a database lock; the same 401 answers a wrong token and a missing one; risk limits are immutable once validated and the admin token must be 16+ characters; the worker validates limits at start; the open-position and daily-loss limits are plainly marked as not enforced until paper trading (`portfolio_tracked: false`); plan and size are stored and shown as exact decimals (no scientific notation, no float rounding).
- Indicator library (`app/analysis/indicators.py`, TA-Lib): SMA, EMA, RSI, MACD, ATR, Bollinger bands and a rolling VWAP. Warm-up values are NaN, never invented; tested against independent long-hand implementations. `ta-lib` and `numpy` are now runtime dependencies (AITP-55).
- Feature pipeline (`app/analysis/features.py`): indicator values aligned to every candle for any timeframe, and `find_lookahead`, which proves no feature at candle t changes when later candles are removed (a deliberately leaky feature is caught) (AITP-56).
- `signals` table (migration `0004`): action BUY/SELL/HOLD/NO_TRADE, confidence 0 to 1, reasons and the feature inputs as JSON, rule version; one row per instrument, timeframe, candle and rule version. Append-only: the database rejects UPDATE, DELETE and TRUNCATE (AITP-57).
- Rule engine `rules-v1` (`app/signals/rules.py`): six plain rules (trend, price vs average, MACD momentum, RSI, Bollinger band, VWAP) vote with weights and reasons; the result is BUY, SELL, HOLD or NO_TRADE with a 0 to 1 agreement score. NO_TRADE on too little data, extreme volatility, conflicting indicators or weak agreement. Deterministic and explainable; thresholds in `RuleConfig` (AITP-58).
- Hourly `run_signals` job (Celery beat, 10 minutes past the hour, after the candle update): decides for the newest closed 1h and 1d candle of every tracked instrument and appends the signal. One signal per instrument, timeframe, candle and rule version, so reruns store nothing new; stale data (newest candle older than 3 candle lengths) is skipped; one failing instrument does not stop the rest (AITP-59).
- `GET /signals` (filter by instrument, timeframe or action; newest first; paged with `before_id`) and `GET /signals/latest` (newest per instrument and timeframe). Read-only. Postman and the typed web client regenerated (AITP-60).
- Web `/signals` page: the latest signal per instrument and timeframe as cards (action badge, agreement score, expandable "Why?" with every reason) and recent history; refreshes every minute; states for no signals and API down; stated plainly as research output, not advice. Prices in reasons are formatted for humans (AITP-61).
- `pnpm tunnel` now builds and serves from its own folder (`.next-tunnel`), so running `next dev` or `next build` for development can no longer overwrite the files the tunnel serves (that had left the phone page unstyled).
- Hardening from review: signals carry a `stale` flag (candle older than 3 candle lengths) and the page shows STALE instead of the action; a signal is skipped when the just-closed candle is not stored yet (the job also runs at :40 to catch up); a gap in the recent candles gives NO_TRADE with a `data_gap` reason; a flat market gives NO_TRADE; the record keeps the previous MACD histogram and candle count so a decision can be reproduced; infinite values count as not available.
- Live stream service (`pnpm stream`, `python -m app.stream`): follows Binance 1-minute candles over WebSocket for every tracked Binance instrument, reconnects with growing backoff, stops promptly on SIGTERM, and refreshes a Redis heartbeat that the new `stream` container health check reads (AITP-49).
- Stream candles are stored: the forming 1m candle goes to Redis (`live:binance:<symbol>:1m` plus a pub/sub channel) and each closed candle is written to TimescaleDB once its final values have arrived; a candle cut short by a disconnect is skipped for the REST backfill. Verified identical to Binance REST for live BTC/USDT candles (AITP-50).
- Stream gap healing: the stream service refetches the last day of 1m candles over REST at startup, after every reconnect and every 5 minutes, logs and refills any holes (including candles cut short by a disconnect) (AITP-51).
- Migration `0003`: TimescaleDB continuous aggregates `candles_5m_agg` and `candles_1h_agg` built from 1m candles (real-time, with a per-bucket candle count so partial buckets are visible), compression of chunks older than 7 days, and a daily job deleting 1m candles older than `CANDLE_1M_RETENTION_DAYS` (default 90, 0 keeps all; the aggregates, 1h and 1d candles are kept). `GET /data/candles?timeframe=5m` serves complete 5-minute buckets from the aggregate (AITP-52).
- `GET /data/stream?symbol=BTC/USDT`: live forming-candle updates as Server-Sent Events relayed from Redis. Slow clients get only the newest update, quiet streams send keepalives, at most 50 streams at once, unknown symbols are rejected, and slots and Redis subscriptions are released when a client leaves (AITP-53).
- Web `/charts` shows a live price and a Live / Reconnecting badge for Binance instruments, and the current candle moves in real time without redrawing the chart. The proxy forwards `/api/data/stream` only, with a validated `symbol` and nothing else. The stream response is marked `no-transform` because the web server's compression otherwise held events back for browsers (AITP-54).
- Hardening from review: REST data is authoritative (it corrects a stream-stored candle and settles 5 s before a candle counts as closed), the aggregates are refreshed after heals, the stream exits for a restart if no update arrives for 3 minutes and survives Redis or database blips, SSE cleanup is shielded from request cancellation, and the chart's 1h/1d forming candle is seeded from 5-minute candles.

- `instruments` and `candles` tables (candles is a TimescaleDB hypertable with exact `NUMERIC` prices, UTC times, one row per instrument, timeframe and open time) and migration `0002` (AITP-41).
- Market data adapter interface and a Binance public-data adapter (`ccxt`, no API key): closed candles only, exact `Decimal` prices, retries with backoff on rate limits, reusable contract test. `ccxt` and `tenacity` are now runtime dependencies so the worker image has them (AITP-42).
- Twelve Data adapter for XAU/USD gold, enabled by the optional `TWELVE_DATA_API_KEY`; gold defaults to `PAXG/USDT` on Binance without a key. The API key never appears in errors or logs (AITP-43).
- Historical backfill: `backfill_candles` Celery task loads N years for an instrument and timeframe page by page, logs progress, and is safe to re-run (existing candles are skipped). Default instrument list in `app/data/universe.py` (AITP-44).
- Hourly `update_candles` job (Celery beat, 2 minutes past the hour): fetches new candles for every tracked instrument, finds holes in the last 30 days and refills them. Market-hours aware: spot gold's weekend closure is not a gap, while crypto never closes. One failing instrument does not stop the rest (AITP-45).
- `GET /data/quality`: per instrument and timeframe, missing candles, stale data, inconsistent candles and price spikes over the last 30 days, shown on the web status page. Postman collection and typed web client regenerated (AITP-46).
- `GET /data/instruments` and `GET /data/candles` (newest-first paging with `before` / `next_before`, up to 1000 per page, prices as exact decimal strings) (AITP-47).
- Web `/charts` page: candlestick chart (lightweight-charts) with instrument and 1h/1d pickers, dark/light aware, responsive with a bottom-nav entry on phones, loading, empty and error states. Checked in a phone-sized browser against real Binance data (AITP-48).

## [0.1.0] - 2026-11-24

First release: the complete project setup. There are no trading features yet.

### Added

- Production Compose stack for one server (web, API, worker, beat, database, Redis, Caddy with automatic HTTPS), web Docker image, `infra/prod.env.example` (AITP-32).
- Pre-commit hooks (`pnpm hooks:install`: whitespace, Ruff, Biome, gitleaks) and a CI secret scan of the full git history (AITP-30, AITP-31).
- Dependency groups `analysis`, `ml`, `ai`, `markets` (uv, install with `--all-groups`), AI settings fields, import smoke tests (CI job "Packages"), and Dependabot for uv, npm, Actions and Docker (AITP-24 … 29).
- Postman collection generated from OpenAPI (`docs/api/`, `pnpm api:postman`, CI-checked), Notion API Reference database, and logging hardening: secret redaction, quiet health probes, optional rotating `LOG_FILE`, optional Sentry via `SENTRY_DSN` (AITP-38 … 40).
- Web app (`apps/web`): Next.js 16, responsive glass UI with dark/light themes, live system status page, Biome and Vitest, typed API client generated from OpenAPI, validated env, pino logs with request IDs shared with the API, `pnpm tunnel` for phone/tablet previews, web CI job (AITP-18 … 23, 36, 37).
- Monorepo root: pnpm workspace, Turborepo pipelines, editor and runtime version files (AITP-1).
- README, CHANGELOG and `.env.example` (AITP-2).
- GitHub PR template, issue templates and CODEOWNERS (AITP-3).
- Claude Code project settings: permission guardrails and a format-on-edit hook (AITP-4).
- Claude Code workflow commands: `/plan-project`, `/start-phase`, `/work-phase`,
  `/work-ticket`, `/phase-status`, `/handoff`, `/address-review`, `/release-phase` (AITP-5).
- Planning docs, ADRs 0001–0002 and the local dev Compose file (project setup).
- Branch protection on `main` and `develop`: PR required, no force pushes or deletions,
  admins included, conversations must be resolved (part of AITP-34, done early).
- Python backend project in `apps/api`: uv, Python 3.13, FastAPI/Uvicorn/Pydantic/structlog/httpx,
  module layout for api, core, data, analysis, signals, risk, execution, backtest (AITP-6).
- Python tooling: Ruff (lint + format), mypy strict, pytest with coverage; `pnpm lint`,
  `typecheck`, `test` and `format` now include the backend (AITP-7).
- FastAPI app factory with typed settings from the environment, `GET /health`,
  `GET /version`, OpenAPI at `/docs`; `pnpm dev` runs the API (AITP-8).
- Structured logging (JSON in production, readable in dev), an `X-Request-ID` on every
  request, response and log line, and one JSON error format with no stack traces (AITP-9).
- API Dockerfile: multi-stage uv build, slim non-root runtime, healthcheck on `/health`,
  `GIT_SHA` build arg; settings no longer assume the monorepo layout at runtime (AITP-10).
- GitHub Actions CI: on PRs and pushes to `develop`/`main`, the API job installs with a uv
  cache, runs Ruff, mypy and pytest, builds the Docker image and smoke-tests it; actions
  pinned to commit SHAs (AITP-11).
- Self-review fixes: error responses keep headers like `Allow`; validation errors no longer
  echo submitted values; `CORS_ORIGINS=*` is rejected; failed requests are still logged
  with status 500 and request context is cleared after each request; uvicorn/stdlib logs
  are JSON in production and the duplicate access log is off (AITP-8 … AITP-11).
- Dev Compose stack finalised: Postgres 17 + TimescaleDB + pgvector and Redis 7 with
  healthchecks, named volumes, localhost-only ports and env-driven credentials;
  `pnpm infra:up/down/logs/ps` (AITP-12).
- Async database layer: SQLAlchemy 2 + asyncpg engine created at startup and disposed at
  shutdown, a per-request session dependency, a declarative base with constraint naming
  conventions, and `GET /health/ready` (503 when a dependency is down) (AITP-13).
- Alembic migrations (async, URL from settings, dated file names) with a baseline that enables
  TimescaleDB and pgvector; `pnpm db:migrate`; migrations ship in the Docker image (AITP-14).
- Async Redis client created at startup and closed at shutdown; `/health/ready` reports
  database and Redis separately (AITP-15).
- Celery worker and beat on Redis (JSON-only, acks-late, one task at a time, UTC, structlog
  logging) with a `ping` task and a minutely `heartbeat`; `pnpm worker` / `pnpm beat` (AITP-16).
- Integration tests against real TimescaleDB and Redis via testcontainers (migrations
  up/down/up, readiness healthy and unhealthy, DB session and Redis round-trips), run in CI;
  `pnpm test:integration` (AITP-17).
- Self-review fixes: migrations accept URL-encoded passwords containing `%`; the app's
  startup closes already-opened clients if a later step fails; Celery tasks are redelivered
  only after a 6-hour visibility timeout (configurable) and never after crashing a worker;
  the heartbeat stores no results; `pnpm beat` works on a fresh clone (AITP-13 … AITP-17).

### Changed (Phase 3)

- Dev database image switched from `timescaledb-ha:pg17` (3.7 GB) to the pinned
  `timescale/timescaledb:2.32.1-pg17` (same TimescaleDB 2.32.1 + pgvector 0.8.7, smaller),
  shared by dev, tests and CI (AITP-17).

### Changed

- Tightened Claude Code permissions after self-review: pushes allowed only to `phase-*`
  branches and tags; refspec, mirror, delete and force pushes denied; all `gh api` calls
  prompt; every env file is unreadable; destructive git commands prompt (AITP-4).
- Workflow: merge `origin/develop` into phase branches instead of rebasing; blocked tickets
  are skipped inside a phase; CHANGELOG updated once per ticket (AITP-5).

[Unreleased]: https://github.com/Vivek-2306/ai-trading-platform/compare/main...develop
