# AI layer

The AI scores news and explains signals. **It never sizes or places an order**, and it cannot change a signal.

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

- Spend is stored in the `ai_calls` table (tokens and cost per call, never prompt or reply text). A database
  lock stops two processes from spending the same remaining budget.
- A call that may have been billed (timeout, lost connection, crash) keeps its worst-case cost. A call the API
  answered with an error status costs nothing but still counts as an attempt.
- Prices are fixed in `app/ai/pricing.py` (checked 2026-11-28). A model without a price is refused. Update the
  table when prices or models change, and set a spend limit in the Anthropic Console as a second line of defence.
- The SDK's automatic retries are off, so one reservation never pays for two requests.
- Opus requests opt into the API's server-side refusal fallback, which can re-run a declined request on another
  model. Both attempts are counted.
