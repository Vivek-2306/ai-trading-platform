"""The paper account's rules, enforced by the database itself."""

import asyncio
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.data.models import AssetClass, Instrument, PaperFill, PaperOrder, Signal
from app.execution.account import PaperError, active_test, end_test, start_test
from app.risk.limits import RiskLimits
from tests.integration.test_market_tables import T0, _migrate, _risk

pytestmark = pytest.mark.integration


async def _signal(session: AsyncSession, action: str, version: str) -> Signal:
    instrument = Instrument(
        venue=version, symbol=f"X/{action}", asset_class=AssetClass.CRYPTO.value
    )
    session.add(instrument)
    await session.flush()
    signal = Signal(
        instrument_id=instrument.id,
        timeframe="1h",
        candle_ts=T0,
        action=action,
        confidence=Decimal("0.7"),
        reasons=[],
        inputs={},
        rule_version=version,
        risk=_risk(action),
    )
    session.add(signal)
    await session.flush()
    return signal


def _order(test_id: int, signal: Signal, status: str = "accepted") -> PaperOrder:
    return PaperOrder(
        test_id=test_id,
        signal_id=signal.id,
        instrument_id=signal.instrument_id,
        timeframe=signal.timeframe,
        status=status,
        created_at=T0,
    )


def _fill(order_id: int, kind: str, **overrides: object) -> PaperFill:
    values: dict[str, object] = {"order_id": order_id, "kind": kind, "ts": T0, "created_at": T0}
    if kind != "cancel":
        values |= {"price": Decimal("100"), "quantity": Decimal("1"), "fee": Decimal("0.1")}
    if kind == "entry":
        values |= {"stop": Decimal("97"), "target": Decimal("106")}
    if kind == "exit":
        values |= {"pnl": Decimal("-3.2"), "reason": "stop"}
    return PaperFill(**(values | overrides))


def test_one_test_at_a_time_and_history_cannot_be_rewritten(postgres_url: str) -> None:
    _migrate(postgres_url)
    limits = RiskLimits(_env_file=None)

    async def go() -> None:
        engine = create_async_engine(postgres_url)
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def refused(*rows: object) -> None:
            async with sessions() as session:
                session.add_all(rows)
                with pytest.raises((IntegrityError, DBAPIError)):
                    await session.commit()

        async def refused_sql(statement: str) -> None:
            async with sessions() as session:
                with pytest.raises((IntegrityError, DBAPIError)):
                    await session.execute(text(statement))
                    await session.commit()

        try:
            async with sessions() as session:
                if await active_test(session) is not None:
                    await end_test(session, "left over from another test")
                test = await start_test(session, limits, now=T0)
            async with sessions() as session:
                with pytest.raises(PaperError, match="already running"):
                    await start_test(session, limits)

            version = f"paper-{uuid4().hex[:8]}"
            async with sessions() as session:
                buy = await _signal(session, "BUY", version)
                hold = await _signal(session, "HOLD", version)
                await session.commit()

            await refused(_order(test.id, hold))  # not a BUY
            wrong = _order(test.id, buy)
            wrong.timeframe = "1d"
            await refused(wrong)  # not the signal's own series
            async with sessions() as session:
                order = _order(test.id, buy)
                session.add(order)
                await session.commit()
            await refused(_order(test.id, buy))  # one order per signal
            await refused(_fill(order.id, "exit"))  # no entry yet
            await refused(_fill(order.id, "entry", stop=None))
            await refused(_fill(order.id, "entry", price=None))
            async with sessions() as session:
                session.add(_fill(order.id, "entry"))
                await session.commit()
            await refused(_fill(order.id, "entry"))
            await refused(_fill(order.id, "cancel"))  # already filled
            async with sessions() as session:
                session.add(_fill(order.id, "exit"))
                await session.commit()
            await refused(_fill(order.id, "exit", ts=T0 + timedelta(hours=1)))

            for table in ("paper_tests", "paper_orders", "paper_fills"):
                await refused_sql(f"DELETE FROM {table}")
                await refused_sql(f"TRUNCATE {table} CASCADE")
            await refused_sql("UPDATE paper_fills SET pnl = 100")
            await refused_sql("UPDATE paper_orders SET status = 'skipped'")
            await refused_sql("UPDATE paper_tests SET capital = capital * 2")
            await refused_sql(
                "UPDATE paper_tests SET capital = 1, ended_at = now(), end_reason = 'sneaky'"
            )

            async with sessions() as session:
                ended = await end_test(session, "done with this one", now=T0 + timedelta(days=1))
            assert ended.ended_at is not None
            await refused_sql("UPDATE paper_tests SET ended_at = NULL, end_reason = NULL")
            async with sessions() as session:
                with pytest.raises(PaperError, match="no paper test"):
                    await end_test(session, "nothing to end")
        finally:
            await engine.dispose()

    asyncio.run(go())
