"""The paper engine against a real database: one order per signal, no late or duplicate
trades, and exits worked out from stored candles."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.data.adapters.base import RawCandle
from app.data.models import (
    AssetClass,
    PaperFill,
    PaperOrder,
    Signal,
    SignalAction,
    Timeframe,
)
from app.data.repository import get_or_create_instrument, insert_candles
from app.data.universe import InstrumentSpec
from app.execution.account import active_test, end_test, start_test
from app.execution.engine import SYMBOLS, paper_step
from app.execution.portfolio import portfolio_state
from app.risk.killswitch import set_kill_switch
from app.risk.limits import RiskLimits
from app.signals.rules import RULE_VERSION, Decision, Reason
from app.signals.runner import HISTORY_CANDLES, run_signal
from tests.integration.test_market_tables import _migrate, _risk

pytestmark = pytest.mark.integration

MINUTE, HOUR = timedelta(minutes=1), timedelta(hours=1)


def _bar(ts: datetime, high: str = "101", low: str = "99") -> RawCandle:
    return RawCandle(ts, Decimal("100"), Decimal(high), Decimal(low), Decimal("100"), Decimal("1"))


class World:
    """A database with a running paper test whose clock starts at `start`."""

    def __init__(self, url: str, start: datetime, **limits: Any) -> None:
        self.engine = create_async_engine(url)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.start = start
        self.limits = RiskLimits(_env_file=None, **limits)
        self.ids: dict[str, int] = {}

    async def __aenter__(self) -> "World":
        async with self.sessions() as session:
            if await active_test(session) is not None:
                await end_test(session, "left over from another test")
            for symbol in SYMBOLS:
                spec = InstrumentSpec("binance", symbol, AssetClass.CRYPTO)
                self.ids[symbol] = (await get_or_create_instrument(session, spec)).id
            await session.commit()
            self.test = await start_test(session, self.limits, now=self.start)
        return self

    async def __aexit__(self, *_: object) -> None:
        async with self.sessions() as session:
            if await active_test(session) is not None:
                await end_test(session, "test finished")
        await self.engine.dispose()

    async def signal(
        self, symbol: str, candle_ts: datetime, made_at: datetime, action: str = "BUY"
    ) -> int:
        async with self.sessions() as session:
            signal = Signal(
                instrument_id=self.ids[symbol],
                timeframe="1h",
                candle_ts=candle_ts,
                action=action,
                confidence=Decimal("0.7"),
                reasons=[],
                inputs={"atr": 2.0},
                rule_version=RULE_VERSION,
                risk=_risk(action),
                created_at=made_at,
            )
            session.add(signal)
            await session.commit()
            return signal.id

    async def candles(self, symbol: str, timeframe: Timeframe, *bars: RawCandle) -> None:
        async with self.sessions() as session:
            await insert_candles(session, self.ids[symbol], timeframe, bars)

    async def step(self, now: datetime, limits: RiskLimits | None = None) -> dict[str, int]:
        return await paper_step(self.sessions, limits or self.limits, now=now)

    async def orders(self) -> list[tuple[str, str]]:
        async with self.sessions() as session:
            rows = await session.execute(
                select(PaperOrder).where(PaperOrder.test_id == self.test.id).order_by(PaperOrder.id)
            )
            return [(o.status, o.reason) for o in rows.scalars()]

    async def fills(self) -> list[PaperFill]:
        async with self.sessions() as session:
            rows = await session.execute(
                select(PaperFill)
                .join(PaperOrder)
                .where(PaperOrder.test_id == self.test.id)
                .order_by(PaperFill.id)
            )
            return list(rows.scalars())


def test_a_trade_opens_at_a_later_price_survives_restarts_and_closes_after_downtime(
    postgres_url: str,
) -> None:
    _migrate(postgres_url)
    hour = datetime(2031, 3, 1, 10, tzinfo=UTC)

    async def go() -> None:
        async with World(postgres_url, hour) as world:
            signal_at = hour + 10 * MINUTE
            await world.signal("BTC/USDT", hour - HOUR, signal_at)

            assert await world.step(signal_at) == {"accepted": 1}
            assert await world.step(signal_at + MINUTE) == {}  # no price yet, no second order
            await world.candles(
                "BTC/USDT",
                Timeframe.M1,
                _bar(hour + 5 * MINUTE, low="50"),  # before the order: never used
                _bar(hour + 11 * MINUTE),
            )
            assert await world.step(signal_at + 3 * MINUTE) == {"opened": 1}
            assert await world.step(signal_at + 4 * MINUTE) == {}

            entry = (await world.fills())[0]
            assert entry.ts == hour + 11 * MINUTE
            assert entry.price == Decimal("100.05")

            # The services were off for a day. The stop was hit three hours after the entry.
            await world.candles(
                "BTC/USDT",
                Timeframe.H1,
                _bar(hour),
                _bar(hour + HOUR),
                _bar(hour + 2 * HOUR),
                _bar(hour + 3 * HOUR, low="90"),
                _bar(hour + 4 * HOUR, high="200"),
            )
            back = hour + timedelta(days=1)
            assert await world.step(back) == {"closed": 1}
            assert await world.step(back) == {}
            exit_ = (await world.fills())[1]
            assert (exit_.kind, exit_.reason, exit_.ts) == ("exit", "stop", hour + 3 * HOUR)
            assert exit_.pnl is not None and exit_.pnl < 0

    asyncio.run(go())


def test_late_signals_limits_and_changed_settings_open_nothing(postgres_url: str) -> None:
    _migrate(postgres_url)
    hour = datetime(2032, 5, 1, 10, tzinfo=UTC)

    async def go() -> None:
        async with World(postgres_url, hour, max_open_positions=1) as world:
            # Made 90 minutes after its candle closed (the laptop had been asleep).
            await world.signal("BTC/USDT", hour - HOUR, hour + 90 * MINUTE)
            await world.step(hour + 91 * MINUTE)
            # Made on time, but the account only saw it 30 minutes later.
            await world.signal("ETH/USDT", hour + HOUR, hour + 2 * HOUR + 10 * MINUTE)
            await world.step(hour + 2 * HOUR + 40 * MINUTE)
            now = hour + 4 * HOUR + 10 * MINUTE
            await world.signal("BTC/USDT", hour + 3 * HOUR, now)
            await world.signal("ETH/USDT", hour + 3 * HOUR, now)
            await world.step(now)
            # No 1m price ever arrives for the accepted order: it is cancelled, not invented.
            assert await world.step(now + timedelta(hours=3)) == {"cancelled": 1}
            assert [(f.kind, f.reason) for f in await world.fills()] == [("cancel", "no_price")]

            later = now + 4 * HOUR
            await world.signal("PAXG/USDT", hour + 7 * HOUR, later)
            await world.step(later, RiskLimits(_env_file=None, max_open_positions=2))
            # The same series twice: the second BUY is skipped while the first is live.
            again = now + 6 * HOUR
            await world.signal("ETH/USDT", hour + 9 * HOUR, again)
            await world.step(again)
            await world.signal("ETH/USDT", hour + 10 * HOUR, again + HOUR)
            await world.step(again + HOUR)

            assert await world.orders() == [
                ("missed", "signal_late"),
                ("missed", "account_late"),
                ("accepted", ""),
                ("skipped", "max_open_positions"),
                ("skipped", "settings_differ"),
                ("accepted", ""),
                ("skipped", "series_open"),
            ]

    asyncio.run(go())


def test_a_sell_signal_closes_the_position_at_a_later_price(postgres_url: str) -> None:
    _migrate(postgres_url)
    hour = datetime(2033, 7, 1, 10, tzinfo=UTC)

    async def go() -> None:
        async with World(postgres_url, hour) as world:
            await world.signal("ETH/USDT", hour - HOUR, hour + 10 * MINUTE)
            await world.step(hour + 10 * MINUTE)
            await world.candles("ETH/USDT", Timeframe.M1, _bar(hour + 11 * MINUTE))
            await world.step(hour + 13 * MINUTE)
            sold_at = hour + HOUR + 10 * MINUTE
            await world.candles("ETH/USDT", Timeframe.H1, _bar(hour))
            await world.signal("ETH/USDT", hour, sold_at, action="SELL")
            await world.candles("ETH/USDT", Timeframe.M1, _bar(hour + HOUR + 11 * MINUTE))

            assert await world.step(hour + HOUR + 20 * MINUTE) == {"closed": 1}
            exit_ = (await world.fills())[1]
            assert (exit_.reason, exit_.ts) == ("signal", hour + HOUR + 11 * MINUTE)

    asyncio.run(go())


def test_signals_are_checked_against_the_paper_account(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _migrate(postgres_url)
    hour = datetime(2034, 9, 1, 10, tzinfo=UTC)
    limits = RiskLimits(_env_file=None, max_open_positions=1)
    monkeypatch.setattr("app.signals.runner.get_risk_limits", lambda: limits)
    monkeypatch.setattr(
        "app.signals.runner.evaluate",
        lambda *_: Decision(
            SignalAction.BUY, Decimal("0.8"), [Reason("t", "t", "buy")], {"atr": 2.0}
        ),
    )

    async def go() -> None:
        async with World(postgres_url, hour, max_open_positions=1) as world:
            await world.candles(
                "PAXG/USDT",
                Timeframe.H1,
                # As many as the signal job reads, so no other test's candles leave a "gap".
                *(_bar(hour - n * HOUR) for n in range(1, HISTORY_CANDLES + 1)),
            )
            await world.signal("BTC/USDT", hour - HOUR, hour + 10 * MINUTE)
            await world.step(hour + 10 * MINUTE)  # one position is now taken
            async with world.sessions() as session:
                state, tracked = await portfolio_state(session, limits, hour + 11 * MINUTE)
            assert (state.open_positions, state.trades_today, tracked) == (1, 1, True)

            spec = InstrumentSpec("binance", "PAXG/USDT", AssetClass.GOLD)
            result = await run_signal(world.sessions, spec, Timeframe.H1, now=hour + 12 * MINUTE)

            assert result is not None and result.action is SignalAction.NO_TRADE
            async with world.sessions() as session:
                stored = (
                    await session.execute(
                        select(Signal).where(
                            Signal.instrument_id == world.ids["PAXG/USDT"],
                            Signal.candle_ts == hour - HOUR,
                        )
                    )
                ).scalar_one()
            assert stored.risk["portfolio_tracked"] is True
            assert [v["code"] for v in stored.risk["vetoes"]] == ["max_open_positions"]

    asyncio.run(go())


def test_a_sell_waiting_for_its_price_stops_later_candles_from_closing_the_trade(
    postgres_url: str,
) -> None:
    _migrate(postgres_url)
    hour = datetime(2035, 2, 1, 10, tzinfo=UTC)

    async def go() -> None:
        async with World(postgres_url, hour) as world:
            await world.signal("BTC/USDT", hour - HOUR, hour + 10 * MINUTE)
            await world.step(hour + 10 * MINUTE)
            await world.candles("BTC/USDT", Timeframe.M1, _bar(hour + 11 * MINUTE))
            await world.step(hour + 13 * MINUTE)
            # SELL at 11:10 while the 1m stream is down; then a candle spikes through the target.
            await world.signal("BTC/USDT", hour, hour + HOUR + 10 * MINUTE, action="SELL")
            await world.candles(
                "BTC/USDT",
                Timeframe.H1,
                _bar(hour),
                _bar(hour + HOUR),
                _bar(hour + 2 * HOUR, high="200"),
            )

            assert await world.step(hour + 3 * HOUR + 2 * MINUTE) == {}  # still waiting
            assert await world.step(hour + 3 * HOUR + 20 * MINUTE) == {"closed": 1}
            exit_ = (await world.fills())[1]
            assert (exit_.reason, exit_.ts) == ("signal", hour + 2 * HOUR)

    asyncio.run(go())


@pytest.mark.parametrize("cause", ["kill_switch", "settings_differ"])
def test_an_accepted_order_is_not_filled_once_trading_is_no_longer_allowed(
    postgres_url: str, cause: str
) -> None:
    _migrate(postgres_url)
    hour = datetime(2036 if cause == "kill_switch" else 2037, 4, 1, 10, tzinfo=UTC)

    async def go() -> None:
        async with World(postgres_url, hour) as world:
            await world.signal("BTC/USDT", hour - HOUR, hour + 10 * MINUTE)
            await world.step(hour + 10 * MINUTE)
            await world.candles("BTC/USDT", Timeframe.M1, _bar(hour + 11 * MINUTE))
            limits = None
            if cause == "kill_switch":
                async with world.sessions() as session:
                    await set_kill_switch(session, active=True, actor="test", reason="testing")
            else:
                limits = RiskLimits(_env_file=None, risk_per_trade_pct=Decimal("2"))
            try:
                assert await world.step(hour + 13 * MINUTE, limits) == {"cancelled": 1}
                assert [(f.kind, f.reason) for f in await world.fills()] == [("cancel", cause)]
            finally:
                async with world.sessions() as session:
                    await set_kill_switch(session, active=False, actor="test", reason="done")

    asyncio.run(go())


def test_a_loss_seen_when_its_candle_closes_starts_the_cooldown_and_an_ended_test_is_tidied(
    postgres_url: str,
) -> None:
    _migrate(postgres_url)
    hour = datetime(2038, 6, 1, 10, tzinfo=UTC)
    overrides = {"cooldown_after_losses": 1, "cooldown_minutes": 60}

    async def go() -> None:
        async with World(postgres_url, hour, **overrides) as world:
            await world.signal("BTC/USDT", hour - HOUR, hour + 10 * MINUTE)
            await world.step(hour + 10 * MINUTE)
            await world.candles("BTC/USDT", Timeframe.M1, _bar(hour + 11 * MINUTE))
            await world.step(hour + 13 * MINUTE)
            await world.candles("BTC/USDT", Timeframe.H1, _bar(hour), _bar(hour + HOUR, low="90"))
            seen = hour + 2 * HOUR + 5 * MINUTE  # the 11:00 candle has just closed
            assert await world.step(seen) == {"closed": 1}
            async with world.sessions() as session:
                state, _ = await portfolio_state(session, world.limits, seen + 5 * MINUTE)
            assert state.in_cooldown

            # The same series signals again during the pause: skipped.
            again = hour + 2 * HOUR + 10 * MINUTE
            await world.signal("BTC/USDT", hour + HOUR, again)
            await world.step(again)
            assert (await world.orders())[-1] == ("skipped", "cooldown_after_losses")

            # An order still waiting when the test ends is cancelled, not left forever.
            later = hour + 5 * HOUR + 10 * MINUTE
            await world.signal("ETH/USDT", hour + 4 * HOUR, later)
            await world.step(later)
            async with world.sessions() as session:
                await end_test(session, "ending with an order waiting", now=later + MINUTE)
            assert await world.step(later + 5 * MINUTE) == {"cancelled": 1}
            assert (await world.fills())[-1].reason == "test_ended"

    asyncio.run(go())
