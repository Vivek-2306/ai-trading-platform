# News

The News page (`/news`) shows saved crypto and gold headlines to every signed-in role. It is for
reading. News never sizes or places an order; whether it helps predict prices is still unknown
(`docs/NEWS_RESEARCH.md`).

## How it works

1. **Collect.** The worker fetches the free sources every `NEWS_FETCH_INTERVAL_MINUTES` (15): RSS
   feeds, and Finnhub if `FINNHUB_API_KEY` is set. Each article is stored once in PostgreSQL.
2. **Summarise.** Every 15 minutes the worker makes one AI call per new article, within the spend cap
   (`docs/AI_LAYER.md`), for a short summary and the ratings. Without `ANTHROPIC_API_KEY`, nothing is
   called.
3. **Read.** The page and `GET /news` answer from the database. They never wait for a news source and
   never call the AI.
4. **Refresh.** If a source last answered more than `NEWS_STALE_MINUTES` (5) ago, reading asks the
   worker to fetch now. At most one such request goes out per `NEWS_REFRESH_MIN_GAP_SECONDS` (300),
   however many people are reading, and also when sources are failing. The open page checks again for
   about half a minute. Saved news stays on screen whatever happens. The worker must be running.
5. **Remove.** Daily at 03:45 UTC, article text older than the retention period is removed.

An article that arrives through a refresh shows the publisher's text until the next summary run.
Only articles first seen in the last 24 hours are summarised: older ones keep the publisher's text.

## What the page shows

- Text is labelled **AI summary** or **From the publisher**. Both are shown as plain text, and only
  ordinary web links are clickable. An AI summary or rating can be wrong, or be skewed by wording in
  the article, so open the article before relying on it.
- Filtering by asset lists rated articles only: nothing else says what an article is about. Without
  an AI key, the asset filter shows nothing.
- Search looks for words in titles, publisher text and AI summaries, using English word forms
  ("upgrades" finds "upgrade"). It does not search by meaning. Quotes search for a phrase and a
  leading minus leaves a word out.

## Keeping 180 days

`NEWS_TEXT_RETENTION_DAYS` is 180. The age counts from when this system first saw the article.
**Removal cannot be undone**, so the setting accepts only 0 (keep everything) or at least 30.

| Removed | Kept |
| --- | --- |
| Title, publisher's text, link | The record itself, its source, publish time and first-seen time |
| AI summary, embeddings | AI ratings (sentiment, relevance) and assets, with model and prompt version |
| Headline and link copies saved with signal explanations | The duplicate-check key (a hash of the link), so the article is not stored again |

What this means:

- **News research** (`docs/NEWS_RESEARCH.md`) uses only times and ratings, so it can still use old
  news. What it can no longer do is rate removed articles again, for example after a prompt change.
  Ratings from different prompt versions are never mixed. `news-v2`, which added the summary, does
  not use `news-v1` ratings.
- **Signal explanations** keep the AI's own explanation. It was written from headlines and may repeat
  what they said. Only the saved list of headlines and links is removed.
- **Backups and copies** are not changed. A database backup, a dump or another database (such as the
  old development database next to the Docker one) still holds the text it held. Delete or replace
  old backups yourself if the text must be gone everywhere.
- Removed text can stay in the database files until PostgreSQL reuses the space.

## Speed

Measured by `tests/integration/test_news_feed.py` on the owner's laptop, 2026-11-30: 50,000 stored
articles, half of them rated, a page of 50, median of 5 database reads. The test fails above 250 ms.

| Read | Time |
| --- | --- |
| Newest page, a later page, one source, one asset | about 1 to 2 ms |
| An asset that few articles have | about 4 ms |
| A search for a rare word, or one that matches nothing | about 1 to 2 ms |
| A search for a word in every article | about 95 to 110 ms |

These are database read times, without the network or drawing the page. Reading is fast because of
indexes and because summaries are made in advance. No AI is involved when you read.

## Not verified

- AI summaries have only been tested with a stand-in model. No real AI key has been used.
- Finnhub has not been called live. The RSS feeds were fetched live on 2026-11-30.
