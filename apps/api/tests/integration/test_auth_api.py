"""Signing in through the API, with a real database and Redis."""

import asyncio
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from redis.asyncio import Redis
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.auth import service, throttle
from app.core.config import Settings
from app.data.models import Instrument, Role
from app.main import create_app
from app.risk.killswitch import set_kill_switch
from tests.test_backtest_redaction import MONEY_KEYS, _run, _walk

pytestmark = pytest.mark.integration

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"
GOOD = "correct horse battery staple"


def _settings(database_url: str, redis_url: str) -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        database_url=database_url,
        redis_url=redis_url,
        dependency_timeout_seconds=3,
    )


def _prepare(database_url: str, redis_url: str) -> dict[str, str]:
    """A clean set of accounts; returns each one's temporary password."""
    config = Config(str(ALEMBIC_INI))
    config.attributes["configure_logger"] = False
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "head")

    async def main() -> dict[str, str]:
        engine = create_async_engine(database_url)
        redis = Redis.from_url(redis_url)
        try:
            await redis.flushdb()
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM users"))
            passwords = {}
            async with async_sessionmaker(engine, expire_on_commit=False)() as session:
                for name, role in (("boss", Role.SUPER_ADMIN), ("watcher", Role.VIEWER)):
                    _, passwords[name] = await service.create_user(
                        session, username=name, role=role, actor="test"
                    )
            return passwords
        finally:
            await redis.aclose()
            await engine.dispose()

    return asyncio.run(main())


def _switch_off(database_url: str) -> None:
    async def main() -> None:
        engine = create_async_engine(database_url)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            await set_kill_switch(session, active=False, actor="test", reason="test finished")
        await engine.dispose()

    asyncio.run(main())


@pytest.fixture
def world(postgres_url: str, redis_url: str) -> Iterator[tuple[TestClient, dict[str, str]]]:
    passwords = _prepare(postgres_url, redis_url)
    with TestClient(create_app(_settings(postgres_url, redis_url))) as client:
        yield client, passwords


def _login(client: TestClient, username: str, password: str) -> tuple[int, dict[str, object]]:
    response = client.post("/auth/login", json={"username": username, "password": password})
    return response.status_code, response.json()


def _bearer(token: object) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_first_sign_in_forces_a_new_password_then_opens_the_app(
    world: tuple[TestClient, dict[str, str]],
) -> None:
    client, passwords = world
    status, body = _login(client, " Boss ", passwords["boss"])
    assert status == 200
    assert body["user"] == {
        "username": "boss",
        "role": "super_admin",
        "permissions": ["market:read", "portfolio:read", "risk:operate", "users:manage"],
        "must_change_password": True,
    }
    token = _bearer(body["token"])

    blocked = client.get("/signals", headers=token)
    assert blocked.status_code == 403
    assert "temporary password" in blocked.json()["error"]["message"]
    assert client.get("/auth/me", headers=token).headers["Cache-Control"] == "no-store"

    for current, new in (("wrong-current-pass", GOOD), (passwords["boss"], "short")):
        refused = client.post(
            "/auth/change-password",
            headers=token,
            json={"current_password": current, "new_password": new},
        )
        assert refused.status_code == 400
        assert new not in refused.text
    changed = client.post(
        "/auth/change-password",
        headers=token,
        json={"current_password": passwords["boss"], "new_password": GOOD},
    )
    assert changed.status_code == 204

    assert client.get("/signals", headers=token).status_code == 200
    assert client.get("/paper/results", headers=token).status_code == 200
    assert client.get("/risk/status", headers=token).status_code == 200
    assert _login(client, "boss", passwords["boss"])[0] == 401
    assert _login(client, "boss", GOOD)[0] == 200


def test_sign_out_ends_the_session_on_the_server(
    world: tuple[TestClient, dict[str, str]],
) -> None:
    client, passwords = world
    _, first = _login(client, "watcher", passwords["watcher"])
    _, second = _login(client, "watcher", passwords["watcher"])

    assert client.post("/auth/logout", headers=_bearer(first["token"])).status_code == 204

    assert client.get("/auth/me", headers=_bearer(first["token"])).status_code == 401
    assert client.get("/auth/me", headers=_bearer(second["token"])).status_code == 200


