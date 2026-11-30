"""Paper trading: simulated money only. Nothing here is ever sent to a broker or an exchange.

The history is append-only (the database refuses UPDATE, DELETE and TRUNCATE). A position is not
stored as a mutable row: it is an order with an `entry` fill and no `exit` fill yet. The one
change allowed to a test is ending it, once. See docs/PAPER_TRADING.md.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.data.base import Base

MONEY = Numeric(38, 18)


class PaperTest(Base):
    """One forward test: its frozen capital, limits, costs and strategy code."""

    __tablename__ = "paper_tests"
    __table_args__ = (
        CheckConstraint("capital > 0", name="capital_positive"),
        CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL)", name="end_is_complete"),
        # At most one test can be running.
        Index(
            "uq_paper_tests_one_active",
            text("(true)"),
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    capital: Mapped[Decimal] = mapped_column(MONEY)
    limits: Mapped[dict[str, str]] = mapped_column(JSONB)
    fee_pct: Mapped[Decimal] = mapped_column(Numeric(8, 4))
    slippage_bps: Mapped[Decimal] = mapped_column(Numeric(8, 4))
    rule_version: Mapped[str] = mapped_column(String(32))
    strategy_fingerprint: Mapped[str] = mapped_column(String(16))
    engine_fingerprint: Mapped[str] = mapped_column(String(16))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_reason: Mapped[str | None] = mapped_column(Text)


class PaperOrder(Base):
    """What the paper account decided about one BUY signal. At most one per signal, ever."""

    __tablename__ = "paper_orders"
    __table_args__ = (
        UniqueConstraint("signal_id", name="uq_paper_orders_signal_id"),
        # "accepted": waiting for (or holding) a fill. "missed": seen too late. "skipped": not
        # allowed to open (limits, series already open, settings differ).
        CheckConstraint("status IN ('accepted', 'missed', 'skipped')", name="status_known"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    test_id: Mapped[int] = mapped_column(
        ForeignKey("paper_tests.id", ondelete="RESTRICT"), index=True
    )
    signal_id: Mapped[int] = mapped_column(ForeignKey("signals.id", ondelete="RESTRICT"))
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id", ondelete="RESTRICT"))
    timeframe: Mapped[str] = mapped_column(String(4))
    status: Mapped[str] = mapped_column(String(8))
    reason: Mapped[str] = mapped_column(String(32), server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PaperFill(Base):
    """What happened to an accepted order: bought (`entry`), sold (`exit`) or never filled
    (`cancel`)."""

    __tablename__ = "paper_fills"
    __table_args__ = (
        CheckConstraint("kind IN ('entry', 'exit', 'cancel')", name="kind_known"),
        # COALESCE: a NULL must fail the check, not slip through it.
        CheckConstraint(
            "kind = 'cancel' OR COALESCE(price > 0 AND quantity > 0 AND fee >= 0, false)",
            name="fill_has_values",
        ),
        CheckConstraint(
            "kind <> 'entry' OR COALESCE(stop < price AND target > price, false)",
            name="entry_has_plan",
        ),
        CheckConstraint("kind <> 'exit' OR pnl IS NOT NULL", name="exit_has_pnl"),
        UniqueConstraint("order_id", "kind", name="uq_paper_fills_order_id"),
        # An order is either filled or cancelled, never both.
        Index(
            "uq_paper_fills_opening",
            "order_id",
            unique=True,
            postgresql_where=text("kind IN ('entry', 'cancel')"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("paper_orders.id", ondelete="RESTRICT"), index=True
    )
    kind: Mapped[str] = mapped_column(String(8))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # market time of the fill
    price: Mapped[Decimal | None] = mapped_column(MONEY)  # after slippage
    quantity: Mapped[Decimal | None] = mapped_column(MONEY)
    fee: Mapped[Decimal | None] = mapped_column(MONEY)
    stop: Mapped[Decimal | None] = mapped_column(MONEY)
    target: Mapped[Decimal | None] = mapped_column(MONEY)
    pnl: Mapped[Decimal | None] = mapped_column(MONEY)  # exit only: net of both fees
    # "stop", "target", "signal" for an exit; why it was cancelled for a cancel.
    reason: Mapped[str] = mapped_column(String(32), server_default="")
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class PaperVerdict(Base):
    """The one verdict of a test against its fixed pass rules. Written once, never changed."""

    __tablename__ = "paper_verdicts"
    __table_args__ = (CheckConstraint("status IN ('pass', 'fail')", name="status_known"),)

    test_id: Mapped[int] = mapped_column(
        ForeignKey("paper_tests.id", ondelete="RESTRICT"), primary_key=True
    )
    # The moment the minimums were first met: only what was known then was used.
    decided_as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(8))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
