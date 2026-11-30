"""Optional: embeddings of articles, to look up similar past news. Off without a Voyage key
and the `ai` dependency group. Calls count against the same spend cap as other AI calls."""

import importlib
import importlib.util
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from sqlalchemy import exists, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.ledger import BudgetExceededError, Ledger, Limits
from app.ai.pricing import Usage, cost, worst_case_cost
from app.core.logging import get_logger
from app.data.models import NewsEmbedding, NewsItem
from app.data.models.news import EMBEDDING_DIMENSIONS

logger = get_logger(__name__)

MAX_AGE = timedelta(hours=24)
BATCH = 64
PURPOSE = "embedding"


class Embedder(Protocol):
    model: str

    async def embed(self, texts: list[str]) -> tuple[list[list[float]], int]:
        """One vector per text, and the number of tokens billed."""
        ...


class VoyageEmbedder:
    def __init__(self, api_key: str, model: str) -> None:
        # Imported by name: the `ai` group is optional and absent from CI and the image.
        voyageai: Any = importlib.import_module("voyageai")
        self.model = model
        self._client: Any = voyageai.AsyncClient(api_key=api_key, max_retries=0, timeout=60)

    async def embed(self, texts: list[str]) -> tuple[list[list[float]], int]:
        result = await self._client.embed(
            texts,
            model=self.model,
            input_type="document",
            output_dimension=EMBEDDING_DIMENSIONS,
        )
        return result.embeddings, result.total_tokens


def voyage_available() -> bool:
    return importlib.util.find_spec("voyageai") is not None


def text_of(item: NewsItem) -> str:
    return f"{item.title}\n{item.summary}".strip()


async def unembedded(
    session: AsyncSession, model: str, now: datetime, limit: int = BATCH
) -> list[NewsItem]:
    done = exists().where(NewsEmbedding.news_id == NewsItem.id, NewsEmbedding.model == model)
    rows = await session.execute(
        select(NewsItem)
        .where(NewsItem.first_seen_at >= now - MAX_AGE, NewsItem.text_removed_at.is_(None), ~done)
        .order_by(NewsItem.first_seen_at.desc(), NewsItem.id.desc())
        .limit(limit)
    )
    return list(rows.scalars())


async def embed_batch(
    embedder: Embedder,
    ledger: Ledger,
    limits: Limits,
    texts: list[str],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> list[list[float]] | None:
    """Vectors for `texts` within the spend cap, or None (refused or failed)."""
    tokens = sum(len(t.encode()) for t in texts)  # an upper bound
    worst = worst_case_cost(embedder.model, tokens, 0)
    try:
        call_id = await ledger.reserve(PURPOSE, embedder.model, worst, limits, clock())
    except BudgetExceededError as error:
        logger.info("embedding_skipped", reason=error.limit)
        return None
    try:
        vectors, billed = await embedder.embed(texts)
    except Exception as error:
        # It is not known whether this was billed, so the worst case stays counted.
        await ledger.settle(call_id, "unknown", worst, [], type(error).__name__)
        logger.warning("embedding_failed", error=type(error).__name__)
        return None
    usage = Usage(embedder.model, input_tokens=billed)
    await ledger.settle(call_id, "ok", cost(usage), [usage], None)
    if len(vectors) != len(texts) or any(len(v) != EMBEDDING_DIMENSIONS for v in vectors):
        logger.warning("embedding_failed", error="unexpected shape")
        return None
    return vectors


async def embed_items(
    sessions: async_sessionmaker[AsyncSession],
    embedder: Embedder,
    ledger: Ledger,
    limits: Limits,
    items: Sequence[NewsItem],
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    if not items:
        return 0
    vectors = await embed_batch(embedder, ledger, limits, [text_of(i) for i in items], clock)
    if vectors is None:
        return 0
    created = clock()
    async with sessions() as session:
        await session.execute(
            insert(NewsEmbedding)
            .values(
                [
                    {
                        "news_id": item.id,
                        "model": embedder.model,
                        "embedding": vector,
                        "created_at": created,
                    }
                    for item, vector in zip(items, vectors, strict=True)
                ]
            )
            .on_conflict_do_nothing()
        )
        await session.commit()
    return len(items)


@dataclass(frozen=True, slots=True)
class SimilarNews:
    news_id: int
    title: str
    url: str
    first_seen_at: datetime
    distance: Decimal  # cosine distance: 0 is the same direction


async def similar_past_news(
    session: AsyncSession, news_id: int, model: str, as_of: datetime, limit: int = 5
) -> list[SimilarNews]:
    """Articles closest to `news_id` that were already seen and embedded before `as_of`."""
    target = (
        await session.execute(
            select(NewsEmbedding.embedding).where(
                NewsEmbedding.news_id == news_id, NewsEmbedding.model == model
            )
        )
    ).scalar_one_or_none()
    if target is None:
        return []
    distance = NewsEmbedding.embedding.cosine_distance(target).label("distance")
    rows = await session.execute(
        select(NewsItem, distance)
        .join(NewsEmbedding, NewsEmbedding.news_id == NewsItem.id)
        .where(
            NewsEmbedding.model == model,
            NewsItem.id != news_id,
            NewsItem.first_seen_at < as_of,
            NewsEmbedding.created_at < as_of,
        )
        .order_by(distance, NewsItem.id)
        .limit(limit)
    )
    return [
        SimilarNews(i.id, i.title, i.url, i.first_seen_at, Decimal(str(round(float(d), 6))))
        for i, d in rows.all()
    ]
