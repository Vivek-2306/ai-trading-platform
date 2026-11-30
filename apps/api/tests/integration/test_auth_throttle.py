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
            _, by_user, by_address = throttle.keys("bob", "10.0.0.3")
            assert await redis.get(by_address) == "0"
            assert await redis.get(by_user) is None

            await redis.flushdb()
            # One address hammering on is refused without using up the username's limit.
            for _ in range(throttle.PER_USERNAME * 3):
                await throttle.register_attempt(redis, "boss", "6.6.6.6")
            assert await throttle.register_attempt(redis, "boss", "10.0.0.4") is None
            assert await redis.get(throttle.keys("boss", "")[1]) == str(throttle.PER_PAIR + 1)
            # The typed name is not readable in Redis.
            assert not [key for key in await redis.keys("*") if "boss" in key]

            # A counter that expired between the attempt and the success stays gone.
            await redis.flushdb()
            await throttle.clear_after_success(redis, "bob", "10.0.0.5")
            assert await redis.keys("*") == []

            # Every counter expires, and one left without an expiry gets one.
            await redis.set(throttle.keys("eve", "10.0.0.6")[2], throttle.PER_ADDRESS)
            wait = await throttle.register_attempt(redis, "eve", "10.0.0.6")
            assert wait == throttle.WINDOW_SECONDS
            assert await redis.ttl(throttle.keys("eve", "10.0.0.6")[2]) > 0

            await redis.flushdb()
            for _ in range(throttle.PER_PAIR + 1):
                await throttle.register_attempt(redis, "amy", "10.0.0.7", "change")
                await throttle.register_attempt(redis, "amy", "10.0.0.7")
            await throttle.unlock(redis, "amy")
            assert await redis.keys("*") == []

            # Nothing typed at sign-in can block somebody's password change.
            await redis.flushdb()
            for n in range(throttle.PER_USERNAME * 2):
                for typed in ("change:superadmin", "superadmin", "change|superadmin"):
                    await throttle.register_attempt(redis, typed, f"10.2.0.{n % 10}")
            assert (
                await throttle.register_attempt(redis, "superadmin", "10.0.0.8", "change") is None
            )
        finally:
            await redis.aclose()

    asyncio.run(scenario())
