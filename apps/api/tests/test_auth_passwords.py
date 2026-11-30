"""Password rules, hashing and the role table."""

import pytest

from app.auth.passwords import (
    generate_password,
    hash_password,
    password_problem,
    verify_password,
)
from app.auth.permissions import ROLE_PERMISSIONS, Permission, permissions_for
from app.data.models import Role


@pytest.mark.parametrize(
    "password",
    [
        "short-pw-1",
        "x" * 129,
        "my-superadmin-password",
        "My-SUPERADMIN-password",
        "aaaaaaaaaaaaaaaa",
        "abababababababab",
        "Password1234",
    ],
)
def test_weak_passwords_are_refused(password: str) -> None:
    assert password_problem(password, "superadmin") is not None


def test_a_long_unrelated_password_is_accepted() -> None:
    assert password_problem("correct horse battery staple", "superadmin") is None


def test_generated_passwords_are_random_and_pass_the_rules() -> None:
    passwords = {generate_password() for _ in range(50)}

    assert len(passwords) == 50
    for password in passwords:
        assert len(password) == 23
        assert password_problem(password, "superadmin") is None
        assert not set(password) & set("0O1lI")


async def test_hashes_are_argon2id_salted_and_verifiable() -> None:
    first = await hash_password("correct horse battery staple")
    second = await hash_password("correct horse battery staple")

    assert first.startswith("$argon2id$")
    assert first != second
    assert "correct horse" not in first
    assert await verify_password(first, "correct horse battery staple")
    assert not await verify_password(first, "correct horse battery stapler")


async def test_a_damaged_hash_never_verifies() -> None:
    assert not await verify_password("not-a-hash", "anything at all here")
    assert not await verify_password("", "")


def test_the_role_table() -> None:
    assert ROLE_PERMISSIONS[Role.SUPER_ADMIN] == frozenset(Permission)
    assert permissions_for("admin") == {
        Permission.MARKET_READ,
        Permission.PORTFOLIO_READ,
        Permission.RISK_OPERATE,
    }
    assert permissions_for("viewer") == {Permission.MARKET_READ}
    assert permissions_for("owner") == frozenset()
    assert set(ROLE_PERMISSIONS) == set(Role)
