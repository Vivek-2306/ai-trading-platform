"""Slows down password guessing. Counts attempts in Redis over a fixed window.

An attempt is counted before the password is checked, so many requests at once cannot all slip
under the limit. If Redis cannot be reached the error reaches the caller, which refuses the
sign-in: guessing must never be unlimited.
"""

from redis.asyncio import Redis

WINDOW_SECONDS = 15 * 60
# Failures allowed per window: for one username from one address, for one username from
# anywhere, and from one address for any username.
PER_PAIR = 5
PER_USERNAME = 20
PER_ADDRESS = 30
_PREFIX = "auth:attempts"


def _keys(username: str, address: str) -> list[tuple[str, int]]:
    return [
        (f"{_PREFIX}:pair:{username}|{address}", PER_PAIR),
        (f"{_PREFIX}:user:{username}", PER_USERNAME),
        (f"{_PREFIX}:address:{address}", PER_ADDRESS),
    ]


async def register_attempt(redis: Redis, username: str, address: str) -> int | None:
    """Count an attempt. Returns None to go ahead, or the seconds to wait."""
    wait: int | None = None
    for key, limit in _keys(username, address):
        async with redis.pipeline(transaction=True) as pipe:
            pipe.set(key, 0, ex=WINDOW_SECONDS, nx=True)
            pipe.incr(key)
            pipe.ttl(key)
            _, count, ttl = await pipe.execute()
        if count > limit:
            wait = max(wait or 1, ttl)
    return wait


async def clear_after_success(redis: Redis, username: str, address: str) -> None:
    """A correct password forgives this username's failures, and does not count against the
    address."""
    pair, user, by_address = (key for key, _ in _keys(username, address))
    await redis.delete(pair, user)
    await redis.decr(by_address)


async def unlock(redis: Redis, username: str) -> int:
    """Forget the attempts for a username (command line only)."""
    keys = [f"{_PREFIX}:user:{username}"]
    keys += [key async for key in redis.scan_iter(match=f"{_PREFIX}:pair:{username}|*")]
    keys += [key async for key in redis.scan_iter(match=f"{_PREFIX}:address:*")]
    return int(await redis.delete(*keys))
