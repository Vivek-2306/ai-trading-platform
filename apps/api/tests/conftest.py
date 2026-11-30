"""Shared test fixtures."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from tests.auth_helpers import signed_in


@pytest.fixture
def settings() -> Settings:
    """Settings that ignore the developer's env file, so tests are repeatable."""
    return Settings(_env_file=None, app_env="test", git_sha="abc1234")


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    """Signed in as a super admin. Sign-in itself is covered by the test_auth_* files."""
    with TestClient(signed_in(create_app(settings))) as test_client:
        yield test_client
