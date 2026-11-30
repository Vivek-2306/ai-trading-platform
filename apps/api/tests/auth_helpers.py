"""Skip real sign-in in tests that are about something else."""

from fastapi import FastAPI

from app.api.security import Principal, current_principal
from app.data.models import Role


def principal(role: Role = Role.SUPER_ADMIN, *, must_change_password: bool = False) -> Principal:
    return Principal("tester", role.value, must_change_password, "test-token")


def signed_in(app: FastAPI, role: Role = Role.SUPER_ADMIN) -> FastAPI:
    app.dependency_overrides[current_principal] = lambda: principal(role)
    return app
