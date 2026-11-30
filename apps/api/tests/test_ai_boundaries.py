"""The AI explains and scores. It never decides, sizes or places anything. These tripwires fail
if code in the AI or news layers gains a way to change a signal or reach order execution."""

import ast
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.ai.explain import SCHEMA, Explanation, asset_of, build_request, is_shortlisted
from app.data.models import Instrument, Signal, SignalExplanation

APP = Path(__file__).resolve().parents[1] / "app"
AI_FILES = sorted([*(APP / "ai").rglob("*.py"), *(APP / "news").rglob("*.py")])
# Code that decides and sizes trades must not read anything the AI wrote.
DECISION_FILES = sorted(
    path for folder in ("risk", "signals", "execution") for path in (APP / folder).rglob("*.py")
)
CANDLE = datetime(2026, 11, 28, 10, tzinfo=UTC)


def _imports(tree: ast.Module) -> set[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{a.name}" for a in node.names)
        elif isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
    return names


def test_the_ai_layer_cannot_reach_execution_sizing_or_signal_writing() -> None:
    forbidden = (
        "app.execution",
        "app.risk.sizing",
        "app.risk.plan",
        "app.risk.veto",
        "app.data.repository.record_signal",
        "app.signals.runner.to_signal",
        "app.signals.runner.run_signal",
    )
    offenders = [
        f"{path.name}: {name}"
        for path in AI_FILES
        for name in _imports(ast.parse(path.read_text()))
        if name.startswith(forbidden)
    ]

    assert offenders == []


def test_the_explainer_only_reads_signals() -> None:
    tree = ast.parse((APP / "ai/explain.py").read_text())
    offenders = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            args = [a.id for a in node.args if isinstance(a, ast.Name)]
            if called in ("Signal", "add", "add_all", "merge", "delete", "update"):
                offenders.append(called)
            if called == "insert" and args != ["SignalExplanation"]:
                offenders.append(f"insert({args})")
        # signal.<anything> = ...
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.ctx, ast.Store | ast.Del)
            and isinstance(node.value, ast.Name)
            and node.value.id == "signal"
        ):
            offenders.append(f"signal.{node.attr} =")

    assert offenders == []


def test_decision_code_never_reads_ai_output() -> None:
    offenders = [
        f"{path.name}: {name}"
        for path in DECISION_FILES
        for name in _imports(ast.parse(path.read_text()))
        if name.startswith(("app.ai", "app.news")) or "SignalExplanation" in name
    ]

    assert offenders == []


def test_the_reply_has_no_field_that_could_carry_a_decision() -> None:
    assert set(SCHEMA["properties"]) == {"summary", "case_for", "risks"}  # type: ignore[call-overload]
    assert set(Explanation.model_fields) == {"summary", "case_for", "risks"}
    columns = set(SignalExplanation.__table__.columns.keys())
    assert not columns & {"action", "size", "quantity", "entry", "stop", "target", "confidence"}
    for extra in ({"action": "SELL"}, {"size": "2"}):
        with pytest.raises(ValidationError):
            Explanation.model_validate({"summary": "s", "case_for": [], "risks": ["r"], **extra})


def _signal(**overrides: object) -> Signal:  # built only to feed the prompt
    values: dict[str, object] = {
        "id": 1,
        "timeframe": "1h",
        "candle_ts": CANDLE,
        "action": "BUY",
        "confidence": Decimal("0.7000"),
        "reasons": [
            {"code": "trend_up", "text": "Uptrend.", "direction": "buy"},
            {"code": "risk_plan", "text": "size 0.1234 (risking 98.76)", "direction": "info"},
        ],
        "inputs": {"rsi": 55.0},
        "risk": {
            "assessed": True,
            "plan": {"entry": "100", "stop": "97", "target": "106", "risk_reward": "2.00"},
            "size": {"quantity": "0.1234", "risk_amount": "98.76"},
            "limits": {"capital": "55555"},
        },
    }
    return Signal(**(values | overrides))


def test_position_size_and_capital_are_never_sent() -> None:
    request = build_request("claude-opus-5-5", _signal(), Instrument(symbol="BTC/USDT"), [])

    for secret in ("0.1234", "98.76", "55555", "quantity", "capital"):
        assert secret not in request.user
    payload = json.loads(request.user.split("\n", 1)[1])
    assert payload["risk_plan"] == {
        "entry": "100",
        "stop": "97",
        "target": "106",
        "risk_reward": "2.00",
    }


@pytest.mark.parametrize(
    ("overrides", "hours_later", "expected"),
    [
        ({}, 1, True),
        ({}, 4, False),  # stale
        ({"action": "HOLD"}, 1, False),
        ({"risk": {}}, 1, False),  # never risk-assessed
        ({"timeframe": "1d"}, 48, True),
    ],
)
def test_only_fresh_risk_approved_buys_are_shortlisted(
    overrides: dict[str, object], hours_later: int, expected: bool
) -> None:
    now = CANDLE + timedelta(hours=hours_later)

    assert is_shortlisted(_signal(**overrides), now) is expected


def test_gold_symbols_map_to_gold() -> None:
    assert [asset_of(s) for s in ("BTC/USDT", "PAXG/USDT", "XAU/USD")] == ["BTC", "GOLD", "GOLD"]


def test_no_web_request_can_make_a_paid_call() -> None:
    """Summaries are made in advance by the worker. The API may read what the AI wrote, but
    holds nothing that can call it."""
    forbidden = (
        "app.ai",
        "app.news.scoring.score_items",
        "app.news.embeddings",
        "app.worker.tasks",
    )
    api_files = [*sorted((APP / "api").rglob("*.py")), APP / "news" / "feed.py"]
    offenders = [
        f"{path.name}: {name}"
        for path in api_files
        for name in _imports(ast.parse(path.read_text()))
        if name.startswith(forbidden)
    ]
    sent = [
        node.args[0].value
        for path in api_files
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Call)
        and getattr(node.func, "attr", "") == "send_task"
        and isinstance(node.args[0], ast.Constant)
    ]

    assert offenders == []
    assert sent == ["app.worker.tasks.fetch_news"]  # a free fetch, never scoring
