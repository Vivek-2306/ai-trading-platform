"""News storage against a real database."""

from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.data.models import NewsItem, NewsScore
from app.news.ingest import store_articles
from app.news.scoring import PROMPT_VERSION, unscored, visible_news
from app.news.sources import Article
from tests.integration.test_market_tables import T0, _migrate, _run

pytestmark = pytest.mark.integration


def test_a_known_article_is_never_rewritten(postgres_url: str) -> None:
    _migrate(postgres_url)
    first = Article("a", "https://news.example/dedup", "Original", "", None)
    again = Article("b", "https://www.news.example/dedup?utm_source=x", "Edited", "", None)

    async def work(session: AsyncSession) -> tuple[int, int, list[NewsItem]]:
        one = await store_articles(session, [first], T0)
        two = await store_articles(session, [again], T0 + timedelta(days=1))
        rows = (
            await session.execute(select(NewsItem).where(NewsItem.dedup_key == first.dedup_key))
        ).scalars()
        return one, two, list(rows)

    one, two, rows = _run(postgres_url, work)

    assert (one, two) == (1, 0)
    assert [(r.title, r.source, r.first_seen_at) for r in rows] == [("Original", "a", T0)]


def test_a_candle_only_sees_news_it_could_have_had(postgres_url: str) -> None:
    _migrate(postgres_url)
    close = T0 + timedelta(days=100)
    hour = timedelta(hours=1)
    # name: (first seen, scored, status, assets)
    cases = {
        "visible": (close - hour, close - hour, "ok", ["BTC", "ETH"]),
        "scored-after-close": (close - hour, close + hour, "ok", ["BTC"]),
        "seen-after-close": (close + hour, close + hour, "ok", ["BTC"]),
        "seen-at-close": (close, close - hour, "ok", ["BTC"]),
        "too-old": (close - 48 * hour, close - 47 * hour, "ok", ["BTC"]),
        "other-asset": (close - hour, close - hour, "ok", ["GOLD"]),
        "rejected": (close - hour, close - hour, "rejected", ["BTC"]),
    }

    async def work(session: AsyncSession) -> tuple[list[str], set[str]]:
        for name, (seen, scored, status, assets) in cases.items():
            article = Article("s", f"https://news.example/visible/{name}", name, "", None)
            await store_articles(session, [article], seen)
            item = (
                await session.execute(
                    select(NewsItem).where(NewsItem.dedup_key == article.dedup_key)
                )
            ).scalar_one()
            session.add(
                NewsScore(
                    news_id=item.id,
                    prompt_version=PROMPT_VERSION,
                    model="m",
                    status=status,
                    sentiment=Decimal("0.5"),
                    relevance=Decimal("0.5"),
                    assets=assets,
                    scored_at=scored,
                )
            )
        await session.commit()
        seen_titles = [n.title for n in await visible_news(session, "BTC", close, 24 * hour)]
        waiting = {i.title for i in await unscored(session, close + 2 * hour, limit=500)}
        return seen_titles, waiting

    titles, waiting = _run(postgres_url, work)

    assert titles == ["visible"]
    assert not waiting & set(cases)  # every one of them already has a score
