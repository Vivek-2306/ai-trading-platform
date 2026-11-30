"""A setting the production Compose file does not pass through silently has no effect there,
which for a spend limit means spending more than the owner asked for."""

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from app.core.config import Settings

COMPOSE = (Path(__file__).parents[3] / "infra/docker-compose.prod.yml").read_text()
NAMES = [
    name
    for name in Settings.model_fields
    if name.startswith(("ai_", "news_")) or name.endswith("_api_key")
]


@pytest.mark.parametrize("name", NAMES)
def test_every_ai_and_news_setting_reaches_production(name: str) -> None:
    variable = name.upper()
    assert f"    {variable}: ${{{variable}" in COMPOSE


@pytest.mark.parametrize("name", [n for n in NAMES if not n.endswith("_api_key")])
def test_production_defaults_match_the_code(name: str) -> None:
    variable = name.upper()
    line = next(x for x in COMPOSE.splitlines() if x.strip().startswith(f"{variable}:"))
    default = line.split("${" + variable, 1)[1].lstrip(":")[1:-1]
    expected = getattr(Settings(_env_file=None), name)
    build: Any = Settings
    parsed = getattr(build(_env_file=None, **{name: default}), name)

    assert parsed == expected or Decimal(str(parsed)) == Decimal(str(expected))
