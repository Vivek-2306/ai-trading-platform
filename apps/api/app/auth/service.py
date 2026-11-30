"""Accounts and sessions. Every function that changes something commits it with its audit row.

Rules that must hold: passwords and session tokens are never stored or logged; there is always
at least one active super admin once one exists; and a change to what a user may do ends their
sessions.
"""

import hashlib
import re
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.passwords import (
    generate_password,
    hash_password,
    needs_rehash,
    password_problem,
    verify_password,
)
from app.core.logging import get_logger
from app.data.models import AuthEvent, AuthSession, Role, User

logger = get_logger(__name__)

SUPER_ADMIN_USERNAME = "superadmin"
USERNAME_PATTERN = re.compile(r"^[a-z][a-z0-9._-]{2,31}$")
# Serialises changes that could leave no super admin, and the bootstrap.
_LOCK_KEY = 7_311_003
# "last seen" is written at most this often, not on every request.
_TOUCH_EVERY = timedelta(seconds=60)
# Verified against when the username does not exist, so both cases take as long.
_dummy_hash: str | None = None


class AccountError(ValueError):
    """A change that is not allowed; the message is safe to show."""


class AccountChangedError(AccountError):
    """The account or session changed while the request was being handled: sign in again."""


def normalize_username(username: str) -> str:
    return username.strip().lower()


def _token_hash(token: str) -> str:
    # A token is 256 random bits, so a fast hash is enough (unlike a password).
    return hashlib.sha256(token.encode()).hexdigest()


def _record(session: AsyncSession, event: str, username: str, actor: str) -> None:
    session.add(AuthEvent(event=event, username=username[:32], actor=actor[:64]))
    logger.info("auth_event", auth_event=event, username=username[:32], actor=actor[:64])


async def _lock(session: AsyncSession) -> None:
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LOCK_KEY})


