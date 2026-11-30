# Telegram alerts

Optional and **send-only**: the platform never reads messages, so nothing sent to the bot can
command it. Off unless both settings below are set.

## What you get

| Alert | When |
| --- | --- |
| BUY signal | A risk-approved BUY made within 60 minutes of its candle closing, in the last hour. Not sent while the kill switch is on. Shows entry, stop and target. |
| Paper trade opened or closed | A paper test's fill in the last 6 hours. A close shows the result as a percentage after costs. |
| Kill switch | Every change in the last 24 hours, with its reason (do not put private things in the reason). |
| Stale data | No new 1-hour candle for over 3 hours, or no new 1-minute candle (live price feed) for over 30 minutes. Once per outage and market. While a paper test runs, also if the live feed has never stored anything. |

Messages never contain position sizes, money amounts or your capital. Telegram does see the
messages: markets, prices, and what the system decided.

**Alerts cannot tell you that your computer is off or the worker has stopped**: the worker sends them.
Silence does not mean everything is fine. After a sleep you may get one stale-data alert before the
data catches up.

## Setting it up

1. In Telegram, open **@BotFather**, send `/newbot` and follow the steps. It gives you a token.
2. Open a chat with your new bot and send it any message.
3. To find your chat ID, open `https://api.telegram.org/bot<your token>/getUpdates` in your browser
   and look for `"chat":{"id": ...}`. This address contains your token: do not share it or a
   screenshot of it. (The platform itself never calls this.)
4. Add both to your local `.env` (never commit them, or paste them into an issue or a chat):

   ```bash
   TELEGRAM_BOT_TOKEN=
   TELEGRAM_CHAT_ID=
   ```

5. Send a test message, then restart the worker and the scheduler:

   ```bash
   cd apps/api
   uv run python -m app.alerts test
   ```

If the token leaks, send `/revoke` to @BotFather and use the new one.

## How delivery works

The `send_alerts` job runs every 5 minutes, separate from the trading jobs, so a Telegram failure
cannot stop them (on a single worker, slow requests can make them wait a few seconds to minutes).
Each alert is claimed in the database before sending (`alert_deliveries`), so it is
sent **at most once**. It is retried, for as long as the event is still recent, only when it
certainly did not arrive: no connection, or Telegram asking to slow down. If the answer is lost, it is
not sent again, so an alert can occasionally be missed. A run stops at the first failure, and at most
15 messages go out per run.

The token is part of Telegram's web address. The sender logs only error types and status codes, and
the log redaction also hides such addresses (also in error reports to Sentry, if that is on).
