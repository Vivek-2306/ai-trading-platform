import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from app.api import news
from app.core.config import Settings
from app.data.models import NewsFetchState
from app.news.refresh import request_refresh
from app.worker.celery_app import celery_app

NOW = datetime(2026, 11, 30, 12, tzinfo=UTC)


class FakeRedis:
    """Only what the gate uses. Expiry is not simulated: tests clear the key."""

    def __init__(self) -> None:
        self.keys: dict[str, str] = {}
        self.ttl: int | None = None

    async def set(self, key: str, value: str, *, nx: bool, ex: int) -> bool | None:
        if nx and key in self.keys:
            return None
        self.keys[key] = value
        self.ttl = ex
        return True

    async def get(self, key: str) -> str | None:
        return self.keys.get(key)


class BrokenRedis(FakeRedis):
    async def set(self, key: str, value: str, *, nx: bool, ex: int) -> bool | None:
        raise ConnectionError("down")


def _settings(**values: Any) -> Settings:
    return Settings(_env_file=None, **values)


def _state(minutes_ago: float, success_minutes_ago: float | None) -> NewsFetchState:
    return NewsFetchState(
        id=1,
        last_attempt_at=NOW - timedelta(minutes=minutes_ago),
        last_success_at=None
        if success_minutes_ago is None
        else NOW - timedelta(minutes=success_minutes_ago),
        failed_sources=[],
    )


def _ask(
    redis: FakeRedis,
    state: NewsFetchState | None,
    sent: list[int],
    settings: Settings | None = None,
    now: datetime = NOW,
) -> bool:
    return asyncio.run(
        request_refresh(
            cast(Any, redis), settings or _settings(), state, lambda: sent.append(1), now
        )
    )


def test_many_readers_of_stale_news_queue_one_fetch() -> None:
    redis = FakeRedis()
    sent: list[int] = []

    answers = [_ask(redis, _state(30, 30), sent) for _ in range(20)]

    assert (len(sent), answers, redis.ttl) == (1, [True] * 20, 300)


def test_fresh_news_queues_nothing() -> None:
    redis = FakeRedis()
    sent: list[int] = []

    assert _ask(redis, _state(4, 4), sent) is False
    assert (sent, redis.keys) == ([], {})


def test_never_fetched_news_counts_as_stale() -> None:
    sent: list[int] = []

    assert _ask(FakeRedis(), None, sent) is True
    assert len(sent) == 1


def test_a_failing_source_is_not_retried_within_the_gap() -> None:
    redis = FakeRedis()
    sent: list[int] = []
    assert _ask(redis, _state(60, 60), sent) is True

    # The worker tried a minute later and every source failed.
    after = _state(-1, 60)

    assert _ask(redis, after, sent, now=NOW + timedelta(minutes=2)) is False
    assert len(sent) == 1


def test_it_stays_refreshing_until_the_requested_fetch_finishes() -> None:
    redis = FakeRedis()
    sent: list[int] = []
    _ask(redis, _state(60, 60), sent)

    assert _ask(redis, _state(60, 60), sent, now=NOW + timedelta(seconds=30)) is True


def test_no_sources_means_nothing_to_fetch() -> None:
    sent: list[int] = []

    assert _ask(FakeRedis(), None, sent, _settings(news_rss_feeds=[])) is False
    assert sent == []


def test_without_redis_the_read_goes_on_and_nothing_is_queued() -> None:
    sent: list[int] = []

    assert _ask(BrokenRedis(), None, sent) is False
    assert sent == []


def test_the_queued_task_expires_and_does_not_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        celery_app, "send_task", lambda name, **options: calls.append((name, options))
    )

    news.send_fetch_task(300)

    assert calls == [("app.worker.tasks.fetch_news", {"expires": 300, "retry": False})]


def test_an_unreachable_broker_never_breaks_the_page(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(name: str, **options: Any) -> None:
        raise ConnectionError("down")

    monkeypatch.setattr(celery_app, "send_task", fail)

    news.send_fetch_task(300)
