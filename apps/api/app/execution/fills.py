"""The fill arithmetic of the paper account: pure functions, no database.

Costs and exit rules are the backtest's own: slippage against us on market fills, a fee on every
fill, the stop checked before the target in one candle, a gap below the stop filled at the open,
and a target filled only when price trades through it.

One difference from a backtest, forced by live trading: a position starts part-way through a
candle. Prices from before the entry must never close it, so the walk uses 1m candles until it
reaches an hour boundary, 1h candles until it reaches a candle boundary, and then the position's
own candles. A SELL that fills part-way through a candle is handled the same way, in reverse.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.backtest.engine import _affordable, _fee, _slip
from app.data.adapters.base import RawCandle
from app.risk.limits import RiskLimits
from app.risk.plan import Veto, plan_long
from app.risk.sizing import position_size, quantity_step

MINUTE = timedelta(minutes=1)
HOUR = timedelta(hours=1)
# How long after an hour ends its 1m candles may still arrive (the stream's gap repair).
MINUTE_GRACE = timedelta(minutes=15)
# A candle still missing this long after it should have closed, while later ones are stored, is
# treated as never published (it happens in exchange outages) and skipped, as a backtest does.
GAP_PATIENCE = timedelta(hours=24)


@dataclass(frozen=True, slots=True)
class Entry:
    price: Decimal
    quantity: Decimal
    fee: Decimal
    stop: Decimal
    target: Decimal


@dataclass(frozen=True, slots=True)
class Exit:
    ts: datetime
    price: Decimal
    fee: Decimal
    pnl: Decimal  # net of both fees
    reason: str  # "stop", "target" or "signal"
    # When the market had shown it: the close of the candle that hit it (a SELL: its fill).
    # The loss limits are timed from this, not from the candle's open.
    known_at: datetime
    gaps_skipped: tuple[datetime, ...] = ()


@dataclass(frozen=True, slots=True)
class Prices:
    """Stored candles by open time. For a 1h position `own` and `hours` hold the same candles."""

    own: Mapping[datetime, RawCandle]
    hours: Mapping[datetime, RawCandle]
    minutes: Sequence[RawCandle]  # oldest first


def plan_entry(
    market_price: Decimal,
    atr: float | None,
    *,
    symbol: str,
    equity: Decimal,
    cash: Decimal,
    limits: RiskLimits,
    fee_pct: Decimal,
    slippage_bps: Decimal,
) -> Entry | Veto:
    """Re-plan from the real fill price, as the backtest does. Never spends more than `cash`."""
    price = _slip(market_price, slippage_bps, "buy")
    plan = plan_long(
        price,
        atr,
        stop_atr_multiple=limits.stop_atr_multiple,
        target_atr_multiple=limits.target_atr_multiple,
        min_risk_reward=limits.min_risk_reward,
        max_stop_distance_pct=limits.max_stop_distance_pct,
    )
    if isinstance(plan, Veto):
        return plan
    step = quantity_step(symbol)
    size = position_size(
        capital=max(equity, Decimal(0)),
        risk_pct=limits.risk_per_trade_pct,
        entry=plan.entry,
        stop=plan.stop,
        max_capital_share_pct=limits.max_capital_share_pct,
        step=step,
    )
    if isinstance(size, Veto):
        return size
    quantity = _affordable(size, price, max(cash, Decimal(0)), fee_pct, step)
    if quantity <= 0:
        return Veto("no_cash", "There is not enough paper cash left for this trade.")
    return Entry(price, quantity, _fee(quantity * price, fee_pct), plan.stop, plan.target)


def close_position(
    entry: Entry,
    ts: datetime,
    market_price: Decimal,
    reason: str,
    *,
    fee_pct: Decimal,
    slippage_bps: Decimal,
    known_at: datetime | None = None,
    gaps_skipped: tuple[datetime, ...] = (),
) -> Exit:
    # A target is a resting limit order (no slippage); a stop or a signal exit is a market fill.
    price = market_price if reason == "target" else _slip(market_price, slippage_bps, "sell")
    proceeds = entry.quantity * price
    fee = _fee(proceeds, fee_pct)
    pnl = proceeds - fee - (entry.quantity * entry.price + entry.fee)
    return Exit(ts, price, fee, pnl, reason, known_at or ts, gaps_skipped)


def floor_time(ts: datetime, step: timedelta) -> datetime:
    seconds = int(step.total_seconds())
    return datetime.fromtimestamp(int(ts.timestamp()) // seconds * seconds, tz=UTC)


def find_exit(
    entry: Entry,
    entry_ts: datetime,
    candle_length: timedelta,
    prices: Prices,
    *,
    sell: RawCandle | None,
    now: datetime,
    fee_pct: Decimal,
    slippage_bps: Decimal,
    sell_pending_since: datetime | None = None,
) -> Exit | None:
    """The first exit after `entry_ts`, or None if the position is still open (or the candles
    needed to know are not stored yet).

    `sell` is the 1m candle at whose open a SELL fills. `sell_pending_since` is the time of a
    SELL whose price is not stored yet: nothing after it may close the position, because the
    SELL gets there first."""
    gaps: list[datetime] = []

    def done(ts: datetime, price: Decimal, reason: str, known_at: datetime) -> Exit:
        return close_position(
            entry,
            ts,
            price,
            reason,
            fee_pct=fee_pct,
            slippage_bps=slippage_bps,
            known_at=known_at,
            gaps_skipped=tuple(gaps),
        )

    def hit(candle: RawCandle, length: timedelta) -> Exit | None:
        if candle.low <= entry.stop:
            return done(candle.ts, min(entry.stop, candle.open), "stop", candle.ts + length)
        if candle.high > entry.target:
            return done(candle.ts, entry.target, "target", candle.ts + length)
        return None

    def never_published(
        stored: Mapping[datetime, RawCandle], ts: datetime, length: timedelta
    ) -> bool:
        return now >= ts + length + GAP_PATIENCE and any(later > ts for later in stored)

    end = sell.ts if sell is not None else sell_pending_since
    cursor = entry_ts
    while True:
        if sell is not None and cursor >= sell.ts:
            return done(sell.ts, sell.open, "signal", sell.ts)
        if end is not None and cursor >= end:
            return None  # waiting for the SELL's price
        if cursor == floor_time(cursor, candle_length) and (
            end is None or cursor + candle_length <= end
        ):
            stored, length = prices.own, candle_length
        elif cursor == floor_time(cursor, HOUR) and (end is None or cursor + HOUR <= end):
            stored, length = prices.hours, HOUR
        else:
            hour = floor_time(cursor, HOUR)
            bound = hour + HOUR if end is None else min(hour + HOUR, end)
            for minute in prices.minutes:
                if cursor <= minute.ts < bound and (found := hit(minute, MINUTE)):
                    return found
            if bound != end:
                # Move on only once the hour is complete.
                whole = prices.hours.get(hour)
                if now < hour + HOUR + MINUTE_GRACE or (
                    whole is None and not never_published(prices.hours, hour, HOUR)
                ):
                    return None
                if whole is None:
                    gaps.append(hour)
                elif _unexplained_stop(entry.stop, whole, prices.minutes, cursor, bound):
                    return done(hour, entry.stop, "stop", hour + HOUR)
            cursor = bound
            continue
        block = stored.get(cursor)
        if block is None:
            if not never_published(stored, cursor, length):
                return None  # not closed yet, or a gap the data jobs still have to fill
            gaps.append(cursor)
        elif found := hit(block, length):
            return found
        cursor += length


def _unexplained_stop(
    stop: Decimal,
    whole_hour: RawCandle,
    minutes: Sequence[RawCandle],
    since: datetime,
    until: datetime,
) -> bool:
    """The hour reached the stop, no stored minute shows when, and minutes after the entry are
    missing. It may have happened while we held the position, so count it (the cautious choice,
    like a candle touching both stop and target)."""
    if whole_hour.low > stop:
        return False
    hour = whole_hour.ts
    inside = [m for m in minutes if hour <= m.ts < hour + HOUR]
    if any(m.low <= stop for m in inside):
        return False  # a stored minute explains it, and none after the entry did (no hit)
    held = sum(1 for m in inside if since <= m.ts < until)
    return held < (until - since) // MINUTE
