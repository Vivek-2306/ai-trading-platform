"""The candle tables against a real TimescaleDB."""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import insert, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.data.models import Candle, Instrument
from app.data.universe import InstrumentSpec
from tests.auth_helpers import signed_in

pytestmark = pytest.mark.integration

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _risk(action: str) -> dict[str, object]:
    """A risk record as the veto layer writes it (a BUY must carry its plan and size)."""
    record: dict[str, object] = {"assessed": True, "vetoes": []}
    if action == "BUY":
        record["plan"] = {
            "entry": "100",
            "stop": "97",
            "target": "106",
            "risk_per_unit": "3",
            "reward_per_unit": "6",
            "risk_reward": "2.00",
        }
        record["size"] = {
            "quantity": "1",
            "notional": "100",
            "risk_amount": "3",
            "capital_share_pct": "10",
            "limited_by": "risk",
        }
    return record


def _migrate(url: str) -> None:
    config = Config(str(ALEMBIC_INI))
    config.attributes["configure_logger"] = False
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "head")


def _candle(instrument_id: int, **overrides: object) -> Candle:
    values: dict[str, object] = {
        "instrument_id": instrument_id,
        "timeframe": "1h",
        "ts": T0,
        "open": Decimal("100.1234567891"),
        "high": Decimal("110"),
        "low": Decimal("90"),
        "close": Decimal("105"),
        "volume": Decimal("12.5"),
    }
    values.update(overrides)
    return Candle(**values)


def _run[T](url: str, work: Callable[[AsyncSession], Awaitable[T]]) -> T:
    async def go() -> T:
        engine = create_async_engine(url)
        try:
            async with async_sessionmaker(engine, expire_on_commit=False)() as session:
                return await work(session)
        finally:
            await engine.dispose()

    return asyncio.run(go())


def test_migration_makes_candles_a_hypertable(postgres_url: str) -> None:
    _migrate(postgres_url)

    async def work(session: AsyncSession) -> set[str]:
        row = await session.execute(
            text("SELECT hypertable_name FROM timescaledb_information.hypertables")
        )
        return {r[0] for r in row}

    assert _run(postgres_url, work) == {"candles"}


def test_price_round_trips_as_decimal_and_duplicates_are_rejected(postgres_url: str) -> None:
    _migrate(postgres_url)

    async def work(session: AsyncSession) -> Decimal:
        instrument = Instrument(venue="binance", symbol="BTC/USDT", asset_class="crypto")
        session.add(instrument)
        await session.flush()
        session.add(_candle(instrument.id))
        await session.commit()

        stored_open = (await session.execute(select(Candle.open))).scalar_one()
        instrument_id = instrument.id
        with pytest.raises(IntegrityError):
            await session.execute(
                insert(Candle).values(
                    instrument_id=instrument_id,
                    timeframe="1h",
                    ts=T0,
                    open=1,
                    high=2,
                    low=1,
                    close=1,
                    volume=0,
                )
            )
        await session.rollback()
        return stored_open

    value = _run(postgres_url, work)
    assert isinstance(value, Decimal)
    assert value == Decimal("100.1234567891")


def test_bad_candles_are_rejected(postgres_url: str) -> None:
    _migrate(postgres_url)

    async def work(session: AsyncSession) -> None:
        instrument = Instrument(venue="binance", symbol="ETH/USDT", asset_class="crypto")
        session.add(instrument)
        await session.flush()
        for bad in (
            {"high": Decimal("1"), "low": Decimal("2")},
            {"volume": Decimal("-1")},
            {"timeframe": "7m"},
        ):
            session.add(_candle(instrument.id, **bad))
            with pytest.raises(IntegrityError):
                await session.commit()
            await session.rollback()

    _run(postgres_url, work)


def test_insert_candles_is_idempotent(postgres_url: str) -> None:
    from app.data.adapters.base import RawCandle
    from app.data.models import AssetClass, Timeframe
    from app.data.repository import get_or_create_instrument, insert_candles, latest_candle_time
    from app.data.universe import InstrumentSpec

    _migrate(postgres_url)
    candles = [
        RawCandle(
            T0 + timedelta(hours=i),
            Decimal(1),
            Decimal(2),
            Decimal(1),
            Decimal(2),
            Decimal(3),
        )
        for i in range(5)
    ]

    async def work(session: AsyncSession) -> tuple[int, int, int, datetime | None, bool]:
        # Own symbol: the database is shared by every test in the session.
        spec = InstrumentSpec("binance", "SOL/USDT", AssetClass.CRYPTO)
        first = await get_or_create_instrument(session, spec)
        again = await get_or_create_instrument(session, spec)
        new_first = await insert_candles(session, first.id, Timeframe.H1, candles)
        new_second = await insert_candles(session, first.id, Timeframe.H1, candles[:3])
        latest = await latest_candle_time(session, first.id, Timeframe.H1)
        return new_first, new_second, len(candles), latest, first.id == again.id

    new_first, new_second, total, latest, same_instrument = _run(postgres_url, work)
    assert (new_first, new_second) == (5, 0)
    assert latest == candles[-1].ts
    assert same_instrument
    assert total == 5


