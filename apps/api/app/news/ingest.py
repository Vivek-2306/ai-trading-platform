"""Fetch every source and store new articles. One broken source never stops the others."""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.data.models import NewsItem
from app.news.sources import USER_AGENT, Article, NewsSource

logger = get_logger(__name__)

SOURCE_DEADLINE_SECONDS = 60


@dataclass(slots=True)
class IngestResult:
    stored: dict[str, int] = field(default_factory=dict)  # new articles per source
    failed: list[str] = field(default_factory=list)


def to_rows(articles: Sequence[Article], seen_at: datetime) -> list[dict[str, object]]:
    """Database rows, one per distinct link. A missing or future publish time becomes the
    time we saw the article."""
    rows: dict[str, dict[str, object]] = {}
    for a in articles:
        published = a.published_at if a.published_at and a.published_at <= seen_at else seen_at
        rows.setdefault(
            a.dedup_key,
            {
                "dedup_key": a.dedup_key,
                "source": a.source,
                "url": a.url,
                "title": a.title,
                "summary": a.summary,
                "published_at": published,
                "first_seen_at": seen_at,
            },
        )
    return list(rows.values())


async def store_articles(
    session: AsyncSession, articles: Sequence[Article], seen_at: datetime
) -> int:
    """Insert unseen articles. Known ones are left untouched. Returns how many were new."""
    rows = to_rows(articles, seen_at)
    if not rows:
        return 0
    statement = (
        insert(NewsItem)
        .values(rows)
        .on_conflict_do_nothing(index_elements=["dedup_key"])
        .returning(NewsItem.id)
    )
    new = len((await session.execute(statement)).all())
    await session.commit()
    return new


async def ingest(
    sessions: async_sessionmaker[AsyncSession],
    sources: Sequence[NewsSource],
    client: httpx.AsyncClient | None = None,
) -> IngestResult:
    result = IngestResult()
    own = client is None
    http = client or httpx.AsyncClient(headers={"User-Agent": USER_AGENT})
    try:
        for source in sources:
            try:
                # An overall deadline: the per-read timeout alone lets a server drip bytes.
                async with asyncio.timeout(SOURCE_DEADLINE_SECONDS):
                    articles = await source.fetch(http)
                async with sessions() as session:
                    # Stamped after the fetch: the article was not available to us earlier.
                    new = await store_articles(session, articles, datetime.now(UTC))
            except Exception as error:
                # Only our own errors are known to be free of URLs and keys.
                logger.warning("news_source_failed", source=source.name, error=type(error).__name__)
                result.failed.append(source.name)
                continue
            result.stored[source.name] = new
            logger.info("news_ingested", source=source.name, fetched=len(articles), new=new)
    finally:
        if own:
            await http.aclose()
    return result
