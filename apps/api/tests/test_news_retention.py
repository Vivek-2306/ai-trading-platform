import asyncio
from typing import Any, cast

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.news.retention import remove_old_news_text


def test_article_text_is_kept_180_days_by_default() -> None:
    assert Settings(_env_file=None).news_text_retention_days == 180


@pytest.mark.parametrize("days", [0, 30, 180])
def test_keep_forever_or_at_least_a_month_is_accepted(days: int) -> None:
    assert Settings(_env_file=None, news_text_retention_days=days).news_text_retention_days == days


@pytest.mark.parametrize("days", [-1, 1, 29])
def test_a_period_that_would_erase_recent_news_is_refused(days: int) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, news_text_retention_days=days)


def test_zero_days_removes_nothing_and_never_touches_the_database() -> None:
    unusable = cast(Any, None)

    assert asyncio.run(remove_old_news_text(unusable, 0)) == 0
