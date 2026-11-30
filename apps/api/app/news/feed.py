"""Reading stored news for people: newest first, a page at a time. Reads the database only; it
never contacts a news source or the AI."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, and_, func, literal_column, select, tuple_, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.data.models import NewsItem, NewsScore
from app.news.scoring import PROMPT_VERSION

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)


@dataclass(frozen=True, slots=True)
class Cursor:
    """Where a page ended. The ID settles articles published at the same moment."""

    published_at: datetime
    news_id: int

    def encode(self) -> str:
        return f"{(self.published_at - _EPOCH) // _MICROSECOND}.{self.news_id}"

    @classmethod
    def decode(cls, value: str) -> "Cursor":
        """Raises ValueError for anything this code did not write."""
        micros, _, news_id = value.partition(".")
        if not (micros.isascii() and micros.isdigit() and news_id.isascii() and news_id.isdigit()):
            raise ValueError("not a cursor")
        if int(news_id) >= 2**63:
            raise ValueError("not a cursor")
        try:
            return cls(_EPOCH + int(micros) * _MICROSECOND, int(news_id))
        except OverflowError:
            raise ValueError("not a cursor") from None


def _matches(words: str) -> ColumnElement[bool]:
    """In the title or publisher's text, or in the AI summary. Two index lookups joined by a
    union: one OR across both tables could use neither index."""
    # Accepts anything a person types (quotes, "or", -word) without a syntax error.
    query = func.websearch_to_tsquery(literal_column("'english'::regconfig"), words)
    in_article = select(NewsItem.id).where(NewsItem.search.bool_op("@@")(query))
    in_summary = select(NewsScore.news_id).where(
        NewsScore.search.bool_op("@@")(query),
        NewsScore.prompt_version == PROMPT_VERSION,
        NewsScore.status == "ok",
    )
    return NewsItem.id.in_(union(in_article, in_summary))


async def read_page(
    session: AsyncSession,
    *,
    limit: int,
    asset: str | None = None,
    source: str | None = None,
    words: str | None = None,
    before: Cursor | None = None,
) -> tuple[list[tuple[NewsItem, NewsScore | None]], Cursor | None]:
    """One page and where the next one starts (None on the last page). Filtering by asset
    leaves out unrated articles: nothing says what they are about."""
    rated = and_(
        NewsScore.news_id == NewsItem.id,
        NewsScore.prompt_version == PROMPT_VERSION,
        NewsScore.status == "ok",
    )
    statement = (
        select(NewsItem, NewsScore)
        .outerjoin(NewsScore, rated)
        .where(NewsItem.text_removed_at.is_(None))
        .order_by(NewsItem.published_at.desc(), NewsItem.id.desc())
        .limit(limit + 1)  # one extra shows whether there is more
    )
    if asset:
        statement = statement.where(NewsScore.assets.contains([asset]))
    if source:
        statement = statement.where(NewsItem.source == source)
    if words:
        statement = statement.where(_matches(words))
    if before:
        statement = statement.where(
            tuple_(NewsItem.published_at, NewsItem.id) < tuple_(before.published_at, before.news_id)
        )
    rows: list[tuple[NewsItem, NewsScore | None]] = [
        (item, score) for item, score in (await session.execute(statement)).all()
    ]
    if len(rows) <= limit:
        return rows, None
    last = rows[limit - 1][0]
    return rows[:limit], Cursor(last.published_at, last.id)


async def kept_sources(session: AsyncSession) -> list[str]:
    """Sources that still have readable news."""
    rows = await session.execute(
        select(NewsItem.source)
        .where(NewsItem.text_removed_at.is_(None))
        .distinct()
        .order_by(NewsItem.source)
    )
    return list(rows.scalars())
