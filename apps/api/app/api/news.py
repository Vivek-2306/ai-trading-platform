"""Stored news (read-only). All text comes from outside or from the AI: show it as plain text."""

from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel

from app.api.deps import SettingsDep
from app.core.database import SessionDep
from app.core.logging import get_logger
from app.core.redis import RedisDep
from app.data.models import NewsFetchState, NewsItem, NewsScore
from app.news.feed import Cursor, kept_sources, read_page
from app.news.refresh import request_refresh
from app.worker.celery_app import celery_app

logger = get_logger(__name__)

router = APIRouter(prefix="/news", tags=["news"])


def send_fetch_task(expires_seconds: int) -> None:
    """Ask the worker to fetch. Runs after the response is sent, so the reader never waits."""
    try:
        # It expires: after a worker outage, a pile of old requests must not all run.
        celery_app.send_task("app.worker.tasks.fetch_news", expires=expires_seconds, retry=False)
    except Exception as error:
        logger.warning("news_refresh_not_queued", error=type(error).__name__)


def fetch_sender() -> Callable[[int], None]:
    return send_fetch_task


FetchSender = Annotated[Callable[[int], None], Depends(fetch_sender)]


class RatingOut(BaseModel):
    """The AI's reading of an article. An opinion, not a signal."""

    sentiment: float  # -1 (bad for prices) to 1 (good)
    relevance: float  # 0 to 1
    assets: list[str]


class NewsOut(BaseModel):
    id: int
    source: str
    title: str
    url: str
    # The short text to show under the title, and who wrote it.
    text: str
    text_by: Literal["ai", "publisher", "none"]
    published_at: datetime
    first_seen_at: datetime
    rating: RatingOut | None  # null until rated


class NewsPage(BaseModel):
    items: list[NewsOut]
    next_cursor: str | None  # pass as `before` for the next page; null on the last one
    updated_at: datetime | None  # when a news source last answered; null if never
    refreshing: bool  # a fetch has been asked for and has not finished: read again shortly


def _out(item: NewsItem, score: NewsScore | None) -> NewsOut:
    ai = score.summary if score else ""
    return NewsOut(
        id=item.id,
        source=item.source,
        title=item.title,
        url=item.url,
        text=ai or item.summary,
        text_by="ai" if ai else "publisher" if item.summary else "none",
        published_at=item.published_at,
        first_seen_at=item.first_seen_at,
        rating=RatingOut(
            sentiment=float(score.sentiment or 0),
            relevance=float(score.relevance or 0),
            assets=list(score.assets),
        )
        if score
        else None,
    )


@router.get("", summary="List news", responses={422: {"description": "Invalid filter or page"}})
async def list_news(
    session: SessionDep,
    redis: RedisDep,
    settings: SettingsDep,
    background: BackgroundTasks,
    send: FetchSender,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    asset: Literal["BTC", "ETH", "GOLD"] | None = None,
    source: Annotated[str | None, Query(max_length=64, pattern=r"^[^\x00]*$")] = None,
    q: Annotated[str | None, Query(max_length=200, pattern=r"^[^\x00]*$")] = None,
    before: Annotated[str | None, Query(max_length=40)] = None,
) -> NewsPage:
    """Newest first, from the database: this never waits for a news source. If the saved news
    is stale, a background fetch is requested. Filtering by asset shows rated articles only.
    News older than the retention period has no text any more and is not listed."""
    try:
        cursor = Cursor.decode(before) if before else None
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid page marker.") from None
    rows, next_cursor = await read_page(
        session,
        limit=limit,
        asset=asset,
        source=source or None,
        words=(q or "").strip() or None,
        before=cursor,
    )
    state = await session.get(NewsFetchState, 1)
    gap = settings.news_refresh_min_gap_seconds
    refreshing = await request_refresh(
        redis, settings, state, lambda: background.add_task(send, gap)
    )
    return NewsPage(
        items=[_out(item, score) for item, score in rows],
        next_cursor=next_cursor.encode() if next_cursor else None,
        updated_at=state.last_success_at if state else None,
        refreshing=refreshing,
    )


@router.get("/sources", summary="List news sources")
async def list_sources(session: SessionDep) -> list[str]:
    """Sources that have news to show, for the source filter."""
    return await kept_sources(session)
