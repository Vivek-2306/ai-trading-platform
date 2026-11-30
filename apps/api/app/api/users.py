"""Accounts, managed by a super admin. There is no sign-up and no deletion: an account is
disabled, so the audit log keeps meaning something.

Temporary passwords are generated here and returned once.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Response
from pydantic import BaseModel, Field

from app.api.security import Principal, require
from app.auth import service
from app.auth.permissions import Permission
from app.core.database import SessionDep
from app.data.models import Role, User

router = APIRouter(prefix="/users", tags=["users"])

Manager = Annotated[Principal, Depends(require(Permission.USERS_MANAGE))]
Username = Annotated[str, Path(min_length=1, max_length=32)]
_ERRORS: dict[int | str, dict[str, str]] = {
    400: {"description": "Not allowed; the message says why"},
    401: {"description": "Not signed in"},
    403: {"description": "Only a super admin manages users"},
    404: {"description": "Unknown user"},
}


class UserOut(BaseModel):
    username: str
    role: str
    is_active: bool
    must_change_password: bool
    created_at: datetime
    last_login_at: datetime | None


class NewUser(BaseModel):
    username: Annotated[str, Field(min_length=1, max_length=64)]
    role: Role = Role.VIEWER


class UserChange(BaseModel):
    role: Role | None = None
    is_active: bool | None = None


class TemporaryPassword(BaseModel):
    user: UserOut
    # Shown once. The user has to change it at their first sign-in.
    temporary_password: str


def _out(user: User) -> UserOut:
    return UserOut.model_validate(user, from_attributes=True)


def _not_yourself(principal: Principal, username: str) -> None:
    if service.normalize_username(username) == principal.username:
        raise HTTPException(
            status_code=400,
            detail="You cannot do this to your own account. Ask another super admin.",
        )


async def _find(session: SessionDep, username: str) -> User:
    user = await service.get_user(session, username)
    if user is None:
        raise HTTPException(status_code=404, detail="No such user")
    return user


@router.get("", summary="List users", responses=_ERRORS)
async def list_users(principal: Manager, session: SessionDep) -> list[UserOut]:
    return [_out(user) for user in await service.list_users(session)]


@router.post("", summary="Create a user", status_code=201, responses=_ERRORS)
async def create_user(
    body: NewUser, principal: Manager, session: SessionDep, response: Response
) -> TemporaryPassword:
    try:
        user, password = await service.create_user(
            session, username=body.username, role=body.role, actor=principal.username
        )
    except service.AccountError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None
    response.headers["Cache-Control"] = "no-store"
    return TemporaryPassword(user=_out(user), temporary_password=password)


@router.patch(
    "/{username}", summary="Change a user's role, or enable or disable them", responses=_ERRORS
)
async def change_user(
    body: UserChange, username: Username, principal: Manager, session: SessionDep
) -> UserOut:
    """The user is signed out everywhere, so the change applies at once."""
    _not_yourself(principal, username)
    try:
        user = await service.update_user(
            session, username, actor=principal.username, role=body.role, is_active=body.is_active
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="No such user") from None
    except service.AccountError as error:
        raise HTTPException(status_code=400, detail=str(error)) from None
    return _out(user)


@router.post(
    "/{username}/reset-password",
    summary="Give a user a new temporary password",
    responses=_ERRORS,
)
async def reset_password(
    username: Username, principal: Manager, session: SessionDep, response: Response
) -> TemporaryPassword:
    """Signs the user out everywhere. To change your own password use /auth/change-password."""
    _not_yourself(principal, username)
    user = await _find(session, username)
    password = await service.reset_password(session, user, actor=principal.username)
    response.headers["Cache-Control"] = "no-store"
    return TemporaryPassword(user=_out(user), temporary_password=password)
