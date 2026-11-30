"""A setting the production Compose file does not pass through silently has no effect there:
a spend limit or a risk limit the owner set would be ignored. So every setting must be passed
through, or be listed here with the reason it is not."""

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic_settings import BaseSettings

from app.core.config import Settings
from app.risk.limits import RiskLimits

COMPOSE = (Path(__file__).parents[3] / "infra/docker-compose.prod.yml").read_text()
NOT_PASSED = {
    "APP_NAME": "fixed name",
    "API_HOST": "set by the image command",
    "API_PORT": "set by the image command",
    "LOG_FILE": "containers log to stdout; Docker rotates it",
}
# Set to a fixed value, not read from prod.env, or without a plain `${NAME:-default}` value.
FIXED = {"APP_ENV", "DATABASE_URL", "REDIS_URL", "CELERY_BROKER_URL", "CELERY_RESULT_BACKEND"}
# Production deliberately defaults to something else.
OWN_DEFAULT = {"CORS_ORIGINS"}  # the site is served on http://localhost, not the dev port
SETTINGS: list[tuple[type[BaseSettings], str, str]] = [
    (cls, field, prefix + field.upper())
    for cls, prefix in ((Settings, ""), (RiskLimits, "RISK_"))
    for field in cls.model_fields
]


def _line(variable: str) -> str | None:
    return next((x.strip() for x in COMPOSE.splitlines() if x.startswith(f"    {variable}:")), None)


@pytest.mark.parametrize("variable", [v for _, _, v in SETTINGS])
def test_every_setting_reaches_production_or_says_why_not(variable: str) -> None:
    line = _line(variable)
    if variable in NOT_PASSED:
        assert line is None, "now passed through: remove it from NOT_PASSED"
    elif variable in FIXED:
        assert line is not None
    elif variable == "GIT_SHA":
        assert "GIT_SHA: ${GIT_SHA:-}" in COMPOSE  # a build argument
    else:
        assert line is not None, f"pass {variable} through in docker-compose.prod.yml"
        assert line.startswith((f"{variable}: ${{{variable}:-", f"{variable}: ${{{variable}-"))


# Keys, tokens and the Sentry address have no default; the rest must default as the code does.
@pytest.mark.parametrize(
    ("cls", "field", "variable"),
    [
        (cls, field, variable)
        for cls, field, variable in SETTINGS
        if variable not in {*NOT_PASSED, *FIXED, *OWN_DEFAULT, "GIT_SHA", "SENTRY_DSN"}
        and not variable.endswith(("_API_KEY", "_TOKEN", "_CHAT_ID"))
    ],
)
def test_production_defaults_match_the_code(
    cls: type[BaseSettings], field: str, variable: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(variable, raising=False)
    line = _line(variable)
    assert line is not None
    default = line.split("${" + variable, 1)[1].lstrip(":")[1:-1]
    build: Any = cls

    expected = getattr(build(_env_file=None), field)
    parsed = getattr(build(_env_file=None, **{field: default}), field)

    if isinstance(expected, Decimal):
        assert parsed == expected
    else:
        assert parsed == expected and type(parsed) is type(expected)
