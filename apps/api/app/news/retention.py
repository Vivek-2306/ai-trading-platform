"""Remove the text of old news. This cannot be undone.

What goes: the title, the publisher's summary, the link, the AI's summary, the embeddings and
the headline copies saved with signal explanations. What stays: the row, its dates and source,
the ratings and assets, and `dedup_key`, so the article is never stored again. The age counts
from when this system first saw the article. Database backups still hold what they held.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.data.models import NewsEmbedding, NewsItem, NewsScore

logger = get_logger(__name__)

BATCH = 500

# The copies hold no article ID, so they are matched by link, and this must run in the same
# transaction that empties the link.
_FORGET_COPIES = text(
    """
    UPDATE signal_explanations SET news = COALESCE(
        (SELECT jsonb_agg(entry ORDER BY position)
           FROM jsonb_array_elements(news) WITH ORDINALITY AS copies(entry, position)
          WHERE NOT (entry ->> 'url' = ANY(:urls))),
        '[]'::jsonb)
    WHERE EXISTS (
        SELECT 1 FROM jsonb_array_elements(news) AS entry WHERE entry ->> 'url' = ANY(:urls))
    """
)


async def _remove_batch(session: AsyncSession, cutoff: datetime, now: datetime) -> int:
    rows = (
        await session.execute(
            select(NewsItem.id, NewsItem.url)
            .where(NewsItem.first_seen_at < cutoff, NewsItem.text_removed_at.is_(None))
            .order_by(NewsItem.first_seen_at, NewsItem.id)
            .limit(BATCH)
            .with_for_update(skip_locked=True)  # a second run takes other rows
        )
    ).all()
    if not rows:
        return 0
    ids = [row.id for row in rows]
    await session.execute(_FORGET_COPIES, {"urls": [row.url for row in rows]})
    await session.execute(delete(NewsEmbedding).where(NewsEmbedding.news_id.in_(ids)))
    await session.execute(update(NewsScore).where(NewsScore.news_id.in_(ids)).values(summary=""))
    await session.execute(
        update(NewsItem)
        .where(NewsItem.id.in_(ids))
        .values(title="", summary="", url="", text_removed_at=now)
    )
    await session.commit()
    return len(ids)


async def remove_old_news_text(
    sessions: async_sessionmaker[AsyncSession], days: int, now: datetime | None = None
) -> int:
    """Empty articles first seen more than `days` ago. Returns how many. 0 keeps everything."""
    if days <= 0:
        return 0
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(days=days)
    removed = 0
    while True:
        async with sessions() as session:
            done = await _remove_batch(session, cutoff, now)
        removed += done
        if done < BATCH:
            break
    logger.info("news_text_removed", days=days, removed=removed)
    return removed
