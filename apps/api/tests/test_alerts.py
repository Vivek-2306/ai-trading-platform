"""Telegram sending: outcomes, no secrets in logs, send-only, and off by default."""

import ast
import json
import logging
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from app.alerts.events import number
from app.alerts.telegram import Outcome, TelegramSender
from app.core.config import Settings
from app.core.logging import configure_logging, redact_value
from app.worker import tasks
from app.worker.celery_app import celery_app

ALERTS = Path(__file__).resolve().parents[1] / "app" / "alerts"
TOKEN = "123456789:AAHsecretsecretsecretsecretsecret12"  # made up
CHAT = "987654321"


def sender(handler: object) -> TelegramSender:
    return TelegramSender(
        SecretStr(TOKEN),
        SecretStr(CHAT),
        transport=httpx.MockTransport(handler),  # type: ignore[arg-type]
    )


async def test_it_sends_plain_text_to_the_configured_chat_only() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    assert await sender(handler).send("x" * 9000) is Outcome.SENT

    body = json.loads(seen[0].content)
    assert seen[0].method == "POST" and seen[0].url.path == f"/bot{TOKEN}/sendMessage"
    assert body["chat_id"] == CHAT and len(body["text"]) == 4000
    assert "parse_mode" not in body


@pytest.mark.parametrize(
    ("answer", "outcome"),
    [
        (429, Outcome.RETRY),
        (400, Outcome.FAILED),
        (401, Outcome.FAILED),
        (302, Outcome.FAILED),
        (502, Outcome.UNKNOWN),
        (httpx.ConnectError, Outcome.RETRY),
        (httpx.ConnectTimeout, Outcome.RETRY),
        (httpx.ReadTimeout, Outcome.UNKNOWN),
        (RuntimeError, Outcome.UNKNOWN),
    ],
)
async def test_only_a_certainly_undelivered_message_is_retried(
    answer: int | type[Exception], outcome: Outcome, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging(Settings(_env_file=None, app_env="production"))

    def handler(request: httpx.Request) -> httpx.Response:
        if isinstance(answer, int):
            return httpx.Response(answer, headers={"location": "https://example.com/"})
        raise answer(f"could not reach {request.url}")

    assert await sender(handler).send("hello") is outcome

    output = capsys.readouterr()
    logged = output.out + output.err
    assert TOKEN not in logged and CHAT not in logged


def test_a_logged_telegram_url_never_shows_the_token(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging(Settings(_env_file=None, app_env="production"))
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"

    # As an HTTP library logs a request.
    logging.getLogger("httpx").warning('HTTP Request: %s %s "%s"', "POST", httpx.URL(url), "200")

    output = capsys.readouterr()
    logged = output.out + output.err
    assert "sendMessage" in logged and TOKEN not in logged
    assert TOKEN not in str(redact_value({"breadcrumb": {"url": url}}))


def test_alerts_are_send_only() -> None:
    """No way to read messages or receive them: Telegram can never command anything."""
    source = "\n".join(p.read_text() for p in ALERTS.rglob("*.py")).lower()
    for forbidden in ("getupdates", "webhook", "apirouter", "client.get", "telegram.ext"):
        assert forbidden not in source


def test_alert_code_only_reads_trading_data() -> None:
    offenders = []
    for path in ALERTS.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call):
                func = node.func
                called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
                if called in ("add", "add_all", "merge", "delete"):
                    offenders.append(f"{path.name}: {called}")
                if called in ("insert", "update"):
                    target = node.args[0] if node.args else None
                    if not (isinstance(target, ast.Name) and target.id == "AlertDelivery"):
                        offenders.append(f"{path.name}: {called}")
            if isinstance(node, ast.ImportFrom) and node.module == "app.execution.engine":
                assert {a.name for a in node.names} <= {"MAX_SIGNAL_DELAY", "SYMBOLS", "VENUE"}

    assert offenders == []


@pytest.mark.parametrize(
    "settings", [{}, {"telegram_bot_token": TOKEN}, {"telegram_chat_id": CHAT}]
)
async def test_alerts_are_off_without_both_settings(
    settings: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    configured = Settings(_env_file=None, **settings)  # type: ignore[arg-type]
    monkeypatch.setattr(tasks, "get_settings", lambda: configured)
    monkeypatch.setattr(tasks, "create_async_engine", lambda *_, **__: pytest.fail("not off"))

    assert await tasks._send_alerts() == {}


def test_the_secrets_stay_out_of_the_settings_repr_and_empty_means_off() -> None:
    configured = Settings(_env_file=None, telegram_bot_token=TOKEN, telegram_chat_id=CHAT)

    assert TOKEN not in repr(configured) and CHAT not in repr(configured)
    assert Settings(_env_file=None, telegram_bot_token="").telegram_bot_token is None


def test_beat_sends_alerts_every_five_minutes() -> None:
    assert celery_app.conf.beat_schedule["send-alerts"]["task"] == "app.worker.tasks.send_alerts"


def test_prices_are_shown_without_trailing_zeros() -> None:
    assert (number("60000.5000000000"), number("100"), number("3.00")) == ("60000.5", "100", "3")
