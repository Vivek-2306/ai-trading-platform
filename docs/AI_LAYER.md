# AI layer

The AI rates and summarises news and explains signals. **It never sizes or places an order**, and it cannot change a signal.

## Spend cap

Every call goes through `app.ai.client.AIClient`. Before a call, its **worst-case** cost is reserved: the
prompt's byte length (a token is at least one byte) as input, plus the full `max_tokens` as output. For models
that use the server-side refusal fallback, a second attempt on the pricier fallback model is added. If that
amount does not fit, nothing is sent. Afterwards the reservation is replaced by the real cost.

| Setting | Default | Meaning |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | unset | Without it, every AI feature is off |
| `AI_MONTHLY_BUDGET_USD` | 5 | Per UTC calendar month; 0 stops paid calls |
| `AI_DAILY_BUDGET_USD` | 0.50 | Per UTC day |
| `AI_MAX_EXPLANATIONS_PER_DAY` | 5 | Attempts per UTC day |
| `AI_MAX_NEWS_SCORED_PER_DAY` | 300 | Attempts per UTC day |
| `AI_MAX_EMBEDDING_BATCHES_PER_DAY` | 100 | Optional embedding calls per UTC day |

- Spend is stored in the `ai_calls` table (tokens and cost per call, never prompt or reply text). A database
  lock stops two processes from spending the same remaining budget.
- A call that may have been billed (timeout, lost connection, crash) keeps its worst-case cost. A call the API
  answered with an error status costs nothing but still counts as an attempt.
- Prices are fixed in `app/ai/pricing.py` (checked 2026-11-28). A model without a price is refused. Update the
  table when prices or models change, and set a spend limit in the Anthropic Console as a second line of defence.
- The SDK's automatic retries are off, so one reservation never pays for two requests.
- A reply that was paid for but is unusable (cut off, not valid, refused, or from a model with no price) is
  recorded as rejected and not asked for again. A scoring call that failed without a reply is retried by a later
  run. An explanation call that may have been billed (for example a timeout) is not retried for that signal.
- Production reads these settings only if `infra/docker-compose.prod.yml` passes them through (a test checks).

### Limits of the cap

- The reservation allows for one fallback attempt. If the API ever chained two, one call could cost more than
  was reserved; the real cost is still recorded and counts against later calls.
- Prices assume standard (global) inference. A workspace set to US-only inference is billed about 10% more.
- All purposes share one budget. An Opus explanation reserves about $0.23, so with the $0.50 default daily
  budget explanations stop once about $0.27 has been spent that day (the real cost is usually far lower).
- A failed or malformed embedding batch is tried again, within the daily batch limit (cost is tiny).
- Opus requests opt into the API's server-side refusal fallback, which can re-run a declined request on another
  model. Both attempts are counted.

## News scoring (`app/news/scoring.py`)

- One call to the bulk model per new article returns `sentiment` (-1 to 1), `relevance` (0 to 1), affected
  `assets` (BTC, ETH, GOLD) and a summary of one or two sentences (`news-v2`). The summary is made in advance,
  so opening the News page never makes a paid call. It is stored and shown as plain text. Without a key or
  budget, for a rejected reply and for articles older than a day when scoring ran, the publisher's text is
  shown instead. A summary can be wrong: the page labels it as AI-written and links to the article.
  The reply must match a fixed schema and the ranges; anything else is stored as `rejected`
  and never repaired or paid for twice. A budget limit or three failed calls in a row end the run.
- Article text is untrusted. It is sent as JSON data with an instruction not to follow anything in it. The
  worst an article can do is skew its own scores or put misleading words in its own summary: scoring has no tools, and scores never size or place orders.
- Only articles first seen in the last 24 hours are scored. Older backlog stays unscored.
- `visible_news(asset, as_of, window)` returns only articles **first seen and scored before** `as_of` (a
  candle's close time). Use it for anything that must not look ahead.
- Change `PROMPT_VERSION` with any prompt or schema change; versions are never mixed.

## Embeddings (optional, `app/news/embeddings.py`)

Off unless `VOYAGE_API_KEY` is set and the `ai` dependency group is installed (it is not in the Docker image).
`voyage-4-lite` vectors go to `news_embeddings` (pgvector). Calls use the same spend cap; the provider's free
allowance is ignored, so every token is counted as paid. `similar_past_news` only returns articles seen and
embedded before the given time. Voyage has not been called live.

## Signal explanations (`app/ai/explain.py`)

- Runs at :15 and :45. Only fresh, risk-approved BUY signals are explained, never while the kill switch is on.
  There is deliberately no API endpoint that triggers a paid call.
- Sent: symbol, timeframe, rule reasons, indicator values, entry, stop, target, risk-to-reward, and up to 8
  scored headlines visible at the candle's close. **Position size and capital are never sent.**
- The reply has only `summary`, `case_for` and `risks`. It is stored in `signal_explanations`, one per signal;
  a refused or invalid reply is stored as rejected. Signal rows are append-only and are never touched.
- `tests/test_ai_boundaries.py` fails if the AI or news code imports execution, sizing or signal writing, if the
  explainer writes anything but explanations, or if risk or signal code reads AI output.
- The API returns the explanation only when it also shows the plan; the web card labels it as AI-written and
  shows it as plain text.
