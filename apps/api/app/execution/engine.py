"""One step of the paper account: take new BUY signals, fill them, and close positions.

Safe to run any number of times: it works only from what is stored, one step at a time (a
database lock), and the database allows one order per signal and one entry and exit per order.
It reads candles and signals and writes only the paper tables. No market is contacted.
"""

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.logging import get_logger
from app.data.adapters.base import RawCandle
from app.data.models import (
    Candle,
    Instrument,
    PaperFill,
    PaperOrder,
    PaperTest,
    Signal,
    SignalAction,
    Timeframe,
)
from app.execution.account import active_test, differences
from app.execution.fills import HOUR, Entry, Prices, find_exit, floor_time, plan_entry
from app.risk.killswitch import kill_switch_state
from app.risk.limits import RiskLimits
from app.risk.plan import Veto

logger = get_logger(__name__)

_LOCK_KEY = 7_311_002  # one paper step at a time
# The six series of the forward test (docs/PAPER_TRADING.md).
SYMBOLS = ("BTC/USDT", "ETH/USDT", "PAXG/USDT")
VENUE = "binance"
TIMEFRAMES = ("1h", "1d")

# A signal made later than this after its candle closed is old news.
MAX_SIGNAL_DELAY = timedelta(minutes=60)
# The account must see a new signal this quickly, or the entry is recorded as missed.
MAX_ORDER_DELAY = timedelta(minutes=15)
# The entry price is the first 1m open within this long after the order.
MAX_FILL_WAIT = timedelta(minutes=15)
# How long to wait for that 1m candle to be stored before giving up.
PRICE_PATIENCE = timedelta(hours=2)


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


def _raw(row: Candle) -> RawCandle:
    return RawCandle(row.ts, row.open, row.high, row.low, row.close, row.volume)


async def _candles(
    session: AsyncSession,
    instrument_id: int,
    timeframe: str,
    start: datetime,
    end: datetime | None = None,
    limit: int | None = None,
) -> list[RawCandle]:
    query = select(Candle).where(
        Candle.instrument_id == instrument_id, Candle.timeframe == timeframe, Candle.ts >= start
    )
    if end is not None:
        query = query.where(Candle.ts < end)
    query = query.order_by(Candle.ts).limit(limit)
    return [_raw(row) for row in (await session.execute(query)).scalars()]


async def _first_minute(
    session: AsyncSession, instrument_id: int, after: datetime, wait: timedelta
) -> RawCandle | None:
    """The first 1m candle that starts at or after `after`: a price nobody had seen yet."""
    found = await _candles(session, instrument_id, "1m", after, after + wait, limit=1)
    return found[0] if found else None


