"""Background tasks. Real jobs (data pulls, analysis, backtests) arrive in feature phases."""

import asyncio
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.ai.client import build_client, limits_from
from app.ai.explain import explain_pending
from app.ai.ledger import DbLedger
from app.alerts.job import send_alerts as deliver_alerts
from app.alerts.telegram import TelegramSender
from app.core.config import get_settings
from app.core.logging import get_logger
from app.data.adapters.base import RawCandle
from app.data.adapters.factory import build_adapter
from app.data.backfill import backfill, years_ago
from app.data.models import AssetClass, Timeframe
from app.data.repository import get_or_create_instrument, insert_candles
from app.data.retention import delete_old_minute_candles
from app.data.universe import InstrumentSpec, default_universe
from app.data.update import update_instrument
from app.execution.engine import paper_step
from app.execution.report import record_verdicts, stored_through
from app.news.embeddings import VoyageEmbedder, embed_items, unembedded, voyage_available
from app.news.ingest import ingest
from app.news.refresh import record_fetch
from app.news.retention import remove_old_news_text
from app.news.scoring import score_items, unscored
from app.news.sources import build_sources
from app.risk.limits import get_risk_limits
from app.signals.runner import run_signal
from app.worker.celery_app import celery_app

logger = get_logger(__name__)


@celery_app.task(name="app.worker.tasks.ping")
def ping() -> str:
    """Round-trip check: a worker is consuming the queue."""
    return "pong"


# ignore_result: nothing reads it, and storing one per minute would fill the result backend.
@celery_app.task(name="app.worker.tasks.heartbeat", ignore_result=True)
def heartbeat() -> str:
    """Scheduled by beat; proves beat and a worker are both alive. Logs only."""
    now = datetime.now(UTC).isoformat()
    logger.info("worker_heartbeat", at=now)
    return now


async def _backfill(venue: str, symbol: str, asset_class: str, timeframe: str, years: float) -> int:
    settings = get_settings()
    adapter = build_adapter(venue, settings)
    # One short-lived engine per run: Celery tasks do not share an event loop.
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    tf = Timeframe(timeframe)
    try:
        async with sessions() as session:
            spec = InstrumentSpec(venue, symbol, AssetClass(asset_class))
            instrument = await get_or_create_instrument(session, spec)
            await session.commit()
            instrument_id = instrument.id

        async def sink(candles: list[RawCandle]) -> int:
            async with sessions() as session:
                return await insert_candles(session, instrument_id, tf, candles, overwrite=True)

        return await backfill(adapter, symbol, tf, years_ago(years), sink)
    finally:
        await adapter.aclose()
        await engine.dispose()


# Safe to run twice (acks_late can redeliver): existing candles are skipped.
@celery_app.task(name="app.worker.tasks.backfill_candles")
def backfill_candles(
    venue: str, symbol: str, asset_class: str, timeframe: str, years: float
) -> int:
    """Load `years` of history for one instrument and timeframe. Returns new candles stored."""
    return asyncio.run(_backfill(venue, symbol, asset_class, timeframe, years))


UPDATE_TIMEFRAMES = (Timeframe.H1, Timeframe.D1)


async def _update_all() -> dict[str, int]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    new_by_instrument: dict[str, int] = {}
    try:
        for spec in default_universe(twelve_data_enabled=settings.twelve_data_api_key is not None):
            adapter = build_adapter(spec.venue, settings)
            try:
                for timeframe in UPDATE_TIMEFRAMES:
                    key = f"{spec.venue}:{spec.symbol}:{timeframe.value}"
                    try:
                        result = await update_instrument(sessions, adapter, spec, timeframe)
                    except Exception:
                        # One failing instrument must not stop the others.
                        logger.exception("candle_update_failed", instrument=key)
                        continue
                    new_by_instrument[key] = result.new
            finally:
                await adapter.aclose()
    finally:
        await engine.dispose()
    return new_by_instrument


