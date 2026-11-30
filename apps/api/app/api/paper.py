"""Paper trading results (read-only). Simulated money: there is no endpoint that trades, and
starting or ending a test is a command-line decision."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select

from app.core.database import SessionDep
from app.data.models import Instrument, PaperTest
from app.execution.account import differences
from app.execution.report import (
    latest_test,
    load_positions,
    load_prices,
    results,
    terms_of,
)
from app.risk.limits import get_risk_limits

router = APIRouter(prefix="/paper", tags=["paper"])


class PaperTestOut(BaseModel):
    id: int
    started_at: datetime
    ended_at: datetime | None
    end_reason: str | None
    capital: Decimal
    fee_pct: Decimal
    slippage_bps: Decimal
    rule_version: str
    strategy_fingerprint: str
    # Names of settings that no longer match the frozen ones: while any do, nothing opens.
    settings_differ: list[str]


class CheckOut(BaseModel):
    rule: str
    passed: bool | None  # null: cannot be said yet
    detail: str


class VerdictOut(BaseModel):
    status: str  # "pass" or "fail"
    decided_as_of: datetime
    recorded_at: datetime
    checks: list[CheckOut]


class PerformanceOut(BaseModel):
    """Where the account stands now. Not the verdict."""

    as_of: datetime
    days: float
    closed_trades: int
    open_trades: int
    # The same measures as a backtest, over an hourly equity curve.
    metrics: dict[str, Any]
    benchmark_return_pct: float | None
    benchmark_max_drawdown_pct: float | None
    checks: list[CheckOut]
    # How recent the oldest of the three markets' last prices is; stale after 3 hours.
    prices_as_of: datetime | None
    stale_prices: bool


class CoverageOut(BaseModel):
    timeframe: str
    expected: int
    on_time: int
    late: int
    missing: int


class SeriesOut(BaseModel):
    symbol: str
    timeframe: str
    closed_trades: int
    net_pnl: Decimal


class PaperResults(BaseModel):
    # Null when no paper test has been started; every other field is then null too.
    test: PaperTestOut | None = None
    # "too_early", "waiting_for_data", "pass", "fail" or "not_judged".
    status: str | None = None
    warning: str | None = None
    performance: PerformanceOut | None = None
    verdict: VerdictOut | None = None
    # Signals expected against signals made on time: downtime shows up here.
    coverage: list[CoverageOut] = []
    # BUY signals that did not become a trade, by "outcome: reason".
    not_opened: dict[str, int] = {}
    gaps_skipped: int = 0
    by_series: list[SeriesOut] = []


class PaperTradeOut(BaseModel):
    id: int
    symbol: str
    timeframe: str
    entry_ts: datetime
    entry_price: Decimal
    quantity: Decimal
    stop: Decimal
    target: Decimal
    # Closed trades only.
    exit_ts: datetime | None = None
    exit_price: Decimal | None = None
    exit_reason: str | None = None
    # Closed: the result after both fees. Open: the same if sold at `last_price` now.
    pnl: Decimal | None = None
    last_price: Decimal | None = None
    last_price_at: datetime | None = None  # it may be old, or from before the entry


class PaperTrades(BaseModel):
    open: list[PaperTradeOut] = []
    closed: list[PaperTradeOut] = []  # newest first
    closed_total: int = 0


async def _find(session: SessionDep, test_id: int | None) -> PaperTest | None:
    test = await latest_test(session, test_id)
    if test is None and test_id is not None:
        raise HTTPException(status_code=404, detail="No such paper test")
    return test


TestId = Annotated[int | None, Query(ge=1, description="Defaults to the newest test")]


@router.get(
    "/results",
    summary="Paper test results against the fixed pass rules",
    responses={404: {"description": "No paper test with that id"}},
)
async def paper_results(session: SessionDep, test_id: TestId = None) -> PaperResults:
    """Simulated money. The pass rules were fixed before the test (docs/PAPER_TRADING.md)."""
    test = await _find(session, test_id)
    if test is None:
        return PaperResults()
    r = await results(session, test, datetime.now(UTC))
    now = r.current
    return PaperResults(
        test=PaperTestOut(
            id=test.id,
            started_at=test.started_at,
            ended_at=test.ended_at,
            end_reason=test.end_reason,
            capital=test.capital,
            fee_pct=test.fee_pct,
            slippage_bps=test.slippage_bps,
            rule_version=test.rule_version,
            strategy_fingerprint=test.strategy_fingerprint,
            settings_differ=[] if test.ended_at else differences(test, get_risk_limits()),
        ),
        status=r.status,
        warning=r.warning,
        performance=PerformanceOut(
            as_of=now.as_of,
            days=now.days,
            closed_trades=now.closed_trades,
            open_trades=now.open_trades,
            metrics=now.metrics,
            benchmark_return_pct=now.benchmark_return_pct,
            benchmark_max_drawdown_pct=now.benchmark_max_drawdown_pct,
            checks=[CheckOut(rule=c.rule, passed=c.passed, detail=c.detail) for c in now.checks],
            prices_as_of=now.prices_as_of,
            stale_prices=now.stale_prices,
        ),
        verdict=None
        if r.verdict is None
        else VerdictOut(
            status=r.verdict.status,
            decided_as_of=r.verdict.decided_as_of,
            recorded_at=r.verdict.recorded_at,
            checks=[CheckOut(**c) for c in r.verdict.details["checks"]],
        ),
        coverage=[
            CoverageOut(
                timeframe=c.timeframe,
                expected=c.expected,
                on_time=c.on_time,
                late=c.late,
                missing=c.missing,
            )
            for c in r.coverage
        ],
        not_opened=r.not_opened,
        gaps_skipped=r.gaps_skipped,
        by_series=[SeriesOut(**s) for s in r.by_series],
    )


@router.get(
    "/trades",
    summary="Open and closed paper trades",
    responses={404: {"description": "No paper test with that id"}},
)
async def paper_trades(
    session: SessionDep,
    test_id: TestId = None,
    limit: Annotated[int, Query(ge=1, le=200, description="Closed trades to return")] = 50,
) -> PaperTrades:
    test = await _find(session, test_id)
    if test is None:
        return PaperTrades()
    now = datetime.now(UTC)
    positions = await load_positions(session, test.id)
    prices = await load_prices(session, test.started_at, now)  # the same prices as /results
    terms = terms_of(test)
    symbols = {i.symbol for i in (await session.execute(select(Instrument))).scalars()}
    open_, closed = [], []
    for p in positions:
        out = PaperTradeOut(
            id=p.order_id,
            symbol=p.symbol,
            timeframe=p.timeframe,
            entry_ts=p.entry_ts,
            entry_price=p.entry_price,
            quantity=p.quantity,
            stop=p.stop,
            target=p.target,
            exit_ts=p.exit_ts,
            exit_price=p.exit_price,
            exit_reason=p.exit_reason,
            pnl=p.pnl,
        )
        if p.pnl is None:
            found = prices.last(p.symbol, now) if p.symbol in symbols else None
            if found is not None:
                out.last_price_at, last = found
                out.last_price = last
                out.pnl = terms.sale_value(p.quantity, last) - (
                    p.quantity * p.entry_price + p.entry_fee
                )
            open_.append(out)
        else:
            closed.append(out)
    closed.sort(key=lambda t: (t.exit_ts, t.id), reverse=True)
    return PaperTrades(open=open_, closed=closed[:limit], closed_total=len(closed))
