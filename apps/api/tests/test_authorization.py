"""Every route has an access rule, and each role gets exactly what that rule allows.

A new route that is not listed in RULES fails the first test: decide who may call it, protect
it, and add it here.
"""

import re
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api.backtests import _drop, _indexed
from app.api.security import current_principal
from app.api.signals import HIDDEN_REASON, _out, _visible_to
from app.api.stream import until_signed_out
from app.auth.permissions import Permission, permissions_for
from app.core.config import Settings
from app.data.models import Instrument, Role, Signal
from app.main import create_app
from tests.auth_helpers import principal

PUBLIC = None
SIGNED_IN = "signed-in"
MARKET = Permission.MARKET_READ
PORTFOLIO = Permission.PORTFOLIO_READ

RULES: dict[tuple[str, str], Permission | str | None] = {
    ("GET", "/health"): PUBLIC,
    ("GET", "/health/ready"): PUBLIC,
    ("GET", "/version"): PUBLIC,
    ("POST", "/auth/login"): PUBLIC,
    ("GET", "/auth/me"): SIGNED_IN,
    ("POST", "/auth/logout"): SIGNED_IN,
    ("POST", "/auth/change-password"): SIGNED_IN,
    ("GET", "/users"): Permission.USERS_MANAGE,
    ("POST", "/users"): Permission.USERS_MANAGE,
    ("PATCH", "/users/{username}"): Permission.USERS_MANAGE,
    ("POST", "/users/{username}/reset-password"): Permission.USERS_MANAGE,
    ("GET", "/data/quality"): MARKET,
    ("GET", "/data/instruments"): MARKET,
    ("GET", "/data/candles"): MARKET,
    ("GET", "/data/stream"): MARKET,
    ("GET", "/signals"): MARKET,
    ("GET", "/signals/latest"): MARKET,
    ("GET", "/backtests"): MARKET,
    ("GET", "/backtests/{run_id}"): MARKET,
    ("GET", "/risk/status"): PORTFOLIO,
    ("GET", "/risk/kill-switch"): MARKET,
    ("POST", "/risk/kill-switch"): Permission.RISK_OPERATE,
    ("GET", "/paper/results"): PORTFOLIO,
    ("GET", "/paper/trades"): PORTFOLIO,
}
PROTECTED = [(m, p) for (m, p), rule in RULES.items() if rule is not PUBLIC]


def _unreachable() -> Settings:
    # Nothing listens on port 1, so a request that gets past the access check fails fast
    # without touching anyone's database.
    return Settings(
        _env_file=None,
        app_env="test",
        database_url="postgresql+asyncpg://u:p@127.0.0.1:1/none",
        redis_url="redis://127.0.0.1:1/0",
        dependency_timeout_seconds=1,
    )


@pytest.fixture(scope="module")
def anonymous() -> Iterator[TestClient]:
    with TestClient(create_app(_unreachable()), raise_server_exceptions=False) as client:
        yield client


def _call(client: TestClient, method: str, path: str, **kwargs: object) -> int:
    url = re.sub(r"{\w+}", "1", path)
    if path == "/data/stream":
        url += "?symbol=NOPE/NOPE"
    return client.request(method, url, **kwargs).status_code  # type: ignore[arg-type]


def test_every_route_has_a_rule_and_nothing_else_does() -> None:
    schema = create_app(_unreachable()).openapi()
    routes = {(m.upper(), path) for path, item in schema["paths"].items() for m in item}

    assert routes == set(RULES)


def test_no_route_is_hidden_from_that_check() -> None:
    sources = Path(__file__).parents[1].glob("app/**/*.py")

    assert [str(s) for s in sources if "include_in_schema" in s.read_text()] == []


@pytest.mark.parametrize(("method", "path"), PROTECTED)
def test_without_a_session_every_protected_route_answers_401(
    anonymous: TestClient, method: str, path: str
) -> None:
    response = anonymous.request(method, re.sub(r"{\w+}", "1", path))

    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize(
    "header", ["Basic dXNlcjpwYXNz", "Bearer", "Bearer " + "x" * 500, "token abc"]
)
def test_other_credentials_are_not_accepted(anonymous: TestClient, header: str) -> None:
    response = anonymous.get("/signals", headers={"Authorization": header})

    assert response.status_code == 401


def test_a_cookie_is_not_a_credential(anonymous: TestClient) -> None:
    """So another website cannot make a browser act on the API."""
    response = anonymous.get("/signals", headers={"Cookie": "aitp_session=anything"})

    assert response.status_code == 401


@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize(("method", "path"), PROTECTED)
def test_each_role_gets_only_what_it_may(
    anonymous: TestClient, role: Role, method: str, path: str
) -> None:
    rule = RULES[(method, path)]
    app = anonymous.app
    app.dependency_overrides[current_principal] = lambda: principal(role)  # type: ignore[attr-defined]
    try:
        status = _call(anonymous, method, path)
    finally:
        app.dependency_overrides.clear()  # type: ignore[attr-defined]

    allowed = rule == SIGNED_IN or rule in permissions_for(role.value)
    if allowed:
        assert status not in (401, 403), status
    else:
        assert status == 403


