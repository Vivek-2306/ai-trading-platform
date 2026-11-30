"""Results from a real database: coverage, the API, and a verdict recorded once."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.api.paper import paper_results, paper_trades
from app.data.models import PaperVerdict, Timeframe
from app.execution import report
from app.execution.report import latest_test, record_verdicts, render, results, stored_through
from tests.integration.test_market_tables import _migrate
from tests.integration.test_paper_engine import MINUTE, World, _bar

pytestmark = pytest.mark.integration

HOUR, DAY = timedelta(hours=1), timedelta(days=1)


def test_results_coverage_and_a_verdict_that_is_recorded_once(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _migrate(postgres_url)
    hour = datetime(2040, 3, 1, 10, tzinfo=UTC)
    monkeypatch.setattr(report, "MIN_TRADES", 1)
    monkeypatch.setattr(report, "MIN_DAYS", 1)

    async def go() -> None:
        async with World(postgres_url, hour) as world:
            # One trade: bought at 10:11, stopped out in the 11:00 candle.
            await world.signal("BTC/USDT", hour - HOUR, hour + 10 * MINUTE)
            await world.step(hour + 10 * MINUTE)
            await world.candles("BTC/USDT", Timeframe.M1, _bar(hour + 11 * MINUTE))
            await world.step(hour + 13 * MINUTE)
            await world.candles("BTC/USDT", Timeframe.H1, _bar(hour), _bar(hour + HOUR, low="90"))
            await world.step(hour + 2 * HOUR + 5 * MINUTE)
            for symbol in ("ETH/USDT", "PAXG/USDT"):
                await world.candles(symbol, Timeframe.H1, _bar(hour), _bar(hour + HOUR))
            # One hourly signal on time, one made late; the rest of the hours have none.
            await world.signal("ETH/USDT", hour + HOUR, hour + 2 * HOUR + 10 * MINUTE, "HOLD")
            await world.signal("ETH/USDT", hour, hour + 3 * HOUR, action="HOLD")

            async with world.sessions() as session:
                test = await latest_test(session)
                assert test is not None
                early = await results(session, test, hour + 3 * HOUR + 30 * MINUTE)
            assert early.status == "too_early" and early.verdict is None
            assert early.current.closed_trades == 1
            hourly = early.coverage[0]
            assert (hourly.timeframe, hourly.expected) == ("1h", 6)
            assert (hourly.on_time, hourly.late, hourly.missing) == (1, 1, 4)

            moment = hour + DAY  # day 1 is after the one trade closed

            async def record(now: datetime) -> list[str]:
                return await record_verdicts(
                    world.sessions, await stored_through(world.sessions), now=now
                )

            assert await record(moment + 2 * HOUR) == []  # not settled yet
            settled = moment + 27 * HOUR
            # Settled, but the candles up to the decision time are not stored: wait.
            assert await record(settled) == []
            before_the_data = await stored_through(world.sessions)
            async with world.sessions() as session:
                waiting = await results(session, test, settled)
            assert waiting.status == "waiting_for_data"
            for symbol in world.ids:
                await world.candles(symbol, Timeframe.H1, _bar(moment - HOUR))
                await world.candles(symbol, Timeframe.D1, _bar(moment.replace(hour=0) - DAY))

            # The candles arrived after the paper step looked: still not ready.
            assert await record_verdicts(world.sessions, before_the_data, now=settled) == []
            assert await record(settled) == ["fail"]
            assert await record(settled + DAY) == []

            async with world.sessions() as session:
                stored = (
                    await session.execute(
                        select(PaperVerdict).where(PaperVerdict.test_id == test.id)
                    )
                ).scalar_one()
                assert (stored.status, stored.decided_as_of) == ("fail", moment)
                final = await results(session, test, settled + DAY)
                assert final.status == "fail"
                shown = render(final)
                assert "## Verdict: FAILED" in shown and "1 late, " in shown
                api = await paper_results(session, test.id)
                trades = await paper_trades(session, test.id, 10)
            assert api.status == "fail" and api.verdict is not None and api.performance
            assert api.test is not None and api.test.capital == Decimal("1000")
            assert (trades.closed_total, trades.open) == (1, [])
            assert trades.closed[0].exit_reason == "stop" and trades.closed[0].pnl is not None
            for statement in ("UPDATE paper_verdicts SET status = 'pass'",
                              "DELETE FROM paper_verdicts"):  # fmt: skip
                async with world.sessions() as session:
                    with pytest.raises((IntegrityError, DBAPIError)):
                        await session.execute(text(statement))
                        await session.commit()

    asyncio.run(go())
