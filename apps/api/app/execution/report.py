"""Results of a paper test against the pass rules fixed in docs/PAPER_TRADING.md.

Read-only on the trading record: the one thing written here is the verdict, once.

The verdict is worked out **as of** the first moment both minimums were met (30 closed trades
and 90 days), from only what was known by then. So it does not depend on when somebody looks,
and waiting for a better day cannot change it.

Amounts reveal the paper capital, which is a private setting: never commit a generated report.
"""

import hashlib
from bisect import bisect_right
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any

import numpy as np
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.backtest.engine import BacktestConfig, BacktestResult, Trade
from app.backtest.metrics import compute_metrics, max_drawdown_pct
from app.core.logging import get_logger
from app.data.models import (
    Candle,
    Instrument,
    PaperFill,
    PaperOrder,
    PaperTest,
    PaperVerdict,
    Signal,
)
from app.execution.engine import MAX_SIGNAL_DELAY, SYMBOLS, TIMEFRAMES, VENUE
from app.execution.fills import HOUR, floor_time
from app.execution.portfolio import holdings, known_at
from app.risk.sizing import quantity_step

logger = get_logger(__name__)

D = Decimal
MIN_TRADES = 30
MIN_DAYS = 90
MIN_PROFIT_FACTOR = 1.2
# Wait this long after the decision time before recording a verdict: long enough for a late
# candle to arrive, or to be given up on (the engine skips a missing candle after 24 hours).
SETTLE = timedelta(hours=26)
# The strategy the one-time locked test judged on 2026-11-30. No series passed it.
JUDGED_FINGERPRINT = "cfa6730bec65302f"
STALE_PRICE_AFTER = timedelta(hours=3)
_STEP = {"1h": timedelta(hours=1), "1d": timedelta(days=1)}


@dataclass(frozen=True, slots=True)
class Position:
    """One paper trade. The exit fields are None while it is open."""

    order_id: int
    symbol: str
    timeframe: str
    entry_ts: datetime
    entry_price: Decimal
    quantity: Decimal
    entry_fee: Decimal
    stop: Decimal
    target: Decimal
    exit_ts: datetime | None = None
    known_at: datetime | None = None
    exit_price: Decimal | None = None
    exit_fee: Decimal | None = None
    pnl: Decimal | None = None
    exit_reason: str | None = None

    def closed_by(self, when: datetime) -> bool:
        return self.known_at is not None and self.known_at <= when


@dataclass(frozen=True, slots=True)
class Prices:
    """1h closes per symbol, and each symbol's first 1h open after the test started."""

    closes: Mapping[str, Sequence[tuple[datetime, Decimal]]]  # (when it closed, price)
    first_open: Mapping[str, tuple[datetime, Decimal]]

    def last(self, symbol: str, when: datetime) -> tuple[datetime, Decimal] | None:
        """The last price known at `when`, and when it was set."""
        series = self.closes.get(symbol, ())
        index = bisect_right(series, when, key=lambda item: item[0])
        return series[index - 1] if index else None

    def at(self, symbol: str, when: datetime) -> Decimal | None:
        found = self.last(symbol, when)
        return None if found is None else found[1]

    def as_of(self, when: datetime) -> datetime | None:
        """How recent the oldest of the three markets' last prices is. None if one has none."""
        found = [self.last(symbol, when) for symbol in SYMBOLS]
        times = [item[0] for item in found if item is not None]
        return min(times) if len(times) == len(SYMBOLS) else None


@dataclass(frozen=True, slots=True)
class Terms:
    """What the test froze that the arithmetic needs."""

    started_at: datetime
    capital: Decimal
    fee_pct: Decimal
    slippage_bps: Decimal

    def sale_value(self, quantity: Decimal, price: Decimal) -> Decimal:
        """What selling at `price` would bring in after slippage and the fee."""
        proceeds = quantity * price * (1 - self.slippage_bps / 10_000)
        return proceeds * (1 - self.fee_pct / 100)


@dataclass(frozen=True, slots=True)
class Check:
    rule: str
    passed: bool | None  # None: cannot be said yet
    detail: str


