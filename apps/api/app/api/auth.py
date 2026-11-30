"""Sign in, sign out and the signed-in user's own account."""

import ipaddress
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from redis.exceptions import RedisError

from app.api.deps import SettingsDep
from app.api.security import SignedIn
from app.auth import service, throttle
from app.auth.permissions import permissions_for
from app.core.database import SessionDep
from app.core.logging import get_logger
from app.core.redis import RedisDep

router = APIRouter(prefix="/auth", tags=["auth"])
logger = get_logger(__name__)

WRONG = "Wrong username or password."


class LoginRequest(BaseModel):
    username: Annotated[str, Field(min_length=1, max_length=64)]
    password: Annotated[str, Field(min_length=1, max_length=128)]


class PasswordChange(BaseModel):
    current_password: Annotated[str, Field(min_length=1, max_length=128)]
    new_password: Annotated[str, Field(min_length=1, max_length=128)]


class MeOut(BaseModel):
    username: str
    role: str
    permissions: list[str]
    # True: nothing but changing the password is allowed until it is changed.
    must_change_password: bool


class LoginOut(BaseModel):
    token: str
    expires_at: datetime
    user: MeOut


def _me(username: str, role: str, must_change_password: bool) -> MeOut:
    return MeOut(
        username=username,
        role=role,
        permissions=sorted(p.value for p in permissions_for(role)),
        must_change_password=must_change_password,
    )


def _client_address(request: Request, forwarded: str | None) -> str:
    """The browser's address as the web app reports it, used only to slow down guessing.
    A direct caller could invent one; the limit per username still applies."""
    for candidate in (forwarded, request.client.host if request.client else None):
        if candidate:
            try:
                return str(ipaddress.ip_address(candidate.strip()))
            except ValueError:
                continue
    return "unknown"


async def _throttle(
    redis: RedisDep, username: str, address: str, purpose: throttle.Purpose = "signin"
) -> None:
    try:
        wait = await throttle.register_attempt(redis, username, address, purpose)
    except (RedisError, OSError, TimeoutError) as error:
        # Without the counter, guessing would be unlimited: refuse instead.
        logger.error("auth_throttle_unavailable", error=type(error).__name__)
        raise HTTPException(status_code=503, detail="Sign-in is unavailable. Try again.") from None
    if wait is not None:
        raise HTTPException(
            status_code=429,
            detail="Too many attempts. Wait before trying again.",
            headers={"Retry-After": str(wait)},
        )


async def _forgive(
    redis: RedisDep, username: str, address: str, purpose: throttle.Purpose = "signin"
) -> None:
    try:
        await throttle.clear_after_success(redis, username, address, purpose)
    except (RedisError, OSError, TimeoutError) as error:
        logger.warning("auth_throttle_not_cleared", error=type(error).__name__)


@router.post(
    "/login",
    summary="Sign in",
    responses={
        401: {"description": WRONG},
        429: {"description": "Too many attempts"},
        503: {"description": "The attempt counter is unavailable"},
    },
)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    session: SessionDep,
    redis: RedisDep,
    settings: SettingsDep,
    x_client_ip: Annotated[str | None, Header()] = None,
) -> LoginOut:
    """Returns a session token, shown once. Send it as `Authorization: Bearer <token>`."""
    username = service.normalize_username(body.username)[:32]
    address = _client_address(request, x_client_ip)
    await _throttle(redis, username, address)
    user = await service.authenticate(session, username, body.password)
    if user is None:
        await service.record_failed_login(session, username)
        raise HTTPException(status_code=401, detail=WRONG)
    try:
        token, expires_at = await service.start_session(
            session, user, body.password, lifetime=timedelta(hours=settings.auth_session_hours)
        )
    except service.AccountChangedError:  # reset or disabled while we were checking
        raise HTTPException(status_code=401, detail=WRONG) from None
    await _forgive(redis, username, address)
    response.headers["Cache-Control"] = "no-store"
    return LoginOut(
        token=token,
        expires_at=expires_at,
        user=_me(user.username, user.role, user.must_change_password),
    )


@router.get("/me", summary="The signed-in user", responses={401: {"description": "Not signed in"}})
async def me(principal: SignedIn, response: Response) -> MeOut:
    response.headers["Cache-Control"] = "no-store"
    return _me(principal.username, principal.role, principal.must_change_password)


@router.post(
    "/logout",
    summary="Sign out",
    status_code=204,
    responses={401: {"description": "Not signed in"}},
)
async def logout(principal: SignedIn, session: SessionDep) -> None:
    """Ends this session on the server: the token stops working."""
    await service.end_session(session, principal.token, principal.username)


@router.post(
    "/change-password",
    summary="Change your own password",
    status_code=204,
    responses={
        400: {"description": "Wrong current password, or the new one is not accepted"},
        401: {"description": "Not signed in"},
        429: {"description": "Too many attempts"},
        503: {"description": "The attempt counter is unavailable"},
    },
)
async def change_password(
    body: PasswordChange,
    principal: SignedIn,
    request: Request,
    session: SessionDep,
    redis: RedisDep,
    x_client_ip: Annotated[str | None, Header()] = None,
) -> None:
    """Your other sessions are signed out; this one stays."""
    # A stolen session must not allow unlimited guessing of the current password.
    address = _client_address(request, x_client_ip)
    await _throttle(redis, principal.username, address, "change")
    user = await service.get_user(session, principal.username)
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in first.")
    try:
        await service.change_password(
            session,
            user,
            current=body.current_password,
            new=body.new_password,
            keep_token=principal.token,
        )
    except service.AccountChangedError as error:
        raise HTTPException(status_code=401, detail=str(error)) from None
    except service.AccountError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None
    await _forgive(redis, principal.username, address, "change")
