"""Free news sources. Everything fetched is untrusted: sizes are capped, markup is removed and
only http(s) links are kept. Errors never include a request URL or key."""

import hashlib
import re
from calendar import timegm
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any, Protocol
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import feedparser
import httpx

MAX_RESPONSE_BYTES = 3_000_000
MAX_ITEMS_PER_FETCH = 100
MAX_TITLE_CHARS = 300
MAX_SUMMARY_CHARS = 2000
MAX_URL_CHARS = 2000
TIMEOUT_SECONDS = 20.0
USER_AGENT = "trading-research-news/0.1"
FINNHUB_URL = "https://finnhub.io/api/v1/news"
_TRACKING_PARAMS = re.compile(r"^(utm_.*|fbclid|gclid|ref)$", re.IGNORECASE)


class NewsSourceError(Exception):
    """A source could not be fetched or understood."""


@dataclass(frozen=True, slots=True)
class Article:
    source: str
    url: str
    title: str
    summary: str
    published_at: datetime | None  # None when the source gives no usable date

    @property
    def dedup_key(self) -> str:
        return hashlib.sha256(normalise_url(self.url).encode()).hexdigest()


class NewsSource(Protocol):
    name: str

    async def fetch(self, client: httpx.AsyncClient) -> list[Article]: ...


def normalise_url(url: str) -> str:
    """The same article with different tracking parameters, fragment or host case is one."""
    parts = urlsplit(url.strip())
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if not _TRACKING_PARAMS.match(k)])
    host = parts.netloc.lower().removeprefix("www.")
    return urlunsplit(("https", host, parts.path.rstrip("/"), query, ""))


class _Text(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self._hidden += 1
        self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style") and self._hidden:
            self._hidden -= 1
        self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self.parts.append(data)


def plain_text(value: object, limit: int) -> str:
    """Markup, control characters and extra spaces removed, then cut to `limit` characters."""
    parser = _Text()
    parser.feed(str(value or "")[: limit * 10])
    parser.close()
    text = "".join(c if c.isprintable() else " " for c in "".join(parser.parts))
    return " ".join(text.split())[:limit]


def _article(
    source: str, url: object, title: object, summary: object, published: datetime | None
) -> Article | None:
    link = str(url or "").strip()
    parts = urlsplit(link)
    if parts.scheme not in ("http", "https") or not parts.netloc or len(link) > MAX_URL_CHARS:
        return None
    clean_title = plain_text(title, MAX_TITLE_CHARS)
    if not clean_title:
        return None
    return Article(source, link, clean_title, plain_text(summary, MAX_SUMMARY_CHARS), published)


async def _get(
    client: httpx.AsyncClient,
    url: str,
    source: str,
    *,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> bytes:
    try:
        async with client.stream(
            "GET", url, params=params, headers=headers, timeout=TIMEOUT_SECONDS
        ) as response:
            if response.status_code != 200:
                raise NewsSourceError(f"{source}: HTTP {response.status_code}")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) > MAX_RESPONSE_BYTES:
                    raise NewsSourceError(f"{source}: response is too large")
    except httpx.HTTPError as error:
        # The message of an httpx error can contain the URL, so only its type is kept.
        raise NewsSourceError(f"{source}: {type(error).__name__}") from None
    return bytes(body)


class RssSource:
    def __init__(self, url: str) -> None:
        self.url = url
        host = urlsplit(url).netloc.lower().removeprefix("www.")
        self.name = f"rss:{host}"[:64]

    async def fetch(self, client: httpx.AsyncClient) -> list[Article]:
        # feedparser only parses bytes here; it never does network access itself.
        parsed = feedparser.parse(await _get(client, self.url, self.name))
        # No entries and no recognised feed format: an error page or empty body, not a quiet feed.
        if not parsed.entries and (parsed.bozo or not parsed.get("version")):
            raise NewsSourceError(f"{self.name}: not a readable feed")
        found = []
        for entry in parsed.entries[:MAX_ITEMS_PER_FETCH]:
            stamp = entry.get("published_parsed") or entry.get("updated_parsed")
            published = datetime.fromtimestamp(timegm(stamp), tz=UTC) if stamp else None
            article = _article(
                self.name, entry.get("link"), entry.get("title"), entry.get("summary"), published
            )
            if article:
                found.append(article)
        return found


class FinnhubSource:
    """Finnhub's free general news endpoint, crypto category."""

    name = "finnhub"

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key

    async def fetch(self, client: httpx.AsyncClient) -> list[Article]:
        # The key goes in a header, so it can never appear in a logged URL.
        body = await _get(
            client,
            FINNHUB_URL,
            self.name,
            params={"category": "crypto"},
            headers={"X-Finnhub-Token": self._api_key},
        )
        try:
            rows = httpx.Response(200, content=body).json()
        except ValueError:
            raise NewsSourceError(f"{self.name}: response is not JSON") from None
        if not isinstance(rows, list):
            raise NewsSourceError(f"{self.name}: unexpected response shape")
        return _finnhub_articles(rows[:MAX_ITEMS_PER_FETCH], self.name)


def _finnhub_articles(rows: list[Any], source: str) -> list[Article]:
    found = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        stamp = row.get("datetime")
        published = None
        if isinstance(stamp, int) and 0 < stamp < 4_102_444_800:  # before the year 2100
            published = datetime.fromtimestamp(stamp, tz=UTC)
        article = _article(
            source, row.get("url"), row.get("headline"), row.get("summary"), published
        )
        if article:
            found.append(article)
    return found


def build_sources(rss_feeds: list[str], finnhub_api_key: str | None) -> list[NewsSource]:
    sources: list[NewsSource] = [RssSource(url) for url in rss_feeds]
    if finnhub_api_key:
        sources.append(FinnhubSource(finnhub_api_key))
    return sources
