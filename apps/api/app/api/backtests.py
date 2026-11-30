"""Stored backtest results (read-only). Running one is a command-line or background job."""

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Path, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import load_only

from app.api.security import SignedIn
from app.auth.permissions import Permission
from app.core.database import SessionDep
from app.data.models import BacktestRun, Instrument, Timeframe

router = APIRouter(prefix="/backtests", tags=["backtests"])

MAX_TRADES = 200
# What a role without the portfolio permission may see of a stored run: percentages, ratios,
# counts, prices and times. These are lists of what is SAFE, so a field added later stays
# hidden until someone lists it. Money and sizes must never be listed: the capital of a run is
# chosen on the command line and may be the owner's real one.
_METRICS = frozenset(
    {
        "trades", "wins", "losses", "breakeven", "win_rate_pct", "profit_factor",
        "expectancy_r", "payoff_ratio", "total_return_pct", "max_drawdown_pct", "sharpe",
        "exposure_pct", "longest_losing_streak", "avg_bars_held", "warnings",
        # walk-forward summary
        "windows", "profitable_windows", "mean_window_return_pct", "best_window_return_pct",
        "worst_window_return_pct", "total_trades",
    }
)  # fmt: skip
_BENCHMARK = frozenset(
    {
        "strategy_return_pct", "benchmark_return_pct", "excess_return_pct",
        "strategy_max_drawdown_pct", "benchmark_max_drawdown_pct", "strategy_sharpe",
        "benchmark_sharpe", "beat_on_return", "beat_on_drawdown", "beat_on_sharpe", "verdict",
    }
)  # fmt: skip
_CONFIG = frozenset(
    {
        "symbol", "timeframe", "strategy", "fee_pct", "maker_fee_pct", "slippage_bps",
        "latency_candles", "risk_per_trade_pct", "max_capital_share_pct", "max_daily_loss_pct",
        "min_risk_reward", "stop_atr_multiple", "target_atr_multiple", "max_stop_distance_pct",
        "max_trades_per_day", "cooldown_after_losses", "cooldown_minutes",
    }
)  # fmt: skip
_TRADE = frozenset(
    {"entry_ts", "exit_ts", "entry_price", "exit_price", "r_multiple", "exit_reason", "bars_held"}
)
_DETAILS = frozenset({"oos_start", "note", "train_size", "test_size", "stats"})
_WINDOW = frozenset({"start", "end", "trades", "return_pct", "max_drawdown_pct"})


def _coarse(value: Any) -> Any:
    # Sizes are rounded to the exchange's lot size, so a very exact percentage moves a little
    # with the capital. Two decimals are plenty to read and give much less away.
    return round(value, 2) if isinstance(value, float) else value


def _only(values: dict[str, Any], safe: frozenset[str]) -> dict[str, Any]:
    return {key: _coarse(value) for key, value in values.items() if key in safe}


def _safe_benchmark(benchmark: dict[str, Any]) -> dict[str, Any]:
    result = _only(benchmark, _BENCHMARK)
    if "benchmark" in benchmark:  # buy-and-hold's own full metrics
        result["benchmark"] = _only(benchmark["benchmark"], _METRICS)
    return result


def _safe_details(details: dict[str, Any]) -> dict[str, Any]:
    result = _only(details, _DETAILS)
    if "windows" in details:
        result["windows"] = [_only(window, _WINDOW) for window in details["windows"]]
    return result


def _indexed(equity: dict[str, Any]) -> dict[str, Any]:
    """Equity curves rescaled to start at 100."""
    result = _only(equity, frozenset({"times"}))
    for name in ("strategy", "benchmark"):
        if name in equity:
            curve = equity[name]
            first = curve[0] if curve else 0
            result[name] = [round(value / first * 100, 2) for value in curve] if first else []
    return result


class BacktestSummary(BaseModel):
    id: int
    created_at: datetime
    symbol: str
    timeframe: str
    strategy: str
    segment: str
    config_hash: str
    range_start: datetime
    range_end: datetime
    candle_count: int
    code_version: str
    metrics: dict[str, Any]
    # What the strategy did compared with buy-and-hold, with a plain-language verdict.
    benchmark: dict[str, Any]


