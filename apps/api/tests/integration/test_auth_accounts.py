"""Accounts, sessions and the audit log against a real database."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.auth import service
from app.data.models import AuthEvent, AuthSession, Role, User

pytestmark = pytest.mark.integration

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"
LIFETIME = timedelta(hours=168)
IDLE = timedelta(hours=12)
GOOD = "correct horse battery staple"


def _run(url: str, scenario: Callable[[AsyncSession], Awaitable[None]]) -> None:
    config = Config(str(ALEMBIC_INI))
    config.attributes["configure_logger"] = False
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "head")

    async def main() -> None:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM users"))
            async with async_sessionmaker(engine, expire_on_commit=False)() as session:
                await scenario(session)
        finally:
            await engine.dispose()

    asyncio.run(main())


def test_bootstrap_creates_one_super_admin_and_never_changes_it(postgres_url: str) -> None:
    async def scenario(session: AsyncSession) -> None:
        created = await service.bootstrap_super_admin(session, actor="cli:test")
        assert created is not None
        user, password = created
        assert (user.username, user.role) == ("superadmin", "super_admin")
        assert user.must_change_password and password not in user.password_hash
        before = user.password_hash

        assert await service.bootstrap_super_admin(session, actor="cli:test") is None
        # Not even a disabled super admin is replaced or reset.
        await session.execute(text("UPDATE users SET is_active = false"))
        await session.commit()
        assert await service.bootstrap_super_admin(session, actor="cli:test") is None
        users = (await session.execute(select(User))).scalars().all()
        await session.refresh(users[0])
        assert len(users) == 1 and users[0].password_hash == before

    _run(postgres_url, scenario)


def test_sign_in_and_session_lifetime(postgres_url: str) -> None:
    async def scenario(session: AsyncSession) -> None:
        user, password = await service.create_user(
            session, username=" Alice ", role=Role.VIEWER, actor="cli:test"
        )
        assert user.username == "alice"
        assert await service.authenticate(session, "alice", "wrong password here") is None
        assert await service.authenticate(session, "nobody", password) is None
        assert await service.authenticate(session, "ALICE", password) is not None

        start = datetime(2027, 1, 1, tzinfo=UTC)
        token, expires = await service.start_session(
            session, user, password, lifetime=LIFETIME, now=start
        )
        assert expires == start + LIFETIME
        stored = (await session.execute(select(AuthSession))).scalar_one()
        assert token not in stored.token_hash and len(stored.token_hash) == 64

        async def at(moment: datetime, *, touch: bool = True) -> bool:
            found = await service.resolve_session(
                session, token, idle=IDLE, now=moment, touch=touch
            )
            return found is not None

        assert await at(start + timedelta(hours=11))
        # Used 11 hours in, so 22 hours in is still within the idle limit.
        assert await at(start + timedelta(hours=22), touch=False)
        # A check that does not count as use leaves the idle clock alone.
        assert not await at(start + timedelta(hours=23, minutes=1))
        assert await at(start + timedelta(hours=22))
        assert not await at(start + LIFETIME)  # the absolute limit, however much it is used
        assert await service.resolve_session(session, "made-up", idle=IDLE) is None

        await service.end_session(session, token, "alice")
        assert not await at(start + timedelta(hours=1))

    _run(postgres_url, scenario)


def test_password_change_and_reset_end_sessions(postgres_url: str) -> None:
    async def scenario(session: AsyncSession) -> None:
        user, temporary = await service.create_user(
            session, username="bob", role=Role.ADMIN, actor="cli:test"
        )
        first, _ = await service.start_session(session, user, temporary, lifetime=LIFETIME)
        second, _ = await service.start_session(session, user, temporary, lifetime=LIFETIME)

        for current, new in (("wrong", GOOD), (temporary, "short"), (temporary, temporary)):
            with pytest.raises(service.AccountError):
                await service.change_password(
                    session, user, current=current, new=new, keep_token=first
                )
        await service.change_password(session, user, current=temporary, new=GOOD, keep_token=first)

        await session.refresh(user)
        assert not user.must_change_password and user.password_changed_at is not None
        assert await service.resolve_session(session, first, idle=IDLE) is not None
        assert await service.resolve_session(session, second, idle=IDLE) is None
        assert await service.authenticate(session, "bob", temporary) is None

        again = await service.reset_password(session, user, actor="superadmin")
        assert await service.resolve_session(session, first, idle=IDLE) is None
        assert await service.authenticate(session, "bob", GOOD) is None
        reset = await service.authenticate(session, "bob", again)
        assert reset is not None and reset.must_change_password

    _run(postgres_url, scenario)


def test_the_last_super_admin_cannot_be_removed(postgres_url: str) -> None:
    async def scenario(session: AsyncSession) -> None:
        created = await service.bootstrap_super_admin(session, actor="cli:test")
        assert created is not None
        for change in ({"is_active": False}, {"role": Role.ADMIN}):
            with pytest.raises(service.AccountError):
                await service.update_user(session, "superadmin", actor="x", **change)

        other, password = await service.create_user(
            session, username="second", role=Role.SUPER_ADMIN, actor="superadmin"
        )
        token, _ = await service.start_session(session, other, password, lifetime=LIFETIME)
        await service.update_user(session, "second", actor="superadmin", role=Role.VIEWER)
        # A role change ends the sessions, so old permissions cannot linger.
        assert await service.resolve_session(session, token, idle=IDLE) is None
        with pytest.raises(service.AccountError):
            await service.update_user(session, "superadmin", actor="x", is_active=False)
        with pytest.raises(LookupError):
            await service.update_user(session, "ghost", actor="x", is_active=False)

    _run(postgres_url, scenario)


def test_a_disabled_user_has_no_session_and_cannot_sign_in(postgres_url: str) -> None:
    async def scenario(session: AsyncSession) -> None:
        user, password = await service.create_user(
            session, username="carol", role=Role.VIEWER, actor="cli:test"
        )
        token, _ = await service.start_session(session, user, password, lifetime=LIFETIME)
        await service.update_user(session, "carol", actor="cli:test", is_active=False)

        assert await service.resolve_session(session, token, idle=IDLE) is None
        assert await service.authenticate(session, "carol", password) is None

    _run(postgres_url, scenario)


def test_usernames_are_checked_and_unique(postgres_url: str) -> None:
    async def scenario(session: AsyncSession) -> None:
        await service.create_user(session, username="dave", role=Role.VIEWER, actor="t")
        for name in ("DAVE", "ab", "1abc", "has space", "a" * 33, "x'; --"):
            with pytest.raises(service.AccountError):
                await service.create_user(session, username=name, role=Role.VIEWER, actor="t")

    _run(postgres_url, scenario)


def test_the_audit_log_is_append_only_and_holds_no_secrets(postgres_url: str) -> None:
    async def scenario(session: AsyncSession) -> None:
        user, password = await service.create_user(
            session, username="erin", role=Role.VIEWER, actor="cli:test"
        )
        token, _ = await service.start_session(session, user, password, lifetime=LIFETIME)
        # A password pasted into the username box is not written down.
        await service.record_failed_login(session, "My Secret Passw0rd!")

        rows = (
            (await session.execute(select(AuthEvent).order_by(AuthEvent.id.desc()).limit(3)))
            .scalars()
            .all()
        )
        assert [r.event for r in rows] == ["login_failed", "login", "user_created"]
        assert rows[0].username == "?"
        dumped = " ".join(f"{r.event} {r.username} {r.actor}" for r in rows)
        assert password not in dumped and token not in dumped

        for statement in (
            "UPDATE auth_events SET actor = 'x'",
            "DELETE FROM auth_events",
            "TRUNCATE auth_events",
        ):
            with pytest.raises(IntegrityError):
                await session.execute(text(statement))
            await session.rollback()

    _run(postgres_url, scenario)
