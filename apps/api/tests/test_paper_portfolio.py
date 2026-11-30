"""Each portfolio limit, worked out from the paper record, blocks a BUY in the risk veto."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.data.models import PaperFill, PaperOrder, SignalAction
from app.execution.portfolio import Holding, state_from
from app.risk.limits import RiskLimits
from app.risk.veto import assess
from app.signals.rules import Decision, Reason

D = Decimal
NOW = datetime(2026, 12, 5, 12, tzinfo=UTC)
LIMITS = RiskLimits(
    _env_file=None,
    capital=D("1000"),
    max_daily_loss_pct=D("2"),  # 20 USDT
    max_open_positions=2,
    max_trades_per_day=3,
    cooldown_after_losses=2,
    cooldown_minutes=60,
)


def holding(
    n: int,
    *,
    hours_ago: float = 1,
    pnl: str | None = None,
    filled: bool = True,
    cancelled: bool = False,
) -> Holding:
    """An order placed `hours_ago`; with `pnl` it was closed at that time."""
    ts = NOW - timedelta(hours=hours_ago)
    order = PaperOrder(id=n, created_at=ts, instrument_id=n, timeframe="1h")
    entry = PaperFill(order_id=n, kind="entry", ts=ts) if filled and not cancelled else None
    # As the engine stores it: `ts` is the candle's open, `known_at` its close an hour later.
    closed = (
        None
        if pnl is None
        else PaperFill(
            order_id=n,
            kind="exit",
            ts=ts - timedelta(hours=1),
            pnl=D(pnl),
            details={"known_at": ts.isoformat()},
        )
    )
    return Holding(order, entry, closed, cancelled)


def vetoes(account: list[Holding]) -> list[str]:
    result = assess(
        Decision(SignalAction.BUY, D("0.8"), [Reason("t", "t", "buy")], {"atr": 2.0}),
        symbol="BTC/USDT",
        entry=D("100"),
        atr=2.0,
        limits=LIMITS,
        state=state_from(account, LIMITS, NOW),
        kill_switch_on=False,
    )
    assert (result.action is SignalAction.BUY) == (result.vetoes == [])
    return [v.code for v in result.vetoes]


def test_an_empty_account_allows_a_buy() -> None:
    assert vetoes([]) == []


@pytest.mark.parametrize(
    ("account", "code"),
    [
        # one open and one still waiting for its price
        (
            [holding(1, hours_ago=30), holding(2, hours_ago=30, filled=False)],
            "max_open_positions",
        ),
        ([holding(1, hours_ago=3, pnl="-25")], "daily_loss_limit"),
        ([holding(n, hours_ago=n + 1, pnl="1") for n in (1, 2, 3)], "max_trades_per_day"),
        (
            [holding(1, hours_ago=0.6, pnl="-1"), holding(2, hours_ago=0.5, pnl="-1")],
            "cooldown_after_losses",
        ),
    ],
)
def test_each_limit_blocks_a_buy(account: list[Holding], code: str) -> None:
    assert vetoes(account) == [code]


def test_a_daily_candle_loss_counts_on_the_day_it_became_known() -> None:
    midnight = NOW.replace(hour=0)
    lost = holding(1, hours_ago=36, pnl="-25")
    assert lost.exit is not None
    lost.exit.ts = midnight - timedelta(days=1)
    lost.exit.details = {"known_at": midnight.isoformat()}

    assert vetoes([lost]) == ["daily_loss_limit"]


@pytest.mark.parametrize(
    "account",
    [
        # yesterday's loss does not count today
        [holding(1, hours_ago=20, pnl="-25")],
        # the pause is over
        [holding(1, hours_ago=3, pnl="-1"), holding(2, hours_ago=2, pnl="-1")],
        # a win breaks the run of losses (two trades today stays under the limit of three)
        [
            holding(1, hours_ago=30, pnl="-1"),
            holding(2, hours_ago=25, pnl="1"),
            holding(3, hours_ago=0.5, pnl="-1"),
        ],
        # cancelled orders are neither positions nor trades
        [holding(n, cancelled=True) for n in range(1, 6)],
    ],
)
def test_what_does_not_count(account: list[Holding]) -> None:
    assert vetoes(account) == []
