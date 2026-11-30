"""Paper trading is simulated: nothing in app/execution may be able to reach a real market."""

import ast
from decimal import Decimal
from pathlib import Path

import pytest

from app.backtest.identity import strategy_fingerprint
from app.data.models import PaperTest
from app.execution.account import (
    FEE_PCT,
    SLIPPAGE_BPS,
    differences,
    engine_fingerprint,
    limits_record,
)
from app.risk.limits import RiskLimits
from app.signals.rules import RULE_VERSION

EXECUTION = Path(__file__).resolve().parents[1] / "app" / "execution"
# No exchange or broker library, no HTTP client, no market adapter.
FORBIDDEN = (
    "ccxt",
    "kiteconnect",
    "alpaca",
    "polygon",
    "httpx",
    "requests",
    "aiohttp",
    "urllib",
    "websockets",
    "socket",
    "app.data.adapters.binance",
    "app.data.adapters.factory",
    "app.data.adapters.twelvedata",
)


def _limits(**overrides: object) -> RiskLimits:
    return RiskLimits(_env_file=None, **overrides)  # type: ignore[arg-type]


def test_execution_code_cannot_reach_a_broker_or_exchange() -> None:
    offenders = []
    for path in sorted(EXECUTION.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            else:
                continue
            offenders += [f"{path.name}: {n}" for n in names if n.startswith(FORBIDDEN)]

    assert offenders == []


@pytest.mark.parametrize(
    ("module", "may_add"),
    [("engine.py", {"PaperOrder", "PaperFill"}), ("report.py", set())],
)
def test_paper_code_only_reads_signals(module: str, may_add: set[str]) -> None:
    offenders = []
    for node in ast.walk(ast.parse((EXECUTION / module).read_text())):
        if isinstance(node, ast.Call):
            called = node.func.id if isinstance(node.func, ast.Name) else ""
            # It may add paper rows only; never a Signal, and never update or delete anything.
            on_session = (
                isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "session"
            )
            attribute = node.func.attr if on_session else ""  # type: ignore[attr-defined]
            if called in ("Signal", "update", "delete"):
                offenders.append(called)
            # The one allowed insert statement is the verdict's.
            if called == "insert":
                target = node.args[0] if node.args else None
                if not (isinstance(target, ast.Name) and target.id == "PaperVerdict"):
                    offenders.append("insert")
            if attribute == "add":
                added = node.args[0].func if isinstance(node.args[0], ast.Call) else None
                if not (isinstance(added, ast.Name) and added.id in may_add):
                    offenders.append("add")
            if attribute in ("add_all", "merge", "delete"):
                offenders.append(attribute)
        # signal.<anything> = ...
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.ctx, ast.Store | ast.Del)
            and isinstance(node.value, ast.Name)
            and node.value.id == "signal"
        ):
            offenders.append(f"signal.{node.attr} =")

    assert offenders == []


def _test_row(limits: RiskLimits) -> PaperTest:
    return PaperTest(
        capital=limits.capital,
        limits=limits_record(limits),
        fee_pct=FEE_PCT,
        slippage_bps=SLIPPAGE_BPS,
        rule_version=RULE_VERSION,
        strategy_fingerprint=strategy_fingerprint(),
        engine_fingerprint=engine_fingerprint(),
    )


def test_unchanged_settings_match_even_when_written_differently() -> None:
    test = _test_row(_limits(capital=Decimal("2500")))

    assert differences(test, _limits(capital=Decimal("2500.00"))) == []


def test_every_frozen_setting_is_checked() -> None:
    test = _test_row(_limits())

    assert differences(test, _limits(capital=Decimal("2000"))) == ["capital"]
    assert differences(test, _limits(max_open_positions=5)) == ["max_open_positions"]
    test.strategy_fingerprint = "0" * 16
    test.rule_version = "rules-v1"
    test.engine_fingerprint = "0" * 16
    test.fee_pct = Decimal("0")
    assert differences(test, _limits()) == [
        "rule_version",
        "strategy_code",
        "engine_code",
        "costs",
    ]


def test_the_admin_token_is_never_stored() -> None:
    record = limits_record(_limits(admin_token="a-long-enough-token-123"))

    assert "admin_token" not in record
    assert "a-long-enough-token-123" not in str(record)