@dataclass(frozen=True, slots=True)
class Evaluation:
    """The account against the pass rules at one moment."""

    as_of: datetime
    days: float
    closed_trades: int
    open_trades: int
    metrics: dict[str, Any]  # the backtest's own metrics, over an hourly equity curve
    benchmark_return_pct: float | None
    benchmark_max_drawdown_pct: float | None
    checks: list[Check]
    passed: bool | None  # None until the sample rule is met
    prices_as_of: datetime | None = None

    @property
    def stale_prices(self) -> bool:
        return self.prices_as_of is None or self.as_of - self.prices_as_of > STALE_PRICE_AFTER


def curve_times(start: datetime, end: datetime) -> list[datetime]:
    times = [start]
    tick = floor_time(start, HOUR) + HOUR
    while tick < end:
        times.append(tick)
        tick += HOUR
    if end > start:
        times.append(end)
    return times


def _equity(
    terms: Terms, positions: Sequence[Position], prices: Prices, when: datetime
) -> tuple[Decimal, bool]:
    """Account value at `when` (open positions as if sold then), and whether any was open."""
    value, holding = terms.capital, False
    for p in positions:
        if p.entry_ts > when:
            continue
        if p.closed_by(when):
            assert p.pnl is not None
            value += p.pnl
        else:
            holding = True
            price = prices.at(p.symbol, when) or p.entry_price
            value += terms.sale_value(p.quantity, price) - (
                p.quantity * p.entry_price + p.entry_fee
            )
    return value, holding


def benchmark_curve(
    terms: Terms, prices: Prices, times: Sequence[datetime]
) -> list[Decimal] | None:
    """The capital split equally across the three markets, bought at the first price after the
    start with the same costs, and held. None until all three have been bought."""
    if any(symbol not in prices.first_open for symbol in SYMBOLS):
        return None
    share = terms.capital / len(SYMBOLS)
    held = []
    for symbol in SYMBOLS:
        bought_at, market = prices.first_open[symbol]
        fill = market * (1 + terms.slippage_bps / 10_000)
        step = quantity_step(symbol)
        quantity = (share / (fill * (1 + terms.fee_pct / 100)) / step).to_integral_value(
            rounding=ROUND_DOWN
        ) * step
        cash = share - quantity * fill * (1 + terms.fee_pct / 100)
        held.append((symbol, bought_at, quantity, cash, fill))
    curve = []
    for when in times:
        total = D(0)
        for symbol, bought_at, quantity, cash, fill in held:
            if when <= bought_at:
                total += share
            else:
                total += cash + terms.sale_value(quantity, prices.at(symbol, when) or fill)
        curve.append(total)
    return curve


