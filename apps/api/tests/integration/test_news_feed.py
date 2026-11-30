"""Reading news from a real database. Uses its own database, so other tests' articles never
appear in a page."""

import asyncio
import statistics
import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.data.models import NewsFetchState, NewsItem, NewsScore
from app.news.feed import Cursor, kept_sources, read_page
from app.news.refresh import record_fetch
from app.news.scoring import PROMPT_VERSION
from tests.integration.test_market_tables import _migrate, _run

pytestmark = pytest.mark.integration

T = datetime(2026, 6, 1, tzinfo=UTC)
# A page must come back within this, measured as the median of several reads.
TIME_LIMIT_SECONDS = 0.25
STORED = 50_000


def _database(server_url: str, name: str) -> str:
    async def create() -> None:
        engine = create_async_engine(server_url, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as connection:
                await connection.execute(text(f"DROP DATABASE IF EXISTS {name}"))
                await connection.execute(text(f"CREATE DATABASE {name}"))
        finally:
            await engine.dispose()

    asyncio.run(create())
    url = make_url(server_url).set(database=name).render_as_string(hide_password=False)
    _migrate(url)
    return url


@pytest.fixture(scope="module")
def feed_url(postgres_url: str) -> Iterator[str]:
    yield _database(postgres_url, "news_feed")


def _add(
    session: AsyncSession,
    key: str,
    hours: int,
    *,
    title: str,
    source: str = "rss:a.example",
    summary: str = "",
    removed: bool = False,
) -> NewsItem:
    at = T + timedelta(hours=hours)
    item = NewsItem(
        dedup_key=key,
        source=source,
        url="" if removed else f"https://a.example/{key}",
        title="" if removed else title,
        summary="" if removed else summary,
        published_at=at,
        first_seen_at=at,
        text_removed_at=at if removed else None,
    )
    session.add(item)
    return item


def _rate(
    item: NewsItem,
    assets: list[str],
    *,
    summary: str = "",
    status: str = "ok",
    version: str = PROMPT_VERSION,
) -> NewsScore:
    return NewsScore(
        news_id=item.id,
        prompt_version=version,
        model="m",
        status=status,
        sentiment=Decimal("0.2"),
        relevance=Decimal("0.6"),
        assets=assets,
        summary=summary,
        scored_at=item.first_seen_at,
    )


def test_newest_first_filters_search_and_paging(feed_url: str) -> None:
    async def work(session: AsyncSession) -> None:
        ether = _add(session, "ether", 1, title="Ether upgrade", summary="Validators vote")
        gold = _add(session, "gold", 2, title="Metals", source="finnhub")
        tie_one = _add(session, "tie1", 3, title="Same moment one")
        tie_two = _add(session, "tie2", 3, title="Same moment two")
        _add(session, "plain", 4, title="Exchange outage")
        _add(session, "gone", 5, title="", removed=True)
        await session.flush()
        session.add_all(
            [
                _rate(ether, ["ETH", "BTC"]),
                _rate(gold, ["GOLD"], summary="Bullion rallied on central bank buying."),
                _rate(tie_one, ["BTC"], status="rejected", summary="zebra"),
                _rate(tie_two, ["BTC"], version="news-v0", summary="zebra"),
            ]
        )
        await session.commit()

        async def titles(**filters: Any) -> list[str]:
            rows, _ = await read_page(session, limit=50, **filters)
            return [item.title for item, _ in rows]

        assert await titles() == [
            "Exchange outage",
            "Same moment two",
            "Same moment one",
            "Metals",
            "Ether upgrade",
        ]
        # Unrated, rejected and old-version ratings say nothing about assets.
        assert await titles(asset="BTC") == ["Ether upgrade"]
        assert await titles(asset="GOLD") == ["Metals"]
        assert await titles(source="finnhub") == ["Metals"]
        assert await titles(words="validator") == ["Ether upgrade"]  # publisher text, stemmed
        assert await titles(words="upgrades") == ["Ether upgrade"]  # title, stemmed
        assert await titles(words="bullion") == ["Metals"]  # AI summary
        assert await titles(words="zebra") == []  # not from rejected or old-version ratings
        assert await titles(words="bullion", asset="ETH") == []
        assert await titles(words='"central bank" -outage') == ["Metals"]
        for odd in ("'; DROP TABLE news_items; --", "((", "&|!", "the", "☃"):
            assert await titles(words=odd) == []

        seen: list[str] = []
        before: Cursor | None = None
        for _ in range(10):
            rows, before = await read_page(session, limit=2, before=before)
            seen += [item.title for item, _ in rows]
            if before is None:
                break
        assert seen == await titles()  # no article twice or missed, ties included
        rows, more = await read_page(session, limit=5)
        assert (len(rows), more) == (5, None)  # a full last page has no next one

        assert await kept_sources(session) == ["finnhub", "rss:a.example"]

    _run(feed_url, work)


# One row every five minutes for about six months, every other one rated.
FILL = f"""
INSERT INTO news_items (dedup_key, source, url, title, summary, published_at, first_seen_at)
SELECT 'perf-' || n,
       (ARRAY['rss:a.example','rss:b.example','rss:c.example','finnhub'])[1 + n % 4],
       'https://perf.example/' || n,
       'Bitcoin market report ' || n || CASE WHEN n % 1000 = 0 THEN ' halving' ELSE '' END,
       repeat('Prices moved while traders watched the market closely. ', 6),
       timestamptz '2026-01-01' + n * interval '5 minutes',
       timestamptz '2026-01-01' + n * interval '5 minutes'
FROM generate_series(1, {STORED}) AS n
"""
RATE = f"""
INSERT INTO news_scores
    (news_id, prompt_version, model, status, sentiment, relevance, assets, summary, scored_at)
SELECT id, '{PROMPT_VERSION}', 'm', 'ok', 0.1, 0.5,
       CASE WHEN id % 500 = 0 THEN '["GOLD"]' ELSE '["BTC"]' END::jsonb,
       'A short summary of the market report.', first_seen_at
FROM news_items WHERE id % 2 = 0
"""


def test_a_page_over_50000_articles_uses_indexes_and_is_quick(postgres_url: str) -> None:
    url = _database(postgres_url, "news_speed")

    async def go() -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as connection:
                await connection.execute(text(FILL))
                await connection.execute(text(RATE))
            async with engine.connect() as connection:
                auto = await connection.execution_options(isolation_level="AUTOCOMMIT")
                await auto.execute(text("VACUUM ANALYZE news_items"))
                await auto.execute(text("VACUUM ANALYZE news_scores"))

            statements: list[tuple[str, Any]] = []

            def record(*args: Any) -> None:
                statements.append((args[2], args[3]))

            async with AsyncSession(engine, expire_on_commit=False) as session:
                middle = Cursor(datetime(2026, 3, 1, tzinfo=UTC), 1)
                reads: dict[str, Callable[[], Awaitable[Any]]] = {
                    "newest": lambda: read_page(session, limit=50),
                    "later page": lambda: read_page(session, limit=50, before=middle),
                    "source": lambda: read_page(session, limit=50, source="finnhub"),
                    "asset": lambda: read_page(session, limit=50, asset="BTC"),
                    "rare asset": lambda: read_page(session, limit=50, asset="GOLD"),
                    "rare word": lambda: read_page(session, limit=50, words="halving"),
                    "common word": lambda: read_page(session, limit=50, words="bitcoin"),
                    "no match": lambda: read_page(session, limit=50, words="nonexistentword"),
                }
                slow: dict[str, float] = {}
                for name, read in reads.items():
                    took = []
                    for _ in range(5):
                        started = time.perf_counter()
                        await read()
                        took.append(time.perf_counter() - started)
                    median = statistics.median(took)
                    print(f"{name}: {median * 1000:.1f} ms")  # noqa: T201 (shown with -s)
                    if median > TIME_LIMIT_SECONDS:
                        slow[name] = median
                assert slow == {}

                # The ordinary pages and a selective search must not read the whole table.
                for name in ("newest", "later page", "source", "rare word", "no match"):
                    statements.clear()
                    event.listen(engine.sync_engine, "before_cursor_execute", record)
                    await reads[name]()
                    event.remove(engine.sync_engine, "before_cursor_execute", record)
                    sql, parameters = statements[-1]
                    connection = await session.connection()
                    plan = await connection.exec_driver_sql("EXPLAIN " + sql, parameters)
                    lines = "\n".join(row[0] for row in plan)
                    assert "Seq Scan on news_items" not in lines, f"{name}:\n{lines}"
        finally:
            await engine.dispose()

    asyncio.run(go())


def test_a_fetch_is_remembered_and_a_failed_one_keeps_the_last_success(
    postgres_url: str,
) -> None:
    url = _database(postgres_url, "news_state")

    async def go() -> None:
        engine = create_async_engine(url)
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def state() -> NewsFetchState | None:
            async with sessions() as session:
                return await session.get(NewsFetchState, 1)

        def seen(row: NewsFetchState | None) -> tuple[datetime, datetime | None, list[str]]:
            assert row is not None
            return row.last_attempt_at, row.last_success_at, row.failed_sources

        try:
            await record_fetch(sessions, 0, [], T)
            assert await state() is None  # no sources: nothing was tried
            await record_fetch(sessions, 2, ["a", "b"], T)
            assert seen(await state()) == (T, None, ["a", "b"])
            later = T + timedelta(minutes=5)
            await record_fetch(sessions, 2, ["a"], later)
            assert seen(await state()) == (later, later, ["a"])
            failed = later + timedelta(minutes=5)
            await record_fetch(sessions, 2, ["a", "b"], failed)
            assert seen(await state()) == (failed, later, ["a", "b"])
            await record_fetch(sessions, 2, [], T)  # an older fetch finishing late
            assert seen(await state()) == (failed, later, [])
        finally:
            await engine.dispose()

    asyncio.run(go())
