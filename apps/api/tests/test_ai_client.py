"""The spend cap and the AI client. No test here can make a paid call."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest

from app.ai.client import (
    AIBadReplyError,
    AIClient,
    AIError,
    AIRefusedError,
    build_client,
    input_token_bound,
    limits_from,
)
from app.ai.ledger import BudgetExceededError, Limits, Spent, check_limits, period_starts
from app.ai.pricing import UnknownModelError, Usage, cost, worst_case_cost
from app.ai.transport import AIRequest, AnthropicTransport, TransportError, reply_from
from app.core.config import Settings
from tests.ai_fakes import LIMITS, FakeTransport, MemoryLedger, Row, reply

NOW = datetime(2026, 11, 28, 12, tzinfo=UTC)


def _request(**overrides: Any) -> AIRequest:
    values: dict[str, Any] = {
        "purpose": "news_score",
        "model": "claude-haiku-5-5",
        "system": "s",
        "user": "u",
        "schema": {"type": "object"},
        "max_tokens": 1000,
    }
    return AIRequest(**(values | overrides))


def _client(ledger: MemoryLedger, transport: FakeTransport, limits: Limits = LIMITS) -> AIClient:
    return AIClient(ledger, transport, limits, clock=lambda: NOW)


def test_cost_matches_the_list_prices() -> None:
    assert cost(Usage("claude-haiku-5-5", 1_000_000, 1_000_000)) == Decimal("0.60")
    assert cost(Usage("claude-opus-5-5", 15_000, 2_000)) == Decimal("0.10")
    assert cost(Usage("claude-opus-5-5", cache_read_tokens=1_000_000)) == Decimal("0.20")
    assert cost(Usage("claude-opus-5-5", cache_write_tokens=1_000_000)) == Decimal("5")
    with pytest.raises(UnknownModelError):
        cost(Usage("some-new-model", 1))


def test_worst_case_includes_a_possible_fallback_attempt() -> None:
    assert worst_case_cost("claude-opus-5-5", 1_000_000, 0) == Decimal("9")
    assert worst_case_cost("claude-haiku-5-5", 1_000_000, 0) == Decimal("0.10")


@pytest.mark.parametrize(
    ("spent", "limit"),
    [
        (Spent(Decimal("4.95"), Decimal(0), 0), "monthly budget"),
        (Spent(Decimal("1"), Decimal("0.95"), 0), "daily budget"),
        (Spent(Decimal(0), Decimal(0), 100), "daily call limit for news_score"),
    ],
)
def test_each_limit_refuses_a_call_that_could_pass_it(spent: Spent, limit: str) -> None:
    with pytest.raises(BudgetExceededError) as error:
        check_limits(LIMITS, spent, "news_score", Decimal("0.10"))
    assert error.value.limit == limit


def test_a_call_that_exactly_fits_is_allowed_and_unknown_purposes_are_not() -> None:
    check_limits(LIMITS, Spent(Decimal("4.90"), Decimal("0.90"), 99), "news_score", Decimal("0.1"))
    with pytest.raises(BudgetExceededError):
        check_limits(LIMITS, Spent(Decimal(0), Decimal(0), 0), "anything_else", Decimal(0))


def test_periods_start_at_utc_midnight_and_the_first_of_the_month() -> None:
    assert period_starts(NOW) == (
        datetime(2026, 11, 1, tzinfo=UTC),
        datetime(2026, 11, 28, tzinfo=UTC),
    )


async def test_a_successful_call_replaces_the_reservation_with_the_real_cost() -> None:
    ledger = MemoryLedger()

    result = await _client(ledger, FakeTransport(reply())).call(_request())

    assert result.data == {"ok": True}
    assert result.cost_usd == Decimal("0.00025")
    assert ledger.rows[0].status == "ok"
    assert ledger.rows[0].cost == Decimal("0.00025")


async def test_nothing_is_sent_once_the_budget_is_used_up() -> None:
    ledger, transport = MemoryLedger(), FakeTransport(reply())
    limits = Limits(Decimal(0), Decimal(1), {"news_score": 10})

    with pytest.raises(BudgetExceededError):
        await _client(ledger, transport, limits).call(_request())

    assert transport.requests == []
    assert ledger.rows == []


async def test_spend_from_earlier_months_does_not_count() -> None:
    ledger = MemoryLedger()
    ledger.rows.append(Row(NOW - timedelta(days=40), "news_score", Decimal(99)))

    await _client(ledger, FakeTransport(reply())).call(_request())


@pytest.mark.parametrize(
    ("maybe_billed", "status", "charged"), [(True, "unknown", True), (False, "failed", False)]
)
async def test_failed_calls_are_charged_only_when_they_may_have_been_billed(
    maybe_billed: bool, status: str, charged: bool
) -> None:
    ledger = MemoryLedger()
    transport = FakeTransport(TransportError("Boom", maybe_billed=maybe_billed))

    with pytest.raises(AIError):
        await _client(ledger, transport).call(_request())

    assert ledger.rows[0].status == status
    assert (ledger.rows[0].cost != 0) is charged


async def test_an_unexpected_crash_leaves_the_worst_case_reserved() -> None:
    ledger = MemoryLedger()

    with pytest.raises(RuntimeError):
        await _client(ledger, FakeTransport(RuntimeError("bug"))).call(_request())

    assert ledger.rows[0].status == "reserved"
    assert ledger.rows[0].cost != 0


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (reply(stop="refusal", text=""), AIRefusedError),
        (reply(stop="max_tokens", text='{"a"'), AIBadReplyError),
        (reply(text="not json"), AIBadReplyError),
        (reply(text="[1]"), AIBadReplyError),
    ],
)
async def test_unusable_replies_are_errors_but_still_paid_for(
    answer: Any, error: type[Exception]
) -> None:
    ledger = MemoryLedger()

    with pytest.raises(error):
        await _client(ledger, FakeTransport(answer)).call(_request())

    assert ledger.rows[0].cost == Decimal("0.00025")


async def test_an_oversized_prompt_is_refused_before_anything_is_reserved() -> None:
    ledger = MemoryLedger()

    with pytest.raises(AIError, match="too long"):
        await _client(ledger, FakeTransport(reply())).call(_request(user="x" * 200_000))

    assert ledger.rows == []


def test_the_input_bound_counts_bytes_not_characters() -> None:
    assert input_token_bound(_request(user="é" * 100)) - input_token_bound(_request(user="")) == 200


def test_ai_is_off_without_a_key_and_defaults_are_low() -> None:
    settings = Settings(_env_file=None)

    assert build_client(settings, None) is None  # type: ignore[arg-type]
    limits = limits_from(settings)
    assert (limits.monthly_usd, limits.daily_usd) == (Decimal("5"), Decimal("0.50"))
    assert limits.daily_calls == {"news_score": 300, "signal_explanation": 5, "embedding": 100}


def _sdk_usage(i: int, o: int, **extra: Any) -> SimpleNamespace:
    return SimpleNamespace(
        input_tokens=i,
        output_tokens=o,
        cache_read_input_tokens=None,
        cache_creation_input_tokens=None,
        **extra,
    )


def test_replies_skip_thinking_blocks_and_bill_every_fallback_attempt() -> None:
    message = SimpleNamespace(
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text="{}"),
        ],
        stop_reason="end_turn",
        usage=_sdk_usage(
            5,
            6,
            iterations=[
                _sdk_usage(1, 2, model="claude-opus-5-5"),
                _sdk_usage(5, 6, model="claude-opus-5"),
            ],
        ),
    )

    result = reply_from("claude-opus-5-5", message)

    assert result.text == "{}"
    assert [(u.model, u.input_tokens) for u in result.usage] == [
        ("claude-opus-5-5", 1),
        ("claude-opus-5", 5),
    ]


class _Create:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.params: dict[str, Any] = {}

    async def create(self, **params: Any) -> Any:
        self.params = params
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


@pytest.mark.parametrize(
    ("model", "uses_fallback"), [("claude-opus-5-5", True), ("claude-haiku-5-5", False)]
)
async def test_the_sdk_request_shape(model: str, uses_fallback: bool) -> None:
    message = SimpleNamespace(content=[], stop_reason="end_turn", usage=_sdk_usage(1, 1))
    plain, beta = _Create(message), _Create(message)
    transport = AnthropicTransport("test-key")
    transport._client = SimpleNamespace(messages=plain, beta=SimpleNamespace(messages=beta))  # type: ignore[assignment]

    await transport.send(_request(model=model, effort="medium"))

    used = beta if uses_fallback else plain
    assert used.params["output_config"]["effort"] == "medium"
    assert used.params["output_config"]["format"]["type"] == "json_schema"
    assert used.params.get("fallbacks") == ("default" if uses_fallback else None)
    assert "thinking" not in used.params and "temperature" not in used.params


async def test_sdk_errors_are_classified_without_their_messages() -> None:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    status = anthropic.BadRequestError(
        "secret detail", response=httpx2.Response(400, request=request), body=None
    )
    lost = anthropic.APIConnectionError(request=request)
    for error, billed in ((status, False), (lost, True)):
        transport = AnthropicTransport("test-key")
        transport._client = SimpleNamespace(messages=_Create(error))  # type: ignore[assignment]
        with pytest.raises(TransportError) as raised:
            await transport.send(_request())
        assert raised.value.maybe_billed is billed
        assert "secret" not in str(raised.value)


async def test_the_real_client_closes() -> None:
    await AnthropicTransport("test-key").aclose()


async def test_a_reply_from_an_unpriced_model_keeps_the_worst_case() -> None:
    ledger = MemoryLedger()

    with pytest.raises(AIBadReplyError, match="without a price"):
        await _client(ledger, FakeTransport(reply(model="claude-next"))).call(_request())

    assert ledger.rows[0].status == "unknown"
    assert ledger.rows[0].cost == worst_case_cost(
        "claude-haiku-5-5", input_token_bound(_request()), 1000
    )
