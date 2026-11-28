"""News features (no look-ahead, no invented zeros), the data gate and the verdict."""

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from app.ml.dataset import Dataset
from app.ml.news_features import (
    Article,
    Collected,
    Comparison,
    compare_with_news,
    covered_rows,
    judge,
    news_features,
    price_only,
    shortfall,
)
from app.ml.news_report import Case, Collection, never_possible, overall, render

T0 = datetime(2026, 12, 1, tzinfo=UTC)
H = timedelta(hours=1)


def _article(seen: float, scored: float, sentiment: float = 1.0, relevance: float = 0.5) -> Article:
    return Article(T0 + seen * H, T0 + scored * H, sentiment, relevance)


def _every_hour(first: int, last: int, scored: bool = True) -> list[Collected]:
    return [
        Collected(T0 + i * H, T0 + (i + 0.1) * H if scored else None) for i in range(first, last)
    ]


def test_features_use_only_what_was_known_before_the_close() -> None:
    articles = [
        _article(30, 30.2, 1.0, 0.9),
        _article(31, 31.2, -1.0, 0.3),
        _article(39, 41, 1.0, 1.0),  # scored after the close
        _article(40, 40, 1.0, 1.0),  # seen at the close
        _article(10, 10.1, -1.0, 1.0),  # older than the window
    ]

    row = news_features([T0 + 40 * H], articles, _every_hour(0, 60))[0]

    assert row.tolist() == pytest.approx([2, (0.9 - 0.3) / 1.2, 0.9])


def test_changing_the_future_changes_nothing_earlier() -> None:
    closes = [T0 + i * H for i in range(25, 60)]
    articles = [_article(i, i + 0.1) for i in range(0, 60, 3)]
    later = [*articles, _article(45.5, 45.6, -1.0, 1.0)]
    collected = _every_hour(0, 60)

    before = news_features(closes, articles, collected)
    after = news_features(closes, later, [*collected, Collected(T0 + 45.5 * H, T0 + 45.6 * H)])

    cut = sum(c <= T0 + 45.5 * H for c in closes)
    np.testing.assert_array_equal(before[:cut], after[:cut])
    assert not np.array_equal(before[cut:], after[cut:])


def test_no_collection_means_missing_not_zero() -> None:
    closes = [T0, T0 + 101 * H, T0 + 130 * H, T0 + 200 * H]

    out = news_features(closes, [], _every_hour(100, 150))

    assert np.isnan(out[0]).all()  # before collection
    assert np.isnan(out[1]).all()  # collection began inside the window
    assert out[2].tolist() == [0, 0, 0]  # running, nothing about this asset
    assert np.isnan(out[3]).all()  # collection stopped


def test_a_pause_inside_the_window_means_missing() -> None:
    close = [T0 + 50 * H]

    paused = [*_every_hour(0, 30), *_every_hour(40, 50)]
    brief = [*_every_hour(0, 30), *_every_hour(34, 50)]

    assert np.isnan(news_features(close, [], paused)).all()
    assert np.isfinite(news_features(close, [], brief)).all()


def test_news_that_was_not_scored_is_missing_not_neutral() -> None:
    close = [T0 + 50 * H]

    unscored = _every_hour(0, 60, scored=False)
    mostly_unscored = [*_every_hour(0, 40), *_every_hour(40, 60, scored=False)]
    scored_too_late = [Collected(c.first_seen_at, T0 + 90 * H) for c in _every_hour(0, 60)]
    just_arrived = [*_every_hour(0, 49), *_every_hour(49, 50, scored=False)]

    for collected in (unscored, mostly_unscored, scored_too_late):
        assert np.isnan(news_features(close, [], collected)).all()
    assert np.isfinite(news_features(close, [], just_arrived)).all()


def _dataset(rows: int, x: np.ndarray, y: np.ndarray) -> Dataset:
    index = np.arange(rows)
    return Dataset(index=index, x=x, y=y.astype(np.int8), label_end=index + 1)


def test_only_rows_with_news_are_kept_and_the_price_columns_are_untouched() -> None:
    data = _dataset(4, np.arange(8.0).reshape(4, 2), np.array([0, 1, 0, 1]))
    features = np.full((4, 3), np.nan)
    features[[1, 3]] = 7.0

    covered = covered_rows(data, features)

    assert covered.index.tolist() == [1, 3]
    assert covered.x.shape == (2, 5)
    np.testing.assert_array_equal(price_only(covered).x, data.x[[1, 3]])


def test_an_informative_news_column_is_detected_and_noise_is_not() -> None:
    pytest.importorskip("lightgbm")
    pytest.importorskip("sklearn")
    rng = np.random.default_rng(3)
    rows = 2000
    price = rng.normal(size=(rows, 2))
    y = rng.integers(0, 2, rows)
    informative = np.column_stack([y + rng.normal(0, 0.3, rows), rng.normal(size=(rows, 2))])
    noise = rng.normal(size=(rows, 3))

    def run(news: np.ndarray) -> Comparison:
        data = _dataset(rows, np.hstack([price, news]), y)
        return compare_with_news(data, min_train_rows=500, test_rows=300)

    assert run(informative).news_helps
    assert not run(noise).news_helps


def test_too_little_data_is_named() -> None:
    assert "6000 are needed" in str(shortfall(5999, 400, 3000, 1000))
    assert "180 are needed" in str(shortfall(6000, 179, 3000, 1000))
    assert shortfall(6000, 180, 3000, 1000) is None


@pytest.mark.parametrize(("rows", "reason"), [(5999, "6000 are needed"), (6000, "test folds")])
def test_enough_rows_but_too_few_folds_is_not_a_verdict(rows: int, reason: str) -> None:
    index = np.arange(rows)
    data = Dataset(
        index=index, x=np.zeros((rows, 5)), y=np.zeros(rows, np.int8), label_end=index + 24
    )

    comparison, missing = judge(data, 400, min_train_rows=3000, test_rows=1000)

    assert comparison is None
    assert reason in str(missing)


def test_a_comparison_with_too_few_folds_is_inconclusive_not_no_go() -> None:
    two_folds = Comparison(2000, 2, 0.25, 0.20, 0.24, 2)

    assert overall([Case("BTC/USDT", "1h", T0, 2000, None, two_folds)]) == "INCONCLUSIVE"


def _case(timeframe: str, helps: bool | None, end: datetime = T0) -> Case:
    comparison = (
        None
        if helps is None
        else Comparison(900, 3, 0.25, 0.20 if helps else 0.26, 0.24, 3 if helps else 0)
    )
    return Case("BTC/USDT", timeframe, end, 0, "too little" if helps is None else None, comparison)


@pytest.mark.parametrize(
    ("cases", "expected"),
    [
        ([], "INCONCLUSIVE"),
        ([_case("1h", True), _case("1d", None)], "INCONCLUSIVE"),
        ([_case("1h", True), _case("1h", False)], "NO-GO"),
        ([_case("1h", True), _case("1h", True), _case("1d", False)], "GO"),
    ],
)
def test_the_overall_verdict(cases: list[Case], expected: str) -> None:
    assert overall(cases) == expected


def test_the_report_says_when_waiting_cannot_help() -> None:
    locked_out = Collection(10, 4, T0 + H)
    cases = [_case("1h", None)]

    assert never_possible(cases, locked_out)
    assert never_possible(cases, Collection(0, 0, None))
    assert "Collecting longer will not change this" in render(cases, locked_out)

    overlapping = Collection(10, 4, T0 - H)
    assert not never_possible(cases, overlapping)
    text = render(cases, overlapping)
    assert "Verdict: INCONCLUSIVE" in text
    assert "will not change this" not in text
