"""The AI spend ledger (one row per call, written before the call) and signal explanations."""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.data.base import Base


class AiCall(Base):
    __tablename__ = "ai_calls"
    __table_args__ = (CheckConstraint("cost_usd >= 0", name="cost_not_negative"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    purpose: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(64))
    # "reserved" (in flight, or the process died: its worst-case cost still counts),
    # "ok", "refused", "failed" (not billed) or "unknown" (may have been billed).
    status: Mapped[str] = mapped_column(String(16))
    # The worst case while reserved or unknown; the real cost once settled.
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6))
    input_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    output_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    cache_read_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    cache_write_tokens: Mapped[int] = mapped_column(Integer, server_default="0")
    # An exception type or stop reason. Never message text, which could hold request data.
    error: Mapped[str | None] = mapped_column(String(64))


class SignalExplanation(Base):
    """AI commentary on a BUY signal. Kept apart from the signal, which it cannot change."""

    __tablename__ = "signal_explanations"
    __table_args__ = (CheckConstraint("status IN ('ok', 'rejected')", name="status_known"),)

    # The primary key: one explanation per signal, ever.
    signal_id: Mapped[int] = mapped_column(
        ForeignKey("signals.id", ondelete="RESTRICT"), primary_key=True
    )
    prompt_version: Mapped[str] = mapped_column(String(32))
    model: Mapped[str] = mapped_column(String(64))
    # "rejected": the model declined or gave unusable output. Kept so it is not paid for again.
    status: Mapped[str] = mapped_column(String(8))
    summary: Mapped[str] = mapped_column(Text, server_default="")
    case_for: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    risks: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    # The articles the model was given: [{"title": ..., "url": ...}]
    news: Mapped[list[dict[str, str]]] = mapped_column(JSONB, server_default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
