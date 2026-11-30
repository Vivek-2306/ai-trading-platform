"""Alerts from a real database: each one once, retries only when safe, old events ignored."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select

from app.alerts.job import send_alerts
from app.alerts.telegram import Outcome
from app.data.models import AlertDelivery, KillSwitchEvent, Timeframe
from app.risk.killswitch import set_kill_switch
from tests.integration.test_market_tables import _migrate
from tests.integration.test_paper_engine import MINUTE, World, _bar

pytestmark = pytest.mark.integration

HOUR = timedelta(hours=1)


class Fake:
    def __init__(self, *outcomes: Outcome) -> None:
        self.outcomes = list(outcomes)
        self.sent: list[str] = []

    async def send(self, message: str) -> Outcome:
        self.sent.append(message)
        return self.outcomes.pop(0) if self.outcomes else Outcome.SENT


def test_each_event_is_alerted_once(postgres_url: str) -> None:
    _migrate(postgres_url)
    # Earlier than the other paper tests: they share the database and read the newest candles.
    hour = datetime(2029, 8, 1, 10, tzinfo=UTC)

    async def go() -> None:
        async with World(postgres_url, hour) as world:
            now = hour + 14 * MINUTE
            for symbol in world.ids:  # fresh prices, so nothing is stale yet
                await world.candles(symbol, Timeframe.H1, _bar(hour - HOUR))
                await world.candles(symbol, Timeframe.M1, _bar(hour + 11 * MINUTE))
            await world.signal("BTC/USDT", hour - HOUR, hour + 10 * MINUTE)
            await world.step(hour + 10 * MINUTE)
            await world.step(hour + 13 * MINUTE)  # fills

            first = Fake()
            await send_alerts(world.sessions, first, now=now)
            second = Fake()
            await send_alerts(world.sessions, second, now=now + MINUTE)

            kinds = sorted(m.splitlines()[0] for m in first.sent)
            assert kinds == [
                "BUY signal: BTC/USDT 1h",
                "PAPER trade opened (simulated): BTC/USDT 1h",
            ]
            assert second.sent == []
            # No amounts, sizes or capital go to Telegram.
            joined = " ".join(first.sent)
            assert "quantity" not in joined and "1000" not in joined and "USDT of" not in joined

            # Stopped out; then the services go quiet for a day.
            await world.candles("BTC/USDT", Timeframe.H1, _bar(hour), _bar(hour + HOUR, low="90"))
            await world.step(hour + 2 * HOUR + 5 * MINUTE)
            third = Fake()
            await send_alerts(world.sessions, third, now=hour + 2 * HOUR + 6 * MINUTE)
            closed = [m for m in third.sent if m.startswith("PAPER trade closed")]
            assert len(closed) == 1 and "stop-loss" in closed[0] and "% after costs" in closed[0]
            assert not any(m.startswith("BUY signal") for m in third.sent)

            later = Fake()
            await send_alerts(world.sessions, later, now=hour + timedelta(days=1))
            stale = [m for m in later.sent if m.startswith("Stale data")]
            assert stale and not any("PAPER" in m for m in later.sent)  # old fills are not replayed
            again = Fake()
            await send_alerts(world.sessions, again, now=hour + timedelta(days=1, hours=1))
            assert again.sent == []  # one alert per outage

    asyncio.run(go())


def test_only_an_undelivered_alert_is_retried(postgres_url: str) -> None:
    _migrate(postgres_url)
    now = datetime(2029, 12, 1, tzinfo=UTC)

    async def go() -> None:
        async with World(postgres_url, now - HOUR) as world:
            async with world.sessions() as session:
                await session.execute(delete(AlertDelivery))
                event = KillSwitchEvent(
                    active=True, actor="test", reason="alert retry test", created_at=now
                )
                session.add(event)
                await session.commit()
                key = f"kill:{event.id}"

            def about_it(fake: Fake) -> int:
                return sum("alert retry test" in m for m in fake.sent)

            async def status() -> tuple[str, int]:
                async with world.sessions() as session:
                    row = (
                        await session.execute(select(AlertDelivery).where(AlertDelivery.key == key))
                    ).scalar_one()
                    return row.status, row.attempts

            down = Fake(Outcome.RETRY)
            assert await send_alerts(world.sessions, down, now=now) == {"retry": 1}
            assert await status() == ("retry", 1)
            for attempt in range(2, 9):  # a long outage does not use the alert up
                still_down = Fake(Outcome.RETRY)
                await send_alerts(world.sessions, still_down, now=now + attempt * MINUTE)
            assert await status() == ("retry", 8)
            past = Fake()  # once the event is old, it is no longer tried
            await send_alerts(world.sessions, past, now=now + timedelta(days=2))
            assert about_it(past) == 0

            async with world.sessions() as session:
                await session.execute(delete(AlertDelivery).where(AlertDelivery.key == key))
                await session.commit()
            # Two runs at the same moment: the claim lets only one of them send it.
            one, two = Fake(), Fake()
            await asyncio.gather(
                send_alerts(world.sessions, one, now=now + 15 * MINUTE),
                send_alerts(world.sessions, two, now=now + 15 * MINUTE),
            )
            assert about_it(one) + about_it(two) == 1
            async with world.sessions() as session:
                await session.execute(delete(AlertDelivery))
                await session.commit()
            lost = Fake(Outcome.UNKNOWN)
            await send_alerts(world.sessions, lost, now=now + 20 * MINUTE)
            assert len(lost.sent) == 1  # the run stops: the others are not risked
            after = Fake()
            await send_alerts(world.sessions, after, now=now + 25 * MINUTE)
            assert (about_it(lost), about_it(after)) == (1, 0)
            assert await status() == ("unknown", 1)
            async with world.sessions() as session:  # leave the shared database as it was
                await set_kill_switch(session, active=False, actor="test", reason="test done")

    asyncio.run(go())
