"""Embeddings with a fake embedder: no Voyage call is ever made."""

from decimal import Decimal

import pytest

from app.ai.ledger import Limits
from app.core.config import Settings
from app.news.embeddings import embed_batch
from app.worker.tasks import embed_news
from tests.ai_fakes import MemoryLedger

LIMITS = Limits(Decimal(1), Decimal(1), {"embedding": 2})


class FakeEmbedder:
    model = "voyage-4-lite"

    def __init__(self, size: int = 1024, error: Exception | None = None) -> None:
        self.size, self.error, self.calls = size, error, 0

    async def embed(self, texts: list[str]) -> tuple[list[list[float]], int]:
        self.calls += 1
        if self.error:
            raise self.error
        return [[1.0] * self.size for _ in texts], 1_000_000


async def test_embedding_cost_is_recorded_and_the_cap_applies() -> None:
    ledger, embedder = MemoryLedger(), FakeEmbedder()

    results = [await embed_batch(embedder, ledger, LIMITS, ["a"]) for _ in range(3)]

    assert [r is not None for r in results] == [True, True, False]
    assert embedder.calls == 2
    assert ledger.rows[0].cost == Decimal("0.02")


@pytest.mark.parametrize(
    ("embedder", "status"),
    [(FakeEmbedder(error=TimeoutError()), "unknown"), (FakeEmbedder(size=3), "ok")],
)
async def test_failures_and_wrong_shapes_give_nothing(embedder: FakeEmbedder, status: str) -> None:
    ledger = MemoryLedger()

    assert await embed_batch(embedder, ledger, LIMITS, ["a"]) is None
    assert ledger.rows[0].status == status


def test_the_task_is_off_without_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VOYAGE_API_KEY", raising=False)
    monkeypatch.setattr("app.worker.tasks.get_settings", lambda: Settings(_env_file=None))

    assert embed_news.apply().get() == 0
