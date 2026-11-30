# Progress

**Last updated:** 2026-11-30 (laptop)

## Current phase

**Phase 14 — News feed** on `phase-14-news-feed` (AITP-108 … 113), approved 2026-11-30: article text kept
180 days (dates, source, ratings and assets stay), AI summaries made in advance, keyword search, no
search by meaning. Phase 13 (sign-in, `docs/AUTH.md`, ADR 0005) was merged on 2026-11-30 (PR #32) and
is not released yet. Phases 1 to 12b are released as v0.2.0. No paper test has been started.
The owner's Docker stack at localhost:8080 runs the Phase 13 code and holds the copy of the backtest
runs and locks; run new research there only.

Results to remember: `rules-v2` has shown **no edge**. Locked test (2026-11-30, `docs/PAPER_TRADING.md`):
1h failed on all three markets, 1d had too few trades; the `rules-v2` locks are now **used**. Phase 9b
scalping: no-go (`docs/SCALPING_RESEARCH.md`). Phase 10 ML: no-go (`docs/ML_RESEARCH.md`; its own locks are
unspent). News: inconclusive (`docs/NEWS_RESEARCH.md`).

## Last completed

- Setup Step 0 (answers) and Step 1 (prerequisites: git, gh as `Vivek-2306`, Node 24.1, pnpm 9.15,
  Python 3.13.3, uv 0.13.9, Docker 28.2.2, Notion) ✅
- Git repo initialised on `main` (no commits yet); GitHub repo created, public:
  https://github.com/Vivek-2306/ai-trading-platform ; remote `origin` set.
- Owner drafted `infra/docker-compose.dev.yml` (to be finalised in AITP-12).
- Notion set up: project page, Phases DB (6 rows), Tickets DB (35 tickets, views: Board,
  By phase, Blocked / Needs decision), Decisions page. Links in `CLAUDE.md`.
- `docs/PLAN.md` written with all six setup phases.
- Local git-ignored `private/` folder created for personal notes.
- Planning docs, ADR 0001 (stack, proposed) and ADR 0002 (Docker Compose, accepted).

- Owner said "go" (stack approved, ADR 0001 Accepted). First commit `bbd94fc` on `develop`;
  `main` created at the same commit; `develop` is GitHub's default branch.
- Phase 1: AITP-1 monorepo root (`d680fa6`), AITP-2 README/CHANGELOG/.env.example (`9e17c0a`),
  AITP-3 GitHub templates (`9e2932e`), AITP-4 Claude settings + format hook (`ef0bf7c`),
  AITP-5 slash commands.

- Phase 1 merged (PR #1). Branch protection on `main` and `develop` since 2026-11-23.
- Phase 2: AITP-6 Python project in `apps/api` (uv, Python 3.13, core deps, module layout).
- AITP-7 Ruff/mypy strict/pytest+coverage, wired into root `pnpm` scripts; format hook
  proved working on a `.py` edit.
- AITP-8 FastAPI `create_app()` factory, settings, `/health`, `/version`, `/docs`; 10 tests, 100% coverage of app code.
- AITP-9 structlog (JSON in prod), X-Request-ID middleware, consistent JSON errors; 24 tests.
- AITP-10 Dockerfile (`1423cb4`): image builds (263 MB), container answers `/health` and
  `/version`, runs as non-root `app`, JSON logs. (Docker Desktop needed the owner's macOS
  password once.)
- AITP-11 CI workflow (`.github/workflows/ci.yml`, job "API (Python)"), with image smoke test.
- Self-review fixes applied (headers on errors, no input echo, CORS wildcard rejected, 500s logged,
  JSON-only prod logs); 34 tests.

- Phase 2 merged (PR #2). "API (Python)" is a required check on `main` and `develop`.
- Phase 3: AITP-12 dev Compose stack (TimescaleDB 2.32 + pgvector 0.8 verified, Redis 7), `pnpm infra:*`.
- AITP-13 async SQLAlchemy engine/sessions, `Base` naming conventions, `/health/ready` (verified 200 against dev DB, 503 when down); 41 tests.
- AITP-14 Alembic + baseline migration `0001` (timescaledb, vector); upgrade/downgrade/upgrade verified on dev DB and from the image; 44 tests.
- AITP-15 async Redis client + readiness check (live: 200 → 503 when Redis stopped → 200); 46 tests.
- AITP-16 Celery app + `ping`/`heartbeat` tasks, beat schedule; live round-trip through Redis verified; 51 tests.
- AITP-17 integration tests (5) with testcontainers, in CI; dev DB image switched to pinned `timescale/timescaledb:2.32.1-pg17`.
- Self-review fixes (`%` in DB passwords, startup cleanup, Celery visibility timeout and no redelivery loops, heartbeat results off, `pnpm beat` on fresh clones); 53 unit + 5 integration tests.

- Phase 3 merged (PR #3, `892f48f`). Phase 4 started: AITP-18 Next.js 16 app in `apps/web` (strict TS, `/api/*` proxied to the API, repo-root env file loaded).
- AITP-19 responsive glass UI shell (Tailwind v4, dark/light, bottom nav on phones), AITP-20 Biome + Vitest, AITP-21 `packages/api-client` generated from OpenAPI (CI checks it is fresh), AITP-22 live system status page (API/DB/Redis; verified Redis down → shows Down), AITP-36 validated env + pino logs + one request ID across web and API logs, AITP-37 `pnpm tunnel` (ngrok; verified from the public URL), AITP-23 web CI job. 10 web tests.

- Phase 4 merged (PR #4). Phase 4b: AITP-39 Postman collection generated from OpenAPI (`pnpm api:postman`, CI checks it), AITP-38 Notion API Reference database (5 rows) + CLAUDE.md rule 12, AITP-40 log redaction, quiet health probes, optional `LOG_FILE` and `SENTRY_DSN`; 61 API tests.

- Phase 4b merged (PR #5). Phase 5: uv groups `analysis` (pandas, NumPy, Polars, SciPy, statsmodels, TA-Lib, vectorbt, QuantStats, exchange-calendars), `ml` (scikit-learn, LightGBM, Optuna, MLflow, SHAP), `ai` (anthropic, voyageai, pgvector) + AI settings, `markets` (kiteconnect, ccxt, alpaca-py, polygon, finnhub, fredapi, feedparser, trafilatura, python-telegram-bot, websockets, tenacity); smoke tests + CI job; Dependabot. Findings: exchange-calendars has BSE (`XBOM`) but no NSE calendar; LightGBM needs `brew install libomp` on macOS (Linux image needs libgomp1, Phase 6). QuantStats pulls in yfinance (Yahoo scraping: fine for experiments, not a production data source); MLflow is the lightweight `mlflow-skinny` client, telemetry off in CI (`MLFLOW_DISABLE_TELEMETRY=true`; set it locally too).

- Phase 5 merged (PR #6). Phase 6: AITP-30 pre-commit hooks (`pnpm hooks:install`), AITP-31 gitleaks in CI (full history clean), AITP-32 production Compose (web, API, worker, beat, db, redis, Caddy; verified locally, only Caddy exposed), AITP-33 quickstart verified from a fresh clone (`pnpm bootstrap`, `pnpm check`), AITP-34 branch protection script (4 required checks; `main` not strict so release PRs cannot deadlock), AITP-35 setup report + CHANGELOG 0.1.0.

- Phase 7 (crypto and gold market data): AITP-41 candle tables (hypertable, NUMERIC, UTC), AITP-42 Binance adapter via ccxt, AITP-43 gold: PAXG/USDT default plus optional Twelve Data XAU/USD, AITP-44 backfill job, AITP-45 hourly update + market-hours-aware gap refill, AITP-46 data-quality checks + `/data/quality` + status page card, AITP-47 `/data/instruments` and `/data/candles`, AITP-48 web `/charts`. Verified live with real Binance data (BTC, ETH, PAXG all healthy). Review fixes: Twelve Data "no data" handling, throttling, NY-time market hours, key never in errors.

## In progress

AITP-101 … 107 done. Two review rounds found real defects, all fixed with tests: viewers could get
money amounts and the run's capital from backtests (also through its configuration hash), a crafted
link could redirect to another site after sign-in, password changes could race a reset, and the
sign-in throttle could be used to lock people out. Checked in headless Chrome against a scratch
database. The owner's local database is at migration `0016` with a first super admin whose
temporary password must be changed at the first sign-in. Not verified live: the production
Compose stack and the ngrok tunnel with sign-in.

**v0.2.0 released** on 2026-11-30: `main` and the `v0.2.0` tag are at `a69d567` (release PRs #28 and #30; #28
was merged before the version bump #29, so #30 brought the bump across). CI passed on that commit, and the
Notion rows for phases 7 to 12b carry the release tag. The release has not been deployed by this work.

After the PR #26 merge (2026-11-30) the worker and scheduler were restarted on the merged code;
the paper and alert jobs each ran successfully once, and the local database is at migration `0015`.
Phase 12b (AITP-98 … 100) added paper results with a one-time verdict, the `/paper` page and optional
send-only Telegram alerts (`docs/ALERTS.md`).
Telegram delivery has not been verified live. Nothing in the AI layer has been called live (no key yet);
Finnhub and Voyage are also untested live.

**Owner decision pending:** news collection starts after the swing/ML tuning region ends, so news can never enter the
tuning region under the current lock rules (the approved plan missed this). Options are in `docs/NEWS_RESEARCH.md`;
the default is to leave news unevaluated. Related: locks are per strategy name and their start dates differ
(`rules-v2` 1d locks from 2025-09-12, the ML research from 2026-02-05), so a new name can get a later boundary.

## Next up

First: finish Phase 14 and open its PR. No phase after it is approved (a strategy research phase was
recommended).

1. Owner, when ready: start the paper test (steps in `docs/PAPER_TRADING.md`; the worker, scheduler and
   price stream must be running and the computer awake). Optional first: set up Telegram (`docs/ALERTS.md`)
   and restart the worker and scheduler.
2. Owner: add `ANTHROPIC_API_KEY` and your own AI spend limits to the env file when ready for live calls.
3. Owner: add to `.env.example` (Claude cannot edit it): `API_URL`, `POSTGRES_PORT`, `REDIS_PORT`, `LOG_FILE`,
   `SENTRY_DSN`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `ANTHROPIC_API_KEY`, `VOYAGE_API_KEY`, `TWELVE_DATA_API_KEY`, `RISK_*`.
4. Owner decision: narrow the over-broad `Bash(* .env.*)` deny rule.
5. Next release: check that every PR meant for it is merged into `develop` before merging the release PR.
6. Before putting the app on a public server: HTTPS with a domain name (plain HTTP sends passwords
   unencrypted), and consider two-factor sign-in and an outside security review (`docs/AUTH.md`).

Feature order: 7 data → 7b live stream → 8a signals → 8b risk → 9 backtest → 9b scalping research → 10 ML → 11 news/AI → 12 paper trading.

## Owner decisions (answered 2026-11-24)

- [x] Personal tool only (no SEBI registration or data resale concerns for now; revisit if it ever goes public).
- [x] MVP market: crypto first; Indian markets later.
- [x] Indian broker: undecided, not urgent (only needed when Indian markets start).
- [x] Hosting: a single server is enough; develop everything on Docker with free tiers, move to cloud plans later.
- [x] Budget: near zero during development (free tiers + local Docker); paid plans only when moving to a server.
- [x] Mobile app: after the web app.

## Known issues

- Phase 9b limitations (deliberate, review-found): the backtest cooldown starts at the exit candle's open time
  (about one candle shorter than configured); the daily trade cap counts an entry on its fill candle's UTC day
  but checks on the decision candle's day (can exceed by one at midnight); the code fingerprint omits
  `backtest/costs.py`, `risk/limits.py` and `scalping/research.py`. Not changed, because the scalping locks are spent
  and the result (no-go) is far from any of these margins.

- Phase 8a limitations (deliberate, to revisit): the signals trigger guards against mistakes but the table owner
  can still disable it (a non-owner app role would fix that); a candle corrected by the REST overwrite after its
  signal was stored leaves that signal's inputs slightly out of step (rare; the close is stored for comparison);
  `GET /signals` orders by recorded id, not candle time; rules-v1 thresholds are untested guesses until Phase 9
  backtests measure them; a long uptrend often reads as NO TRADE because RSI/Bollinger rules disagree with trend.

- Phase 12a limitations: see `docs/PAPER_TRADING.md` (missing 1m candles, 1d stop seen only at the day's close, a
  candle missing for 24 hours is skipped).

- Phase 7b limitations (deliberate, to revisit): quiet minutes on thin symbols (e.g. PAXG) have no 1m candle
  at all (Binance sends none), so the gap check reports them and the healer refetches them every 5 minutes;
  the stream heartbeat is global (one busy symbol keeps it fresh); the SSE stream limit is global (50), not
  per client; migration `0003` is not atomic (the aggregates are created outside a transaction, so a failed
  run needs a manual fix); the ngrok tunnel was not re-tested because another tunnel (pid 65021) was
  already running on this laptop.

- Phase 7 limitations (deliberate, to revisit): exchange holidays for spot gold (Dec 25, Jan 1) show as
  candle gaps and are re-fetched hourly; the chart shows only the newest 500 candles (no scroll-back yet);
  `/data/quality` is uncached; the Twelve Data adapter has never been called live (needs a free key, then
  check that an old `start_date` with `order=ASC` returns the oldest rows).

- Old dev volume `aitp_db-data` (from the previous timescaledb-ha image) is unused; the owner
  can delete it with `docker volume rm aitp_db-data` (it only held an empty dev database).

- Non-Claude prices in `docs/COSTS.md` are approximate and were not verified live.

## Session log

| Date | Env | Summary |
| --- | --- | --- |
| 2026-11-23 | laptop | Setup answers, prerequisites, plan doc, project memory files, Docker Compose decision |
| 2026-11-23 | laptop | GitHub repo created; Notion phases/tickets DBs + 35 tickets; PLAN.md; working mode → Claude implements, owner reviews PRs |
| 2026-11-28 | laptop | Phase 11 (AITP-87 … 92): news, spend-capped AI, explanations, news evaluation (inconclusive); review fixes |
| 2026-11-30 | laptop | AITP-93: production Compose passes the risk settings |
| 2026-11-30 | laptop | Phase 12a started; AITP-94: swing locked test judged once, no pass |
| 2026-11-30 | laptop | AITP-95 … 97: paper account; review fixes; PR #25 merged |
| 2026-11-30 | laptop | Phase 12b (AITP-98 … 100): paper results, web page, Telegram alerts; PR #26 merged; worker and scheduler restarted |
| 2026-11-30 | laptop | Released v0.2.0 (PRs #28, #29, #30); tagged `a69d567`; Notion release tags set |
| 2026-11-30 | laptop | Phase 13 (AITP-101 … 107): sign-in, roles, user management; two review rounds and fixes; PR opened |
| 2026-11-30 | laptop | Deployed the Docker stack and copied backtest runs and locks into it; PR #32 merged; Phase 14 started |
| 2026-11-23 | laptop | Branching → develop/main; first commit on develop; Phase 1 (AITP-1 … 5) implemented, PR opened |
