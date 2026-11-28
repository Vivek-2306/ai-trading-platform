"""News storage against a real database."""

from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.data.models import NewsItem
from app.news.ingest import store_articles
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
