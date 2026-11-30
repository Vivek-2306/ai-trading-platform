"""What a viewer receives for a stored backtest, built by the real engine with a capital that
is easy to spot. Nothing that depends on the capital may reach them, wherever it is nested."""

import dataclasses
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from app.api.backtests import _CONFIG, _METRICS, _detail, _summary_fields
from app.backtest.benchmark import run_buy_and_hold
from app.backtest.costs import cost_drag
from app.backtest.engine import BacktestConfig, run_backtest
from app.backtest.metrics import Metrics
from app.backtest.runner import _row, _window_summary
from app.backtest.walkforward import WindowResult
from app.data.models import BacktestRun, SignalAction
from tests.test_backtest_engine import candles, cfg, script

CAPITAL = Decimal("987654")
MONEY_KEYS = {
    "capital", "initial_equity", "final_equity", "fees_paid", "gross_pnl", "net_pnl",
    "expectancy", "avg_win", "avg_loss", "avg_notional", "quantity", "pnl", "fees",
    "risk_amount", "cost_drag",
}  # fmt: skip


def _run(segment: str = "tuning") -> BacktestRun:
    # A target, then a stop, so there are wins and losses.
    data = candles(
        120,
        c63={"open": "100", "high": "110", "low": "99.5", "close": "100"},
        c83={"open": "100", "high": "100.5", "low": "90", "close": "100"},
    )
    config: BacktestConfig = cfg(capital=CAPITAL)
    result = run_backtest(data, config, script({61: SignalAction.BUY, 81: SignalAction.BUY}))
    assert len(result.trades) == 2
    summary, rows = _window_summary([WindowResult(None, result)])  # type: ignore[arg-type]
    details: dict[str, Any] = {"stats": result.stats, "cost_drag": cost_drag(result)}
    if segment == "walk_forward":
        run = _row(
            1, config, segment, data, None, None, {"windows": rows}, metrics_override=summary
        )
    else:
        run = _row(1, config, segment, data, result, run_buy_and_hold(data, config), details)
    run.id, run.created_at = 1, datetime(2026, 11, 30, tzinfo=UTC)
    return run


def _walk(value: Any) -> tuple[set[str], list[Any]]:
    """Every key and every plain value, at any depth."""
    keys: set[str] = set()
    values: list[Any] = []
    if isinstance(value, dict):
        for key, item in value.items():
            keys.add(key)
            inner = _walk(item)
            keys |= inner[0]
            values += inner[1]
    elif isinstance(value, list):
        for item in value:
            inner = _walk(item)
            keys |= inner[0]
            values += inner[1]
    else:
        values.append(value)
    return keys, values


def _large(values: list[Any]) -> list[Any]:
    """Numbers of the size of the capital or a share of it (prices here are about 100)."""
    found = []
    for value in values:
        try:
            number = abs(float(value))
        except (TypeError, ValueError):
            continue
        if number >= 1000:
            found.append(value)
    return found


@pytest.mark.parametrize("segment", ["tuning", "walk_forward", "oos"])
def test_a_viewer_gets_nothing_that_depends_on_the_capital(segment: str) -> None:
    run = _run(segment)

    seen = _detail(run, "BTC/USDT", amounts=False).model_dump(mode="json")
    listed = _summary_fields(run, "BTC/USDT", False)

    for payload in (seen, {**listed, "created_at": None, "range_start": None, "range_end": None}):
        keys, values = _walk(payload)
        assert keys & MONEY_KEYS == set()
        # The configuration hash covers the capital: a viewer could guess it back from that.
        assert payload["config_hash"] == "" and run.config_hash not in str(payload)
        # Hashes and the like are text and do not parse as numbers.
        assert _large([v for v in values if v not in (run.id, run.candle_count)]) == []
        assert "987654" not in str(payload)


def test_the_check_above_would_notice_the_full_answer() -> None:
    full = _detail(_run(), "BTC/USDT", amounts=True).model_dump(mode="json")

    keys, values = _walk(full)

    assert {"capital", "avg_win", "risk_amount", "cost_drag"} <= keys
    assert _large(values) and "987654" in str(full)


def test_a_viewer_gets_percentages_with_two_decimals() -> None:
    seen = _detail(_run(), "BTC/USDT", amounts=False).model_dump(mode="json")

    for part in (seen["metrics"], seen["benchmark"], seen["benchmark"]["benchmark"]):
        for name, value in part.items():
            if isinstance(value, float):
                assert value == round(value, 2), name


def test_what_a_viewer_is_meant_to_see_stays() -> None:
    seen = _detail(_run(), "BTC/USDT", amounts=False)

    assert seen.metrics["trades"] == 2 and "total_return_pct" in seen.metrics
    assert seen.benchmark["verdict"] and "total_return_pct" in seen.benchmark["benchmark"]
    assert {"entry_price", "exit_price", "r_multiple", "exit_reason"} <= set(seen.trades[0])
    assert seen.config["fee_pct"] == "0.1"
    assert seen.equity["strategy"][0] == 100.0
    windows = _detail(_run("walk_forward"), "BTC/USDT", amounts=False).details["windows"]
    assert set(windows[0]) == {"start", "end", "trades", "return_pct", "max_drawdown_pct"}


def test_every_field_the_engine_writes_has_been_looked_at() -> None:
    """A new metric, setting or trade field is hidden from viewers until listed as safe. This
    fails so that somebody decides."""
    hidden_metrics = {
        "expectancy", "avg_win", "avg_loss", "fees_paid", "gross_pnl", "net_pnl",
        "initial_equity", "final_equity",
    }  # fmt: skip
    assert {f.name for f in dataclasses.fields(Metrics)} - _METRICS == hidden_metrics
    assert {f.name for f in dataclasses.fields(BacktestConfig)} - _CONFIG == {"capital"}
    assert set(_run().trades[0]) == {
        "entry_ts", "exit_ts", "entry_price", "exit_price", "quantity", "pnl", "fees",
        "risk_amount", "r_multiple", "exit_reason", "bars_held",
    }  # fmt: skip