def test_wrong_name_wrong_password_and_disabled_look_the_same(
    world: tuple[TestClient, dict[str, str]], postgres_url: str
) -> None:
    client, passwords = world
    _, signed = _login(client, "watcher", passwords["watcher"])

    async def disable() -> None:
        engine = create_async_engine(postgres_url)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            await service.update_user(session, "watcher", actor="t", is_active=False)
        await engine.dispose()

    asyncio.run(disable())

    answers = [
        _login(client, "nobody", GOOD),
        _login(client, "boss", GOOD),
        _login(client, "watcher", passwords["watcher"]),
    ]
    messages = {(status, body["error"]["message"]) for status, body in answers}  # type: ignore[index]
    assert messages == {(401, "Wrong username or password.")}
    assert client.get("/auth/me", headers=_bearer(signed["token"])).status_code == 401


def test_repeated_failures_are_slowed_down_even_with_the_right_password(
    world: tuple[TestClient, dict[str, str]],
) -> None:
    client, passwords = world
    for _ in range(throttle.PER_PAIR):
        assert _login(client, "boss", "not the password")[0] == 401

    response = client.post("/auth/login", json={"username": "boss", "password": passwords["boss"]})

    assert response.status_code == 429
    assert int(response.headers["Retry-After"]) > 0
    assert _login(client, "watcher", passwords["watcher"])[0] == 200


def test_sign_in_is_refused_when_attempts_cannot_be_counted(
    postgres_url: str, redis_url: str
) -> None:
    passwords = _prepare(postgres_url, redis_url)
    settings = _settings(postgres_url, "redis://127.0.0.1:1/0")
    with TestClient(create_app(settings)) as client:
        assert _login(client, "boss", passwords["boss"])[0] == 503


def test_a_login_request_never_echoes_the_password(
    world: tuple[TestClient, dict[str, str]],
) -> None:
    client, _ = world
    response = client.post("/auth/login", json={"username": "boss", "password": "S3cret" * 40})

    assert response.status_code == 422
    assert "S3cret" not in response.text


def test_the_kill_switch_records_who_used_it(
    world: tuple[TestClient, dict[str, str]], postgres_url: str
) -> None:
    client, passwords = world
    _, body = _login(client, "boss", passwords["boss"])
    token = _bearer(body["token"])
    client.post(
        "/auth/change-password",
        headers=token,
        json={"current_password": passwords["boss"], "new_password": GOOD},
    )

    on = client.post(
        "/risk/kill-switch", headers=token, json={"active": True, "reason": "testing sign-in"}
    )
    # Switching off still needs the admin token, whatever the role.
    off = client.post(
        "/risk/kill-switch", headers=token, json={"active": False, "reason": "testing sign-in"}
    )

    # The database is shared by the other tests: leave the switch off.
    _switch_off(postgres_url)

    assert on.status_code == 200 and on.json()["actor"] == "api:boss"
    assert off.status_code == 403


def _ready(client: TestClient, username: str, temporary: str) -> dict[str, str]:
    """Sign in and set a password; returns the headers."""
    _, body = _login(client, username, temporary)
    headers = _bearer(body["token"])
    changed = client.post(
        "/auth/change-password",
        headers=headers,
        json={"current_password": temporary, "new_password": f"{GOOD} {username[::-1]}"},
    )
    assert changed.status_code == 204, changed.text
    return headers