def evaluate(
    terms: Terms, positions: Sequence[Position], prices: Prices, as_of: datetime
) -> Evaluation:
    """Only what was known at `as_of` is used."""
    times = curve_times(terms.started_at, as_of)
    points = [_equity(terms, positions, prices, when) for when in times]
    closed = sorted(
        (p for p in positions if p.closed_by(as_of)), key=lambda p: (p.known_at, p.order_id)
    )
    trades = []
    for p in closed:
        assert p.exit_ts and p.exit_price is not None and p.exit_fee is not None
        assert p.pnl is not None and p.exit_reason
        trades.append(
            Trade(
                entry_ts=p.entry_ts,
                exit_ts=p.exit_ts,
                entry_price=p.entry_price,
                exit_price=p.exit_price,
                quantity=p.quantity,
                pnl=p.pnl,
                fees=p.entry_fee + p.exit_fee,
                risk_amount=p.quantity * (p.entry_price - p.stop),
                exit_reason=p.exit_reason,
                bars_held=max(int((p.exit_ts - p.entry_ts) / _STEP[p.timeframe]), 0),
            )
        )
    result = BacktestResult(
        config=BacktestConfig(symbol="PAPER", timeframe="1h", capital=terms.capital),
        times=times,
        equity=[value for value, _ in points],
        trades=trades,
        first_decision_index=0,
    )
    measured = compute_metrics(result)
    # Several positions can be open at once: exposure is the share of hours with any.
    measured = replace(
        measured, exposure_pct=sum(1 for _, holding in points if holding) / len(points) * 100
    )
    benchmark = benchmark_curve(terms, prices, times)
    bench_return = (
        None if benchmark is None else float((benchmark[-1] - terms.capital) / terms.capital * 100)
    )
    bench_fall = (
        None
        if benchmark is None
        else max_drawdown_pct(np.array([float(v) for v in benchmark], dtype=np.float64))
    )

    days = (as_of - terms.started_at) / timedelta(days=1)
    count = len(trades)
    enough = count >= MIN_TRADES and days >= MIN_DAYS
    returned = measured.total_return_pct
    factor = measured.profit_factor
    # No losing trade at all leaves the ratio undefined; with any profit that clears the bar.
    factor_ok = factor >= MIN_PROFIT_FACTOR if factor is not None else measured.net_pnl > 0
    factor_text = "no losing trades" if factor is None else f"{factor:.2f}"
    # With nothing traded, "met" or "not met" would only mislead.
    traded = any(p.entry_ts <= as_of for p in positions)
    if not count:
        factor_text = "no closed trades"
    checks = [
        Check(
            f"At least {MIN_TRADES} closed trades and {MIN_DAYS} days",
            enough,
            f"{count} closed trades, {int(days)} days",
        ),
        Check(
            "Total return above 0 after costs", returned > 0 if traded else None, f"{returned:.2f}%"
        ),
        Check(
            f"Profit factor at least {MIN_PROFIT_FACTOR}",
            factor_ok if count else None,
            factor_text,
        ),
        Check(
            "Total return above holding the three markets",
            None if bench_return is None or not traded else returned > bench_return,
            "no benchmark price yet"
            if bench_return is None
            else f"{returned:.2f}% vs {bench_return:.2f}%",
        ),
    ]
    passed = None
    if enough and bench_return is not None:
        passed = all(c.passed is True for c in checks)
    return Evaluation(
        as_of=as_of,
        days=days,
        closed_trades=count,
        open_trades=sum(1 for p in positions if p.entry_ts <= as_of and not p.closed_by(as_of)),
        metrics=measured.to_dict(),
        benchmark_return_pct=bench_return,
        benchmark_max_drawdown_pct=bench_fall,
        checks=checks,
        passed=passed,
        prices_as_of=prices.as_of(as_of),
    )


def decision_time(
    terms: Terms, positions: Sequence[Position], ended_at: datetime | None, now: datetime
) -> datetime | None:
    """The first moment both minimums were met, if it has come while the test was running."""
    known = sorted(p.known_at for p in positions if p.known_at is not None)
    if len(known) < MIN_TRADES:
        return None
    moment = max(terms.started_at + timedelta(days=MIN_DAYS), known[MIN_TRADES - 1])
    if moment > now or (ended_at is not None and moment > ended_at):
        return None
    return moment


def terms_of(test: PaperTest) -> Terms:
    return Terms(test.started_at, test.capital, test.fee_pct, test.slippage_bps)


async def load_positions(session: AsyncSession, test_id: int) -> list[Position]:
    symbols = {i.id: i.symbol for i in (await session.execute(select(Instrument))).scalars()}
    positions = []
    for h in await holdings(session, test_id):
        if h.entry is None:
            continue
        entry, leave = h.entry, h.exit
        assert entry.price is not None and entry.quantity is not None and entry.fee is not None
        assert entry.stop is not None and entry.target is not None
        position = Position(
            h.order.id,
            symbols[h.order.instrument_id],
            h.order.timeframe,
            entry.ts,
            entry.price,
            entry.quantity,
            entry.fee,
            entry.stop,
            entry.target,
        )
        if leave is not None:
            position = replace(
                position,
                exit_ts=leave.ts,
                known_at=known_at(leave),
                exit_price=leave.price,
                exit_fee=leave.fee,
                pnl=leave.pnl,
                exit_reason=leave.reason,
            )
        positions.append(position)
    return positions


async def _instrument_ids(session: AsyncSession) -> dict[str, int]:
    rows = await session.execute(
        select(Instrument).where(Instrument.venue == VENUE, Instrument.symbol.in_(SYMBOLS))
    )
    return {i.symbol: i.id for i in rows.scalars()}


