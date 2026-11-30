"""What is worth an alert, worked out from the database. Read-only.

Each alert has a key that stays the same however often it is found, which is how it is sent
only once. Only recent events count, so switching alerts on does not replay history. Messages
carry prices and percentages, never position sizes, amounts or capital.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.data.models import (
    Candle,
    Instrument,
    KillSwitchEvent,
    PaperFill,
    PaperOrder,
    Signal,
    SignalAction,
    Timeframe,
)
from app.execution.account import active_test
from app.execution.engine import MAX_SIGNAL_DELAY, SYMBOLS, VENUE
from app.risk.killswitch import kill_switch_state
from app.signals.rules import RULE_VERSION

SIGNAL_MAX_AGE = timedelta(hours=1)  # an older BUY is no longer news
FILL_MAX_AGE = timedelta(hours=6)
KILL_SWITCH_MAX_AGE = timedelta(hours=24)
# Newest candle closed longer ago than this: the prices are stale.
STALE_AFTER = {"1h": timedelta(hours=3), "1m": timedelta(minutes=30)}
_LENGTH = {"1h": timedelta(hours=1), "1m": timedelta(minutes=1)}
_FEEDS = {"1h": "hourly prices", "1m": "the live price feed"}


@dataclass(frozen=True, slots=True)
class Alert:
    key: str
    kind: str
    text: str


def number(value: Decimal | str) -> str:
    """A price without trailing zeros."""
    text = format(Decimal(value), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def clock(moment: datetime) -> str:
    return f"{moment:%Y-%m-%d %H:%M} UTC"


async def _buys(session: AsyncSession, now: datetime) -> list[Alert]:
    if (await kill_switch_state(session)).active:
        return []  # nothing is actionable
    rows = await session.execute(
        select(Signal, Instrument.symbol)
        .join(Instrument, Instrument.id == Signal.instrument_id)
        .where(
            Signal.action == SignalAction.BUY.value,
            Signal.rule_version == RULE_VERSION,
            Signal.created_at >= now - SIGNAL_MAX_AGE,
        )
        .order_by(Signal.id)
    )
    alerts = []
    for signal, symbol in rows.all():
        record = signal.risk or {}
        plan = record.get("plan")
        closed = signal.candle_ts + timedelta(seconds=Timeframe(signal.timeframe).seconds)
        if (
            record.get("assessed") is not True
            or not plan
            or signal.created_at - closed > MAX_SIGNAL_DELAY
        ):
            continue
        alerts.append(
            Alert(
                f"buy:{signal.id}",
                "buy_signal",
                f"BUY signal: {symbol} {signal.timeframe}\n"
                f"Entry near {number(plan['entry'])}, stop {number(plan['stop'])}, "
                f"target {number(plan['target'])}\n"
                f"Made {clock(signal.created_at)}.\n"
                "Research output from rules that have not passed testing. Not financial advice.",
            )
        )
    return alerts


async def _fills(session: AsyncSession, now: datetime) -> list[Alert]:
    rows = await session.execute(
        select(PaperFill, PaperOrder, Instrument.symbol)
        .join(PaperOrder, PaperOrder.id == PaperFill.order_id)
        .join(Instrument, Instrument.id == PaperOrder.instrument_id)
        .where(
            PaperFill.kind.in_(("entry", "exit")),
            PaperFill.created_at >= now - FILL_MAX_AGE,
        )
        .order_by(PaperFill.id)
    )
    alerts = []
    for fill, order, symbol in rows.all():
        assert fill.price is not None and fill.quantity is not None
        name = f"{symbol} {order.timeframe}"
        if fill.kind == "entry":
            assert fill.stop is not None and fill.target is not None
            message = (
                f"PAPER trade opened (simulated): {name}\n"
                f"At {number(fill.price)}, stop {number(fill.stop.quantize(Decimal('0.01')))}, "
                f"target {number(fill.target.quantize(Decimal('0.01')))}\n"
                f"Market time {clock(fill.ts)}."
            )
        else:
            entry = (
                await session.execute(
                    select(PaperFill).where(
                        PaperFill.order_id == fill.order_id, PaperFill.kind == "entry"
                    )
                )
            ).scalar_one()
            assert entry.price is not None and fill.pnl is not None
            result = fill.pnl / (fill.quantity * entry.price) * 100
            how = {"stop": "stop-loss", "target": "target", "signal": "SELL signal"}
            message = (
                f"PAPER trade closed (simulated): {name}\n"
                f"By {how.get(fill.reason, fill.reason)} at "
                f"{number(fill.price.quantize(Decimal('0.01')))}, {result:+.2f}% after costs\n"
                f"Market time {clock(fill.ts)}."
            )
        alerts.append(Alert(f"fill:{fill.id}", f"paper_{fill.kind}", message))
    return alerts


async def _kill_switch(session: AsyncSession, now: datetime) -> list[Alert]:
    rows = await session.execute(
        select(KillSwitchEvent)
        .where(KillSwitchEvent.created_at >= now - KILL_SWITCH_MAX_AGE)
        .order_by(KillSwitchEvent.id)
    )
    return [
        Alert(
            f"kill:{event.id}",
            "kill_switch",
            f"Kill switch {'ON: nothing is actionable' if event.active else 'OFF'}\n"
            f"Reason: {event.reason[:300]}\n{clock(event.created_at)}",
        )
        for event in rows.scalars()
    ]


async def _stale(session: AsyncSession, now: datetime) -> list[Alert]:
    instruments = (
        await session.execute(
            select(Instrument).where(Instrument.venue == VENUE, Instrument.symbol.in_(SYMBOLS))
        )
    ).scalars()
    # A running paper test needs the live feed even if it never produced a candle.
    testing = await active_test(session) is not None
    alerts = []
    for instrument in list(instruments):
        for timeframe, limit in STALE_AFTER.items():
            newest = (
                await session.execute(
                    select(Candle.ts)
                    .where(Candle.instrument_id == instrument.id, Candle.timeframe == timeframe)
                    .order_by(Candle.ts.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if newest is None and testing and timeframe == "1m":
                alerts.append(
                    Alert(
                        f"stale:{instrument.symbol}:1m:never",
                        "stale_data",
                        f"Stale data: {instrument.symbol}\nThe live price feed has stored nothing, "
                        "and the paper test needs it to open trades. Is the stream running?",
                    )
                )
            if newest is None or now - (newest + _LENGTH[timeframe]) <= limit:
                continue
            # Keyed by the last candle: one alert per outage.
            alerts.append(
                Alert(
                    f"stale:{instrument.symbol}:{timeframe}:{newest:%Y%m%dT%H%M}",
                    "stale_data",
                    f"Stale data: {instrument.symbol}\n"
                    f"Nothing new from {_FEEDS[timeframe]} since "
                    f"{clock(newest + _LENGTH[timeframe])}. Check that the services are running.",
                )
            )
    return alerts


async def pending_alerts(session: AsyncSession, now: datetime) -> list[Alert]:
    """Everything recent enough to alert about, whether or not it was already sent."""
    return [
        *await _kill_switch(session, now),
        *await _fills(session, now),
        *await _buys(session, now),
        *await _stale(session, now),
    ]
