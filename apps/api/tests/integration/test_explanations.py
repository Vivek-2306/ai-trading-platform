"""Explaining a real stored signal with a fake model: the signal itself stays untouched."""

import asyncio
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.ai.client import AIClient
from app.ai.explain import explain_pending, pending_signals
from app.ai.transport import RawReply, TransportError
from app.api.signals import _explanations, _out
from app.data.models import AssetClass, Instrument, Signal, SignalExplanation
from tests.ai_fakes import LIMITS, FakeTransport, MemoryLedger, reply
from tests.integration.test_market_tables import T0, _migrate, _risk

pytestmark = pytest.mark.integration

ANSWER = '{"summary": "Uptrend.", "case_for": ["Trend"], "risks": ["Reversal"]}'


def test_one_explanation_per_buy_and_the_signal_never_changes(postgres_url: str) -> None:
    _migrate(postgres_url)
    candle = T0 + timedelta(days=300)
    now = candle + timedelta(hours=1)

    async def go() -> None:
        engine = create_async_engine(postgres_url)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with sessions() as session:
                instrument = Instrument(
                    venue="explain-test",
                    symbol="BTC/USDT",
                    asset_class=AssetClass.CRYPTO.value,
                )
                session.add(instrument)
                await session.flush()
                for timeframe, action in (("1h", "BUY"), ("1d", "HOLD")):
                    session.add(
                        Signal(
                            instrument_id=instrument.id,
                            timeframe=timeframe,
                            candle_ts=candle,
                            action=action,
                            confidence=Decimal("0.7"),
                            reasons=[],
                            inputs={},
                            rule_version="explain-test",
                            risk=_risk(action),
                        )
                    )
                await session.commit()

            async def row() -> str:
                async with sessions() as session:
                    result = await session.execute(
                        text(
                            "SELECT row_to_json(s)::text FROM signals s "
                            "WHERE rule_version = 'explain-test' AND action = 'BUY'"
                        )
                    )
                    return str(result.scalar_one())

            before = await row()
            transport = FakeTransport(reply(ANSWER, model="claude-opus-5-5"))
            client = AIClient(MemoryLedger(), transport, LIMITS, clock=lambda: now)
            first = await explain_pending(sessions, client, "claude-opus-5-5", clock=lambda: now)
            second = await explain_pending(sessions, client, "claude-opus-5-5", clock=lambda: now)

            assert (first.explained, second.explained, len(transport.requests)) == (1, 0, 1)
            assert await row() == before
            async with sessions() as session:
                signal, instrument = (
                    await session.execute(
                        select(Signal, Instrument)
                        .join(Instrument)
                        .where(Signal.rule_version == "explain-test", Signal.action == "BUY")
                    )
                ).one()
                notes = await _explanations(session, [signal.id])
                stored = (
                    await session.execute(
                        select(SignalExplanation).where(SignalExplanation.signal_id == signal.id)
                    )
                ).scalar_one()
            assert stored.status == "ok"
            shown = _out(signal, instrument, now=now, explanation=notes[signal.id])
            assert shown.explanation is not None
            assert shown.explanation.risks == ["Reversal"]
            hidden = _out(
                signal, instrument, now=now, kill_switch_on=True, explanation=notes[signal.id]
            )
            assert hidden.explanation is None
        finally:
            await engine.dispose()

    asyncio.run(go())


@pytest.mark.parametrize(
    ("failure", "stored"),
    [
        (reply('{"summ', stop="max_tokens"), True),
        (TransportError("APITimeoutError", maybe_billed=True), True),
        (TransportError("RateLimitError", maybe_billed=False), False),
    ],
)
def test_a_failed_signal_does_not_block_the_next_or_get_paid_for_twice(
    postgres_url: str, failure: RawReply | TransportError, stored: bool
) -> None:
    _migrate(postgres_url)
    candle = T0 + timedelta(days=400)
    now = candle + timedelta(hours=1, minutes=30)

    async def go() -> None:
        engine = create_async_engine(postgres_url)
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        version = f"fail-{uuid4().hex[:10]}"
        try:
            async with sessions() as session:
                instrument = Instrument(
                    venue=version, symbol="ETH/USDT", asset_class=AssetClass.CRYPTO.value
                )
                session.add(instrument)
                await session.flush()
                for at in (candle, candle - timedelta(hours=1)):
                    session.add(
                        Signal(
                            instrument_id=instrument.id,
                            timeframe="1h",
                            candle_ts=at,
                            action="BUY",
                            confidence=Decimal("0.7"),
                            reasons=[],
                            inputs={},
                            rule_version=version,
                            risk=_risk("BUY"),
                        )
                    )
                await session.commit()
            transport = FakeTransport(failure, reply(ANSWER, model="claude-opus-5-5"))
            client = AIClient(MemoryLedger(), transport, LIMITS, clock=lambda: now)

            result = await explain_pending(sessions, client, "claude-opus-5-5", lambda: now)
            async with sessions() as session:
                left = [
                    s for s, _ in await pending_signals(session, now) if s.rule_version == version
                ]

            assert result.explained == 1  # the older signal still got its explanation
            assert len(transport.requests) == 2
            assert len(left) == (0 if stored else 1)
        finally:
            await engine.dispose()

    asyncio.run(go())
