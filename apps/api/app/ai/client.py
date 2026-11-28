"""Every AI call goes through here: limits first, then the call, then the books."""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.ledger import DbLedger, Ledger, Limits
from app.ai.pricing import MAX_INPUT_TOKENS, UnknownModelError, cost, worst_case_cost
from app.ai.transport import AIRequest, AnthropicTransport, Transport, TransportError
from app.core.config import Settings
from app.core.logging import get_logger

logger = get_logger(__name__)

# Room for the schema and the framing the API adds around a request.
_OVERHEAD_TOKENS = 1000


class AIError(Exception):
    """The call gave no usable answer."""

    def __init__(self, message: str, *, maybe_billed: bool = False) -> None:
        super().__init__(message)
        self.maybe_billed = maybe_billed


class AIBadReplyError(AIError):
    """The model answered (and was paid) but the answer is unusable. Asking the same thing
    again would most likely pay for the same result, so callers must not retry it."""

    def __init__(self, message: str) -> None:
        super().__init__(message, maybe_billed=True)


class AIRefusedError(AIBadReplyError):
    """The model declined."""


@dataclass(frozen=True, slots=True)
class AIResult:
    data: dict[str, Any]
    model: str  # the model that answered
    cost_usd: Decimal


def input_token_bound(request: AIRequest) -> int:
    """An upper bound, not an estimate: a token is at least one byte of text."""
    text = request.system + request.user + json.dumps(request.schema)
    return len(text.encode()) + _OVERHEAD_TOKENS


def limits_from(settings: Settings) -> Limits:
    return Limits(
        monthly_usd=settings.ai_monthly_budget_usd,
        daily_usd=settings.ai_daily_budget_usd,
        daily_calls={
            "news_score": settings.ai_max_news_scored_per_day,
            "signal_explanation": settings.ai_max_explanations_per_day,
            "embedding": settings.ai_max_embedding_batches_per_day,
        },
    )


class AIClient:
    def __init__(
        self,
        ledger: Ledger,
        transport: Transport,
        limits: Limits,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._ledger = ledger
        self._transport = transport
        self._limits = limits
        self._clock = clock

    async def call(self, request: AIRequest) -> AIResult:
        """Raises BudgetExceededError (nothing sent), AIRefusedError or AIError."""
        tokens = input_token_bound(request)
        if tokens > MAX_INPUT_TOKENS:
            raise AIError("prompt is too long")
        worst = worst_case_cost(request.model, tokens, request.max_tokens)
        call_id = await self._ledger.reserve(
            request.purpose, request.model, worst, self._limits, self._clock()
        )
        try:
            reply = await self._transport.send(request)
        except TransportError as error:
            status, charged = ("unknown", worst) if error.maybe_billed else ("failed", Decimal(0))
            await self._ledger.settle(call_id, status, charged, [], error.kind)
            logger.warning("ai_call_failed", purpose=request.purpose, error=error.kind)
            raise AIError(error.kind, maybe_billed=error.maybe_billed) from None
        # Anything else propagates and leaves the reservation in place, counted in full.

        try:
            charged = sum((cost(u) for u in reply.usage), Decimal(0))
        except UnknownModelError:
            # A fallback answered with a model we have no price for: keep the worst case.
            await self._ledger.settle(call_id, "unknown", worst, reply.usage, "unpriced model")
            logger.error("ai_unpriced_model", models=[u.model for u in reply.usage])
            raise AIBadReplyError("reply from a model without a price") from None
        status = "refused" if reply.stop_reason == "refusal" else "ok"
        error_code = None if reply.stop_reason == "end_turn" else reply.stop_reason
        await self._ledger.settle(call_id, status, charged, reply.usage, error_code)
        logger.info(
            "ai_call",
            purpose=request.purpose,
            model=reply.usage[-1].model,
            stop_reason=reply.stop_reason,
            input_tokens=sum(u.input_tokens for u in reply.usage),
            output_tokens=sum(u.output_tokens for u in reply.usage),
            cost_usd=str(charged),
        )
        if status == "refused":
            raise AIRefusedError("the model declined")
        if reply.stop_reason != "end_turn":
            raise AIBadReplyError(f"incomplete reply: {reply.stop_reason}")
        try:
            data = json.loads(reply.text)
        except ValueError:
            raise AIBadReplyError("reply is not JSON") from None
        if not isinstance(data, dict):
            raise AIBadReplyError("reply is not a JSON object")
        return AIResult(data, reply.usage[-1].model, charged)


def build_client(
    settings: Settings, sessions: async_sessionmaker[AsyncSession]
) -> tuple[AIClient, AnthropicTransport] | None:
    """None without an API key: the AI features are then off. Close the transport after use."""
    if settings.anthropic_api_key is None:
        return None
    transport = AnthropicTransport(settings.anthropic_api_key.get_secret_value())
    return AIClient(DbLedger(sessions), transport, limits_from(settings)), transport