async def load_prices(session: AsyncSession, started_at: datetime, until: datetime) -> Prices:
    closes: dict[str, list[tuple[datetime, Decimal]]] = {}
    first_open: dict[str, tuple[datetime, Decimal]] = {}
    for symbol, instrument_id in (await _instrument_ids(session)).items():
        rows = await session.execute(
            select(Candle.ts, Candle.open, Candle.close)
            .where(
                Candle.instrument_id == instrument_id,
                Candle.timeframe == "1h",
                Candle.ts >= started_at - timedelta(days=2),
                Candle.ts < until,
            )
            .order_by(Candle.ts)
        )
        series = []
        for ts, open_, close in rows.all():
            series.append((ts + HOUR, close))
            if ts >= started_at and symbol not in first_open:
                first_open[symbol] = (ts, open_)
        closes[symbol] = series
    return Prices(closes, first_open)


@dataclass(frozen=True, slots=True)
class Coverage:
    """Were the signals there when they should have been? Time the services were off shows up
    here as missing or late signals."""

    timeframe: str
    expected: int
    on_time: int
    late: int
    missing: int


async def coverage(session: AsyncSession, test: PaperTest, until: datetime) -> list[Coverage]:
    ids = list((await _instrument_ids(session)).values())
    out = []
    for timeframe in TIMEFRAMES:
        step = _STEP[timeframe]
        # Candle closes after the start whose signal has had its full time to arrive.
        closes = []
        close = floor_time(test.started_at, step) + step
        while close + MAX_SIGNAL_DELAY <= until:
            closes.append(close)
            close += step
        made: dict[tuple[int, datetime], datetime] = {}
        if closes:
            rows = await session.execute(
                select(Signal.instrument_id, Signal.candle_ts, Signal.created_at).where(
                    Signal.instrument_id.in_(ids),
                    Signal.timeframe == timeframe,
                    Signal.rule_version == test.rule_version,
                    Signal.candle_ts >= closes[0] - step,
                    Signal.candle_ts <= closes[-1] - step,
                )
            )
            made = {(i, ts + step): created for i, ts, created in rows.all()}
        delays = [made[(i, c)] - c if (i, c) in made else None for i in ids for c in closes]
        on_time = sum(1 for d in delays if d is not None and d <= MAX_SIGNAL_DELAY)
        late = sum(1 for d in delays if d is not None and d > MAX_SIGNAL_DELAY)
        expected = len(closes) * len(SYMBOLS)
        out.append(Coverage(timeframe, expected, on_time, late, expected - on_time - late))
    return out


async def not_opened(session: AsyncSession, test_id: int) -> dict[str, int]:
    """BUY signals that did not become a trade, counted as "outcome: reason"."""
    counts: Counter[str] = Counter()
    orders = await session.execute(
        select(PaperOrder.status, PaperOrder.reason).where(
            PaperOrder.test_id == test_id, PaperOrder.status != "accepted"
        )
    )
    for status, reason in orders.all():
        counts[f"{status}: {reason}"] += 1
    cancels = await session.execute(
        select(PaperFill.reason)
        .join(PaperOrder)
        .where(PaperOrder.test_id == test_id, PaperFill.kind == "cancel")
    )
    for (reason,) in cancels.all():
        counts[f"cancelled: {reason}"] += 1
    return dict(sorted(counts.items()))


async def _gaps_skipped(session: AsyncSession, test_id: int) -> int:
    rows = await session.execute(
        select(PaperFill.details)
        .join(PaperOrder)
        .where(PaperOrder.test_id == test_id, PaperFill.kind == "exit")
    )
    return sum(len((details or {}).get("gaps_skipped", [])) for (details,) in rows.all())


@dataclass(frozen=True, slots=True)
class Results:
    test: PaperTest
    # "too_early", "waiting_for_data", "pass", "fail" or "not_judged" (ended too soon).
    status: str
    warning: str
    current: Evaluation
    verdict: PaperVerdict | None
    coverage: list[Coverage]
    not_opened: dict[str, int]
    gaps_skipped: int
    by_series: list[dict[str, Any]]


def strategy_warning(test: PaperTest) -> str:
    if test.strategy_fingerprint == JUDGED_FINGERPRINT:
        return (
            "These rules did NOT pass the one-time locked test (2026-11-30): no series passed. "
            "This paper test is of rules that have not passed."
        )
    return "This version of the strategy has not passed a locked test."


