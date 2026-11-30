"""The paper fill logic on hand-built candles, and its agreement with the backtest."""

from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal

import pytest

from app.backtest.engine import Trade, run_backtest
from app.data.adapters.base import RawCandle
from app.execution.fills import Entry, Exit, Prices, find_exit, plan_entry
from app.risk.limits import RiskLimits
from app.risk.plan import Veto
from tests.test_backtest_engine import BUY, SELL, T0, D, candles, cfg, script

HOUR, DAY, MINUTE = timedelta(hours=1), timedelta(days=1), timedelta(minutes=1)
LATER = T0 + timedelta(days=400)
COSTS = {"fee_pct": D("0.1"), "slippage_bps": D("5")}
POSITION = Entry(D("100"), D("2"), D("0.2"), stop=D("97"), target=D("106"))


def candle(at: timedelta, open_: str = "100", high: str = "101", low: str = "99") -> RawCandle:
    return RawCandle(T0 + at, D(open_), D(high), D(low), D(open_), D("1"))


def look(
    entry_at: timedelta,
    *,
    own: Sequence[RawCandle] = (),
    hours: Sequence[RawCandle] | None = None,
    minutes: Sequence[RawCandle] = (),
    length: timedelta = HOUR,
    sell: RawCandle | None = None,
) -> Exit | None:
    return find_exit(
        POSITION,
        T0 + entry_at,
        length,
        Prices(
            {c.ts: c for c in own},
            {c.ts: c for c in (own if hours is None else hours)},
            list(minutes),
        ),
        sell=sell,
        now=LATER,
        **COSTS,
    )


@pytest.mark.parametrize(
    ("moves", "plan"),
    [
        ({"c62": {"high": "108", "low": "100.5", "close": "107"}}, {60: BUY}),  # target
        ({"c63": {"low": "90", "close": "95"}}, {60: BUY}),  # stop
        ({"c63": {"open": "92", "high": "93", "low": "90", "close": "91"}}, {60: BUY}),  # gap
        ({"c62": {"high": "108", "low": "90"}}, {60: BUY}),  # both in one candle: the stop
        ({"c61": {"low": "90", "close": "95"}}, {60: BUY}),  # on the entry candle itself
        ({}, {60: BUY, 64: SELL}),  # a SELL signal
    ],
)
def test_exits_match_the_backtest_on_the_same_candles(
    moves: dict[str, dict[str, str]], plan: dict[int, object]
) -> None:
    data = candles(90, **moves)
    config = cfg()
    trade: Trade = run_backtest(data, config, script(plan)).trades[0]  # type: ignore[arg-type]
    entry = plan_entry(
        data[61].open,
        2.0,
        symbol=config.symbol,
        equity=config.capital,
        cash=config.capital,
        limits=config.risk_limits(config.capital),
        **COSTS,
    )
    assert isinstance(entry, Entry)
    assert (entry.price, entry.quantity) == (trade.entry_price, trade.quantity)
    stored = {c.ts: c for c in data}
    sell = data[65] if SELL in plan.values() else None

    found = find_exit(
        entry,
        trade.entry_ts,
        HOUR,
        Prices(stored, stored, []),
        sell=sell,
        now=LATER,
        **COSTS,
    )

    assert found is not None
    assert (found.ts, found.price, found.pnl, found.reason) == (
        trade.exit_ts,
        trade.exit_price,
        trade.pnl,
        trade.exit_reason,
    )


def test_prices_from_before_the_entry_never_close_the_position() -> None:
    # Bought at 10:11. The 10:00 hour fell to 90 before that, which must not count.
    found = look(
        11 * MINUTE,
        own=[candle(timedelta(0), low="90"), candle(HOUR)],
        minutes=[candle(5 * MINUTE, low="90"), candle(11 * MINUTE), candle(12 * MINUTE)],
    )

    assert found is None


def test_a_stop_inside_the_entry_hour_is_found_in_the_minutes() -> None:
    found = look(11 * MINUTE, minutes=[candle(11 * MINUTE), candle(40 * MINUTE, low="96")])

    assert found is not None
    assert (found.reason, found.ts) == ("stop", T0 + 40 * MINUTE)
    assert found.price == D("97") * (1 - D("0.0005"))


def test_it_does_not_move_past_the_entry_hour_until_the_hour_is_stored() -> None:
    # The next hour would stop it out, but the entry hour is not complete yet.
    waiting = look(11 * MINUTE, hours=[candle(HOUR, low="90")], own=[candle(HOUR, low="90")])

    assert waiting is None


def test_a_missing_candle_stops_the_walk_instead_of_skipping_it() -> None:
    stored = [candle(timedelta(0)), candle(2 * HOUR, low="90")]

    assert look(timedelta(0), own=stored) is None  # the 01:00 candle could have hit the target
    filled = look(timedelta(0), own=[*stored, candle(HOUR, high="107")])
    assert filled is not None and (filled.reason, filled.ts) == ("target", T0 + HOUR)


def test_a_daily_position_walks_minutes_then_hours_then_days() -> None:
    hours = [candle(timedelta(0))] + [candle(h * HOUR) for h in range(1, 24)]
    hours[5] = candle(5 * HOUR, high="107")

    first_day = look(30 * MINUTE, length=DAY, own=[], hours=hours)

    assert first_day is not None and (first_day.reason, first_day.ts) == ("target", T0 + 5 * HOUR)
    # The whole first day's daily candle fell to 90 before the entry: it is never read.
    quiet = [candle(h * HOUR) for h in range(24)]
    later = look(
        30 * MINUTE,
        length=DAY,
        own=[candle(timedelta(0), low="90"), candle(DAY, low="95")],
        hours=quiet,
    )
    assert later is not None and (later.reason, later.ts) == ("stop", T0 + DAY)


def test_a_sell_part_way_through_a_candle_ignores_what_came_after_it() -> None:
    sell = candle(HOUR + 10 * MINUTE, open_="102")

    found = look(
        timedelta(0),
        own=[candle(timedelta(0)), candle(HOUR, low="90")],  # the low came after the sale
        minutes=[candle(HOUR), sell],
        sell=sell,
    )

    assert found is not None and (found.reason, found.ts) == ("signal", sell.ts)
    assert found.price == D("102") * (1 - D("0.0005"))


@pytest.mark.parametrize(
    ("equity", "cash", "atr", "code"),
    [
        ("1000", "0", 2.0, "no_cash"),
        ("0", "0", 2.0, "bad_sizing_input"),
        ("1000", "1000", None, "bad_atr"),
    ],
)
def test_an_unaffordable_or_unplannable_entry_is_refused(
    equity: str, cash: str, atr: float | None, code: str
) -> None:
    refused = plan_entry(
        D("100"),
        atr,
        symbol="BTC/USDT",
        equity=Decimal(equity),
        cash=Decimal(cash),
        limits=RiskLimits(_env_file=None),
        **COSTS,
    )

    assert isinstance(refused, Veto) and refused.code == code
