"""Removing old article text against a real database. The dates are far in the past, so the
cutoff can never reach rows that other tests store."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.data.models import (
    AssetClass,
    Instrument,
    NewsEmbedding,
    NewsItem,
    NewsScore,
    Signal,
    SignalExplanation,
)
from app.news import retention
from app.news.ingest import store_articles
from app.news.retention import remove_old_news_text
from app.news.scoring import PROMPT_VERSION
from app.news.sources import Article
from tests.integration.test_market_tables import _migrate, _risk

pytestmark = pytest.mark.integration

NOW = datetime(2001, 9, 1, tzinfo=UTC)
OLD = Article("rss:old.example", "https://old.example/a", "Old title", "Old summary", None)
EDGE = Article("rss:old.example", "https://old.example/edge", "Edge", "Edge summary", None)
NEW = Article("rss:old.example", "https://old.example/b", "New title", "New summary", None)


async def _item(session: AsyncSession, article: Article) -> NewsItem:
    statement = select(NewsItem).where(NewsItem.dedup_key == article.dedup_key)
    return (await session.execute(statement.execution_options(populate_existing=True))).scalar_one()


def test_old_text_and_every_copy_go_and_the_rest_stays(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _migrate(postgres_url)
    monkeypatch.setattr(retention, "BATCH", 1)  # more than one batch

    async def go() -> None:
        engine = create_async_engine(postgres_url)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        seen = {OLD: 200, EDGE: 180, NEW: 10}  # days before NOW
        try:
            async with sessions() as session:
                for article, days in seen.items():
                    await store_articles(session, [article], NOW - timedelta(days=days))
                    item = await _item(session, article)
                    session.add(
                        NewsScore(
                            news_id=item.id,
                            prompt_version=PROMPT_VERSION,
                            model="m",
                            status="ok",
                            sentiment=Decimal("0.5"),
                            relevance=Decimal("0.4"),
                            assets=["BTC"],
                            summary=f"AI summary of {article.title}",
                            scored_at=item.first_seen_at,
                        )
                    )
                    session.add(
                        NewsEmbedding(
                            news_id=item.id,
                            model="retention-m",  # other tests search model "m"
                            embedding=[1.0] * 1024,
                            created_at=item.first_seen_at,
                        )
                    )
                instrument = Instrument(
                    venue="retention-test", symbol="BTC/USDT", asset_class=AssetClass.CRYPTO.value
                )
                session.add(instrument)
                await session.flush()
                signal = Signal(
                    instrument_id=instrument.id,
                    timeframe="1d",
                    candle_ts=NOW - timedelta(days=200),
                    action="BUY",
                    confidence=Decimal("0.7"),
                    reasons=[],
                    inputs={},
                    rule_version="retention-test",
                    risk=_risk("BUY"),
                )
                session.add(signal)
                await session.flush()
                copies = [{"title": a.title, "url": a.url} for a in (NEW, OLD, EDGE)]
                session.add(
                    SignalExplanation(
                        signal_id=signal.id,
                        prompt_version="explain-v1",
                        model="m",
                        status="ok",
                        summary="What the rules saw.",
                        news=copies,
                        created_at=signal.candle_ts,
                    )
                )
                await session.commit()

            first = await remove_old_news_text(sessions, 180, now=NOW)
            second = await remove_old_news_text(sessions, 180, now=NOW)

            # Exactly 180 days old is not yet older than 180 days.
            assert (first, second) == (1, 0)
            async with sessions() as session:
                old = await _item(session, OLD)
                assert (old.title, old.summary, old.url) == ("", "", "")
                assert old.text_removed_at == NOW  # the second run changed nothing
                assert (old.source, old.first_seen_at) == (OLD.source, NOW - timedelta(days=200))
                assert old.published_at == old.first_seen_at
                for article in (EDGE, NEW):
                    kept = await _item(session, article)
                    assert (kept.title, kept.url, kept.text_removed_at) == (
                        article.title,
                        article.url,
                        None,
                    )

                score = (
                    await session.execute(select(NewsScore).where(NewsScore.news_id == old.id))
                ).scalar_one()
                assert (score.summary, score.sentiment, score.relevance, score.assets) == (
                    "",
                    Decimal("0.500"),
                    Decimal("0.400"),
                    ["BTC"],
                )
                summaries = await session.execute(
                    select(NewsScore.summary)
                    .join(NewsItem)
                    .where(NewsItem.dedup_key == NEW.dedup_key)
                )
                assert summaries.scalar_one() == "AI summary of New title"

                async def embeddings(news_id: int) -> int:
                    statement = select(func.count()).where(NewsEmbedding.news_id == news_id)
                    return int((await session.execute(statement)).scalar_one())

                assert await embeddings(old.id) == 0
                assert await embeddings((await _item(session, NEW)).id) == 1

                explanation = (
                    await session.execute(
                        select(SignalExplanation)
                        .join(Signal)
                        .where(Signal.rule_version == "retention-test")
                    )
                ).scalar_one()
                assert explanation.summary == "What the rules saw."
                assert explanation.news == [copies[0], copies[2]]  # order kept

                # The same article turning up again is still a known one.
                assert await store_articles(session, [OLD], NOW) == 0
                assert (await _item(session, OLD)).title == ""

            # Later the other two age out too; an explanation can end with no headlines.
            assert await remove_old_news_text(sessions, 180, now=NOW + timedelta(days=400)) >= 2
            async with sessions() as session:
                stored = await session.execute(
                    select(SignalExplanation.news)
                    .join(Signal)
                    .where(Signal.rule_version == "retention-test")
                )
                assert stored.scalar_one() == []

            async with sessions() as session:
                row = await _item(session, OLD)
                row.title = "back again"
                with pytest.raises(IntegrityError):
                    await session.commit()
        finally:
            await engine.dispose()

    asyncio.run(go())