async def _lock_user(session: AsyncSession, user_id: int) -> User | None:
    """The account as it is now, locked until the transaction ends. Everything that changes an
    account or starts a session takes this lock and then looks at the fresh row. Hash
    passwords BEFORE taking it: hashing is slow on purpose."""
    found = await session.execute(
        select(User)
        .where(User.id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return found.scalar_one_or_none()


async def _unchanged(session: AsyncSession, user_id: int, verified_hash: str) -> User:
    """Lock the account and refuse if its password changed or it was disabled since the
    caller checked it."""
    user = await _lock_user(session, user_id)
    if user is None or not user.is_active or user.password_hash != verified_hash:
        await session.rollback()
        raise AccountChangedError("Your account changed. Sign in again.")
    return user


async def get_user(session: AsyncSession, username: str) -> User | None:
    found = await session.execute(select(User).where(User.username == normalize_username(username)))
    return found.scalar_one_or_none()


async def list_users(session: AsyncSession) -> list[User]:
    return list((await session.execute(select(User).order_by(User.username))).scalars())


async def create_user(
    session: AsyncSession, *, username: str, role: Role, actor: str
) -> tuple[User, str]:
    """A new account with a random temporary password, returned once and never stored."""
    username = normalize_username(username)
    if not USERNAME_PATTERN.fullmatch(username):
        raise AccountError(
            "A username is 3 to 32 characters: letters, digits, dot, dash or underscore, "
            "starting with a letter."
        )
    if await get_user(session, username) is not None:
        raise AccountError("That username is taken.")
    password = generate_password()
    user = User(
        username=username,
        password_hash=await hash_password(password),
        role=role.value,
        is_active=True,
        must_change_password=True,
    )
    session.add(user)
    _record(session, "user_created", username, actor)
    try:
        await session.commit()
    except IntegrityError as error:  # created at the same moment by someone else
        await session.rollback()
        raise AccountError("That username is taken.") from error
    await session.refresh(user)
    return user, password


async def bootstrap_super_admin(session: AsyncSession, *, actor: str) -> tuple[User, str] | None:
    """Create the first super admin. Does nothing if any super admin exists, even a disabled
    one: this must never be a way back in that changes an existing account."""
    await _lock(session)
    existing = await session.scalar(
        select(func.count()).select_from(User).where(User.role == Role.SUPER_ADMIN.value)
    )
    if existing:
        await session.rollback()
        return None
    return await create_user(
        session, username=SUPER_ADMIN_USERNAME, role=Role.SUPER_ADMIN, actor=actor
    )


async def authenticate(session: AsyncSession, username: str, password: str) -> User | None:
    """The active user with this password, or None. Wrong name, wrong password and a disabled
    account look the same to the caller."""
    global _dummy_hash
    user = await get_user(session, username)
    if user is None:
        _dummy_hash = _dummy_hash or await hash_password(generate_password())
        await verify_password(_dummy_hash, password)
        return None
    if not await verify_password(user.password_hash, password) or not user.is_active:
        return None
    return user


async def record_failed_login(session: AsyncSession, username: str) -> None:
    # Only the name of an account that exists is written down. People paste passwords into the
    # username box, and a password can look just like a username. This log cannot be erased.
    user = await get_user(session, username)
    _record(session, "login_failed", user.username if user else "?", "login")
    await session.commit()


async def start_session(
    session: AsyncSession,
    user: User,
    password: str,
    *,
    lifetime: timedelta,
    now: datetime | None = None,
) -> tuple[str, datetime]:
    """Sign the user in. Returns the token (given out once) and when it ends. `user` is the
    account `password` was just checked against; if that changed since, nothing starts."""
    verified = user.password_hash
    rehashed = await hash_password(password) if needs_rehash(verified) else None
    user = await _unchanged(session, user.id, verified)
    now = now or datetime.now(UTC)
    token = secrets.token_urlsafe(32)
    expires = now + lifetime
    await session.execute(
        delete(AuthSession).where(AuthSession.user_id == user.id, AuthSession.expires_at <= now)
    )
    session.add(
        AuthSession(
            token_hash=_token_hash(token),
            user_id=user.id,
            created_at=now,
            last_seen_at=now,
            expires_at=expires,
        )
    )
    if rehashed:
        user.password_hash = rehashed
    user.last_login_at = now
    _record(session, "login", user.username, user.username)
    await session.commit()
    return token, expires


async def resolve_session(
    session: AsyncSession,
    token: str,
    *,
    idle: timedelta,
    now: datetime | None = None,
    touch: bool = True,
) -> User | None:
    """The user signed in with this token, or None if it is unknown, expired, left unused too
    long or belongs to a disabled account. `touch=False` checks without counting as use."""
    now = now or datetime.now(UTC)
    row = (
        await session.execute(
            select(AuthSession, User)
            .join(User, User.id == AuthSession.user_id)
            .where(AuthSession.token_hash == _token_hash(token))
            # Always what the database says now, not what this database session saw before.
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        return None
    record, user = row
    if not user.is_active or now >= record.expires_at or now - record.last_seen_at >= idle:
        return None
    if touch and now - record.last_seen_at >= _TOUCH_EVERY:
        # A plain statement: if the session was just removed, this changes nothing.
        await session.execute(
            update(AuthSession)
            .where(AuthSession.token_hash == record.token_hash)
            .values(last_seen_at=now)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
    return user


async def end_session(session: AsyncSession, token: str, username: str) -> None:
    await session.execute(delete(AuthSession).where(AuthSession.token_hash == _token_hash(token)))
    _record(session, "logout", username, username)
    await session.commit()


async def _end_sessions(session: AsyncSession, user_id: int, *, keep: str | None = None) -> None:
    statement = delete(AuthSession).where(AuthSession.user_id == user_id)
    if keep is not None:
        statement = statement.where(AuthSession.token_hash != _token_hash(keep))
    await session.execute(statement)


async def change_password(
    session: AsyncSession,
    user: User,
    *,
    current: str,
    new: str,
    keep_token: str,
    now: datetime | None = None,
) -> None:
    """The user's own password change. Every other session of theirs ends."""
    verified = user.password_hash
    if not await verify_password(verified, current):
        raise AccountError("The current password is wrong.")
    problem = password_problem(new, user.username)
    if problem is None and new == current:
        problem = "The new password must be different."
    if problem:
        raise AccountError(problem)
    new_hash = await hash_password(new)
    user = await _unchanged(session, user.id, verified)
    if await session.get(AuthSession, _token_hash(keep_token), populate_existing=True) is None:
        await session.rollback()  # signed out meanwhile
        raise AccountChangedError("Your session ended. Sign in again.")
    user.password_hash = new_hash
    user.must_change_password = False
    user.password_changed_at = now or datetime.now(UTC)
    await _end_sessions(session, user.id, keep=keep_token)
    _record(session, "password_changed", user.username, user.username)
    await session.commit()


async def reset_password(session: AsyncSession, user: User, *, actor: str) -> str:
    """A new temporary password, set by someone else. All the user's sessions end."""
    password = generate_password()
    new_hash = await hash_password(password)
    locked = await _lock_user(session, user.id)
    if locked is None:
        await session.rollback()
        raise AccountError("no such user")
    locked.password_hash = new_hash
    locked.must_change_password = True
    await _end_sessions(session, locked.id)
    _record(session, "password_reset", locked.username, actor)
    await session.commit()
    return password


async def update_user(
    session: AsyncSession,
    username: str,
    *,
    actor: str,
    role: Role | None = None,
    is_active: bool | None = None,
) -> User:
    """Change a role or enable and disable an account."""
    await _lock(session)
    found = await get_user(session, username)
    user = await _lock_user(session, found.id) if found else None
    if user is None:
        await session.rollback()
        raise LookupError("no such user")
    new_role = role.value if role is not None else user.role
    new_active = is_active if is_active is not None else user.is_active
    if new_role == user.role and new_active == user.is_active:
        await session.rollback()
        await session.refresh(user)
        return user
    stays_super = new_role == Role.SUPER_ADMIN.value and new_active
    if user.role == Role.SUPER_ADMIN.value and user.is_active and not stays_super:
        others = await session.scalar(
            select(func.count())
            .select_from(User)
            .where(
                User.role == Role.SUPER_ADMIN.value, User.is_active.is_(True), User.id != user.id
            )
        )
        if not others:
            await session.rollback()
            raise AccountError("This is the only active super admin: it cannot be removed.")
    if new_role != user.role:
        _record(session, f"role_{new_role}", user.username, actor)
    if new_active != user.is_active:
        _record(session, "user_enabled" if new_active else "user_disabled", user.username, actor)
    user.role, user.is_active = new_role, new_active
    await _end_sessions(session, user.id)
    await session.commit()
    return user
