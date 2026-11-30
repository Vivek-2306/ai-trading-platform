"""Saved news first, then a fetch in the background.

Reading never waits for a news source. When the saved news is stale, a read asks the worker to
fetch. A gate in Redis lets one request through per gap, however many people are reading, so
readers cannot make the system hammer a source, including one that keeps failing.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from redis.asyncio import Redis
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.logging import get_logger
from app.data.models import NewsFetchState

logger = get_logger(__name__)

GATE_KEY = "news:refresh:queued_at"


async def record_fetch(
    sessions: async_sessionmaker[AsyncSession], sources: int, failed: list[str], at: datetime
) -> None:
    """Remember a finished fetch. It succeeded if at least one source answered."""
    if sources == 0:
        return
    statement = insert(NewsFetchState).values(
        id=1,
        last_attempt_at=at,
        last_success_at=at if len(failed) < sources else None,
        failed_sources=failed,
    )
    statement = statement.on_conflict_do_update(
        index_elements=["id"],
        set_={
            # greatest() ignores nulls and keeps the newer time if two fetches finish out
            # of order.
            "last_attempt_at": func.greatest(
                NewsFetchState.last_attempt_at, statement.excluded.last_attempt_at
            ),
            "last_success_at": func.greatest(
                NewsFetchState.last_success_at, statement.excluded.last_success_at
            ),
            "failed_sources": statement.excluded.failed_sources,
        },
    )
    async with sessions() as session:
        await session.execute(statement)
        await session.commit()


async def request_refresh(
    redis: Redis,
    settings: Settings,
    state: NewsFetchState | None,
    enqueue: Callable[[], None],
    now: datetime | None = None,
) -> bool:
    """Call `enqueue` if the saved news is stale and nobody has asked within the gap. True while
    a requested fetch has not finished. Never raises: a read must not fail because of this."""
    if not settings.news_rss_feeds and settings.finnhub_api_key is None:
        return False
    now = now or datetime.now(UTC)
    success = state.last_success_at if state else None
    if success and now - success < timedelta(minutes=settings.news_stale_minutes):
        return False
    try:
        gap = settings.news_refresh_min_gap_seconds
        if await redis.set(GATE_KEY, str(now.timestamp()), nx=True, ex=gap):
            enqueue()
            return True
        queued = await redis.get(GATE_KEY)
    except Exception as error:
        logger.warning("news_refresh_unavailable", error=type(error).__name__)
        return False
    if queued is None:
        return False
    return state is None or state.last_attempt_at.timestamp() < float(queued)