async def _sell_price(
    session: AsyncSession, holding: Holding, rule_version: str, now: datetime
) -> RawCandle | None:
    """Where the first SELL signal after the order fills, if there is one and its price is in."""
    sell = (
        await session.execute(
            select(Signal)
            .where(
                Signal.instrument_id == holding.order.instrument_id,
                Signal.timeframe == holding.order.timeframe,
                Signal.rule_version == rule_version,
                Signal.action == SignalAction.SELL.value,
                Signal.created_at > holding.order.created_at,
            )
            .order_by(Signal.created_at, Signal.id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if sell is None:
        return None
    instrument_id = holding.order.instrument_id
    minute = await _first_minute(session, instrument_id, sell.created_at, MAX_FILL_WAIT)
    if minute is None and now - sell.created_at > PRICE_PATIENCE:
        # No 1m data (the stream was off): an exit must still happen, at the next hour's open.
        later = await _candles(session, instrument_id, "1h", sell.created_at, limit=1)
        minute = later[0] if later else None
    return minute


def _as_entry(fill: PaperFill) -> Entry:
    assert fill.price is not None and fill.quantity is not None and fill.fee is not None
    assert fill.stop is not None and fill.target is not None
    return Entry(fill.price, fill.quantity, fill.fee, fill.stop, fill.target)


async def _close_positions(
    session: AsyncSession, test: PaperTest, now: datetime, done: Counter[str]
) -> None:
    for holding in await holdings(session, test.id):
        if holding.entry is None or not holding.live:
            continue
        order, entry_ts = holding.order, holding.entry.ts
        timeframe = Timeframe(order.timeframe)
        length = timedelta(seconds=timeframe.seconds)
        sell = await _sell_price(session, holding, test.rule_version, now)
        start = floor_time(entry_ts, length)
        minutes: list[RawCandle] = []
        hours_to_read = {floor_time(entry_ts, HOUR)}
        if sell is not None:
            hours_to_read.add(floor_time(sell.ts, HOUR))
        for hour in sorted(hours_to_read):
            minutes += await _candles(session, order.instrument_id, "1m", hour, hour + HOUR)
        own = await _candles(session, order.instrument_id, timeframe.value, start)
        hours = (
            own
            if timeframe is Timeframe.H1
            else await _candles(session, order.instrument_id, "1h", start)
        )
        found = find_exit(
            _as_entry(holding.entry),
            entry_ts,
            length,
            Prices({c.ts: c for c in own}, {c.ts: c for c in hours}, minutes),
            sell=sell,
            now=now,
            fee_pct=test.fee_pct,
            slippage_bps=test.slippage_bps,
        )
        if found is None:
            continue
        session.add(
            PaperFill(
                order_id=order.id,
                kind="exit",
                ts=found.ts,
                price=found.price,
                quantity=holding.entry.quantity,
                fee=found.fee,
                pnl=found.pnl,
                reason=found.reason,
                created_at=now,
            )
        )
        await session.flush()
        done["closed"] += 1
        logger.info("paper_position_closed", order_id=order.id, reason=found.reason)


async def _fill_orders(
    session: AsyncSession, test: PaperTest, limits: RiskLimits, now: datetime, done: Counter[str]
) -> None:
    for holding in await holdings(session, test.id):
        if holding.entry is not None or not holding.live:
            continue
        order = holding.order
        minute = await _first_minute(session, order.instrument_id, order.created_at, MAX_FILL_WAIT)
        if minute is None:
            if now - order.created_at > PRICE_PATIENCE:
                await _cancel(session, order, now, "no_price", done)
            continue
        signal = (
            await session.execute(select(Signal).where(Signal.id == order.signal_id))
        ).scalar_one()
        instrument = (
            await session.execute(select(Instrument).where(Instrument.id == order.instrument_id))
        ).scalar_one()
        account = await holdings(session, test.id)
        realised = sum(
            (h.exit.pnl for h in account if h.exit is not None and h.exit.pnl is not None),
            Decimal(0),
        )
        tied_up = Decimal(0)
        for other in account:
            if other.entry is not None and other.live:
                held = _as_entry(other.entry)
                tied_up += held.quantity * held.price + held.fee
        equity = test.capital + realised
        entry = plan_entry(
            minute.open,
            signal.inputs.get("atr"),
            symbol=instrument.symbol,
            equity=equity,
            cash=equity - tied_up,
            limits=limits,
            fee_pct=test.fee_pct,
            slippage_bps=test.slippage_bps,
        )
        if isinstance(entry, Veto):
            await _cancel(session, order, now, entry.code, done)
            continue
        session.add(
            PaperFill(
                order_id=order.id,
                kind="entry",
                ts=minute.ts,
                price=entry.price,
                quantity=entry.quantity,
                fee=entry.fee,
                stop=entry.stop,
                target=entry.target,
                created_at=now,
            )
        )
        await session.flush()
        done["opened"] += 1
        logger.info("paper_position_opened", order_id=order.id, symbol=instrument.symbol)


async def _cancel(
    session: AsyncSession, order: PaperOrder, now: datetime, reason: str, done: Counter[str]
) -> None:
    session.add(
        PaperFill(order_id=order.id, kind="cancel", ts=now, reason=reason[:32], created_at=now)
    )
    await session.flush()
    done["cancelled"] += 1


async def _new_signals(session: AsyncSession, test: PaperTest) -> list[Signal]:
    ordered = select(PaperOrder.signal_id)
    return list(
        (
            await session.execute(
                select(Signal)
                .join(Instrument, Instrument.id == Signal.instrument_id)
                .where(
                    Instrument.venue == VENUE,
                    Instrument.symbol.in_(SYMBOLS),
                    Signal.timeframe.in_(TIMEFRAMES),
                    Signal.action == SignalAction.BUY.value,
                    Signal.rule_version == test.rule_version,
                    Signal.created_at >= test.started_at,
                    Signal.id.not_in(ordered),
                )
                .order_by(Signal.created_at, Signal.id)
            )
        ).scalars()
    )


def _refusal(
    signal: Signal,
    account: list[Holding],
    limits: RiskLimits,
    changed: list[str],
    kill_switch_on: bool,
    now: datetime,
) -> tuple[str, str]:
    """(status, reason) for a new BUY signal."""
    closed = signal.candle_ts + timedelta(seconds=Timeframe(signal.timeframe).seconds)
    if signal.created_at - closed > MAX_SIGNAL_DELAY:
        return "missed", "signal_late"
    if now - signal.created_at > MAX_ORDER_DELAY:
        return "missed", "account_late"
    if changed:
        return "skipped", "settings_differ"
    if kill_switch_on:
        return "skipped", "kill_switch"
    live = [h for h in account if h.live]
    if any(
        (h.order.instrument_id, h.order.timeframe) == (signal.instrument_id, signal.timeframe)
        for h in live
    ):
        return "skipped", "series_open"
    if len(live) >= limits.max_open_positions:
        return "skipped", "max_open_positions"
    return "accepted", ""


async def _take_signals(
    session: AsyncSession, test: PaperTest, limits: RiskLimits, now: datetime, done: Counter[str]
) -> None:
    changed = differences(test, limits)
    kill_switch_on = (await kill_switch_state(session)).active
    for signal in await _new_signals(session, test):
        if (signal.risk or {}).get("assessed") is not True:
            continue  # never an order for a signal the risk engine did not assess
        account = await holdings(session, test.id)
        status, reason = _refusal(signal, account, limits, changed, kill_switch_on, now)
        session.add(
            PaperOrder(
                test_id=test.id,
                signal_id=signal.id,
                instrument_id=signal.instrument_id,
                timeframe=signal.timeframe,
                status=status,
                reason=reason,
                created_at=now,
            )
        )
        await session.flush()
        done[status] += 1
        logger.info("paper_order", signal_id=signal.id, status=status, reason=reason)
    if changed:
        logger.warning("paper_settings_differ", changed=changed)


async def paper_step(
    sessions: async_sessionmaker[AsyncSession],
    limits: RiskLimits,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    """Advance the paper account. Returns what it did."""
    done: Counter[str] = Counter()
    async with sessions() as session:
        await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LOCK_KEY})
        now = now or datetime.now(UTC)
        running = await active_test(session)
        # Positions of an ended test are still followed to their exit; only the running test
        # opens anything.
        tests = (await session.execute(select(PaperTest).order_by(PaperTest.id))).scalars()
        for test in list(tests):
            await _close_positions(session, test, now, done)
        if running is not None:
            await _fill_orders(session, running, limits, now, done)
            await _close_positions(session, running, now, done)
            await _take_signals(session, running, limits, now, done)
        await session.commit()
    return dict(done)
