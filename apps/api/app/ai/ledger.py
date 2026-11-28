"""The spend cap. A call is allowed only if its worst-case cost still fits every limit; that
cost is reserved before the call and replaced by the real one afterwards. Periods are UTC."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.pricing import Usage
from app.data.models import AiCall

# Serialises "check the limits, then reserve" across every process using the database.
_LOCK_KEY = 0x41495450  # "AITP"


class BudgetExceededError(Exception):
    """The call was not made. `limit` names the limit that stopped it."""

    def __init__(self, limit: str) -> None:
        super().__init__(f"AI call refused: {limit} reached")
        self.limit = limit


@dataclass(frozen=True, slots=True)
class Limits:
    monthly_usd: Decimal
    daily_usd: Decimal
    daily_calls: dict[str, int]  # per purpose; a purpose without an entry is refused


@dataclass(frozen=True, slots=True)
class Spent:
    month_usd: Decimal
    day_usd: Decimal
    calls_today: int  # for the purpose being asked about


def check_limits(limits: Limits, spent: Spent, purpose: str, worst: Decimal) -> None:
    if spent.calls_today >= limits.daily_calls.get(purpose, 0):
        raise BudgetExceededError(f"daily call limit for {purpose}")
    if spent.month_usd + worst > limits.monthly_usd:
        raise BudgetExceededError("monthly budget")
    if spent.day_usd + worst > limits.daily_usd:
        raise BudgetExceededError("daily budget")


def period_starts(now: datetime) -> tuple[datetime, datetime]:
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return day.replace(day=1), day


class Ledger(Protocol):
    async def reserve(
        self, purpose: str, model: str, worst: Decimal, limits: Limits, now: datetime
    ) -> int: ...

    async def settle(
        self, call_id: int, status: str, cost: Decimal, usage: list[Usage], error: str | None
    ) -> None: ...


async def spent_since(session: AsyncSession, purpose: str, now: datetime) -> Spent:
    month, day = period_starts(now)
    total = func.coalesce(func.sum(AiCall.cost_usd), 0)
    row = (
        await session.execute(
            select(
                total,
                func.coalesce(func.sum(AiCall.cost_usd).filter(AiCall.created_at >= day), 0),
                # A call that failed unbilled still counts as an attempt, which stops a
                # broken job from retrying without end.
                func.count().filter(AiCall.created_at >= day, AiCall.purpose == purpose),
            ).where(AiCall.created_at >= month)
        )
    ).one()
    return Spent(Decimal(row[0]), Decimal(row[1]), int(row[2]))


class DbLedger:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def reserve(
        self, purpose: str, model: str, worst: Decimal, limits: Limits, now: datetime
    ) -> int:
        async with self._sessions() as session, session.begin():
            await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LOCK_KEY})
            check_limits(limits, await spent_since(session, purpose, now), purpose, worst)
            call = AiCall(
                created_at=now, purpose=purpose, model=model, status="reserved", cost_usd=worst
            )
            session.add(call)
            await session.flush()
            return call.id

    async def settle(
        self, call_id: int, status: str, cost: Decimal, usage: list[Usage], error: str | None
    ) -> None:
        async with self._sessions() as session, session.begin():
            await session.execute(
                update(AiCall)
                .where(AiCall.id == call_id)
                .values(
                    status=status,
                    cost_usd=cost,
                    input_tokens=sum(u.input_tokens for u in usage),
                    output_tokens=sum(u.output_tokens for u in usage),
                    cache_read_tokens=sum(u.cache_read_tokens for u in usage),
                    cache_write_tokens=sum(u.cache_write_tokens for u in usage),
                    error=error[:64] if error else None,
                )
            )
