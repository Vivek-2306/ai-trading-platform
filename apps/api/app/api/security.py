"""Who is calling, and whether they may. Every route except the short public list depends on
this (a test fails for a route that does not).

The caller sends `Authorization: Bearer <token>`. The API reads no cookies, so another website
cannot make a browser act on it; the web app keeps the token in its own HttpOnly cookie and
adds the header on the server.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, cast

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.deps import SettingsDep
from app.auth import service
from app.auth.permissions import Permission, permissions_for
from app.core.config import Settings

PASSWORD_CHANGE_REQUIRED = "Change your temporary password first."
_MAX_TOKEN = 128
_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True, slots=True)
class Principal:
    username: str
    role: str
    must_change_password: bool
    token: str

    @property
    def permissions(self) -> frozenset[Permission]:
        return permissions_for(self.role)

    def can(self, permission: Permission) -> bool:
        return permission in self.permissions


def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401, detail="Sign in first.", headers={"WWW-Authenticate": "Bearer"}
    )


async def lookup(request: Request, settings: Settings, token: str, *, touch: bool) -> Principal:
    """The signed-in caller, or 401. Opens and closes its own database session, so a long
    response (the live stream) never holds a connection."""
    sessions = cast(async_sessionmaker[AsyncSession], request.app.state.sessionmaker)
    async with sessions() as session:
        user = await service.resolve_session(
            session, token, idle=timedelta(minutes=settings.auth_idle_minutes), touch=touch
        )
        if user is None:
            raise _unauthorized()
        return Principal(user.username, user.role, user.must_change_password, token)


async def current_principal(
    request: Request,
    settings: SettingsDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Principal:
    if credentials is None or len(credentials.credentials) > _MAX_TOKEN:
        raise _unauthorized()
    return await lookup(request, settings, credentials.credentials, touch=True)


# Signed in, even with a temporary password: only for the account's own endpoints.
SignedIn = Annotated[Principal, Depends(current_principal)]


def check(principal: Principal, permission: Permission) -> Principal:
    if principal.must_change_password:
        raise HTTPException(status_code=403, detail=PASSWORD_CHANGE_REQUIRED)
    if not principal.can(permission):
        raise HTTPException(status_code=403, detail="Your role does not allow this.")
    return principal


def require(permission: Permission) -> Callable[..., Awaitable[Principal]]:
    """A dependency that lets the request through only with this permission."""

    async def dependency(principal: SignedIn) -> Principal:
        return check(principal, permission)

    return dependency