async def latest_test(session: AsyncSession, test_id: int | None = None) -> PaperTest | None:
    """The asked-for test, or the newest one (a running test is always the newest)."""
    query = select(PaperTest).order_by(PaperTest.id.desc()).limit(1)
    if test_id is not None:
        query = select(PaperTest).where(PaperTest.id == test_id)
    return (await session.execute(query)).scalar_one_or_none()


async def results(session: AsyncSession, test: PaperTest, now: datetime) -> Results:
    positions = await load_positions(session, test.id)
    # An ended test opens nothing more, but its open positions are followed to their exit: the
    # figures run to the last of those exits (to now while any is still open).
    until = now
    if test.ended_at and all(p.known_at is not None for p in positions):
        until = max([test.ended_at, *(p.known_at for p in positions if p.known_at)])
        until = min(until, now)
    prices = await load_prices(session, test.started_at, until)
    current = evaluate(terms_of(test), positions, prices, until)
    # Signals only matter while the test was running.
    watched = min(now, test.ended_at) if test.ended_at else now
    verdict = await session.get(PaperVerdict, test.id)
    if verdict is not None:
        status = verdict.status
    elif decision_time(terms_of(test), positions, test.ended_at, now) is not None:
        status = "waiting_for_data"
    elif test.ended_at is not None:
        status = "not_judged"
    else:
        status = "too_early"
    series: dict[tuple[str, str], list[Decimal]] = {}
    for p in positions:
        if p.closed_by(until):
            assert p.pnl is not None
            series.setdefault((p.symbol, p.timeframe), []).append(p.pnl)
    by_series = [
        {"symbol": s, "timeframe": t, "closed_trades": len(v), "net_pnl": format(sum(v, D(0)), "f")}
        for (s, t), v in sorted(series.items())
    ]
    return Results(
        test,
        status,
        strategy_warning(test),
        current,
        verdict,
        await coverage(session, test, watched),
        await not_opened(session, test.id),
        await _gaps_skipped(session, test.id),
        by_series,
    )


Stored = dict[tuple[int, str], datetime]  # (instrument, timeframe) -> newest candle's close


