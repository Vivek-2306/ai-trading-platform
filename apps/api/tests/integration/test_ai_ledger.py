"""The spend ledger against a real database, including concurrent reservations."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.ai.ledger import BudgetExceededError, DbLedger, Limits, spent_since
from app.ai.pricing import Usage
from app.data.models import AiCall
from tests.integration.test_market_tables import _migrate

pytestmark = pytest.mark.integration

NOW = datetime(2031, 3, 5, 12, tzinfo=UTC)


def test_concurrent_calls_cannot_share_the_last_of_the_budget(postgres_url: str) -> None:
    _migrate(postgres_url)
    limits = Limits(Decimal("1"), Decimal("1"), {"news_score": 100})

    async def go() -> None:
        engine = create_async_engine(postgres_url)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        ledger = DbLedger(sessions)
        try:
            results = await asyncio.gather(
                *(ledger.reserve("news_score", "m", Decimal("0.3"), limits, NOW) for _ in range(8)),
                return_exceptions=True,
            )
            ids = [r for r in results if isinstance(r, int)]
            assert len(ids) == 3
            assert all(isinstance(r, BudgetExceededError) for r in results if r not in ids)

            usage = [Usage("m", 10, 20, 1, 2), Usage("m", 1, 1)]
            await ledger.settle(ids[0], "ok", Decimal("0.000123"), usage, None)
            async with sessions() as session:
                spent = await spent_since(session, "news_score", NOW)
                row = (
                    await session.execute(select(AiCall).where(AiCall.id == ids[0]))
                ).scalar_one()
            assert spent.day_usd == Decimal("0.600123")
            assert (row.input_tokens, row.output_tokens, row.cache_write_tokens) == (11, 21, 2)
        finally:
            async with sessions() as session, session.begin():
                await session.execute(delete(AiCall))
            await engine.dispose()

    asyncio.run(go())
