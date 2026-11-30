"""Check the Telegram setup by sending one test message.

cd apps/api
uv run python -m app.alerts test
"""

import argparse
import asyncio

from app.alerts.telegram import Outcome, TelegramSender
from app.core.config import get_settings
from app.core.logging import configure_logging


async def _test() -> int:
    settings = get_settings()
    if settings.telegram_bot_token is None or settings.telegram_chat_id is None:
        print("Alerts are off: set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID.")  # noqa: T201
        return 2
    sender = TelegramSender(settings.telegram_bot_token, settings.telegram_chat_id)
    try:
        outcome = await sender.send("Test message from AI Trading Platform. Alerts work.")
    finally:
        await sender.aclose()
    print(f"result: {outcome.value}")  # noqa: T201
    return 0 if outcome is Outcome.SENT else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="Telegram alerts (send-only).")
    parser.add_subparsers(dest="command", required=True).add_parser("test")
    parser.parse_args()
    configure_logging(get_settings())
    raise SystemExit(asyncio.run(_test()))


if __name__ == "__main__":
    main()