class BacktestDetail(BacktestSummary):
    config: dict[str, Any]
    data_fingerprint: str
    # The latest trades only (at most MAX_TRADES); `trade_count` is how many there were.
    trades: list[dict[str, Any]]
    trade_count: int
    # Downsampled equity curves: {"times": [...], "strategy": [...], "benchmark": [...]}.
    equity: dict[str, Any]
    details: dict[str, Any]


def _summary_fields(run: BacktestRun, symbol: str, amounts: bool) -> dict[str, Any]:
    return {
        "id": run.id,
        "created_at": run.created_at,
        "symbol": symbol,
        "timeframe": run.timeframe,
        "strategy": run.strategy,
        "segment": run.segment,
        # A short hash of the whole configuration, capital included. With the public code
        # anyone could try capitals until the hash matches, so it counts as the amount itself.
        "config_hash": run.config_hash if amounts else "",
        "range_start": run.range_start,
        "range_end": run.range_end,
        "candle_count": run.candle_count,
        "code_version": run.code_version,
        "metrics": run.metrics if amounts else _only(run.metrics, _METRICS),
        "benchmark": run.benchmark if amounts else _safe_benchmark(run.benchmark),
    }


@router.get("", summary="List backtest runs")
async def list_backtests(
    session: SessionDep,
    principal: SignedIn,
    symbol: str | None = None,
    timeframe: Timeframe | None = None,
    segment: Annotated[str | None, Query(pattern="^(tuning|walk_forward|oos)$")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> list[BacktestSummary]:
    """Newest first. Past results with simulated costs: not a forecast and not advice."""
    summary_columns = [
        getattr(BacktestRun, name)
        for name in (
            "id",
            "created_at",
            "instrument_id",
            "timeframe",
            "strategy",
            "segment",
            "config_hash",
            "range_start",
            "range_end",
            "candle_count",
            "code_version",
            "metrics",
            "benchmark",
        )
    ]
    statement = (
        select(BacktestRun, Instrument.symbol)
        .options(load_only(*summary_columns))  # not the big trades / curves JSON
        .join(Instrument, Instrument.id == BacktestRun.instrument_id)
        .order_by(BacktestRun.id.desc())
        .limit(limit)
    )
    if symbol:
        statement = statement.where(Instrument.symbol == symbol)
    if timeframe:
        statement = statement.where(BacktestRun.timeframe == timeframe.value)
    if segment:
        statement = statement.where(BacktestRun.segment == segment)
    rows = (await session.execute(statement)).all()
    amounts = principal.can(Permission.PORTFOLIO_READ)
    return [BacktestSummary(**_summary_fields(run, sym, amounts)) for run, sym in rows]


@router.get(
    "/{run_id}",
    summary="One backtest run in full",
    responses={404: {"description": "Unknown run"}},
)
async def get_backtest(
    session: SessionDep,
    principal: SignedIn,
    run_id: Annotated[int, Path(ge=1, le=2**63 - 1)],
) -> BacktestDetail:
    row = (
        await session.execute(
            select(BacktestRun, Instrument.symbol)
            .join(Instrument, Instrument.id == BacktestRun.instrument_id)
            .where(BacktestRun.id == run_id)
        )
    ).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Backtest run not found")
    run, symbol = row
    return _detail(run, symbol, principal.can(Permission.PORTFOLIO_READ))


def _detail(run: BacktestRun, symbol: str, amounts: bool) -> BacktestDetail:
    trades = run.trades[-MAX_TRADES:]
    return BacktestDetail(
        **_summary_fields(run, symbol, amounts),
        config=run.config if amounts else _only(run.config, _CONFIG),
        data_fingerprint=run.data_fingerprint,
        trades=trades if amounts else [_only(trade, _TRADE) for trade in trades],
        trade_count=len(run.trades),
        equity=run.equity if amounts else _indexed(run.equity),
        details=run.details if amounts else _safe_details(run.details),
    )
