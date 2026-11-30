"""The one place that talks to the Anthropic API. Everything else uses AIClient."""

from dataclasses import dataclass
from typing import Any, Protocol

import anthropic

from app.ai.pricing import FALLBACK_MODELS, Usage

FALLBACK_BETA = "server-side-fallback-2026-07-01"
TIMEOUT_SECONDS = 120.0


@dataclass(frozen=True, slots=True)
class AIRequest:
    purpose: str
    model: str
    system: str
    user: str
    schema: dict[str, Any]  # JSON schema the reply must match
    max_tokens: int  # includes thinking
    effort: str = "low"


@dataclass(frozen=True, slots=True)
class RawReply:
    text: str
    stop_reason: str
    usage: list[Usage]  # one entry per model attempt that is billed


class TransportError(Exception):
    def __init__(self, kind: str, *, maybe_billed: bool) -> None:
        super().__init__(kind)
        self.kind = kind
        self.maybe_billed = maybe_billed


class Transport(Protocol):
    async def send(self, request: AIRequest) -> RawReply: ...


def _usage(model: str, raw: Any) -> Usage:
    return Usage(
        model,
        input_tokens=raw.input_tokens or 0,
        output_tokens=raw.output_tokens or 0,
        cache_read_tokens=raw.cache_read_input_tokens or 0,
        cache_write_tokens=raw.cache_creation_input_tokens or 0,
    )


def reply_from(requested_model: str, message: Any) -> RawReply:
    """The text, stop reason and billed usage of an SDK message."""
    iterations = getattr(message.usage, "iterations", None)
    if iterations:
        # With a fallback, the top-level usage covers only the model that answered.
        usage = [_usage(getattr(i, "model", None) or requested_model, i) for i in iterations]
    else:
        usage = [_usage(requested_model, message.usage)]
    # Read blocks by type: a reply can start with thinking blocks.
    reply = "".join(b.text for b in message.content if b.type == "text")
    return RawReply(reply, message.stop_reason or "", usage)


class AnthropicTransport:
    def __init__(self, api_key: str) -> None:
        # No automatic retries: a retried request could be billed twice against one
        # reservation. The jobs run again later anyway.
        self._client = anthropic.AsyncAnthropic(
            api_key=api_key, max_retries=0, timeout=TIMEOUT_SECONDS
        )

    async def send(self, request: AIRequest) -> RawReply:
        params: dict[str, Any] = {
            "model": request.model,
            "max_tokens": request.max_tokens,
            "system": request.system,
            "messages": [{"role": "user", "content": request.user}],
            "output_config": {
                "effort": request.effort,
                "format": {"type": "json_schema", "schema": request.schema},
            },
        }
        try:
            if request.model in FALLBACK_MODELS:
                # If a safety classifier declines, the API re-runs the request on another model.
                message: Any = await self._client.beta.messages.create(
                    **params, betas=[FALLBACK_BETA], fallbacks="default"
                )
            else:
                message = await self._client.messages.create(**params)
        except anthropic.APIStatusError as error:
            # The API answered with an error status: no model output, so nothing billed.
            raise TransportError(type(error).__name__, maybe_billed=False) from None
        except anthropic.APIError as error:
            # Timeout or dropped connection: the request may have run.
            raise TransportError(type(error).__name__, maybe_billed=True) from None
        return reply_from(request.model, message)

    async def aclose(self) -> None:
        await self._client.close()