# Safe to run twice: candles already stored are skipped.
@celery_app.task(name="app.worker.tasks.update_candles", ignore_result=True)
def update_candles() -> dict[str, int]:
    """Fetch new candles for every tracked instrument and refill recent gaps."""
    return asyncio.run(_update_all())


async def _retention() -> int:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        return await delete_old_minute_candles(sessions, settings.candle_1m_retention_days)
    finally:
        await engine.dispose()


@celery_app.task(name="app.worker.tasks.apply_candle_retention", ignore_result=True)
def apply_candle_retention() -> int:
    """Delete 1m candles older than CANDLE_1M_RETENTION_DAYS. Safe to run twice."""
    return asyncio.run(_retention())


SIGNAL_TIMEFRAMES = (Timeframe.H1, Timeframe.D1)


async def _run_signals() -> dict[str, str]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    out: dict[str, str] = {}
    try:
        # Bring the paper account up to date first: the risk check reads its losses.
        await _safe_paper_step(sessions)
        for spec in default_universe(twelve_data_enabled=settings.twelve_data_api_key is not None):
            for timeframe in SIGNAL_TIMEFRAMES:
                key = f"{spec.venue}:{spec.symbol}:{timeframe.value}"
                try:
                    result = await run_signal(sessions, spec, timeframe)
                except Exception:
                    # One failing instrument must not stop the others.
                    logger.exception("signal_run_failed", instrument=key)
                    continue
                if result is not None:
                    out[key] = result.action.value
                    # Take a new BUY at once, so the next signal's risk check can see it.
                    await _safe_paper_step(sessions)
    finally:
        await engine.dispose()
    return out


async def _safe_paper_step(sessions: async_sessionmaker[AsyncSession]) -> dict[str, int]:
    """The paper account must never stop the signal job."""
    try:
        return await paper_step(sessions, get_risk_limits())
    except Exception:
        logger.exception("paper_step_failed")
        return {}


async def _paper() -> dict[str, int]:
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        # Noted before the step: a verdict may rest only on candles the step could see.
        stored = await stored_through(sessions)
        done = await paper_step(sessions, get_risk_limits())
        await record_verdicts(sessions, stored)
        return done
    finally:
        await engine.dispose()


# Safe to run twice: the step works from stored data, under a database lock.
@celery_app.task(name="app.worker.tasks.run_paper", ignore_result=True)
def run_paper() -> dict[str, int]:
    """Fill and close simulated trades. Does nothing unless a paper test was started."""
    return asyncio.run(_paper())


# Safe to run twice: one signal is stored per instrument, timeframe and candle.
@celery_app.task(name="app.worker.tasks.run_signals", ignore_result=True)
def run_signals() -> dict[str, str]:
    """Produce a signal for the newest closed candle of every tracked instrument."""
    return asyncio.run(_run_signals())


async def _fetch_news() -> dict[str, int]:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    key = settings.finnhub_api_key
    sources = build_sources(settings.news_rss_feeds, key.get_secret_value() if key else None)
    try:
        result = await ingest(sessions, sources)
        await record_fetch(sessions, len(sources), result.failed, datetime.now(UTC))
        return result.stored
    finally:
        await engine.dispose()


# Safe to run twice: an article already stored is skipped.
@celery_app.task(name="app.worker.tasks.fetch_news", ignore_result=True)
def fetch_news() -> dict[str, int]:
    """Store new articles from the free news sources."""
    return asyncio.run(_fetch_news())


async def _news_retention() -> int:
    settings = get_settings()
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        return await remove_old_news_text(sessions, settings.news_text_retention_days)
    finally:
        await engine.dispose()


@celery_app.task(name="app.worker.tasks.apply_news_retention", ignore_result=True)
def apply_news_retention() -> int:
    """Remove article text older than NEWS_TEXT_RETENTION_DAYS. Safe to run twice."""
    return asyncio.run(_news_retention())


async def _score_news() -> int:
    settings = get_settings()
    if settings.anthropic_api_key is None:
        logger.info("news_scoring_off", reason="no ANTHROPIC_API_KEY")
        return 0
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    built = build_client(settings, sessions)
    assert built is not None  # the key was checked above
    client, transport = built
    try:
        async with sessions() as session:
            items = await unscored(session, datetime.now(UTC))
        return (await score_items(sessions, client, settings.ai_model_bulk, items)).scored
    finally:
        await transport.aclose()
        await engine.dispose()