def test_backfill_task_stores_candles_and_a_rerun_adds_none(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.config import Settings
    from app.data.adapters.base import RawCandle
    from app.worker import tasks

    _migrate(postgres_url)
    recent = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(days=2)
    source = [
        RawCandle(
            recent + timedelta(hours=i),
            Decimal(1),
            Decimal(2),
            Decimal(1),
            Decimal(2),
            Decimal(3),
        )
        for i in range(30)
    ]

    class Fake:
        venue = "binance"

        async def fetch_candles(
            self, symbol: str, timeframe: object, since: datetime | None = None, limit: int = 500
        ) -> list[RawCandle]:
            return [c for c in source if since is None or c.ts >= since][:limit]

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(
        tasks, "get_settings", lambda: Settings(_env_file=None, database_url=postgres_url)
    )
    monkeypatch.setattr(tasks, "build_adapter", lambda venue, settings: Fake())

    first = tasks.backfill_candles.apply(args=("binance", "BTC/USDT", "crypto", "1h", 1)).get()
    second = tasks.backfill_candles.apply(args=("binance", "BTC/USDT", "crypto", "1h", 1)).get()

    assert (first, second) == (30, 0)


def test_update_instrument_fetches_new_candles_and_refills_a_gap(postgres_url: str) -> None:
    from app.data.adapters.base import RawCandle
    from app.data.models import AssetClass, Timeframe
    from app.data.repository import get_or_create_instrument, insert_candles
    from app.data.universe import InstrumentSpec
    from app.data.update import update_instrument

    _migrate(postgres_url)
    now = datetime(2026, 3, 1, 12, 30, tzinfo=UTC)
    start = datetime(2026, 3, 1, 0, tzinfo=UTC)  # 12 closed hourly candles by 12:00
    full = [
        RawCandle(
            start + timedelta(hours=i), Decimal(1), Decimal(2), Decimal(1), Decimal(2), Decimal(3)
        )
        for i in range(12)
    ]
    spec = InstrumentSpec("binance", "ADA/USDT", AssetClass.CRYPTO)

    class Source:
        venue = "binance"

        async def fetch_candles(
            self, symbol: str, timeframe: object, since: datetime | None = None, limit: int = 500
        ) -> list[RawCandle]:
            return [c for c in full if since is None or c.ts >= since][:limit]

        async def aclose(self) -> None:
            return None

    async def work(session: AsyncSession) -> tuple[int, int, int, int]:
        bind = session.bind
        sessions = async_sessionmaker(bind, expire_on_commit=False)
        instrument = await get_or_create_instrument(session, spec)
        await session.commit()
        # Stored: hours 0-3 and 8-9, so there is a hole at 4-7 and new data after 9.
        stored = [c for c in full if c.ts.hour in (0, 1, 2, 3, 8, 9)]
        await insert_candles(session, instrument.id, Timeframe.H1, stored)
        first = await update_instrument(sessions, Source(), spec, Timeframe.H1, now=now)
        second = await update_instrument(sessions, Source(), spec, Timeframe.H1, now=now)
        return first.new, first.gaps_found, first.gaps_refilled, second.new

    new, gaps_found, refilled, second_new = _run(postgres_url, work)
    assert new == 6  # hours 4-7 (gap) and 10-11 (new)
    assert gaps_found == 1
    assert refilled == 1
    assert second_new == 0


def test_update_task_survives_one_failing_instrument(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.config import Settings
    from app.data.adapters.base import AdapterError
    from app.worker import tasks

    _migrate(postgres_url)

    class Flaky:
        venue = "binance"

        async def fetch_candles(
            self, symbol: str, timeframe: object, since: datetime | None = None, limit: int = 500
        ) -> list[object]:
            if symbol == "ETH/USDT":
                raise AdapterError("boom")
            return []

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(
        tasks, "get_settings", lambda: Settings(_env_file=None, database_url=postgres_url)
    )
    monkeypatch.setattr(tasks, "build_adapter", lambda venue, settings: Flaky())

    result = tasks.update_candles.apply().get()

    assert result["binance:BTC/USDT:1h"] == 0
    assert "binance:ETH/USDT:1h" not in result
    assert "binance:PAXG/USDT:1d" in result


def test_quality_endpoint_reports_per_instrument(postgres_url: str, redis_url: str) -> None:
    from fastapi.testclient import TestClient

    from app.core.config import Settings
    from app.main import create_app

    _migrate(postgres_url)
    settings = Settings(
        _env_file=None, app_env="test", database_url=postgres_url, redis_url=redis_url
    )

    with TestClient(signed_in(create_app(settings))) as client:
        response = client.get("/data/quality")

    body = response.json()
    assert response.status_code == 200
    keys = {(i["symbol"], i["timeframe"]) for i in body["instruments"]}
    assert ("BTC/USDT", "1h") in keys
    assert ("PAXG/USDT", "1d") in keys
    assert ("XAU/USD", "1h") not in keys  # no Twelve Data key set
    assert body["ok"] is False  # nothing loaded in this fresh database


def test_instruments_and_candles_endpoints(postgres_url: str, redis_url: str) -> None:
    from fastapi.testclient import TestClient

    from app.core.config import Settings
    from app.data.adapters.base import RawCandle
    from app.data.models import AssetClass, Timeframe
    from app.data.repository import get_or_create_instrument, insert_candles
    from app.data.universe import InstrumentSpec
    from app.main import create_app

    _migrate(postgres_url)
    base = datetime(2026, 2, 1, tzinfo=UTC)
    candles = [
        RawCandle(
            base + timedelta(hours=i),
            Decimal("100.1234567891"),
            Decimal(2) + i,
            Decimal(1),
            Decimal(2),
            Decimal(3),
        )
        for i in range(10)
    ]

    async def seed(session: AsyncSession) -> int:
        spec = InstrumentSpec("binance", "DOGE/USDT", AssetClass.CRYPTO)
        instrument = await get_or_create_instrument(session, spec)
        await insert_candles(session, instrument.id, Timeframe.H1, candles)
        return instrument.id

    instrument_id = _run(postgres_url, seed)
    settings = Settings(
        _env_file=None, app_env="test", database_url=postgres_url, redis_url=redis_url
    )
    with TestClient(signed_in(create_app(settings))) as client:
        listing = client.get("/data/instruments").json()
        page1 = client.get(
            "/data/candles", params={"instrument_id": instrument_id, "timeframe": "1h", "limit": 4}
        ).json()
        page2 = client.get(
            "/data/candles",
            params={
                "instrument_id": instrument_id,
                "timeframe": "1h",
                "limit": 4,
                "before": page1["next_before"],
            },
        ).json()
        last = client.get(
            "/data/candles",
            params={
                "instrument_id": instrument_id,
                "timeframe": "1h",
                "limit": 4,
                "before": page2["next_before"],
            },
        ).json()
        missing = client.get("/data/candles", params={"instrument_id": 99999, "timeframe": "1h"})
        naive = client.get(  # no timezone: treated as UTC
            "/data/candles",
            params={
                "instrument_id": instrument_id,
                "timeframe": "1h",
                "before": "2026-02-01T03:00:00",
            },
        ).json()

    assert any(i["symbol"] == "DOGE/USDT" and i["id"] == instrument_id for i in listing)
    # Newest four first page, oldest-first inside the page.
    assert [c["ts"][:13] for c in page1["candles"]] == [
        "2026-02-01T06",
        "2026-02-01T07",
        "2026-02-01T08",
        "2026-02-01T09",
    ]
    assert page1["candles"][0]["open"] == "100.1234567891"  # exact decimal string
    assert len(page2["candles"]) == 4 and page2["candles"][-1]["ts"][:13] == "2026-02-01T05"
    assert len(last["candles"]) == 2 and last["next_before"] is None
    assert missing.status_code == 404
    assert [c["ts"][:13] for c in naive["candles"]] == [
        "2026-02-01T00",
        "2026-02-01T01",
        "2026-02-01T02",
    ]


def test_streamed_candles_are_stored_once_even_when_replayed(postgres_url: str) -> None:
    from app.data.adapters.base import RawCandle
    from app.data.models import AssetClass, Timeframe
    from app.data.repository import get_or_create_instrument, insert_candles
    from app.data.universe import InstrumentSpec
    from app.stream.writer import CandleWriter

    _migrate(postgres_url)
    base = 1_795_500_000_000

    def row(minute: int) -> list[float]:
        return [float(base + minute * 60_000), 10.0, 11.0, 9.0, 10.5, 2.0]

    class FakeRedis:
        async def set(self, *_: object, **__: object) -> None: ...
        async def publish(self, *_: object) -> None: ...

    async def work(session: AsyncSession) -> int:
        spec = InstrumentSpec("binance", "XRP/USDT", AssetClass.CRYPTO)
        instrument = await get_or_create_instrument(session, spec)
        await session.commit()
        instrument_id = instrument.id
        engine = session.bind
        sessions = async_sessionmaker(engine, expire_on_commit=False)

        async def persist(symbol: str, candles: list[RawCandle]) -> int:
            async with sessions() as inner:
                return await insert_candles(inner, instrument_id, Timeframe.M1, candles)

        clock = {"now": 0.0}
        for _ in range(2):  # the second pass is a restarted service replaying the same minutes
            writer = CandleWriter(FakeRedis(), persist, clock_ms=lambda: clock["now"])  # type: ignore[arg-type]
            for minute in range(4):
                clock["now"] = float(base + minute * 60_000 + 60_500)  # just after each close
                await writer.handle("XRP/USDT", [row(minute)])
        count = await session.execute(
            text("SELECT count(*) FROM candles WHERE instrument_id = :i AND timeframe = '1m'"),
            {"i": instrument_id},
        )
        return int(count.scalar_one())

    assert _run(postgres_url, work) == 3  # minutes 0, 1, 2: the forming minute 3 is not stored


def test_a_simulated_stream_drop_is_healed_by_rest_backfill(postgres_url: str) -> None:
    from structlog.testing import capture_logs

    from app.data.adapters.base import RawCandle
    from app.data.models import AssetClass, Timeframe
    from app.data.repository import get_or_create_instrument, insert_candles
    from app.data.universe import InstrumentSpec
    from app.data.update import update_instrument

    _migrate(postgres_url)
    start = datetime(2026, 4, 1, 10, 0, tzinfo=UTC)
    now = start + timedelta(minutes=14, seconds=30)
    full = [
        RawCandle(
            start + timedelta(minutes=i), Decimal(1), Decimal(2), Decimal(1), Decimal(2), Decimal(3)
        )
        for i in range(14)
    ]
    spec = InstrumentSpec("binance", "LTC/USDT", AssetClass.CRYPTO)

    class Rest:
        venue = "binance"

        async def fetch_candles(
            self, symbol: str, timeframe: object, since: datetime | None = None, limit: int = 500
        ) -> list[RawCandle]:
            return [c for c in full if since is None or c.ts >= since][:limit]

        async def aclose(self) -> None:
            return None

    async def work(session: AsyncSession) -> tuple[int, int, int]:
        sessions = async_sessionmaker(session.bind, expire_on_commit=False)
        instrument = await get_or_create_instrument(session, spec)
        await session.commit()
        # The stream stored minutes 0-4 and 9-13, then dropped for minutes 5-8.
        stored = [c for c in full if c.ts.minute not in (5, 6, 7, 8)]
        await insert_candles(session, instrument.id, Timeframe.M1, stored)
        with capture_logs() as logs:
            result = await update_instrument(
                sessions, Rest(), spec, Timeframe.M1, now=now, lookback_days=1
            )
        logged = sum(1 for log in logs if log["event"] == "candle_gaps_found")
        total = (
            await session.execute(
                text("SELECT count(*) FROM candles WHERE instrument_id = :i"), {"i": instrument.id}
            )
        ).scalar_one()
        return result.new, logged, int(total)

    new, gap_logs, total = _run(postgres_url, work)
    assert new == 4  # minutes 5-8
    assert gap_logs == 1  # the gap was logged
    assert total == 14


def test_aggregates_compression_and_retention(postgres_url: str) -> None:
    from sqlalchemy import insert as core_insert

    from app.data.models import AssetClass
    from app.data.repository import get_or_create_instrument
    from app.data.retention import delete_old_minute_candles
    from app.data.universe import InstrumentSpec

    _migrate(postgres_url)
    start = datetime(2026, 1, 5, 10, 0, tzinfo=UTC)  # 2 hours of 1m candles
    minutes = [start + timedelta(minutes=i) for i in range(120)]

    def row(instrument_id: int, ts: datetime, i: int, timeframe: str = "1m") -> dict[str, object]:
        base = Decimal(100 + i)
        return {
            "instrument_id": instrument_id,
            "timeframe": timeframe,
            "ts": ts,
            "open": base,
            "high": base + 2,
            "low": base - 1,
            "close": base + 1,
            "volume": Decimal(2),
        }

    async def work(session: AsyncSession) -> dict[str, object]:
        spec = InstrumentSpec("binance", "AVAX/USDT", AssetClass.CRYPTO)
        instrument = await get_or_create_instrument(session, spec)
        await session.commit()
        iid = instrument.id
        await session.execute(
            core_insert(Candle), [row(iid, ts, i) for i, ts in enumerate(minutes)]
        )
        await session.commit()
        out: dict[str, object] = {}

        # Real-time aggregates match the raw candles before any refresh.
        five = (
            await session.execute(
                text(
                    "SELECT bucket, open, high, low, close, volume, candles FROM candles_5m_agg "
                    "WHERE instrument_id = :i ORDER BY bucket LIMIT 2"
                ),
                {"i": iid},
            )
        ).all()
        out["first_5m"] = (
            five[0].open,
            five[0].high,
            five[0].low,
            five[0].close,
            five[0].volume,
            five[0].candles,
        )
        hour = (
            await session.execute(
                text(
                    "SELECT open, high, low, close, volume, candles FROM candles_1h_agg "
                    "WHERE instrument_id = :i ORDER BY bucket LIMIT 1"
                ),
                {"i": iid},
            )
        ).one()
        out["first_1h"] = tuple(hour)

        # Compression: compress every chunk, then duplicate and new inserts must still work.
        await session.execute(text("SELECT compress_chunk(c, true) FROM show_chunks('candles') c"))
        await session.commit()
        dup = await session.execute(
            pg_insert(Candle).values(row(iid, minutes[0], 0)).on_conflict_do_nothing()
        )
        late = await session.execute(
            pg_insert(Candle)
            .values(row(iid, start + timedelta(minutes=500), 500))
            .on_conflict_do_nothing()
        )
        await session.commit()
        out["dup_inserted"] = dup.rowcount  # type: ignore[attr-defined]
        out["new_inserted"] = late.rowcount  # type: ignore[attr-defined]

        # Materialize the aggregates (needs autocommit), so they outlive the raw rows below.
        async with session.bind.connect() as conn:  # type: ignore[union-attr]
            auto = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await auto.execute(
                text(
                    "CALL refresh_continuous_aggregate("
                    "'candles_5m_agg', '2026-01-01', '2026-01-10')"
                )
            )

        # Retention: old 1m rows go, old 1h rows stay, recent 1m rows stay.
        await session.execute(core_insert(Candle), [row(iid, start - timedelta(days=200), 0, "1h")])
        await session.commit()
        sessions = async_sessionmaker(session.bind, expire_on_commit=False)
        out["deleted"] = await delete_old_minute_candles(
            sessions, 90, now=start + timedelta(days=100)
        )
        remaining = await session.execute(
            text(
                "SELECT timeframe, count(*) FROM candles "
                "WHERE instrument_id = :i GROUP BY 1 ORDER BY 1"
            ),
            {"i": iid},
        )
        out["remaining"] = {r[0]: r[1] for r in remaining}
        out["kept_5m"] = (
            await session.execute(
                text("SELECT count(*) FROM candles_5m_agg WHERE instrument_id = :i"), {"i": iid}
            )
        ).scalar_one()
        return out

    out = _run(postgres_url, work)
    # Minutes 0-4 have open 100..104, high 102..106, low 99..103, close 101..105, volume 2 each.
    assert out["first_5m"] == (
        Decimal(100),
        Decimal(106),
        Decimal(99),
        Decimal(105),
        Decimal(10),
        5,
    )
    # The first hour (minutes 0-59): open 100, high 161, low 99, close 160, volume 120, 60 candles.
    assert out["first_1h"] == (
        Decimal(100),
        Decimal(161),
        Decimal(99),
        Decimal(160),
        Decimal(120),
        60,
    )
    assert out["dup_inserted"] == 0
    assert out["new_inserted"] == 1
    assert out["deleted"] == 121  # all 1m rows are older than 90 days at "now"
    assert out["remaining"] == {"1h": 1}
    assert isinstance(out["kept_5m"], int) and out["kept_5m"] >= 24  # 2 hours of 5m buckets survive


def test_five_minute_candles_come_from_the_aggregate(postgres_url: str, redis_url: str) -> None:
    from fastapi.testclient import TestClient
    from sqlalchemy import insert as core_insert

    from app.core.config import Settings
    from app.data.models import AssetClass
    from app.data.repository import get_or_create_instrument
    from app.data.universe import InstrumentSpec
    from app.main import create_app

    _migrate(postgres_url)
    start = datetime(2026, 2, 3, 9, 0, tzinfo=UTC)

    async def seed(session: AsyncSession) -> int:
        instrument = await get_or_create_instrument(
            session, InstrumentSpec("binance", "DOT/USDT", AssetClass.CRYPTO)
        )
        await session.commit()
        rows = [
            {
                "instrument_id": instrument.id,
                "timeframe": "1m",
                "ts": start + timedelta(minutes=i),
                "open": Decimal(10 + i),
                "high": Decimal(12 + i),
                "low": Decimal(9 + i),
                "close": Decimal(11 + i),
                "volume": Decimal(1),
            }
            for i in range(13)  # two full buckets and a partial third
        ]
        await session.execute(core_insert(Candle), rows)
        await session.commit()
        return instrument.id

    instrument_id = _run(postgres_url, seed)
    settings = Settings(
        _env_file=None, app_env="test", database_url=postgres_url, redis_url=redis_url
    )
    with TestClient(signed_in(create_app(settings))) as client:
        body = client.get(
            "/data/candles", params={"instrument_id": instrument_id, "timeframe": "5m"}
        ).json()

    # Ended buckets are returned even when a quiet market left a minute without a candle.
    assert [c["ts"][:16] for c in body["candles"]] == [
        "2026-02-03T09:00",
        "2026-02-03T09:05",
        "2026-02-03T09:10",
    ]
    first = body["candles"][0]
    assert (first["open"], first["high"], first["low"], first["close"], first["volume"]) == (
        "10.0000000000",
        "16.0000000000",
        "9.0000000000",
        "15.0000000000",
        "5.0000000000",
    )


def test_sse_stream_relays_published_candles_and_cleans_up(
    postgres_url: str, redis_url: str
) -> None:
    import socket
    import threading
    import time

    import httpx
    import uvicorn
    from redis import Redis as SyncRedis

    from app.core.config import Settings
    from app.main import create_app

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    settings = Settings(
        _env_file=None, app_env="test", database_url=postgres_url, redis_url=redis_url
    )
    app = signed_in(create_app(settings))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started

    sync_redis = SyncRedis.from_url(redis_url, decode_responses=True)
    channel = "candles:binance:BTC/USDT:1m"
    sync_redis.set("live:binance:BTC/USDT:1m", '{"close": "1"}')
    events: list[str] = []
    try:
        with httpx.stream(
            "GET", f"http://127.0.0.1:{port}/data/stream", params={"symbol": "BTC/USDT"}, timeout=10
        ) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            for line in response.iter_lines():
                if line.startswith("data:"):
                    events.append(line[5:].strip())
                    if len(events) == 1:  # the stored latest arrived: now publish an update
                        sync_redis.publish(channel, '{"close": "2"}')
                    if len(events) == 2:
                        break
        # The client left: the server must release its slot and its Redis subscription.
        for _ in range(60):
            if getattr(app.state, "stream_clients", 1) == 0:
                break
            time.sleep(0.1)
        released = getattr(app.state, "stream_clients", 1) == 0
        subscribers = sync_redis.pubsub_numsub(channel)[0][1]
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        sync_redis.delete("live:binance:BTC/USDT:1m")

    assert events == ['{"close": "1"}', '{"close": "2"}']
    assert released
    assert subscribers == 0


def test_rest_overwrite_corrects_a_candle_but_the_default_keeps_it(postgres_url: str) -> None:
    from app.data.adapters.base import RawCandle
    from app.data.models import AssetClass, Timeframe
    from app.data.repository import get_or_create_instrument, insert_candles
    from app.data.universe import InstrumentSpec

    _migrate(postgres_url)
    ts = datetime(2026, 5, 1, 12, 0, tzinfo=UTC)

    def candle(close: str) -> RawCandle:
        return RawCandle(ts, Decimal(1), Decimal(5), Decimal(1), Decimal(close), Decimal(2))

    async def work(session: AsyncSession) -> tuple[int, int, int, int, Decimal]:
        spec = InstrumentSpec("binance", "ATOM/USDT", AssetClass.CRYPTO)
        iid = (await get_or_create_instrument(session, spec)).id
        await session.commit()
        first = await insert_candles(session, iid, Timeframe.M1, [candle("2")])
        kept = await insert_candles(session, iid, Timeframe.M1, [candle("3")])  # default: keep
        same = await insert_candles(session, iid, Timeframe.M1, [candle("2")], overwrite=True)
        fixed = await insert_candles(session, iid, Timeframe.M1, [candle("4")], overwrite=True)
        close = (
            await session.execute(select(Candle.close).where(Candle.instrument_id == iid))
        ).scalar_one()
        return first, kept, same, fixed, close

    first, kept, same, fixed, close = _run(postgres_url, work)
    assert (first, kept, same, fixed) == (1, 0, 0, 1)  # unchanged rows are not rewritten
    assert close == Decimal(4)


def test_refresh_aggregates_materializes_old_minutes(postgres_url: str) -> None:
    from sqlalchemy import insert as core_insert
    from sqlalchemy.ext.asyncio import AsyncEngine

    from app.data.aggregates import refresh_aggregates
    from app.data.models import AssetClass
    from app.data.repository import get_or_create_instrument
    from app.data.universe import InstrumentSpec

    _migrate(postgres_url)
    now = datetime(2026, 6, 10, 12, 0, tzinfo=UTC)
    old = now - timedelta(days=5)  # outside the policy's 2-day window

    async def work(session: AsyncSession) -> int:
        iid = (
            await get_or_create_instrument(
                session, InstrumentSpec("binance", "NEAR/USDT", AssetClass.CRYPTO)
            )
        ).id
        await session.commit()
        rows = [
            {
                "instrument_id": iid,
                "timeframe": "1m",
                "ts": old + timedelta(minutes=i),
                "open": Decimal(1),
                "high": Decimal(2),
                "low": Decimal(1),
                "close": Decimal(2),
                "volume": Decimal(1),
            }
            for i in range(10)
        ]
        await session.execute(core_insert(Candle), rows)
        await session.commit()
        engine = session.bind
        assert isinstance(engine, AsyncEngine)
        await refresh_aggregates(engine, days=30, now=now)
        # Materialized-only view of the aggregate: the buckets are stored, not just computed.
        count = await session.execute(
            text(
                "SELECT count(*) FROM candles_5m_agg WHERE instrument_id = :i "
                "AND bucket >= :s AND bucket < :e"
            ),
            {"i": iid, "s": old, "e": old + timedelta(hours=1)},
        )
        return int(count.scalar_one())

    assert _run(postgres_url, work) == 2


def test_signals_are_append_only(postgres_url: str) -> None:
    from sqlalchemy.exc import DBAPIError

    from app.data.models import AssetClass, Signal, Timeframe
    from app.data.repository import get_or_create_instrument, record_signal
    from app.data.universe import InstrumentSpec

    _migrate(postgres_url)
    ts = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)

    def sig(iid: int, action: str = "BUY", confidence: str = "0.7") -> Signal:
        return Signal(
            instrument_id=iid,
            timeframe=Timeframe.H1.value,
            candle_ts=ts,
            action=action,
            confidence=Decimal(confidence),
            reasons=[{"code": "rsi_oversold", "text": "RSI is 25", "direction": "buy"}],
            inputs={"rsi": 25.0},
            rule_version="rules-v1",
            risk=_risk(action),
        )

    async def work(session: AsyncSession) -> dict[str, object]:
        spec = InstrumentSpec("binance", "ALGO/USDT", AssetClass.CRYPTO)
        iid = (await get_or_create_instrument(session, spec)).id
        await session.commit()
        out: dict[str, object] = {}
        out["first"] = await record_signal(session, sig(iid))
        out["again"] = await record_signal(session, sig(iid, action="SELL"))  # same candle
        for name, statement in (
            ("update", "UPDATE signals SET action = 'SELL' WHERE instrument_id = :i"),
            ("delete", "DELETE FROM signals WHERE instrument_id = :i"),
        ):
            try:
                await session.execute(text(statement), {"i": iid})
                await session.commit()
                out[name] = "allowed"
            except DBAPIError as exc:
                await session.rollback()
                out[name] = "append-only" if "append-only" in str(exc) else str(exc)
        # A plain TRUNCATE is already refused because explanations reference signals; CASCADE
        # gets past that and must be stopped by the append-only trigger.
        for name, statement, refusal in (
            ("truncate_plain", "TRUNCATE signals", "referenced in a foreign key"),
            ("truncate", "TRUNCATE signals CASCADE", "append-only"),
        ):
            try:
                await session.execute(text(statement))
                await session.commit()
                out[name] = "allowed"
            except DBAPIError as exc:
                await session.rollback()
                out[name] = refusal if refusal in str(exc) else str(exc)
        row = (
            await session.execute(
                text(
                    "SELECT action, confidence, reasons, inputs FROM signals "
                    "WHERE instrument_id = :i"
                ),
                {"i": iid},
            )
        ).one()
        out["row"] = (row.action, row.confidence, row.reasons, row.inputs)
        for bad in ({"action": "MAYBE"}, {"confidence": "1.5"}):
            try:
                await record_signal(
                    session, sig(iid, **bad).__class__(**{**_asdict(sig(iid)), **bad})
                )
                out["bad_" + next(iter(bad))] = "accepted"
            except DBAPIError:
                await session.rollback()
                out["bad_" + next(iter(bad))] = "rejected"
        return out

    def _asdict(s: Signal) -> dict[str, object]:
        return {
            "instrument_id": s.instrument_id,
            "timeframe": s.timeframe,
            "candle_ts": s.candle_ts + timedelta(hours=1),
            "action": s.action,
            "confidence": s.confidence,
            "reasons": s.reasons,
            "inputs": s.inputs,
            "rule_version": s.rule_version,
            "risk": s.risk,
        }

    out = _run(postgres_url, work)
    assert out["first"] is True
    assert out["again"] is False  # one signal per instrument, timeframe, candle and rule version
    assert out["update"] == out["delete"] == out["truncate"] == "append-only"
    assert out["truncate_plain"] == "referenced in a foreign key"
    assert out["row"] == (
        "BUY",
        Decimal("0.7000"),
        [{"code": "rsi_oversold", "text": "RSI is 25", "direction": "buy"}],
        {"rsi": 25.0},
    )  # untouched by the blocked update
    assert out["bad_action"] == out["bad_confidence"] == "rejected"


def test_signal_run_stores_one_signal_per_candle(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import numpy as np
    from sqlalchemy import insert as core_insert

    from app.data.models import AssetClass, Timeframe
    from app.data.repository import get_or_create_instrument
    from app.data.universe import InstrumentSpec
    from app.signals.runner import run_signal

    _migrate(postgres_url)
    rng = np.random.default_rng(5)
    start = datetime(2026, 8, 1, tzinfo=UTC)
    price = 100.0
    rows = []
    spec = InstrumentSpec(
        "binance", "SIGTEST/USDT", AssetClass.CRYPTO
    )  # not shared with other tests

    async def seed(session: AsyncSession) -> int:
        nonlocal price
        iid = (await get_or_create_instrument(session, spec)).id
        await session.commit()
        for i in range(120):
            price *= 1 + rng.normal(0.0005, 0.01)
            rows.append(
                {
                    "instrument_id": iid,
                    "timeframe": "1h",
                    "ts": start + timedelta(hours=i),
                    "open": Decimal(str(round(price, 4))),
                    "high": Decimal(str(round(price * 1.004, 4))),
                    "low": Decimal(str(round(price * 0.996, 4))),
                    "close": Decimal(str(round(price, 4))),
                    "volume": Decimal(5),
                }
            )
        await session.execute(core_insert(Candle), rows)
        await session.commit()
        return iid

    iid = _run(postgres_url, seed)
    now = start + timedelta(hours=120, minutes=10)  # just after the last candle closed

    async def work(session: AsyncSession) -> dict[str, object]:
        sessions = async_sessionmaker(session.bind, expire_on_commit=False)
        first = await run_signal(sessions, spec, Timeframe.H1, now=now)
        second = await run_signal(sessions, spec, Timeframe.H1, now=now)
        stale = await run_signal(sessions, spec, Timeframe.H1, now=now + timedelta(days=3))
        none_for_unknown = await run_signal(
            sessions,
            InstrumentSpec("binance", "NOPE/USDT", AssetClass.CRYPTO),
            Timeframe.H1,
            now=now,
        )
        row = (
            await session.execute(
                text(
                    "SELECT count(*) AS n, min(candle_ts) AS ts, min(action) AS action, "
                    "min(rule_version) AS version, "
                    "bool_and(jsonb_array_length(reasons) > 0) AS explained, "
                    "bool_and(inputs ? 'rsi') AS has_inputs "
                    "FROM signals WHERE instrument_id = :i"
                ),
                {"i": iid},
            )
        ).one()
        return {
            "first": first,
            "second": second,
            "stale": stale,
            "unknown": none_for_unknown,
            "row": row,
        }

    out = _run(postgres_url, work)
    last_candle = start + timedelta(hours=119)
    first, second = out["first"], out["second"]
    assert first is not None and second is not None
    assert (first.stored, second.stored) == (True, False)  # type: ignore[attr-defined]
    assert first.candle_ts == last_candle  # type: ignore[attr-defined]
    assert out["stale"] is None  # data lagging: no signal about an old candle
    assert out["unknown"] is None
    row = out["row"]
    assert row.n == 1 and row.ts == last_candle  # type: ignore[attr-defined]
    assert row.version == "rules-v2" and row.explained and row.has_inputs  # type: ignore[attr-defined]


def test_signal_task_survives_a_failing_instrument(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core.config import Settings
    from app.data.universe import InstrumentSpec
    from app.worker import tasks

    _migrate(postgres_url)
    monkeypatch.setattr(
        tasks, "get_settings", lambda: Settings(_env_file=None, database_url=postgres_url)
    )

    async def flaky(sessions: object, spec: InstrumentSpec, timeframe: object) -> None:
        if spec.symbol == "ETH/USDT":
            raise RuntimeError("boom")
        return None

    monkeypatch.setattr(tasks, "run_signal", flaky)

    assert tasks.run_signals.apply().get() == {}  # nothing stored, and no exception escaped


def test_signals_endpoints_filter_page_and_show_latest(postgres_url: str, redis_url: str) -> None:
    from fastapi.testclient import TestClient

    from app.core.config import Settings
    from app.data.models import AssetClass, Signal
    from app.data.repository import get_or_create_instrument, record_signal
    from app.data.universe import InstrumentSpec
    from app.main import create_app

    _migrate(postgres_url)
    base = datetime(2026, 9, 1, tzinfo=UTC)

    def sig(iid: int, tf: str, hours: int, action: str) -> Signal:
        return Signal(
            instrument_id=iid,
            timeframe=tf,
            candle_ts=base + timedelta(hours=hours),
            action=action,
            confidence=Decimal("0.6"),
            reasons=[{"code": "trend_up", "text": "Uptrend.", "direction": "buy", "weight": 2.0}],
            inputs={"rsi": 55.0},
            rule_version="rules-v1",
            risk=_risk(action),
        )

    async def seed(session: AsyncSession) -> tuple[int, int]:
        a = (
            await get_or_create_instrument(
                session, InstrumentSpec("binance", "SIGA/USDT", AssetClass.CRYPTO)
            )
        ).id
        b = (
            await get_or_create_instrument(
                session, InstrumentSpec("binance", "SIGB/USDT", AssetClass.CRYPTO)
            )
        ).id
        await session.commit()
        for hours, action in enumerate(["BUY", "HOLD", "SELL", "NO_TRADE"]):
            await record_signal(session, sig(a, "1h", hours, action))
        await record_signal(session, sig(a, "1d", 0, "HOLD"))
        await record_signal(session, sig(b, "1h", 0, "BUY"))
        return a, b

    a, _b = _run(postgres_url, seed)
    settings = Settings(
        _env_file=None, app_env="test", database_url=postgres_url, redis_url=redis_url
    )
    with TestClient(signed_in(create_app(settings))) as client:
        mine = client.get("/signals", params={"instrument_id": a, "timeframe": "1h"}).json()
        page1 = client.get(
            "/signals", params={"instrument_id": a, "timeframe": "1h", "limit": 3}
        ).json()
        page2 = client.get(
            "/signals",
            params={
                "instrument_id": a,
                "timeframe": "1h",
                "limit": 3,
                "before_id": page1["next_before_id"],
            },
        ).json()
        sells = client.get("/signals", params={"instrument_id": a, "action": "SELL"}).json()
        latest = client.get("/signals/latest").json()

    assert [s["action"] for s in mine["signals"]] == [
        "NO_TRADE",
        "SELL",
        "HOLD",
        "BUY",
    ]  # newest first
    assert mine["next_before_id"] is None
    first = mine["signals"][0]
    assert first["symbol"] == "SIGA/USDT" and first["confidence"] == "0.6000"
    assert first["reasons"][0]["code"] == "trend_up" and first["inputs"] == {"rsi": 55.0}
    assert [s["action"] for s in page1["signals"]] == ["NO_TRADE", "SELL", "HOLD"]
    assert [s["action"] for s in page2["signals"]] == ["BUY"] and page2["next_before_id"] is None
    assert [s["action"] for s in sells["signals"]] == ["SELL"]
    mine_latest = {
        (s["symbol"], s["timeframe"]): s["action"]
        for s in latest
        if s["symbol"] in {"SIGA/USDT", "SIGB/USDT"}
    }
    assert mine_latest == {
        ("SIGA/USDT", "1d"): "HOLD",
        ("SIGA/USDT", "1h"): "NO_TRADE",  # the newest candle, not the first stored
        ("SIGB/USDT", "1h"): "BUY",
    }


def test_signal_run_skips_a_late_candle_and_flags_a_data_gap(postgres_url: str) -> None:
    import numpy as np
    from sqlalchemy import insert as core_insert

    from app.data.models import AssetClass, Timeframe
    from app.data.repository import get_or_create_instrument
    from app.data.universe import InstrumentSpec
    from app.signals.runner import run_signal

    _migrate(postgres_url)
    rng = np.random.default_rng(9)
    start = datetime(2026, 10, 1, tzinfo=UTC)
    spec = InstrumentSpec("binance", "GAPTEST/USDT", AssetClass.CRYPTO)

    async def seed(session: AsyncSession) -> int:
        iid = (await get_or_create_instrument(session, spec)).id
        await session.commit()
        price = 100.0
        rows = []
        for i in range(100):
            price *= 1 + rng.normal(0, 0.01)
            if i in (40, 41, 42):
                continue  # three missing hourly candles
            rows.append(
                {
                    "instrument_id": iid,
                    "timeframe": "1h",
                    "ts": start + timedelta(hours=i),
                    "open": Decimal(str(round(price, 4))),
                    "high": Decimal(str(round(price * 1.004, 4))),
                    "low": Decimal(str(round(price * 0.996, 4))),
                    "close": Decimal(str(round(price, 4))),
                    "volume": Decimal(5),
                }
            )
        await session.execute(core_insert(Candle), rows)
        await session.commit()
        return iid

    iid = _run(postgres_url, seed)

    async def work(session: AsyncSession) -> dict[str, object]:
        sessions = async_sessionmaker(session.bind, expire_on_commit=False)
        # Newest stored candle is hour 99; "now" is shortly after hour 99 closed: on time.
        on_time = await run_signal(
            sessions, spec, Timeframe.H1, now=start + timedelta(hours=100, minutes=10)
        )
        # An hour later the update job has not brought hour 100: the candle is late.
        late = await run_signal(
            sessions, spec, Timeframe.H1, now=start + timedelta(hours=101, minutes=10)
        )
        row = (
            await session.execute(
                text("SELECT action, reasons FROM signals WHERE instrument_id = :i"), {"i": iid}
            )
        ).one()
        return {"on_time": on_time, "late": late, "row": row}

    out = _run(postgres_url, work)
    assert out["late"] is None  # skipped, nothing stored for a stale candle
    on_time = out["on_time"]
    assert on_time is not None and on_time.action.value == "NO_TRADE"  # type: ignore[attr-defined]
    row = out["row"]
    assert row.action == "NO_TRADE"  # type: ignore[attr-defined]
    assert row.reasons[0]["code"] == "data_gap" and "3 candle" in row.reasons[0]["text"]  # type: ignore[attr-defined]


def test_kill_switch_state_audit_and_append_only(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse

    from sqlalchemy.exc import DBAPIError

    from app.core.config import Settings
    from app.risk import killswitch
    from app.risk.killswitch import kill_switch_state, recent_events, set_kill_switch

    _migrate(postgres_url)

    async def work(session: AsyncSession) -> dict[str, object]:
        out: dict[str, object] = {}
        await session.execute(text("ALTER TABLE kill_switch_events DISABLE TRIGGER USER"))
        await session.execute(text("DELETE FROM kill_switch_events"))  # clean slate for the test
        await session.execute(text("ALTER TABLE kill_switch_events ENABLE TRIGGER USER"))
        await session.commit()
        out["initial"] = (await kill_switch_state(session)).active
        s1, changed1 = await set_kill_switch(session, active=True, actor="api", reason="outage")
        s2, changed2 = await set_kill_switch(session, active=True, actor="api", reason="again")
        s3, changed3 = await set_kill_switch(
            session, active=False, actor="cli:me", reason="all clear"
        )
        out["flow"] = (s1.active, changed1, s2.active, changed2, s3.active, changed3)
        out["audit"] = [
            (e.active, e.actor, e.reason) for e in reversed(await recent_events(session))
        ]
        try:
            await set_kill_switch(session, active=True, actor="api", reason=" ")
            out["blank_reason"] = "accepted"
        except ValueError:
            out["blank_reason"] = "rejected"
        for name, statement in (
            ("update", "UPDATE kill_switch_events SET active = false"),
            ("delete", "DELETE FROM kill_switch_events"),
            ("truncate", "TRUNCATE kill_switch_events"),
        ):
            try:
                await session.execute(text(statement))
                await session.commit()
                out[name] = "allowed"
            except DBAPIError as exc:
                await session.rollback()
                out[name] = "append-only" if "append-only" in str(exc) else str(exc)
        return out

    out = _run(postgres_url, work)
    assert out["initial"] is False  # off when nothing was ever recorded
    assert out["flow"] == (True, True, True, False, False, True)  # the repeat changed nothing
    assert out["audit"] == [(True, "api", "outage"), (False, "cli:me", "all clear")]
    assert out["blank_reason"] == "rejected"
    assert out["update"] == out["delete"] == out["truncate"] == "append-only"

    # The command line writes to the same log.
    monkeypatch.setattr(
        "app.risk.killswitch.get_settings",
        lambda: Settings(_env_file=None, database_url=postgres_url),
    )
    assert (
        asyncio.run(killswitch._cli(argparse.Namespace(command="on", reason="from the cli"))) == 0
    )

    async def after(session: AsyncSession) -> tuple[bool, str | None]:
        state = await kill_switch_state(session)
        return state.active, state.reason

    assert _run(postgres_url, after) == (True, "from the cli")


def test_kill_switch_api_on_is_open_off_needs_the_token(
    postgres_url: str, redis_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    from app.core.config import Settings
    from app.main import create_app
    from app.risk.limits import get_risk_limits

    _migrate(postgres_url)
    settings = Settings(
        _env_file=None, app_env="test", database_url=postgres_url, redis_url=redis_url
    )

    def post(client: TestClient, active: bool, token: str | None = None) -> int:
        headers = {"X-Admin-Token": token} if token else {}
        body = {"active": active, "reason": "testing the switch"}
        return client.post("/risk/kill-switch", json=body, headers=headers).status_code

    monkeypatch.delenv("RISK_ADMIN_TOKEN", raising=False)
    get_risk_limits.cache_clear()
    with TestClient(signed_in(create_app(settings))) as client:
        assert post(client, True) == 200  # switching ON needs nothing
        assert client.get("/risk/status").json()["kill_switch"]["active"] is True
        # No token configured: OFF only from the command line. Same answer as a wrong token.
        assert post(client, False) == 403
        assert post(client, False, "guess") == 403

    monkeypatch.setenv("RISK_ADMIN_TOKEN", "open-sesame-0123456789")
    get_risk_limits.cache_clear()
    try:
        with TestClient(signed_in(create_app(settings))) as client:
            assert post(client, False) == 403  # token configured, none sent
            assert post(client, False, "wrong") == 403
            assert client.get("/risk/status").json()["kill_switch"]["active"] is True
            assert post(client, False, "open-sesame-0123456789") == 200
            status = client.get("/risk/status").json()
            assert status["kill_switch"]["active"] is False
            assert status["limits"]["risk_per_trade_pct"] == "0.5"
            assert "admin_token" not in str(status) and "open-sesame-0123456789" not in str(status)
            assert [e["active"] for e in status["recent_events"][:2]] == [False, True]
    finally:
        monkeypatch.delenv("RISK_ADMIN_TOKEN")
        get_risk_limits.cache_clear()


def test_the_runner_stores_the_post_veto_action_and_the_database_refuses_a_bare_buy(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import numpy as np
    from sqlalchemy import insert as core_insert
    from sqlalchemy.exc import IntegrityError

    from app.data.models import AssetClass, SignalAction, Timeframe
    from app.data.repository import get_or_create_instrument
    from app.data.universe import InstrumentSpec
    from app.risk.killswitch import set_kill_switch
    from app.signals import runner
    from app.signals.rules import Decision, Reason

    _migrate(postgres_url)
    rng = np.random.default_rng(11)
    start = datetime(2026, 11, 1, tzinfo=UTC)
    spec = InstrumentSpec("binance", "RISKTEST/USDT", AssetClass.CRYPTO)

    async def seed(session: AsyncSession) -> int:
        iid = (await get_or_create_instrument(session, spec)).id
        await session.commit()
        price = 100.0
        rows = []
        for i in range(120):
            price *= 1 + rng.normal(0, 0.01)
            rows.append(
                {
                    "instrument_id": iid,
                    "timeframe": "1h",
                    "ts": start + timedelta(hours=i),
                    "open": Decimal(str(round(price, 4))),
                    "high": Decimal(str(round(price * 1.004, 4))),
                    "low": Decimal(str(round(price * 0.996, 4))),
                    "close": Decimal(str(round(price, 4))),
                    "volume": Decimal(5),
                }
            )
        await session.execute(core_insert(Candle), rows)
        await session.commit()
        return iid

    iid = _run(postgres_url, seed)
    now = start + timedelta(hours=120, minutes=10)

    def buy_decision(features: object, config: object = None) -> Decision:
        return Decision(
            SignalAction.BUY,
            Decimal("0.8"),
            [Reason("trend_up", "Uptrend.", "buy", 2.0)],
            {"atr": 1.2, "close": 100.0, "rsi": 55.0},
        )

    monkeypatch.setattr(runner, "evaluate", buy_decision)

    async def work(session: AsyncSession) -> dict[str, object]:
        sessions = async_sessionmaker(session.bind, expire_on_commit=False)
        out: dict[str, object] = {}
        await runner.run_signal(sessions, spec, Timeframe.H1, now=now)
        row = (
            await session.execute(
                text("SELECT action, risk, reasons FROM signals WHERE instrument_id = :i"),
                {"i": iid},
            )
        ).one()
        out["buy"] = (row.action, row.risk, [r["code"] for r in row.reasons])

        # Kill switch on: the next candle's signal must come out as NO_TRADE.
        await set_kill_switch(session, active=True, actor="test", reason="integration test")
        later = now + timedelta(hours=1)
        await session.execute(  # one more candle so there is a new signal to make
            core_insert(Candle),
            [
                {
                    "instrument_id": iid,
                    "timeframe": "1h",
                    "ts": start + timedelta(hours=120),
                    "open": Decimal(100),
                    "high": Decimal(101),
                    "low": Decimal(99),
                    "close": Decimal(100),
                    "volume": Decimal(5),
                }
            ],
        )
        await session.commit()
        await runner.run_signal(sessions, spec, Timeframe.H1, now=later)
        killed = (
            await session.execute(
                text(
                    "SELECT action, risk, reasons FROM signals WHERE instrument_id = :i "
                    "ORDER BY candle_ts DESC LIMIT 1"
                ),
                {"i": iid},
            )
        ).one()
        out["killed"] = (
            killed.action,
            killed.risk["kill_switch"],
            killed.risk["rules_action"],
            [r["code"] for r in killed.reasons],
        )
        await set_kill_switch(session, active=False, actor="test", reason="integration test done")

        # The database itself refuses a BUY that carries no plan, whoever writes it.
        try:
            await session.execute(
                text(
                    "INSERT INTO signals (instrument_id, timeframe, candle_ts, action, confidence, "
                    "reasons, inputs, rule_version, risk) VALUES (:i, '1h', now(), 'BUY', 0.9, "
                    "'[]'::jsonb, '{}'::jsonb, 'x', '{}'::jsonb)"
                ),
                {"i": iid},
            )
            await session.commit()
            out["bare_buy"] = "accepted"
        except IntegrityError:
            await session.rollback()
            out["bare_buy"] = "refused"
        return out

    out: dict[str, Any] = _run(postgres_url, work)
    action, risk, codes = out["buy"]
    assert action == "BUY" and risk["assessed"] is True
    assert risk["plan"]["entry"] and risk["plan"]["stop"] and risk["size"]["quantity"]
    assert "risk_plan" in codes  # the human-readable plan is part of the reasons
    killed_action, kill_flag, rules_action, killed_codes = out["killed"]
    assert (killed_action, kill_flag, rules_action) == ("NO_TRADE", True, "BUY")
    assert "risk_kill_switch" in killed_codes
    assert out["bare_buy"] == "refused"


def test_signals_api_reads_the_kill_switch_live_and_a_legacy_buy_does_not_block_the_migration(
    postgres_url: str, redis_url: str
) -> None:
    from fastapi.testclient import TestClient
    from sqlalchemy.ext.asyncio import create_async_engine as make_engine

    from app.core.config import Settings
    from app.data.models import AssetClass, Signal
    from app.data.repository import get_or_create_instrument, record_signal
    from app.data.universe import InstrumentSpec
    from app.main import create_app
    from app.risk.killswitch import set_kill_switch

    _migrate(postgres_url)
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)

    async def seed(session: AsyncSession) -> int:
        iid = (
            await get_or_create_instrument(
                session, InstrumentSpec("binance", "LIVEKS/USDT", AssetClass.CRYPTO)
            )
        ).id
        await session.commit()
        await record_signal(
            session,
            Signal(
                instrument_id=iid,
                timeframe="1h",
                candle_ts=now - timedelta(hours=1),
                action="BUY",
                confidence=Decimal("0.8"),
                reasons=[],
                inputs={},
                rule_version="rules-v2",
                risk=_risk("BUY"),
            ),
        )
        await set_kill_switch(session, active=False, actor="test", reason="reset for this test")
        return iid

    iid = _run(postgres_url, seed)
    settings = Settings(
        _env_file=None, app_env="test", database_url=postgres_url, redis_url=redis_url
    )

    def fetch(client: TestClient) -> dict[str, object]:
        rows = client.get("/signals", params={"instrument_id": iid}).json()["signals"]
        return rows[0]  # type: ignore[no-any-return]

    with TestClient(signed_in(create_app(settings))) as client:
        before = fetch(client)

        async def turn_on(session: AsyncSession) -> None:
            await set_kill_switch(session, active=True, actor="test", reason="live check")

        _run(postgres_url, turn_on)
        during = fetch(client)

        async def turn_off(session: AsyncSession) -> None:
            await set_kill_switch(session, active=False, actor="test", reason="live check done")

        _run(postgres_url, turn_off)

    assert before["actionable"] is True and before["risk"]["plan"]["stop"] == "97"  # type: ignore[index]
    assert before["risk"]["portfolio_tracked"] is False  # type: ignore[index]
    # Switched on AFTER the BUY was stored: it must stop being actionable and lose its plan.
    assert during["actionable"] is False
    assert during["risk"]["plan"] is None and during["risk"]["size"] is None  # type: ignore[index]
    assert during["risk"]["kill_switch"] is True  # type: ignore[index]

    # A database that already holds a BUY from before the risk engine can still be migrated.
    async def legacy() -> str:
        engine = make_engine(postgres_url, isolation_level="AUTOCOMMIT")
        try:
            async with engine.connect() as conn:
                await conn.execute(text("DROP DATABASE IF EXISTS legacy_mig"))
                await conn.execute(text("CREATE DATABASE legacy_mig"))
        finally:
            await engine.dispose()
        return postgres_url.rsplit("/", 1)[0] + "/legacy_mig"

    legacy_url = asyncio.run(legacy())
    config = Config(str(ALEMBIC_INI))
    config.attributes["configure_logger"] = False
    config.set_main_option("sqlalchemy.url", legacy_url)
    command.upgrade(config, "0005")

    async def old_buy_then_migrate() -> str:
        engine = make_engine(legacy_url)
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        "INSERT INTO instruments (venue, symbol, asset_class) "
                        "VALUES ('binance', 'OLD/USDT', 'crypto')"
                    )
                )
                await conn.execute(
                    text(
                        "INSERT INTO signals (instrument_id, timeframe, candle_ts, action, "
                        "confidence, reasons, inputs, rule_version) SELECT id, '1h', now(), "
                        "'BUY', 0.9, '[]'::jsonb, '{}'::jsonb, 'rules-v1' FROM instruments"
                    )
                )
        finally:
            await engine.dispose()
        return "inserted"

    assert asyncio.run(old_buy_then_migrate()) == "inserted"
    command.upgrade(config, "head")  # must not fail on the old BUY


def _seed_walk(
    postgres_url: str, symbol: str, n: int = 1500, seed: int = 21
) -> tuple[int, InstrumentSpec]:
    import numpy as np
    from sqlalchemy import insert as core_insert

    from app.data.models import AssetClass
    from app.data.repository import get_or_create_instrument

    _migrate(postgres_url)
    rng = np.random.default_rng(seed)
    start = datetime(2024, 1, 1, tzinfo=UTC)
    spec = InstrumentSpec("binance", symbol, AssetClass.CRYPTO)

    async def seed_rows(session: AsyncSession) -> int:
        iid = (await get_or_create_instrument(session, spec)).id
        await session.commit()
        price = 100.0
        rows = []
        for i in range(n):
            price *= 1 + rng.normal(0.0001, 0.012)
            rows.append(
                {
                    "instrument_id": iid,
                    "timeframe": "1h",
                    "ts": start + timedelta(hours=i),
                    "open": Decimal(str(round(price, 4))),
                    "high": Decimal(str(round(price * 1.004, 4))),
                    "low": Decimal(str(round(price * 0.996, 4))),
                    "close": Decimal(str(round(price, 4))),
                    "volume": Decimal(5),
                }
            )
        await session.execute(core_insert(Candle), rows)
        await session.commit()
        return iid

    return _run(postgres_url, seed_rows), spec


def test_backtests_are_stored_append_only_and_repeatable(postgres_url: str) -> None:
    from sqlalchemy.exc import DBAPIError

    from app.backtest.engine import BacktestConfig
    from app.backtest.runner import rerun, run_and_store

    _, spec = _seed_walk(postgres_url, "BTEST/USDT")
    config = BacktestConfig("BTEST/USDT", "1h", capital=Decimal("1000"))

    async def work(session: AsyncSession) -> dict[str, Any]:
        sessions = async_sessionmaker(session.bind, expire_on_commit=False)
        out: dict[str, Any] = {}
        runs = await run_and_store(sessions, spec, config)
        out["segments"] = [r.segment for r in runs]
        tuning = next(r for r in runs if r.segment == "tuning")
        wf = next(r for r in runs if r.segment == "walk_forward")
        out["tuning_metrics"] = tuning.metrics
        out["wf_metrics"] = wf.metrics
        out["rerun"] = await rerun(sessions, tuning.id)
        row = (
            await session.execute(
                text(
                    "SELECT config_hash, candle_count, length(data_fingerprint) AS fp, "
                    "jsonb_typeof(trades) AS tt, jsonb_array_length(equity -> 'times') AS pts, "
                    "benchmark ->> 'verdict' AS verdict FROM backtest_runs WHERE id = :i"
                ),
                {"i": tuning.id},
            )
        ).one()
        out["row"] = (row.config_hash, row.candle_count, row.fp, row.tt, row.pts, row.verdict)
        for name, statement in (
            ("update", "UPDATE backtest_runs SET strategy = 'x'"),
            ("delete", "DELETE FROM backtest_runs"),
        ):
            try:
                await session.execute(text(statement))
                await session.commit()
                out[name] = "allowed"
            except DBAPIError as exc:
                await session.rollback()
                out[name] = "append-only" if "append-only" in str(exc) else str(exc)
        return out

    out = _run(postgres_url, work)
    assert out["segments"] == ["tuning", "walk_forward"]  # the locked period is not touched
    assert out["tuning_metrics"]["trades"] >= 0 and "max_drawdown_pct" in out["tuning_metrics"]
    assert out["wf_metrics"]["windows"] >= 1
    assert out["rerun"].identical is True, out["rerun"].reasons
    config_hash, candle_count, fp, trades_type, points, verdict = out["row"]
    assert config_hash == config.config_hash() and fp == 64 and trades_type == "array"
    assert 2 <= points <= 401 and candle_count > 1000 and "buy-and-hold" in verdict
    assert out["update"] == out["delete"] == "append-only"


def test_the_locked_period_is_judged_once_and_the_database_enforces_it(
    postgres_url: str,
) -> None:
    from sqlalchemy.exc import DBAPIError

    from app.backtest.engine import BacktestConfig
    from app.backtest.runner import run_and_store
    from app.backtest.splits import OosLockedError

    _, spec = _seed_walk(postgres_url, "OOSTEST/USDT", seed=33)
    first = BacktestConfig("OOSTEST/USDT", "1h")
    second = BacktestConfig("OOSTEST/USDT", "1h", fee_pct=Decimal("0.05"))

    async def work(session: AsyncSession) -> dict[str, Any]:
        sessions = async_sessionmaker(session.bind, expire_on_commit=False)
        out: dict[str, Any] = {}
        runs = await run_and_store(sessions, spec, first, judge_oos_period=True)
        out["segments"] = [r.segment for r in runs]
        again = await run_and_store(sessions, spec, first, judge_oos_period=True)
        out["again"] = [r.segment for r in again]  # the same configuration may re-judge
        before = (
            await session.execute(text("SELECT count(*) FROM backtest_runs WHERE segment = 'oos'"))
        ).scalar_one()
        try:
            await run_and_store(sessions, spec, second, judge_oos_period=True)
            out["second"] = "accepted"
        except OosLockedError as exc:
            out["second"] = "refused"
            out["message"] = str(exc)
        after = (
            await session.execute(text("SELECT count(*) FROM backtest_runs WHERE segment = 'oos'"))
        ).scalar_one()
        out["oos_runs_unchanged"] = before == after
        # Tuning the second configuration without touching the locked period is still allowed.
        tuned = await run_and_store(sessions, spec, second)
        out["tuning_ok"] = [r.segment for r in tuned]
        # And the database itself refuses to change or erase the lock.
        for name, statement in (
            ("overwrite", "UPDATE oos_locks SET config_hash = 'zzz' WHERE symbol = 'OOSTEST/USDT'"),
            ("move", "UPDATE oos_locks SET oos_start = now() WHERE symbol = 'OOSTEST/USDT'"),
            ("delete", "DELETE FROM oos_locks WHERE symbol = 'OOSTEST/USDT'"),
        ):
            try:
                await session.execute(text(statement))
                await session.commit()
                out[name] = "allowed"
            except DBAPIError as exc:
                await session.rollback()
                out[name] = "refused" if "append-only" in str(exc) else str(exc)
        out["lock"] = (
            await session.execute(
                text("SELECT config_hash FROM oos_locks WHERE symbol = 'OOSTEST/USDT'")
            )
        ).scalar_one()
        return out

    out = _run(postgres_url, work)
    assert out["segments"] == ["tuning", "walk_forward", "oos"]
    assert out["again"] == ["tuning", "walk_forward", "oos"]
    assert out["second"] == "refused" and first.config_hash() in out["message"]
    assert out["oos_runs_unchanged"] is True  # the refused attempt stored nothing
    assert out["tuning_ok"] == ["tuning", "walk_forward"]
    assert out["overwrite"] == out["move"] == out["delete"] == "refused"
    assert out["lock"] == first.config_hash()


def test_the_cli_and_the_celery_task_run_backtests(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    from app.backtest import __main__ as cli
    from app.core.config import Settings
    from app.worker import tasks

    _seed_walk(postgres_url, "CLITEST/USDT", seed=44)
    settings = Settings(_env_file=None, database_url=postgres_url)
    monkeypatch.setattr("app.backtest.__main__.get_settings", lambda: settings)
    monkeypatch.setattr(tasks, "get_settings", lambda: settings)
    monkeypatch.setattr("app.backtest.runner.get_settings", lambda: settings)

    args = argparse.Namespace(
        command="run",
        symbol="CLITEST/USDT",
        timeframe="1h",
        capital="1000",
        fee_pct="0.1",
        slippage_bps="5",
        latency=0,
        judge_oos=False,
        yes=False,
    )
    assert asyncio.run(cli._main(args)) == 0
    printed = capsys.readouterr().out
    assert "[tuning]" in printed and "[walk_forward]" in printed

    again = asyncio.run(
        cli._main(argparse.Namespace(command="rerun", run_id=_latest_run(postgres_url)))
    )
    assert again == 0  # identical
    assert "identical" in capsys.readouterr().out

    runs = tasks.run_backtest_task.apply(args=("CLITEST/USDT", "1h", {"fee_pct": "0.2"})).get()
    assert [r["segment"] for r in runs] == ["tuning", "walk_forward"]  # never the locked period


def _latest_run(url: str) -> int:
    async def get(session: AsyncSession) -> int:
        return int(
            (
                await session.execute(
                    text(
                        "SELECT id FROM backtest_runs WHERE segment = 'tuning' "
                        "ORDER BY id DESC LIMIT 1"
                    )
                )
            ).scalar_one()
        )

    return _run(url, get)


def test_backtest_endpoints_list_filter_and_show_a_run(postgres_url: str, redis_url: str) -> None:
    from fastapi.testclient import TestClient

    from app.backtest.engine import BacktestConfig
    from app.backtest.runner import run_and_store
    from app.core.config import Settings
    from app.main import create_app

    _, spec = _seed_walk(postgres_url, "APITEST/USDT", seed=55)
    config = BacktestConfig("APITEST/USDT", "1h")

    async def work(session: AsyncSession) -> list[int]:
        sessions = async_sessionmaker(session.bind, expire_on_commit=False)
        runs = await run_and_store(sessions, spec, config)
        return [r.id for r in runs]

    ids = _run(postgres_url, work)
    settings = Settings(
        _env_file=None, app_env="test", database_url=postgres_url, redis_url=redis_url
    )
    with TestClient(signed_in(create_app(settings))) as client:
        listing = client.get("/backtests", params={"symbol": "APITEST/USDT"}).json()
        tuning_only = client.get(
            "/backtests", params={"symbol": "APITEST/USDT", "segment": "tuning"}
        ).json()
        detail = client.get(f"/backtests/{ids[0]}").json()
        missing = client.get("/backtests/999999")

    assert [r["segment"] for r in listing] == ["walk_forward", "tuning"]  # newest first
    assert [r["segment"] for r in tuning_only] == ["tuning"]
    first = tuning_only[0]
    assert first["symbol"] == "APITEST/USDT" and first["config_hash"] == config.config_hash()
    assert "total_return_pct" in first["metrics"] and "verdict" in first["benchmark"]
    assert detail["config"]["fee_pct"] == "0.1" and len(detail["data_fingerprint"]) == 64
    assert isinstance(detail["trades"], list) and set(detail["equity"]) == {
        "times",
        "strategy",
        "benchmark",
    }
    assert missing.status_code == 404


def test_changed_rules_cannot_re_judge_the_locked_period_and_the_cli_asks_first(
    postgres_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    from app.backtest import __main__ as cli
    from app.backtest.engine import BacktestConfig
    from app.backtest.runner import run_and_store
    from app.backtest.splits import OosLockedError
    from app.core.config import Settings

    _, spec = _seed_walk(postgres_url, "RULESCHG/USDT", seed=66)
    config = BacktestConfig("RULESCHG/USDT", "1h")
    before = config.config_hash()  # computed with the real rules code

    async def work(session: AsyncSession) -> dict[str, Any]:
        sessions = async_sessionmaker(session.bind, expire_on_commit=False)
        out: dict[str, Any] = {}
        await run_and_store(sessions, spec, config, judge_oos_period=True)
        # The owner edits the rules (simulated by a different code fingerprint) but keeps the
        # same settings: that is a different configuration and must be refused.
        monkeypatch.setattr("app.backtest.engine.strategy_fingerprint", lambda: "edited-0001")
        edited = BacktestConfig("RULESCHG/USDT", "1h")
        out["hash_changed"] = edited.config_hash() != before
        try:
            await run_and_store(sessions, spec, edited, judge_oos_period=True)
            out["edited"] = "accepted"
        except OosLockedError:
            out["edited"] = "refused"
        return out

    out = _run(postgres_url, work)
    assert out["hash_changed"] is True and out["edited"] == "refused"

    # The command line asks before spending the period.
    settings = Settings(_env_file=None, database_url=postgres_url)
    monkeypatch.setattr("app.backtest.__main__.get_settings", lambda: settings)
    args = argparse.Namespace(
        command="run",
        symbol="RULESCHG/USDT",
        timeframe="1h",
        capital="1000",
        fee_pct="0.1",
        slippage_bps="5",
        latency=0,
        judge_oos=True,
        yes=False,
    )
    assert asyncio.run(cli._main(args)) == 3
    assert "run again with --yes" in capsys.readouterr().out


def test_a_second_timeframe_shares_the_locked_start_and_too_little_history_refuses(
    postgres_url: str,
) -> None:
    from sqlalchemy import insert as core_insert

    from app.backtest.engine import BacktestConfig
    from app.backtest.runner import run_and_store
    from app.data.models import AssetClass
    from app.data.repository import get_or_create_instrument

    _, spec = _seed_walk(postgres_url, "SHARED/USDT", seed=77)
    start = datetime(2024, 1, 1, tzinfo=UTC)

    def rows(
        instrument_id: int, timeframe: str, count: int, step: timedelta, first: datetime = start
    ) -> list[dict[str, Any]]:
        return [
            {
                "instrument_id": instrument_id,
                "timeframe": timeframe,
                "ts": first + step * i,
                "open": Decimal(100 + i % 9),
                "high": Decimal(110 + i % 9),
                "low": Decimal(90 + i % 9),
                "close": Decimal(100 + (i * 7) % 11),
                "volume": Decimal(5),
            }
            for i in range(count)
        ]

    async def work(session: AsyncSession) -> dict[str, Any]:
        sessions = async_sessionmaker(session.bind, expire_on_commit=False)
        out: dict[str, Any] = {}
        iid = (await get_or_create_instrument(session, spec)).id
        await run_and_store(sessions, spec, BacktestConfig("SHARED/USDT", "1h"))
        await session.execute(
            core_insert(Candle),
            rows(iid, "1d", 1200, timedelta(days=1), datetime(2021, 1, 1, tzinfo=UTC)),
        )
        await session.commit()
        await run_and_store(sessions, spec, BacktestConfig("SHARED/USDT", "1d"))
        locks = (
            await session.execute(
                text(
                    "SELECT timeframe, oos_start FROM oos_locks "
                    "WHERE symbol = 'SHARED/USDT' ORDER BY timeframe"
                )
            )
        ).all()
        out["starts"] = {r.timeframe: r.oos_start for r in locks}
        tiny_spec = InstrumentSpec("binance", "TINY/USDT", AssetClass.CRYPTO)
        tiny = (await get_or_create_instrument(session, tiny_spec)).id
        await session.execute(core_insert(Candle), rows(tiny, "1h", 200, timedelta(hours=1)))
        await session.commit()
        try:
            await run_and_store(sessions, tiny_spec, BacktestConfig("TINY/USDT", "1h"))
            out["tiny"] = "ran"
        except ValueError as exc:
            out["tiny"] = str(exc)
        return out

    out = _run(postgres_url, work)
    assert set(out["starts"]) == {"1d", "1h"}
    assert out["starts"]["1d"] == out["starts"]["1h"]  # the same price history, the same lock
    assert "backfill at least" in out["tiny"]
