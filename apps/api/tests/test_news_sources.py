"""News sources and ingestion rows. HTTP is faked: no test touches the network."""

import gzip
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from app.core.config import Settings
from app.news import sources as src
from app.news.ingest import ingest, to_rows
from app.news.sources import (
    Article,
    FinnhubSource,
    NewsSourceError,
    RssSource,
    build_sources,
    normalise_url,
    plain_text,
)
from app.worker.celery_app import celery_app

SEEN = datetime(2026, 11, 28, 12, tzinfo=UTC)
FEED = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>BTC &amp; ETH rally</title><link>https://www.example.com/a/?utm_source=rss</link>
<description>&lt;p&gt;Up &lt;b&gt;5%&lt;/b&gt;&lt;script&gt;x()
&lt;/script&gt;&lt;/p&gt;</description>
<pubDate>Sat, 28 Nov 2026 10:00:00 GMT</pubDate></item>
<item><title>Bad link</title><link>javascript:alert(1)</link></item>
<item><title></title><link>https://example.com/untitled</link></item>
</channel></rss>"""


def _client(handler: httpx.MockTransport | None = None, content: bytes = b"") -> httpx.AsyncClient:
    transport = handler or _streaming({}, content)
    return httpx.AsyncClient(transport=transport)


async def test_rss_items_are_cleaned_and_unsafe_ones_dropped() -> None:
    async with _client(content=FEED) as client:
        articles = await RssSource("https://www.example.com/feed").fetch(client)

    assert len(articles) == 1
    article = articles[0]
    assert article.source == "rss:example.com"
    assert article.title == "BTC & ETH rally"
    assert article.summary == "Up 5%"
    assert article.published_at == datetime(2026, 11, 28, 10, tzinfo=UTC)


@pytest.mark.parametrize("body", [b"<html>not a feed", b""])
async def test_unreadable_feed_is_an_error(body: bytes) -> None:
    async with _client(content=body) as client:
        with pytest.raises(NewsSourceError):
            await RssSource("https://example.com/feed").fetch(client)


async def test_http_errors_and_oversized_bodies_are_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _client(httpx.MockTransport(lambda _: httpx.Response(503))) as client:
        with pytest.raises(NewsSourceError, match="HTTP 503"):
            await RssSource("https://example.com/feed").fetch(client)
    monkeypatch.setattr(src, "MAX_RESPONSE_BYTES", 10)
    async with _client(content=FEED) as client:
        with pytest.raises(NewsSourceError, match="too large"):
            await RssSource("https://example.com/feed").fetch(client)


async def test_finnhub_sends_the_key_in_a_header_and_never_in_errors() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        rows = [
            {
                "url": "https://x.com/1",
                "headline": "H",
                "summary": "S",
                "datetime": 1_700_000_000,
            },
            {"url": "https://x.com/2", "headline": "No date", "datetime": "soon"},
            "junk",
        ]
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(rows).encode()))

    async with _client(httpx.MockTransport(handler)) as client:
        articles = await FinnhubSource("sekret").fetch(client)

    assert [a.title for a in articles] == ["H", "No date"]
    assert articles[1].published_at is None
    assert "sekret" not in str(seen[0].url)
    assert seen[0].headers["X-Finnhub-Token"] == "sekret"

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url} sekret", request=request)

    async with _client(httpx.MockTransport(broken)) as client:
        with pytest.raises(NewsSourceError) as error:
            await FinnhubSource("sekret").fetch(client)
    assert "sekret" not in str(error.value)


@pytest.mark.parametrize("body", [b"nope", b'{"error": "x"}'])
async def test_finnhub_rejects_unexpected_bodies(body: bytes) -> None:
    async with _client(content=body) as client:
        with pytest.raises(NewsSourceError):
            await FinnhubSource("k").fetch(client)


def test_the_same_article_has_one_key() -> None:
    assert normalise_url("http://WWW.Example.com/a/?utm_medium=x#top") == normalise_url(
        "https://example.com/a"
    )
    assert normalise_url("https://example.com/a?id=1") != normalise_url(
        "https://example.com/a?id=2"
    )


def test_plain_text_removes_markup_and_control_characters_and_cuts() -> None:
    assert plain_text("<p>a\x00<br>b</p><style>x{}</style>", 100) == "a b"
    assert plain_text("abcdef", 3) == "abc"
    assert plain_text(None, 3) == ""


def test_rows_dedupe_and_never_trust_a_future_or_missing_publish_time() -> None:
    def article(url: str, published: datetime | None) -> Article:
        return Article("s", url, "t", "", published)

    rows = to_rows(
        [
            article("https://x.com/1", SEEN - timedelta(hours=1)),
            article("https://x.com/1?utm_source=a", None),
            article("https://x.com/2", SEEN + timedelta(days=1)),
            article("https://x.com/3", None),
        ],
        SEEN,
    )

    assert [r["published_at"] for r in rows] == [SEEN - timedelta(hours=1), SEEN, SEEN]
    assert {r["first_seen_at"] for r in rows} == {SEEN}


async def test_a_failing_source_does_not_stop_the_others() -> None:
    class Broken:
        name = "broken"

        async def fetch(self, client: httpx.AsyncClient) -> list[Article]:
            raise RuntimeError("boom")

    class Empty:
        name = "empty"

        async def fetch(self, client: httpx.AsyncClient) -> list[Article]:
            return []

    class Session:
        async def __aenter__(self) -> "Session":
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

    result = await ingest(Session, [Broken(), Empty()])  # type: ignore[arg-type]

    assert result.failed == ["broken"]
    assert result.stored == {"empty": 0}


def test_finnhub_is_only_used_with_a_key_and_feeds_come_from_settings() -> None:
    assert [s.name for s in build_sources(["https://a.com/rss"], None)] == ["rss:a.com"]
    assert [s.name for s in build_sources([], "k")] == ["finnhub"]
    settings = Settings(_env_file=None, news_rss_feeds="https://a.com/r, https://b.com/r")
    assert settings.news_rss_feeds == ["https://a.com/r", "https://b.com/r"]
    assert Settings(_env_file=None, finnhub_api_key="").finnhub_api_key is None


def test_beat_schedules_the_news_fetch() -> None:
    assert celery_app.conf.beat_schedule["fetch-news"]["task"] == "app.worker.tasks.fetch_news"


async def test_a_body_naming_a_local_file_is_not_opened(tmp_path: Path) -> None:
    secret = tmp_path / "local.xml"
    secret.write_bytes(FEED)

    async with _client(content=str(secret).encode()) as client:
        with pytest.raises(NewsSourceError, match="not a readable feed"):
            await RssSource("https://example.com/feed").fetch(client)


def _streaming(headers: dict[str, str], body: bytes) -> httpx.MockTransport:
    return httpx.MockTransport(
        lambda _: httpx.Response(200, headers=headers, stream=httpx.ByteStream(body))
    )


async def test_gzip_is_unpacked_with_a_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    headers = {"content-encoding": "gzip"}
    async with _client(_streaming(headers, gzip.compress(FEED))) as client:
        assert len(await RssSource("https://example.com/feed").fetch(client)) == 1

    monkeypatch.setattr(src, "MAX_RESPONSE_BYTES", 10_000)
    bomb = gzip.compress(b"0" * 20_000_000)
    for headers_, body, message in (
        (headers, bomb, "too large"),
        ({"content-encoding": "gzip, gzip"}, gzip.compress(bomb), "unsupported"),
        (headers, b"not gzip at all", "broken"),
    ):
        async with _client(_streaming(headers_, body)) as client:
            with pytest.raises(NewsSourceError, match=message):
                await RssSource("https://example.com/feed").fetch(client)


def _redirecting(location: str, seen: list[httpx.Request]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(302, headers={"location": location})
        return httpx.Response(200, stream=httpx.ByteStream(FEED))

    return httpx.MockTransport(handler)


@pytest.mark.parametrize(
    "location", ["/moved", "https://www.example.com/moved", "https://feeds.public.test/x"]
)
async def test_safe_redirects_are_followed(location: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(src, "_is_public_host", lambda host: host == "feeds.public.test")
    seen: list[httpx.Request] = []

    async with _client(_redirecting(location, seen)) as client:
        assert len(await RssSource("https://example.com/feed").fetch(client)) == 1


@pytest.mark.parametrize(
    "location",
    [
        "http://example.com/plain",
        "https://169.254.169.254/latest",
        "https://10.0.0.5/",
        "file:///x",
    ],
)
async def test_unsafe_redirects_are_refused(location: str) -> None:
    seen: list[httpx.Request] = []

    async with _client(_redirecting(location, seen)) as client:
        with pytest.raises(NewsSourceError, match="redirect"):
            await RssSource("https://example.com/feed").fetch(client)

    assert len(seen) == 1


async def test_finnhub_never_follows_a_redirect_with_its_key() -> None:
    seen: list[httpx.Request] = []

    async with _client(_redirecting("https://finnhub.io/elsewhere", seen)) as client:
        with pytest.raises(NewsSourceError):
            await FinnhubSource("sekret").fetch(client)

    assert len(seen) == 1


def test_one_bad_entry_does_not_take_the_feed_with_it() -> None:
    bad = ["http://[abc", "https://x.com/\x00", "https://x.com/\ud800", "https://x.com/a\nb"]

    for url in bad:
        assert src._article("s", url, "t", "", None) is None
    assert src._date(None) is None
    assert src._date((999_999, 1, 1, 0, 0, 0, 0, 0, 0)) is None  # type: ignore[arg-type]
