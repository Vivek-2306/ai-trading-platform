from datetime import UTC, datetime

import pytest

from app.api.news import _out
from app.data.models import NewsItem, NewsScore
from app.news.feed import Cursor

AT = datetime(2026, 11, 30, 12, 0, 0, 123456, tzinfo=UTC)


def test_a_page_marker_survives_the_round_trip_exactly() -> None:
    cursor = Cursor(AT, 42)

    assert Cursor.decode(cursor.encode()) == cursor
    assert "+" not in cursor.encode()  # safe in a web address


@pytest.mark.parametrize(
    "value",
    [
        "",
        "1",
        "1.",
        ".1",
        "a.1",
        "1.a",
        "-1.1",
        "1.-1",
        "1.2.3",
        "\u0661.\u0661",  # digits, but not ASCII ones
        f"1.{2**63}",
        "9" * 30 + ".1",
    ],
)
def test_other_page_markers_are_refused(value: str) -> None:
    with pytest.raises(ValueError, match="not a cursor"):
        Cursor.decode(value)


def _item(summary: str) -> NewsItem:
    return NewsItem(
        id=1,
        source="rss:example.com",
        url="https://example.com/a",
        title="Title",
        summary=summary,
        published_at=AT,
        first_seen_at=AT,
    )


def test_the_ai_summary_is_shown_when_there_is_one_and_says_so() -> None:
    score = NewsScore(summary="Short AI text.", sentiment=None, relevance=None, assets=["BTC"])

    out = _out(_item("Publisher text."), score)

    assert (out.text, out.text_by) == ("Short AI text.", "ai")


def test_without_an_ai_summary_the_publishers_text_is_shown() -> None:
    unrated = _out(_item("Publisher text."), None)

    assert (unrated.text, unrated.text_by, unrated.rating) == (
        "Publisher text.",
        "publisher",
        None,
    )
    assert _out(_item(""), None).text_by == "none"
