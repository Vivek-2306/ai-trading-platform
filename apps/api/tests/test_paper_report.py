"""The pass rules and the numbers behind them, on a hand-built paper record."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.execution.engine import SYMBOLS
from app.execution.report import (
    Position,
    Prices,
    Terms,
    benchmark_curve,
    curve_times,
    decision_time,
    evaluate,
)

D = Decimal
START = datetime(2027, 1, 1, tzinfo=UTC)
HOUR, DAY = timedelta(hours=1), timedelta(days=1)
TERMS = Terms(START, D("1000"), D("0.1"), D("5"))


def prices(days: int = 120, drift: str = "0") -> Prices:
    """Every market opens at 100 and then moves `drift` per hour."""
    series = [(START + (n + 1) * HOUR, D("100") + n * D(drift)) for n in range(days * 24)]
    return Prices({s: series for s in SYMBOLS}, {s: (START, D("100")) for s in SYMBOLS})


def trade(n: int, pnl: str | None, *, day: float = 1, symbol: str = "BTC/USDT") -> Position:
    """Bought on `day`; closed an hour later with `pnl` (None: still open)."""
    entry = START + day * DAY
    opened = Position(n, symbol, "1h", entry, D("100"), D("1"), D("0.1"), D("97"), D("106"))
    if pnl is None:
        return opened
    return Position(
        n, symbol, "1h", entry, D("100"), D("1"), D("0.1"), D("97"), D("106"),
        exit_ts=entry, known_at=entry + HOUR, exit_price=D("101"), exit_fee=D("0.1"),
        pnl=D(pnl), exit_reason="target",
    )  # fmt: skip


def record(count: int, pnl: str = "2", *, every_days: float = 1) -> list[Position]:
    return [trade(n, pnl, day=1 + n * every_days) for n in range(count)]


@pytest.mark.parametrize(
    ("count", "days", "judged"),
    [(29, 100, False), (30, 89, False), (30, 100, True), (29, 89, False)],
)
def test_nothing_is_judged_until_both_minimums_are_met(count: int, days: int, judged: bool) -> None:
    result = evaluate(TERMS, record(count), prices(), START + days * DAY)

    assert (result.passed is not None) is judged
    assert result.checks[0].passed is judged


def test_a_pass_needs_every_rule() -> None:
    won = [*record(25, "3"), *[trade(100 + n, "-2", day=40 + n) for n in range(10)]]

    good = evaluate(TERMS, won, prices(), START + 100 * DAY)
    assert good.passed is True
    assert good.metrics["trades"] == 35
    assert good.metrics["profit_factor"] == pytest.approx(3.75)
    assert good.metrics["total_return_pct"] == pytest.approx(5.5)

    # The same trades while the markets rose far more than the account did.
    beaten = evaluate(TERMS, won, prices(drift="0.01"), START + 100 * DAY)
    assert beaten.passed is False
    assert [c.passed for c in beaten.checks] == [True, True, True, False]

    lost = evaluate(TERMS, record(30, "-1"), prices(), START + 100 * DAY)
    assert [c.passed for c in lost.checks][1:3] == [False, False]
    assert lost.passed is False


def test_profit_factor_below_the_bar_fails_even_with_a_profit() -> None:
    mixed = [*record(16, "1.1"), *[trade(100 + n, "-1", day=40 + n) for n in range(15)]]

    result = evaluate(TERMS, mixed, prices(drift="-0.001"), START + 100 * DAY)

    assert [c.passed for c in result.checks] == [True, True, False, True]


def test_an_open_position_counts_at_the_latest_price_less_exit_costs() -> None:
    result = evaluate(TERMS, [trade(1, None)], prices(days=3, drift="0.5"), START + 2 * DAY)

    last = D("100") + 47 * D("0.5")  # the close known at the end of day 2
    expected = last * (1 - D("0.0005")) * (1 - D("0.001")) - (D("100") + D("0.1"))
    assert result.metrics["total_return_pct"] == pytest.approx(float(expected / D("1000") * 100))
    assert (result.open_trades, result.closed_trades) == (1, 0)
    assert result.metrics["exposure_pct"] == pytest.approx(50, abs=3)


def test_nothing_after_the_asked_moment_is_used() -> None:
    later = [*record(30), trade(99, "-500", day=99)]
    moment = START + 95 * DAY

    result = evaluate(TERMS, later, prices(drift="0.001"), moment)
    without = evaluate(TERMS, record(30), prices(days=95, drift="0.001"), moment)

    assert result == without


def test_a_position_closed_after_the_moment_counts_as_open_at_it() -> None:
    moment = START + 95 * DAY
    # Hit on a candle that opened before the moment but closed after it.
    late = Position(
        99, "BTC/USDT", "1d", START + 90 * DAY, D("100"), D("1"), D("0.1"), D("97"), D("106"),
        exit_ts=moment - DAY, known_at=moment + HOUR, exit_price=D("50"), exit_fee=D("0.1"),
        pnl=D("-500"), exit_reason="stop",
    )  # fmt: skip

    result = evaluate(TERMS, [*record(30), late], prices(), moment)

    assert (result.closed_trades, result.open_trades) == (30, 1)
    assert result.metrics["total_return_pct"] == pytest.approx(5.97, abs=0.02)


def test_with_nothing_traded_no_rule_reads_as_met() -> None:
    falling = evaluate(TERMS, [], prices(drift="-0.001"), START + DAY * 89 + HOUR * 20)

    assert [c.passed for c in falling.checks] == [False, None, None, None]
    assert falling.checks[0].detail == "0 closed trades, 89 days"
    assert falling.checks[2].detail == "no closed trades"


def test_old_prices_are_flagged() -> None:
    fresh = evaluate(TERMS, [], prices(days=3), START + 2 * DAY)
    old = evaluate(TERMS, [], prices(days=3), START + 5 * DAY)

    assert not fresh.stale_prices and old.stale_prices
    assert old.prices_as_of == START + 3 * DAY


def test_the_benchmark_pays_the_same_costs() -> None:
    flat = benchmark_curve(TERMS, prices(days=2), curve_times(START, START + DAY))

    assert flat is not None
    assert float(flat[0]) == pytest.approx(1000)  # nothing bought yet at the very start
    # Flat prices: it loses exactly slippage and the fee both ways, about 0.3%.
    assert float((flat[-1] - 1000) / 1000 * 100) == pytest.approx(-0.3, abs=0.02)
    missing = Prices({}, {"BTC/USDT": (START, D("100"))})
    assert benchmark_curve(TERMS, missing, [START]) is None


def test_the_decision_time_is_the_first_moment_both_minimums_are_met() -> None:
    now = START + 400 * DAY

    # 30th trade known early: the 90th day decides.
    assert decision_time(TERMS, record(40), None, now) == START + 90 * DAY
    # 30th trade closes after day 90: its closing time decides.
    slow = record(40, every_days=4)
    assert decision_time(TERMS, slow, None, now) == slow[29].known_at
    assert decision_time(TERMS, record(29), None, now) is None
    assert decision_time(TERMS, record(40), None, START + 80 * DAY) is None
    # Ended before the minimums were met: never judged.
    assert decision_time(TERMS, record(40), START + 80 * DAY, now) is None
    assert decision_time(TERMS, record(40), START + 95 * DAY, now) == START + 90 * DAY
