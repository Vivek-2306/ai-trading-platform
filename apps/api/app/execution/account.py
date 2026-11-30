"""Starting, reading and ending a paper test.

A test freezes the capital, the risk limits, the costs and a fingerprint of the strategy code
(docs/PAPER_TRADING.md). While the running settings differ from the frozen ones, no new paper
trade opens.
"""

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.backtest.identity import strategy_fingerprint
from app.core.logging import get_logger
from app.data.models import PaperTest
from app.risk.limits import RiskLimits
from app.signals.rules import RULE_VERSION

logger = get_logger(__name__)

# The same costs as the swing backtests. Fixed for every paper test.
FEE_PCT = Decimal("0.1")  # per fill, percent of notional
SLIPPAGE_BPS = Decimal("5")  # on market fills, against us


class PaperError(Exception):
    """The request does not fit the state of the paper account."""


def limits_record(limits: RiskLimits) -> dict[str, str]:
    return {name: str(value) for name, value in limits.model_dump(exclude={"admin_token"}).items()}


def differences(test: PaperTest, limits: RiskLimits) -> list[str]:
    """What no longer matches the frozen test (names only). Empty means it may open trades."""
    changed = [
        name
        for name, value in limits_record(limits).items()
        if name not in test.limits or Decimal(test.limits[name]) != Decimal(value)
    ]
    if test.rule_version != RULE_VERSION:
        changed.append("rule_version")
    if test.strategy_fingerprint != strategy_fingerprint():
        changed.append("strategy_code")
    if test.fee_pct != FEE_PCT or test.slippage_bps != SLIPPAGE_BPS:
        changed.append("costs")
    return changed


async def active_test(session: AsyncSession) -> PaperTest | None:
    return (
        await session.execute(select(PaperTest).where(PaperTest.ended_at.is_(None)))
    ).scalar_one_or_none()


async def start_test(
    session: AsyncSession, limits: RiskLimits, *, now: datetime | None = None
) -> PaperTest:
    if await active_test(session) is not None:
        raise PaperError("a paper test is already running; end it before starting another")
    test = PaperTest(
        started_at=now or datetime.now(UTC),
        capital=limits.capital,
        limits=limits_record(limits),
        fee_pct=FEE_PCT,
        slippage_bps=SLIPPAGE_BPS,
        rule_version=RULE_VERSION,
        strategy_fingerprint=strategy_fingerprint(),
    )
    session.add(test)
    try:
        await session.commit()
    except IntegrityError as error:  # another start got there first
        await session.rollback()
        raise PaperError("a paper test is already running") from error
    logger.info("paper_test_started", test_id=test.id)
    return test


async def end_test(session: AsyncSession, reason: str, *, now: datetime | None = None) -> PaperTest:
    reason = reason.strip()
    if len(reason) < 3:
        raise PaperError("a reason (at least 3 characters) is required")
    test = await active_test(session)
    if test is None:
        raise PaperError("no paper test is running")
    test.ended_at = now or datetime.now(UTC)
    test.end_reason = reason[:500]
    await session.commit()
    logger.warning("paper_test_ended", test_id=test.id, reason=test.end_reason)
    return test
