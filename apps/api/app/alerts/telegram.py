"""Sending one message through the Telegram Bot API.

Telegram puts the bot token in the URL, so no exception or URL from here is ever logged: only
the error's type and the status code. (The log redaction also hides such URLs, as a backstop.)
"""

from enum import StrEnum

import httpx
from pydantic import SecretStr

from app.core.logging import get_logger

logger = get_logger(__name__)

API = "https://api.telegram.org"
MAX_LENGTH = 4000  # Telegram's limit is 4096


class Outcome(StrEnum):
    SENT = "sent"
    RETRY = "retry"  # certainly not delivered: safe to try again
    FAILED = "failed"  # refused: trying again would be refused too
    UNKNOWN = "unknown"  # may have been delivered: never send it again


class TelegramSender:
    def __init__(
        self,
        token: SecretStr,
        chat_id: SecretStr,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._token = token
        self._chat_id = chat_id
        self._client = httpx.AsyncClient(timeout=10, follow_redirects=False, transport=transport)

    async def send(self, message: str) -> Outcome:
        try:
            response = await self._client.post(
                f"{API}/bot{self._token.get_secret_value()}/sendMessage",
                # Plain text (no parse mode): nothing in a message can become markup or a link
                # preview.
                json={
                    "chat_id": self._chat_id.get_secret_value(),
                    "text": message[:MAX_LENGTH],
                    "link_preview_options": {"is_disabled": True},
                },
            )
        except (httpx.ConnectError, httpx.ConnectTimeout) as error:
            logger.warning("telegram_not_sent", error=type(error).__name__)
            return Outcome.RETRY
        except Exception as error:  # the request may have arrived; the text may hold the URL
            logger.warning("telegram_send_unknown", error=type(error).__name__)
            return Outcome.UNKNOWN
        if response.status_code == 200:
            return Outcome.SENT
        logger.warning("telegram_refused", status=response.status_code)
        if response.status_code == 429:
            return Outcome.RETRY
        return Outcome.UNKNOWN if response.status_code >= 500 else Outcome.FAILED

    async def aclose(self) -> None:
        await self._client.aclose()