@pytest.mark.parametrize(
    ("method", "path"), [(m, p) for m, p in PROTECTED if RULES[(m, p)] != SIGNED_IN]
)
def test_a_temporary_password_allows_nothing_but_the_account(
    anonymous: TestClient, method: str, path: str
) -> None:
    app = anonymous.app
    app.dependency_overrides[current_principal] = lambda: principal(  # type: ignore[attr-defined]
        Role.SUPER_ADMIN, must_change_password=True
    )
    try:
        assert _call(anonymous, method, path) == 403
    finally:
        app.dependency_overrides.clear()  # type: ignore[attr-defined]


def test_api_docs_are_not_served_in_production() -> None:
    settings = _unreachable().model_copy(update={"app_env": "production"})
    with TestClient(create_app(settings)) as client:
        assert [client.get(p).status_code for p in ("/docs", "/openapi.json")] == [404, 404]


def _buy_signal(extra_reasons: list[dict[str, object]], vetoes: list[dict[str, str]]) -> Signal:
    risk = {
        "assessed": True,
        "vetoes": vetoes,
        "plan": {
            "entry": "100",
            "stop": "97",
            "target": "106",
            "risk_per_unit": "3",
            "reward_per_unit": "6",
            "risk_reward": "2.00",
        },
        "size": {
            "quantity": "7.77",
            "notional": "777",
            "risk_amount": "23.31",
            "capital_share_pct": "19.4",
            "limited_by": "risk",
        },
    }
    return Signal(
        id=1,
        instrument_id=1,
        timeframe="1h",
        candle_ts=datetime(2026, 11, 30, 8, tzinfo=UTC),
        action="BUY",
        confidence=Decimal("0.7"),
        reasons=[
            {"code": "trend", "text": "Above the average", "direction": "buy", "weight": 1.0},
            *extra_reasons,
        ],
        inputs={},
        rule_version="rules-v2",
        created_at=datetime(2026, 11, 30, 9, tzinfo=UTC),
        risk=risk,
    )


def _info(code: str, text: str) -> dict[str, object]:
    return {"code": code, "text": text, "direction": "info", "weight": 0.0}


def test_a_viewer_gets_no_sizes_or_amounts_even_inside_text() -> None:
    signal = _buy_signal(
        [
            _info("risk_plan", "Plan: buy near 100, size 7.77 (risking 23.31)."),
            _info("risk_daily_loss_limit", "Today's losses (41.5) reached the limit (40)."),
        ],
        [{"code": "daily_loss_limit", "text": "Today's losses (41.5) reached the limit (40)."}],
    )
    instrument = Instrument(id=1, venue="binance", symbol="BTC/USDT", asset_class="crypto")
    full = [_out(signal, instrument, now=datetime(2026, 11, 30, 9, 30, tzinfo=UTC))]

    [seen] = _visible_to(full, principal(Role.VIEWER))

    text = seen.model_dump_json()
    for secret in ("7.77", "777", "23.31", "19.4", "41.5"):
        assert secret not in text
    assert seen.risk.size is None
    assert [r.code for r in seen.reasons] == ["trend", "risk_limit"]
    assert [v.text for v in seen.risk.vetoes] == [HIDDEN_REASON]
    # What a viewer is meant to see stays.
    assert seen.risk.plan is not None and seen.risk.plan.stop == Decimal("97")
    # Others are not affected, and the original was not changed.
    assert _visible_to(full, principal(Role.ADMIN)) == full
    assert full[0].risk.size is not None and "23.31" in full[0].model_dump_json()


def test_a_viewer_still_sees_that_the_kill_switch_is_on() -> None:
    signal = _buy_signal([], [])
    instrument = Instrument(id=1, venue="binance", symbol="BTC/USDT", asset_class="crypto")
    full = [_out(signal, instrument, kill_switch_on=True)]

    [seen] = _visible_to(full, principal(Role.VIEWER))

    assert seen.risk.kill_switch
    assert [v.code for v in seen.risk.vetoes] == ["kill_switch"]


def test_backtest_amounts_are_removed_and_curves_rescaled() -> None:
    assert _drop({"capital": "5000", "fee_pct": "0.1"}, frozenset({"capital"})) == {
        "fee_pct": "0.1"
    }
    equity = {"times": ["a", "b"], "strategy": [5000.0, 5500.0], "benchmark": [5000.0, 4000.0]}

    assert _indexed(equity) == {
        "times": ["a", "b"],
        "strategy": [100.0, 110.0],
        "benchmark": [100.0, 80.0],
    }
    assert _indexed({}) == {}


async def test_an_open_stream_ends_when_its_session_does() -> None:
    now = [0.0]
    allowed = [True]
    checks: list[float] = []

    async def connected() -> bool:
        return False

    async def still_allowed() -> bool:
        checks.append(now[0])
        return allowed[0]

    gone = until_signed_out(connected, still_allowed, every=60, clock=lambda: now[0])
    assert not await gone()
    now[0] = 61
    assert not await gone()
    allowed[0] = False
    now[0] = 90
    assert not await gone()  # not asked again yet
    now[0] = 122
    assert await gone()
    assert checks == [61, 122]
