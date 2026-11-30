"""Password rules and Argon2id hashing."""

import asyncio
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

MIN_LENGTH = 12
MAX_LENGTH = 128
_MIN_DISTINCT = 5
# Long enough to pass the length rule, and still among the first guesses.
_COMMON = frozenset(
    {
        "123456789012",
        "1234567890123",
        "password1234",
        "password12345",
        "passwordpassword",
        "qwertyuiop12",
        "qwerty123456",
        "administrator",
        "admin1234567",
        "letmein123456",
        "changeme12345",
        "welcome12345",
        "iloveyou1234",
        "trading12345",
    }
)
# No look-alike characters (0/O, 1/l/I), so a password can be retyped without guessing.
_ALPHABET = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"

# The library's defaults follow RFC 9106 (Argon2id).
_hasher = PasswordHasher()
# Each hash uses about 64 MiB: bound how many run at once.
_slots = asyncio.Semaphore(4)


def password_problem(password: str, username: str) -> str | None:
    """Why a password chosen by a user is not accepted, or None."""
    if len(password) < MIN_LENGTH:
        return f"Use at least {MIN_LENGTH} characters."
    if len(password) > MAX_LENGTH:
        return f"Use at most {MAX_LENGTH} characters."
    folded = password.casefold()
    if username.casefold() in folded:
        return "Do not put your username in the password."
    if len(set(folded)) < _MIN_DISTINCT or folded in _COMMON:
        return "That password is too easy to guess."
    return None


def generate_password() -> str:
    """A random temporary password (about 115 bits), in groups so it is easy to copy."""
    return "-".join("".join(secrets.choice(_ALPHABET) for _ in range(5)) for _ in range(4))


async def hash_password(password: str) -> str:
    async with _slots:
        return await asyncio.to_thread(_hasher.hash, password)


def _verify(hashed: str, password: str) -> bool:
    try:
        return _hasher.verify(hashed, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


async def verify_password(hashed: str, password: str) -> bool:
    async with _slots:
        return await asyncio.to_thread(_verify, hashed, password)


def needs_rehash(hashed: str) -> bool:
    return _hasher.check_needs_rehash(hashed)