# A rare double run can pay for an article twice; the spend cap still holds and one score is kept.
@celery_app.task(name="app.worker.tasks.score_news", ignore_result=True)
def score_news() -> int:
    """Rate new articles with the bulk AI model, within the spend cap."""
    return asyncio.run(_score_news())


async def _embed_news() -> int:
    settings = get_settings()
    if settings.voyage_api_key is None or not voyage_available():
        return 0
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        embedder = VoyageEmbedder(
            settings.voyage_api_key.get_secret_value(), settings.ai_embedding_model
        )
        async with sessions() as session:
            items = await unembedded(session, embedder.model, datetime.now(UTC))
        return await embed_items(
            sessions, embedder, DbLedger(sessions), limits_from(settings), items
        )
    finally:
        await engine.dispose()


@celery_app.task(name="app.worker.tasks.embed_news", ignore_result=True)
def embed_news() -> int:
    """Embed new articles (optional), within the spend cap."""
    return asyncio.run(_embed_news())


async def _explain_signals() -> int:
    settings = get_settings()
    if settings.anthropic_api_key is None:
        return 0
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    built = build_client(settings, sessions)
    assert built is not None  # the key was checked above
    client, transport = built
    try:
        return (await explain_pending(sessions, client, settings.ai_model_reasoning)).explained
    finally:
        await transport.aclose()
        await engine.dispose()


@celery_app.task(name="app.worker.tasks.explain_signals", ignore_result=True)
def explain_signals() -> int:
    """Write explanations for new BUY signals, within the spend cap. Changes no signal."""
    return asyncio.run(_explain_signals())


async def _backtest(
    symbol: str, timeframe: str, options: dict[str, str]
) -> list[dict[str, object]]:
    from decimal import Decimal

    from app.backtest.engine import BacktestConfig
    from app.backtest.runner import run_and_store
    from app.data.models import AssetClass

    settings = get_settings()
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    spec = InstrumentSpec(
        "binance", symbol, AssetClass.GOLD if symbol.startswith("PAXG") else AssetClass.CRYPTO
    )
    config = BacktestConfig(
        symbol=symbol,
        timeframe=timeframe,
        capital=Decimal(options.get("capital", "1000")),
        fee_pct=Decimal(options.get("fee_pct", "0.1")),
        slippage_bps=Decimal(options.get("slippage_bps", "5")),
        latency_candles=int(options.get("latency", "0")),
    )
    try:
        runs = await run_and_store(sessions, spec, config)  # never spends the locked period
        return [{"id": r.id, "segment": r.segment} for r in runs]
    finally:
        await engine.dispose()


@celery_app.task(name="app.worker.tasks.run_backtest")
def run_backtest_task(
    symbol: str, timeframe: str, options: dict[str, str] | None = None
) -> list[dict[str, object]]:
    """Tuning run and walk-forward for one instrument. Judging the locked out-of-sample period
    is deliberately not available here: it is a one-time decision made from the command line."""
    return asyncio.run(_backtest(symbol, timeframe, options or {}))


async def _send_alerts() -> dict[str, int]:
    settings = get_settings()
    if settings.telegram_bot_token is None or settings.telegram_chat_id is None:
        return {}  # off
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    sender = TelegramSender(settings.telegram_bot_token, settings.telegram_chat_id)
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        return await deliver_alerts(sessions, sender)
    finally:
        await sender.aclose()
        await engine.dispose()


# Its own task, so a Telegram problem can never delay or stop a trading job. Safe to run
# twice: each alert is claimed in the database before it is sent.
@celery_app.task(name="app.worker.tasks.send_alerts", ignore_result=True)
def send_alerts() -> dict[str, int]:
    """Send new alerts to Telegram. Does nothing without a token and chat ID."""
    return asyncio.run(_send_alerts())
