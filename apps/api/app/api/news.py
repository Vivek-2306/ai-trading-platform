"""Stored news (read-only). All text comes from outside or from the AI: show it as plain text."""

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from app.core.database import SessionDep
from app.data.models import NewsItem, NewsScore
from app.news.feed import Cursor, kept_sources, read_page

router = APIRouter(prefix="/news", tags=["news"])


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
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    asset: Literal["BTC", "ETH", "GOLD"] | None = None,
    source: Annotated[str | None, Query(max_length=64, pattern=r"^[^\x00]*$")] = None,
    q: Annotated[str | None, Query(max_length=200, pattern=r"^[^\x00]*$")] = None,
    before: Annotated[str | None, Query(max_length=40)] = None,
) -> NewsPage:
    """Newest first, from the database. Filtering by asset shows rated articles only. News
    older than the retention period has no text any more and is not listed."""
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
    return NewsPage(
        items=[_out(item, score) for item, score in rows],
        next_cursor=next_cursor.encode() if next_cursor else None,
    )


@router.get("/sources", summary="List news sources")
async def list_sources(session: SessionDep) -> list[str]:
    """Sources that have news to show, for the source filter."""
    return await kept_sources(session)
