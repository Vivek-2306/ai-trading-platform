"""Account commands. Run from apps/api:

    uv run python -m app.auth bootstrap                      # first super admin, if none
    uv run python -m app.auth list
    uv run python -m app.auth create <username> --role viewer
    uv run python -m app.auth reset-password <username>      # also ends their sessions
    uv run python -m app.auth enable <username> | disable <username>
    uv run python -m app.auth set-role <username> <role>
    uv run python -m app.auth unlock <username>              # after too many failed sign-ins

Temporary passwords are printed once, here only. They are never stored or logged.
"""

import argparse
import asyncio
import getpass
import sys

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.auth import service, throttle
from app.core.config import get_settings
from app.core.redis import create_redis
from app.data.models import Role, User


def _say(text: str) -> None:
    sys.stdout.write(text + "\n")


def _show_password(user: User, password: str) -> None:
    _say(f"username: {user.username}")
    _say(f"temporary password: {password}")
    _say("It is shown only now. You will be asked to change it at the first sign-in.")


async def _existing(session: AsyncSession, username: str) -> User:
    user = await service.get_user(session, username)
    if user is None:
        raise service.AccountError("no such user")
    return user


async def run(args: argparse.Namespace, session: AsyncSession) -> None:
    actor = f"cli:{getpass.getuser()}"
    match args.command:
        case "bootstrap":
            created = await service.bootstrap_super_admin(session, actor=actor)
            if created is None:
                _say("A super admin already exists: nothing was changed.")
            else:
                _say("Created the first super admin.")
                _show_password(*created)
        case "list":
            for user in await service.list_users(session):
                state = "active" if user.is_active else "disabled"
                _say(f"{user.username}  {user.role}  {state}")
        case "create":
            _show_password(
                *await service.create_user(
                    session, username=args.username, role=Role(args.role), actor=actor
                )
            )
        case "reset-password":
            user = await _existing(session, args.username)
            _show_password(user, await service.reset_password(session, user, actor=actor))
        case "enable" | "disable":
            await service.update_user(
                session, args.username, actor=actor, is_active=args.command == "enable"
            )
            _say("Done.")
        case "set-role":
            await service.update_user(session, args.username, actor=actor, role=Role(args.role))
            _say("Done. Their sessions were ended.")


async def _main(args: argparse.Namespace) -> int:
    settings = get_settings()
    if args.command == "unlock":
        redis = create_redis(settings)
        try:
            await throttle.unlock(redis, service.normalize_username(args.username))
        finally:
            await redis.aclose()
        _say("Failed sign-in counts were cleared.")
        return 0
    engine = create_async_engine(settings.database_url)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            await run(args, session)
    except (service.AccountError, LookupError) as error:
        _say(f"Not done: {error}")
        return 1
    finally:
        await engine.dispose()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.auth", description="Manage accounts.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("bootstrap")
    commands.add_parser("list")
    roles = [role.value for role in Role]
    create = commands.add_parser("create")
    create.add_argument("username")
    create.add_argument("--role", choices=roles, default=Role.VIEWER.value)
    for name in ("reset-password", "enable", "disable", "unlock"):
        commands.add_parser(name).add_argument("username")
    set_role = commands.add_parser("set-role")
    set_role.add_argument("username")
    set_role.add_argument("role", choices=roles)
    return parser


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(build_parser().parse_args())))
