"""News items from free sources. All text here comes from outside: treat it as untrusted data."""

from datetime import datetime

from sqlalchemy import BigInteger, DateTime, String, Text, UniqueConstraint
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