def test_a_super_admin_manages_users(world: tuple[TestClient, dict[str, str]]) -> None:
    client, passwords = world
    boss = _ready(client, "boss", passwords["boss"])

    created = client.post("/users", headers=boss, json={"username": "Newbie", "role": "viewer"})
    assert created.status_code == 201 and created.headers["Cache-Control"] == "no-store"
    temporary = created.json()["temporary_password"]
    assert created.json()["user"]["must_change_password"] is True
    listed = client.get("/users", headers=boss)
    assert [u["username"] for u in listed.json()] == ["boss", "newbie", "watcher"]
    assert temporary not in listed.text and "password_hash" not in listed.text

    for body, status in (
        ({"username": "newbie"}, 400),
        ({"username": "no spaces"}, 400),
        ({"username": "other", "role": "owner"}, 422),
    ):
        assert client.post("/users", headers=boss, json=body).status_code == status

    newbie = _ready(client, "newbie", temporary)
    assert client.get("/users", headers=newbie).status_code == 403
    assert client.get("/paper/results", headers=newbie).status_code == 403

    # A new role signs them out; signing in again gives the new permissions.
    promoted = client.patch("/users/newbie", headers=boss, json={"role": "admin"})
    assert promoted.json()["role"] == "admin"
    assert client.get("/auth/me", headers=newbie).status_code == 401
    _, again = _login(client, "newbie", f"{GOOD} eibwen")
    newbie = _bearer(again["token"])
    assert client.get("/paper/results", headers=newbie).status_code == 200
    assert client.get("/users", headers=newbie).status_code == 403

    reset = client.post("/users/newbie/reset-password", headers=boss)
    assert reset.status_code == 200
    assert client.get("/auth/me", headers=newbie).status_code == 401
    assert _login(client, "newbie", f"{GOOD} eibwen")[0] == 401
    assert _login(client, "newbie", reset.json()["temporary_password"])[0] == 200

    disabled = client.patch("/users/newbie", headers=boss, json={"is_active": False})
    assert disabled.json()["is_active"] is False
    assert _login(client, "newbie", reset.json()["temporary_password"])[0] == 401

    own_account: tuple[tuple[str, str, dict[str, object] | None], ...] = (
        ("PATCH", "/users/boss", {"is_active": False}),
        ("PATCH", "/users/BOSS", {"role": "viewer"}),
        ("POST", "/users/boss/reset-password", None),
    )
    for method, path, change in own_account:
        refused = client.request(method, path, headers=boss, json=change)
        assert refused.status_code == 400, (method, path)
    assert client.patch("/users/ghost", headers=boss, json={}).status_code == 404
    assert client.post("/users/ghost/reset-password", headers=boss).status_code == 404
    assert client.get("/auth/me", headers=boss).status_code == 200


def test_a_viewer_reads_the_market_only(world: tuple[TestClient, dict[str, str]]) -> None:
    client, passwords = world
    watcher = _ready(client, "watcher", passwords["watcher"])

    flag = client.get("/risk/kill-switch", headers=watcher).json()
    assert flag == {"active": False}
    for path in ("/signals", "/signals/latest", "/backtests", "/data/instruments"):
        assert client.get(path, headers=watcher).status_code == 200, path
    for path in ("/paper/results", "/paper/trades", "/risk/status", "/users"):
        assert client.get(path, headers=watcher).status_code == 403, path
    switch = client.post(
        "/risk/kill-switch", headers=watcher, json={"active": True, "reason": "not allowed"}
    )
    assert switch.status_code == 403


def _store_backtest(database_url: str) -> tuple[int, str]:
    """A real engine run with a capital of 987654; returns its id and configuration hash."""

    async def main() -> tuple[int, str]:
        engine = create_async_engine(database_url)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            instrument = (
                await session.execute(select(Instrument).where(Instrument.symbol == "REDACT/TEST"))
            ).scalar_one_or_none()
            if instrument is None:
                instrument = Instrument(venue="test", symbol="REDACT/TEST", asset_class="crypto")
                session.add(instrument)
                await session.flush()
            run = _run()
            run.instrument_id = instrument.id
            run.id, run.created_at = None, None  # type: ignore[assignment]
            session.add(run)
            await session.commit()
        await engine.dispose()
        return run.id, run.config_hash

    return asyncio.run(main())


def test_the_backtest_routes_hide_amounts_from_a_viewer_only(
    world: tuple[TestClient, dict[str, str]], postgres_url: str
) -> None:
    client, passwords = world
    run_id, config_hash = _store_backtest(postgres_url)
    watcher = _ready(client, "watcher", passwords["watcher"])
    boss = _ready(client, "boss", passwords["boss"])

    for path in ("/backtests?symbol=REDACT/TEST", f"/backtests/{run_id}"):
        seen = client.get(path, headers=watcher)
        assert seen.status_code == 200
        keys, _ = _walk(seen.json())
        assert keys & MONEY_KEYS == set(), path
        assert "987654" not in seen.text and config_hash not in seen.text, path
        # The same request by someone allowed does have them, so the check can fail.
        full = client.get(path, headers=boss)
        assert "987654" in full.text and config_hash in full.text, path


def test_a_sign_in_overtaken_by_a_change_gets_the_generic_answer(
    world: tuple[TestClient, dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, passwords = world

    async def overtaken(*args: object, **kwargs: object) -> None:
        raise service.AccountChangedError("Your account changed. Sign in again.")

    monkeypatch.setattr(service, "start_session", overtaken)

    status, body = _login(client, "boss", passwords["boss"])

    assert status == 401
    assert body["error"]["message"] == "Wrong username or password."  # type: ignore[index]