async def stored_through(sessions: async_sessionmaker[AsyncSession]) -> Stored:
    """How far the candles of the six series reach. Read it BEFORE a paper step: the step is then
    known to have seen at least this much."""
    through: Stored = {}
    async with sessions() as session:
        for instrument_id in (await _instrument_ids(session)).values():
            for timeframe, step in _STEP.items():
                newest = (
                    await session.execute(
                        select(Candle.ts)
                        .where(Candle.instrument_id == instrument_id, Candle.timeframe == timeframe)
                        .order_by(Candle.ts.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if newest is not None:
                    through[(instrument_id, timeframe)] = newest + step
    return through


def _reaches(stored: Stored, moment: datetime) -> bool:
    """Were the candles up to the decision time stored, for every series?"""
    return len(stored) == len(SYMBOLS) * len(_STEP) and all(
        through >= floor_time(moment, _STEP[timeframe])
        for (_, timeframe), through in stored.items()
    )


def report_code() -> str:
    """Identifies the code that applied the rules (it is in neither frozen fingerprint)."""
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16]


def check_record(check: Check) -> dict[str, Any]:
    return {"rule": check.rule, "passed": check.passed, "detail": check.detail}


async def record_verdicts(
    sessions: async_sessionmaker[AsyncSession],
    stored: Stored,
    *,
    now: datetime | None = None,
) -> list[str]:
    """Store the verdict of every test that is due one. Each test gets one, ever.

    `stored` is `stored_through` from before the latest paper step. A verdict cannot be
    corrected, so candles that arrived after the step must not make a test look ready."""
    now = now or datetime.now(UTC)
    recorded = []
    async with sessions() as session:
        await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": 7_311_003})
        tests = (await session.execute(select(PaperTest).order_by(PaperTest.id))).scalars()
        for test in list(tests):
            if await session.get(PaperVerdict, test.id) is not None:
                continue
            positions = await load_positions(session, test.id)
            moment = decision_time(terms_of(test), positions, test.ended_at, now)
            if moment is None or now < moment + SETTLE or not _reaches(stored, moment):
                continue
            prices = await load_prices(session, test.started_at, moment)
            judged = evaluate(terms_of(test), positions, prices, moment)
            if judged.passed is None:
                continue
            status = "pass" if judged.passed else "fail"
            await session.execute(
                insert(PaperVerdict)
                .values(
                    test_id=test.id,
                    decided_as_of=moment,
                    status=status,
                    details={
                        "checks": [check_record(c) for c in judged.checks],
                        "metrics": judged.metrics,
                        "benchmark_return_pct": judged.benchmark_return_pct,
                        "warning": strategy_warning(test),
                        "report_code": report_code(),
                    },
                    recorded_at=now,
                )
                .on_conflict_do_nothing()
            )
            recorded.append(status)
            logger.warning("paper_verdict_recorded", test_id=test.id, status=status)
        await session.commit()
    return recorded


_HEADLINES = {
    "too_early": "Too early to say",
    "waiting_for_data": "Minimums met: waiting for data to settle before the verdict",
    "pass": "PASSED",
    "fail": "FAILED",
    "not_judged": "Not judged: the test ended before the minimums were met",
}


def render(r: Results) -> str:
    """The report as Markdown. It contains amounts: keep it out of the repository."""
    test, now = r.test, r.current
    lines = [
        f"# Paper test {test.id}",
        "",
        "Simulated money. Not financial advice, and not permission to trade real money.",
        "",
        f"**{r.warning}**",
        "",
        f"Started {test.started_at:%Y-%m-%d %H:%M} UTC with capital {test.capital:f}."
        + (f" Ended {test.ended_at:%Y-%m-%d %H:%M}: {test.end_reason}." if test.ended_at else ""),
        "",
        f"## Verdict: {_HEADLINES[r.status]}",
        "",
    ]
    if r.verdict is not None:
        lines.append(
            f"Decided as of {r.verdict.decided_as_of:%Y-%m-%d %H:%M} UTC. It does not change."
        )
        checks = r.verdict.details["checks"]
    else:
        lines.append("Where the rules stand now (not a verdict):")
        checks = [check_record(c) for c in now.checks]
    marks = {True: "met", False: "not met", None: "unknown"}
    lines += ["", "| Rule | Now | Result |", "| --- | --- | --- |"]
    lines += [f"| {c['rule']} | {c['detail']} | {marks[c['passed']]} |" for c in checks]
    m = now.metrics
    factor = "n/a" if m["profit_factor"] is None else f"{m['profit_factor']:.2f}"
    win = "n/a" if m["win_rate_pct"] is None else f"{m['win_rate_pct']:.0f}%"
    bench = "n/a" if now.benchmark_return_pct is None else f"{now.benchmark_return_pct:.2f}%"
    lines += [
        "",
        f"## As of {now.as_of:%Y-%m-%d %H:%M} UTC",
        "",
        *(
            [
                "**Prices are stale"
                + (
                    f": the oldest is from {now.prices_as_of:%Y-%m-%d %H:%M} UTC.**"
                    if now.prices_as_of
                    else ": a market has no price yet.**"
                ),
                "",
            ]
            if now.stale_prices
            else []
        ),
        f"- Closed trades {now.closed_trades}, open {now.open_trades}",
        f"- Return {m['total_return_pct']:.2f}% (holding the three markets: {bench})",
        f"- Win rate {win}, profit factor {factor}, worst fall {m['max_drawdown_pct']:.2f}%",
        f"- Net result of closed trades {Decimal(m['net_pnl']):.2f}, fees "
        f"{Decimal(m['fees_paid']):.2f}",
    ]
    lines += [f"- Note: {warning}" for warning in m["warnings"]]
    lines += ["", "## By series (information only)", ""]
    lines += [
        f"- {s['symbol']} {s['timeframe']}: {s['closed_trades']} closed, "
        f"net {Decimal(s['net_pnl']):.2f}"
        for s in r.by_series
    ] or ["- No closed trades."]
    lines += ["", "## Downtime and missed signals", ""]
    lines += [
        f"- {c.timeframe} signals: {c.on_time} of {c.expected} on time, {c.late} late, "
        f"{c.missing} missing"
        for c in r.coverage
    ]
    lines += [f"- BUY not opened ({k}): {v}" for k, v in r.not_opened.items()] or [
        "- Every BUY became a trade (or there were none)."
    ]
    lines.append(f"- Missing candles skipped while closing trades: {r.gaps_skipped}")
    return "\n".join(lines) + "\n"
