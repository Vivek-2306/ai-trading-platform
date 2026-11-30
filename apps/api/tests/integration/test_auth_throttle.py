"""The sign-in throttle against a real Redis."""

import asyncio

import pytest
from redis.asyncio import Redis

from app.auth import throttle

pytestmark = pytest.mark.integration


def test_failures_are_limited_per_pair_username_and_address(redis_url: str) -> None:
    async def scenario() -> None:
        redis = Redis.from_url(redis_url, decode_responses=True)
        try:
            await redis.flushdb()
            for _ in range(throttle.PER_PAIR):
                assert await throttle.register_attempt(redis, "alice", "10.0.0.1") is None
            wait = await throttle.register_attempt(redis, "alice", "10.0.0.1")
            assert wait is not None and 0 < wait <= throttle.WINDOW_SECONDS
            # Somebody else's guessing does not lock the same user out from another address...
            assert await throttle.register_attempt(redis, "alice", "10.0.0.2") is None
            # ...until the username's own limit is reached from many addresses.
            results = [
                await throttle.register_attempt(redis, "alice", f"10.1.0.{n}")
                for n in range(throttle.PER_USERNAME)
            ]
            assert results[-1] is not None

            await redis.flushdb()
            results = [
                await throttle.register_attempt(redis, f"user{n}", "10.0.0.9")
                for n in range(throttle.PER_ADDRESS + 1)
            ]
            assert results[-2] is None and results[-1] is not None

            await redis.flushdb()
            # Many at once cannot slip under the limit.
            burst = await asyncio.gather(
                *(throttle.register_attempt(redis, "bob", "10.0.0.3") for _ in range(20))
            )
            assert sum(result is None for result in burst) == throttle.PER_PAIR

            await throttle.unlock(redis, "bob")
            assert await throttle.register_attempt(redis, "bob", "10.0.0.3") is None
            await throttle.clear_after_success(redis, "bob", "10.0.0.3")
            assert await redis.get("auth:attempts:address:10.0.0.3") == "0"
            assert await redis.get("auth:attempts:user:bob") is None
        finally:
            await redis.aclose()

    asyncio.run(scenario())
