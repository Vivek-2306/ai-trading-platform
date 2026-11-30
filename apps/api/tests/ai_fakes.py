"""An in-memory ledger and a scripted transport, so tests never make a paid call."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from app.ai.ledger import Limits, Spent, check_limits, period_starts
from app.ai.pricing import Usage
from app.ai.transport import AIRequest, RawReply

LIMITS = Limits(
    monthly_usd=Decimal("5"),
    daily_usd=Decimal("1"),
    daily_calls={"news_score": 100, "signal_explanation": 5},
)


@dataclass
class Row:
    at: datetime
    purpose: str
    cost: Decimal
    model: str = "m"
    status: str = "reserved"
    error: str | None = None


class MemoryLedger:
    def __init__(self) -> None:
        self.rows: list[Row] = []

    async def reserve(
        self, purpose: str, model: str, worst: Decimal, limits: Limits, now: datetime
    ) -> int:
        month, day = period_starts(now)
        mine = [r for r in self.rows if r.at >= month]
        today = [r for r in mine if r.at >= day]
        spent = Spent(
            sum((r.cost for r in mine), Decimal(0)),
            sum((r.cost for r in today), Decimal(0)),
            sum(r.purpose == purpose for r in today),
        )
        check_limits(limits, spent, purpose, worst)
        self.rows.append(Row(now, purpose, worst, model))
        return len(self.rows) - 1

    async def settle(
        self, call_id: int, status: str, cost: Decimal, usage: list[Usage], error: str | None
    ) -> None:
        row = self.rows[call_id]
        row.status, row.cost, row.error = status, cost, error


class FakeTransport:
    """Returns each scripted item in turn; an exception is raised, a reply returned."""

    def __init__(self, *script: RawReply | Exception) -> None:
        self.script = list(script)
        self.requests: list[AIRequest] = []

    async def send(self, request: AIRequest) -> RawReply:
        self.requests.append(request)
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, Exception):
            raise item
        return item


def reply(
    text: str = '{"ok": true}', stop: str = "end_turn", model: str = "claude-haiku-5-5"
) -> RawReply:
    return RawReply(text, stop, [Usage(model, input_tokens=1500, output_tokens=200)])
