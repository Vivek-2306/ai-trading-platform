"""News items from free sources. All text here comes from outside: treat it as untrusted data."""

from datetime import datetime
from decimal import Decimal

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.data.base import Base


class NewsItem(Base):
    """One article. Inserted once and never rewritten, so `first_seen_at` stays honest."""

    __tablename__ = "news_items"
    __table_args__ = (UniqueConstraint("dedup_key", name="uq_news_items_dedup_key"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # SHA-256 of the normalised link: the same article from two sources is stored once.
    dedup_key: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(64))  # "rss:coindesk.com", "finnhub"
    url: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text, server_default="")
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    # When this system first had the article. Anything that must not look ahead filters on this,
    # never on published_at (publishers backdate and edit).
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class NewsScore(Base):
    """The AI's reading of one article, once per prompt version."""

    __tablename__ = "news_scores"
    __table_args__ = (
        UniqueConstraint("news_id", "prompt_version", name="uq_news_scores_news_id"),
        CheckConstraint("status IN ('ok', 'rejected')", name="status_known"),
        CheckConstraint(
            "status <> 'ok' OR (sentiment IS NOT NULL AND relevance IS NOT NULL)",
            name="ok_has_values",
        ),
        CheckConstraint("sentiment BETWEEN -1 AND 1", name="sentiment_in_range"),
        CheckConstraint("relevance BETWEEN 0 AND 1", name="relevance_in_range"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    news_id: Mapped[int] = mapped_column(ForeignKey("news_items.id", ondelete="CASCADE"))
    prompt_version: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(64))
    # "rejected": the model declined or gave unusable output. Kept so it is not paid for again.
    status: Mapped[str] = mapped_column(String(8))
    sentiment: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))  # -1 bad to +1 good
    relevance: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))  # 0 to 1
    assets: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")  # BTC, ETH, GOLD
    scored_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


EMBEDDING_DIMENSIONS = 1024


class NewsEmbedding(Base):
    """A vector for "have we seen news like this before?". Context only."""

    __tablename__ = "news_embeddings"

    news_id: Mapped[int] = mapped_column(
        ForeignKey("news_items.id", ondelete="CASCADE"), primary_key=True
    )
    # Vectors from different models cannot be compared.
    model: Mapped[str] = mapped_column(String(64), primary_key=True)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
