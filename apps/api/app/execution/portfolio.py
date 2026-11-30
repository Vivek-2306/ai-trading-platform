"""What the paper account has at risk: the inputs to the risk veto's portfolio limits.

With no paper test running there is no position data, so the limits that need it cannot trigger
and signals say so (`portfolio_tracked: false`). The state is worked out from the append-only
record each time; nothing is cached.

(`app.risk.veto.current_portfolio_state` is the old empty placeholder. It is left in place on
purpose: `veto.py` is part of the strategy fingerprint that the locked test judged, and the
forward test should run exactly that code.)
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.data.models import PaperFill, PaperOrder
from app.execution.account import active_test
from app.risk.limits import RiskLimits
from app.risk.veto import PortfolioState


@dataclass(frozen=True, slots=True)
class Holding:
    """An accepted order and what has happened to it."""

    order: PaperOrder
    entry: PaperFill | None
    exit: PaperFill | None
    cancelled: bool

    @property
    def live(self) -> bool:
        """Waiting for a fill, or open."""
        return not self.cancelled and self.exit is None


async def holdings(session: AsyncSession, test_id: int) -> list[Holding]:
    orders = (
        await session.execute(
            select(PaperOrder)
            .where(PaperOrder.test_id == test_id, PaperOrder.status == "accepted")
            .order_by(PaperOrder.id)
        )
    ).scalars()
    fills: dict[tuple[int, str], PaperFill] = {
        (f.order_id, f.kind): f
        for f in (
            await session.execute(
                select(PaperFill).join(PaperOrder).where(PaperOrder.test_id == test_id)
            )
        ).scalars()
    }
    return [
        Holding(o, fills.get((o.id, "entry")), fills.get((o.id, "exit")), (o.id, "cancel") in fills)
        for o in orders
    ]


def known_at(fill: PaperFill) -> datetime:
    """When the market had shown this exit. `ts` is the open of the candle that hit it, which is
    up to a candle earlier than anyone could know."""
    recorded = (fill.details or {}).get("known_at")
    return datetime.fromisoformat(recorded) if recorded else fill.ts


def state_from(account: Sequence[Holding], limits: RiskLimits, now: datetime) -> PortfolioState:
    """Days are UTC. An order still waiting for its price counts as a position and a trade.
    Losses count from when they were known (`known_at`)."""
    today = now.astimezone(UTC).date()
    exits = sorted(
        (h.exit for h in account if h.exit is not None),
        key=lambda f: (known_at(f), f.order_id),
    )
    lost_today = Decimal(0)
    losses_in_a_row = 0
    cooldown_until: datetime | None = None
    for fill in exits:
        assert fill.pnl is not None
        if fill.pnl >= 0:
            losses_in_a_row = 0
            continue
        if known_at(fill).astimezone(UTC).date() == today:
            lost_today -= fill.pnl
        losses_in_a_row += 1
        if losses_in_a_row >= limits.cooldown_after_losses:
            cooldown_until = known_at(fill) + timedelta(minutes=limits.cooldown_minutes)
            losses_in_a_row = 0
    trades_today = sum(
        1
        for h in account
        if not h.cancelled
        and (h.entry.ts if h.entry is not None else h.order.created_at).astimezone(UTC).date()
        == today
    )
    return PortfolioState(
        open_positions=sum(1 for h in account if h.live),
        realized_loss_today=lost_today,
        trades_today=trades_today,
        in_cooldown=cooldown_until is not None and now < cooldown_until,
    )


async def portfolio_state(
    session: AsyncSession, limits: RiskLimits, now: datetime
) -> tuple[PortfolioState, bool]:
    """The state for the risk veto, and whether it comes from a real (paper) account."""
    test = await active_test(session)
    if test is None:
        return PortfolioState(), False
    return state_from(await holdings(session, test.id), limits, now), True
