"""News features for the model, and the question "does news help?".

A candle's features use only articles first seen AND scored before it closed. Where the system
was not collecting or not scoring news, the features are missing (NaN), never zero: "no data"
is not "no news".

The test is fair only on the same rows: price-only and price-plus-news are trained and scored on
exactly the rows that have news features, with the same folds and parameters. The minimum data
and the pass rule are fixed here, before any news result exists.
"""

import itertools
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

import numpy as np

from app.ml.dataset import Dataset
from app.ml.train import purged_folds, walk_forward_predict

NEWS_FEATURE_NAMES = ("news_count", "news_sentiment", "news_max_relevance")
WINDOW = timedelta(hours=24)
# Coverage: the feeds publish around the clock, so a longer silence means collection stopped.
MAX_GAP = timedelta(hours=6)
SCORING_GRACE = timedelta(hours=1)
MIN_SCORED_SHARE = 0.8
# Fixed in advance. Enough rows for this many test folds, over at least this long.
MIN_FOLDS = 3
MIN_COVERED_DAYS = 180


@dataclass(frozen=True, slots=True)
class Article:
    """What the features need from one scored article about the instrument."""

    first_seen_at: datetime
    scored_at: datetime
    sentiment: float
    relevance: float


@dataclass(frozen=True, slots=True)
class Collected:
    """One stored article, whatever its asset: shows that collecting and scoring were working."""

    first_seen_at: datetime
    scored_at: datetime | None  # None if it never got a usable score


def _covered(close: datetime, seen: list[datetime], collected: Sequence[Collected]) -> bool:
    """Whether the window before `close` is real data: collection was already running when it
    began, never paused for longer than MAX_GAP, and what had arrived was being scored."""
    start = close - WINDOW
    lo, hi = bisect_left(seen, start), bisect_left(seen, close)
    if lo == 0 or hi == lo:
        return False
    times = [start, *seen[lo:hi], close]
    if any(later - earlier > MAX_GAP for earlier, later in itertools.pairwise(times)):
        return False
    # The newest arrivals may not have had their turn with the scorer yet.
    due = collected[lo : bisect_left(seen, close - SCORING_GRACE)]
    scored = sum(c.scored_at is not None and c.scored_at < close for c in due)
    return bool(due) and scored >= MIN_SCORED_SHARE * len(due)


def news_features(
    close_times: Sequence[datetime],
    articles: Sequence[Article],
    collected: Sequence[Collected],
) -> np.ndarray:
    """(len(close_times), 3), NaN for a candle without news coverage. `collected` is EVERY
    stored article. Only what happened before each close is looked at."""
    out = np.full((len(close_times), len(NEWS_FEATURE_NAMES)), np.nan)
    everything = sorted(collected, key=lambda c: c.first_seen_at)
    seen = [c.first_seen_at for c in everything]
    ordered = sorted(articles, key=lambda a: a.first_seen_at)
    first_seen = [a.first_seen_at for a in ordered]
    for row, close in enumerate(close_times):
        if not _covered(close, seen, everything):
            continue
        start = close - WINDOW
        window = ordered[bisect_left(first_seen, start) : bisect_left(first_seen, close)]
        known = [a for a in window if a.scored_at < close]
        weight = sum(a.relevance for a in known)
        out[row] = (
            len(known),
            sum(a.sentiment * a.relevance for a in known) / weight if weight > 0 else 0.0,
            max((a.relevance for a in known), default=0.0),
        )
    return out


def covered_rows(data: Dataset, features: np.ndarray) -> Dataset:
    """The dataset's rows that have news features, with those columns added. `features` has one
    row per candle."""
    extra = features[data.index] if len(data) else np.empty((0, len(NEWS_FEATURE_NAMES)))
    keep = np.isfinite(extra).all(axis=1)
    return Dataset(
        index=data.index[keep],
        x=np.hstack([data.x[keep], extra[keep]]),
        y=data.y[keep],
        label_end=data.label_end[keep],
    )


def price_only(data: Dataset) -> Dataset:
    return replace(data, x=data.x[:, : -len(NEWS_FEATURE_NAMES)])


def shortfall(rows: int, covered_days: float, min_train_rows: int, test_rows: int) -> str | None:
    """Why there is too little data to say anything, or None."""
    needed = min_train_rows + MIN_FOLDS * test_rows
    if rows < needed:
        return f"{rows} labelled rows have news; {needed} are needed"
    if covered_days < MIN_COVERED_DAYS:
        return f"news covers {covered_days} days; {MIN_COVERED_DAYS} are needed"
    return None


@dataclass(frozen=True, slots=True)
class Comparison:
    rows: int
    folds: int
    brier_price: float
    brier_news: float
    brier_prior: float
    better_folds: int  # folds where adding news lowered the Brier score

    @property
    def news_helps(self) -> bool:
        """Lower Brier with news than without AND than the base rate, in two folds of three."""
        return (
            self.folds >= MIN_FOLDS
            and self.brier_news < self.brier_price
            and self.brier_news < self.brier_prior
            and self.better_folds * 3 >= self.folds * 2
        )


def judge(
    data: Dataset, covered_days: int, *, min_train_rows: int, test_rows: int
) -> tuple["Comparison | None", str | None]:
    """The comparison, or why there is too little data to make one. Never both."""
    missing = shortfall(len(data), covered_days, min_train_rows, test_rows)
    if missing:
        return None, missing
    # Enough rows is not enough: purging and one-class folds can remove test folds.
    folds = purged_folds(data, min_train_rows=min_train_rows, test_rows=test_rows)
    too_few = f"fewer than {MIN_FOLDS} test folds could be scored"
    if len(folds) < MIN_FOLDS:
        return None, too_few
    result = compare_with_news(data, min_train_rows=min_train_rows, test_rows=test_rows)
    return (result, None) if result.folds >= MIN_FOLDS else (None, too_few)


def compare_with_news(data: Dataset, *, min_train_rows: int, test_rows: int) -> Comparison:
    """`data` comes from `covered_rows`. Both models see the same rows and folds."""
    with_news = walk_forward_predict(data, min_train_rows=min_train_rows, test_rows=test_rows)
    without = walk_forward_predict(
        price_only(data), min_train_rows=min_train_rows, test_rows=test_rows
    )
    if not with_news.folds:
        raise ValueError("no fold could be scored")
    weights = [f.rows for f in with_news.folds]

    def mean(values: list[float]) -> float:
        return float(np.average(values, weights=weights))

    return Comparison(
        rows=sum(weights),
        folds=len(weights),
        brier_price=mean([f.brier for f in without.folds]),
        brier_news=mean([f.brier for f in with_news.folds]),
        brier_prior=mean([f.brier_base for f in with_news.folds]),
        better_folds=sum(
            n.brier < p.brier for n, p in zip(with_news.folds, without.folds, strict=True)
        ),
    )
