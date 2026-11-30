"""Slows down password guessing. Counts attempts in Redis over a fixed window.

An attempt is checked and counted in one step before the password is looked at, so many
requests at once cannot all slip under the limit. A refused attempt is not counted: otherwise
one address, once blocked, could go on to use up the username's limit and lock its owner out
everywhere. If Redis cannot be reached the error reaches the caller, which refuses the
sign-in: guessing must never be unlimited.
"""

import hashlib
from typing import Literal

from redis.asyncio import Redis

WINDOW_SECONDS = 15 * 60
# Attempts allowed per window: for one username from one address, for one username from
# anywhere, and from one address for any username.
PER_PAIR = 5
PER_USERNAME = 20
PER_ADDRESS = 30
_PREFIX = "auth:attempts"
# Password changes have their own counters. The purpose is part of the key, never of the
# name: a username is free text at sign-in, so nothing typed there can reach these.
Purpose = Literal["signin", "change"]
_PURPOSES: tuple[Purpose, ...] = ("signin", "change")

# KEYS: the three counters. ARGV: their limits, then the window. Returns 0 to go ahead (and
# counts the attempt), or the seconds to wait (and counts nothing).
_TAKE = """
local wait = 0
for i = 1, #KEYS do
  if tonumber(redis.call('GET', KEYS[i]) or '0') >= tonumber(ARGV[i]) then
    local left = redis.call('TTL', KEYS[i])
    if left < 0 then
      redis.call('EXPIRE', KEYS[i], ARGV[#ARGV])
      left = tonumber(ARGV[#ARGV])
    end
    wait = math.max(wait, left, 1)
  end
end
if wait == 0 then
  for i = 1, #KEYS do
    if redis.call('INCR', KEYS[i]) == 1 then redis.call('EXPIRE', KEYS[i], ARGV[#ARGV]) end
  end
end
return wait
"""
# Takes one back only from a counter that still exists: decrementing an expired one would
# create a counter that never expires.
_GIVE_BACK = "if redis.call('EXISTS', KEYS[1]) == 1 then redis.call('DECR', KEYS[1]) end"


def _name(username: str) -> str:
    # What was typed is not kept as it is: it may be a password in the wrong box.
    return hashlib.sha256(username.encode()).hexdigest()[:32]


def keys(username: str, address: str, purpose: Purpose = "signin") -> tuple[str, str, str]:
    """The counters for a username from an address, for the username, and for the address."""
    name, prefix = _name(username), f"{_PREFIX}:{purpose}"
    return (
        f"{prefix}:pair:{name}|{address}",
        f"{prefix}:user:{name}",
        f"{prefix}:address:{address}",
    )


async def register_attempt(
    redis: Redis, username: str, address: str, purpose: Purpose = "signin"
) -> int | None:
    """Count an attempt. Returns None to go ahead, or the seconds to wait."""
    counters = keys(username, address, purpose)
    args = (PER_PAIR, PER_USERNAME, PER_ADDRESS, WINDOW_SECONDS)
    wait = await redis.eval(_TAKE, len(counters), *counters, *args)
    return int(wait) or None


async def clear_after_success(
    redis: Redis, username: str, address: str, purpose: Purpose = "signin"
) -> None:
    """A correct password forgives this username's attempts, and does not count against the
    address."""
    pair, user, by_address = keys(username, address, purpose)
    await redis.delete(pair, user)
    await redis.eval(_GIVE_BACK, 1, by_address)


async def unlock(redis: Redis, username: str) -> None:
    """Forget the attempts for a username, and every address count (command line only)."""
    name = _name(username)
    doomed: list[str] = []
    for purpose in _PURPOSES:
        prefix = f"{_PREFIX}:{purpose}"
        doomed.append(f"{prefix}:user:{name}")
        doomed += [key async for key in redis.scan_iter(match=f"{prefix}:pair:{name}|*")]
        doomed += [key async for key in redis.scan_iter(match=f"{prefix}:address:*")]
    await redis.delete(*doomed)
