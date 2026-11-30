"""The whole News feature against a real database and Redis: collect, summarise, read through
the signed-in API, remove, and collect again. The feed and the model are stand-ins: no request
leaves the test and nothing is paid for."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.ai.client import AIClient
from app.ai.ledger import DbLedger, Limits
from app.api.news import fetch_sender
from app.main import create_app
from app.news.ingest import ingest
from app.news.refresh import record_fetch
from app.news.retention import remove_old_news_text
from app.news.scoring import score_items, unscored
from app.news.sources import RssSource
from tests.ai_fakes import LIMITS, FakeTransport, reply
from tests.integration.test_auth_api import GOOD, _bearer, _login, _prepare, _settings
from tests.integration.test_news_feed import _database

pytestmark = pytest.mark.integration

FEED = """<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Bitcoin fund sees inflows</title><link>https://feed.example/one</link>
<description>&lt;b&gt;Money&lt;/b&gt; moved into funds.</description></item>
<item><title>Exchange adds a market</title><link>https://feed.example/two</link>
<description>A new pair opens.</description></item>
</channel></rss>"""
SUMMARY = "Investors put more into bitcoin funds."
RATING = '{"sentiment": 0.5, "relevance": 0.8, "assets": ["BTC"], "summary": "' + SUMMARY + '"}'


def _with_database[T](url: str, work: Callable[..., Awaitable[T]]) -> T:
    async def go() -> T:
        engine = create_async_engine(url)
        try:
            return await work(async_sessionmaker(engine, expire_on_commit=False))
        finally:
            await engine.dispose()

    return asyncio.run(go())


def _collect(url: str) -> int:
    async def work(sessions: async_sessionmaker) -> int:  # type: ignore[type-arg]
        transport = httpx.MockTransport(
            lambda _: httpx.Response(200, stream=httpx.ByteStream(FEED.encode()))
        )
        async with httpx.AsyncClient(transport=transport) as client:
            result = await ingest(sessions, [RssSource("https://feed.example/rss")], client)
        await record_fetch(sessions, 1, result.failed, datetime.now(UTC))
        assert result.failed == []
        return sum(result.stored.values())

    return _with_database(url, work)


def _summarise_one(url: str) -> tuple[int, str | None]:
    """The budget allows one call: one article gets a summary, the other waits."""

    async def work(sessions: async_sessionmaker) -> tuple[int, str | None]:  # type: ignore[type-arg]
        limits = Limits(LIMITS.monthly_usd, LIMITS.daily_usd, {"news_score": 1})
        client = AIClient(DbLedger(sessions), FakeTransport(reply(RATING)), limits)
        async with sessions() as session:
            items = await unscored(session, datetime.now(UTC))
        # The one to be summarised first.
        items.sort(key=lambda item: item.title)
        result = await score_items(sessions, client, "claude-haiku-5-5", items)
        return result.scored, result.stopped

    return _with_database(url, work)


def test_collect_summarise_read_and_remove(postgres_url: str, redis_url: str) -> None:
    url = _database(postgres_url, "news_end_to_end")
    passwords = _prepare(url, redis_url)
    asked: list[int] = []

    assert _collect(url) == 2
    assert _summarise_one(url) == (1, "daily call limit for news_score")

    app = create_app(_settings(url, redis_url))
    app.dependency_overrides[fetch_sender] = lambda: asked.append
    with TestClient(app) as client:
        assert client.get("/news").status_code == 401
        _, body = _login(client, "watcher", passwords["watcher"])
        token = _bearer(body["token"])
        changed = {"current_password": passwords["watcher"], "new_password": GOOD}
        assert client.post("/auth/change-password", headers=token, json=changed).status_code == 204

        def read(query: str = "") -> dict[str, object]:
            response = client.get("/news" + query, headers=token)
            assert response.status_code == 200, response.text
            page: dict[str, object] = response.json()
            return page

        def shown(query: str = "") -> dict[str, tuple[str, str]]:
            items = read(query)["items"]
            assert isinstance(items, list)
            return {i["title"]: (i["text"], i["text_by"]) for i in items}

        assert shown() == {
            "Bitcoin fund sees inflows": (SUMMARY, "ai"),
            "Exchange adds a market": ("A new pair opens.", "publisher"),
        }
        assert list(shown("?q=investors")) == ["Bitcoin fund sees inflows"]
        assert list(shown("?asset=BTC")) == ["Bitcoin fund sees inflows"]
        assert client.get("/news/sources", headers=token).json() == ["rss:feed.example"]
        for bad in ("?before=nonsense", "?limit=51", "?asset=DOGE", "?q=%00"):
            assert client.get("/news" + bad, headers=token).status_code == 422
        # Just fetched, so nothing to ask for.
        assert (read()["refreshing"], asked) == (False, [])
        assert read()["updated_at"] is not None

        async def remove(sessions: async_sessionmaker) -> int:  # type: ignore[type-arg]
            later = datetime.now(UTC) + timedelta(days=181)
            return await remove_old_news_text(sessions, 180, now=later)

        assert _with_database(url, remove) == 2
        assert shown() == {}
        assert shown("?q=investors") == {}
        assert client.get("/news/sources", headers=token).json() == []

        assert _collect(url) == 0  # still known, so not stored again
        assert shown() == {}
