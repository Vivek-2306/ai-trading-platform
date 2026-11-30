"""Send each alert once.

An alert is claimed in the database before it is sent. If the process dies mid-send, or
Telegram's answer is lost, it is not sent again: a missed alert is better than repeats. An
attempt that certainly did not arrive is retried for as long as the event is still recent.
"""

from collections import Counter
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.alerts.events import Alert, pending_alerts
from app.alerts.telegram import Outcome
from app.data.models import AlertDelivery

MAX_PER_RUN = 15  # Telegram limits how fast one chat may receive


class Sender(Protocol):
    async def send(self, message: str) -> Outcome: ...


async def _claim(session: AsyncSession, alert: Alert, now: datetime) -> bool:
    """True if this run, and no other, should send the alert."""
    new = await session.execute(
        insert(AlertDelivery)
        .values(
            key=alert.key,
            kind=alert.kind,
            status="sending",
            attempts=1,
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_nothing()
        .returning(AlertDelivery.key)
    )
    claimed = new.first() is not None
    if not claimed:
        again = await session.execute(
            update(AlertDelivery)
            .where(AlertDelivery.key == alert.key, AlertDelivery.status == Outcome.RETRY.value)
            .values(status="sending", attempts=AlertDelivery.attempts + 1, updated_at=now)
            .returning(AlertDelivery.key)
        )
        claimed = again.first() is not None
    await session.commit()
    return claimed


async def send_alerts(
    sessions: async_sessionmaker[AsyncSession],
    sender: Sender,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    now = now or datetime.now(UTC)
    done: Counter[str] = Counter()
    async with sessions() as session:
        for alert in await pending_alerts(session, now):
            if not await _claim(session, alert, now):
                continue
            outcome = await sender.send(alert.text)
            await session.execute(
                update(AlertDelivery)
                .where(AlertDelivery.key == alert.key)
                .values(status=outcome.value, updated_at=now)
            )
            await session.commit()
            done[outcome.value] += 1
            # Stop at the first sign of trouble: during an outage, carrying on would mark alert
            # after alert as lost. The rest wait for the next run.
            if outcome in (Outcome.RETRY, Outcome.UNKNOWN) or sum(done.values()) >= MAX_PER_RUN:
                break
    return dict(done)
