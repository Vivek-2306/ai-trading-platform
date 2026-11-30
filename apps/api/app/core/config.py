"""Application settings, loaded from environment variables (and the repo-root env file in dev)."""

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


def _find_repo_root(start: Path) -> Path | None:
    """The monorepo root (has pnpm-workspace.yaml), or None when running outside it (Docker)."""
    for folder in start.parents:
        if (folder / "pnpm-workspace.yaml").is_file():
            return folder
    return None


REPO_ROOT = _find_repo_root(Path(__file__).resolve())
# In the repo, load the root env file for local dev; in a container, env vars only.
ENV_FILE = REPO_ROOT / ".env" if REPO_ROOT else None


class Settings(BaseSettings):
    """Typed settings. Every field maps to an upper-case environment variable."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "trading-api"
    app_env: Literal["development", "test", "production"] = "development"
    log_level: Literal["debug", "info", "warning", "error"] = "info"
    # Optional rotating JSON log file (e.g. logs/api.log). Off by default.
    log_file: str | None = None
    # Optional error reporting. Off unless set; no personal data is sent.
    sentry_dsn: str | None = None
    trading_mode: Literal["paper", "live"] = "paper"

    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"]
    )

    # Set by CI / the Docker build so /version can report exactly what is running.
    git_sha: str | None = None

    # Dev default matches infra/docker-compose.dev.yml; production always sets DATABASE_URL.
    database_url: str = "postgresql+asyncpg://trading:trading_dev@localhost:5432/trading"
    database_pool_size: int = Field(default=5, ge=1, le=50)
    # Cache, live prices and pub/sub (the Celery broker uses CELERY_BROKER_URL).
    redis_url: str = "redis://localhost:6379/0"

    # Sign-in sessions: each ends this long after sign-in, or sooner if left unused.
    auth_session_hours: int = Field(default=168, ge=1, le=720)
    auth_idle_minutes: int = Field(default=720, ge=5, le=10080)

    # Background jobs. Separate Redis databases keep queues, results and cache apart.
    celery_broker_url: str = "redis://localhost:6379/1"
    celery_result_backend: str = "redis://localhost:6379/2"
    heartbeat_interval_seconds: float = Field(default=60, ge=5)
    # Longer than the longest background task (6 h default); see celery_app.py.
    task_visibility_timeout_seconds: int = Field(default=6 * 3600, ge=60)
    # AI. Keys are optional until a feature needs them; SecretStr keeps them out of logs and reprs.
    anthropic_api_key: SecretStr | None = None
    voyage_api_key: SecretStr | None = None
    # Gold (XAU/USD) candles from Twelve Data. Optional: without it, gold uses PAXG/USDT on Binance.
    twelve_data_api_key: SecretStr | None = None
    # Telegram alerts (send-only). Off unless both are set. The chat ID is personal: kept secret.
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: SecretStr | None = None
    ai_model_bulk: str = "claude-haiku-5-5"  # cheap, high-volume work such as news tagging
    ai_model_reasoning: str = "claude-opus-5-5"  # final reasoning on a signal
    # AI spend cap, per UTC month and day. Calls are refused once a limit would be passed.
    # Low defaults on purpose; set your own in the env file. 0 turns paid calls off.
    ai_monthly_budget_usd: Decimal = Field(default=Decimal("5"), ge=0, le=200)
    ai_daily_budget_usd: Decimal = Field(default=Decimal("0.50"), ge=0, le=20)
    ai_max_explanations_per_day: int = Field(default=5, ge=0, le=100)
    ai_embedding_model: str = "voyage-4-lite"  # used only with VOYAGE_API_KEY
    ai_max_embedding_batches_per_day: int = Field(default=100, ge=0, le=1000)
    ai_max_news_scored_per_day: int = Field(default=300, ge=0, le=3000)
    # News. RSS needs no key; Finnhub's free tier is used only when a key is set.
    finnhub_api_key: SecretStr | None = None
    news_rss_feeds: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: [
            "https://www.coindesk.com/arc/outboundfeeds/rss/",
            "https://cointelegraph.com/rss",
            "https://decrypt.co/feed",
        ]
    )
    news_fetch_interval_minutes: int = Field(default=15, ge=5, le=60)
    # Reading news that was last fetched longer ago than this asks the worker to fetch now,
    # at most once per gap however many people are reading.
    news_stale_minutes: int = Field(default=5, ge=1, le=1440)
    news_refresh_min_gap_seconds: int = Field(default=300, ge=60, le=3600)
    # Article text (title, summary, link) older than this, counted from when the article was
    # first seen, is removed daily and cannot be recovered. Dates, source and ratings are kept.
    # 0 keeps the text forever; a shorter period than 30 days is refused.
    news_text_retention_days: int = Field(default=180, ge=0, le=3650)
    # 1-minute candles older than this are deleted daily (0 keeps them forever). The 5m and 1h
    # aggregates built from them are kept. 1h and 1d candles are never deleted.
    candle_1m_retention_days: int = Field(default=90, ge=0)
    # Seconds a readiness check may wait for a dependency before calling it unavailable.
    dependency_timeout_seconds: float = Field(default=2.0, gt=0, le=30)

    @field_validator(
        "anthropic_api_key",
        "voyage_api_key",
        "twelve_data_api_key",
        "finnhub_api_key",
        "telegram_bot_token",
        "telegram_chat_id",
        "sentry_dsn",
        "log_file",
        "git_sha",
        mode="before",
    )
    @classmethod
    def _empty_means_unset(cls, value: object) -> object:
        """`ANTHROPIC_API_KEY=` in an env file means "not set", not an empty secret."""
        return None if value == "" else value

    @field_validator("news_text_retention_days")
    @classmethod
    def _retention_is_off_or_a_month(cls, days: int) -> int:
        """Removal cannot be undone, so a typo like 1 must not erase yesterday's news."""
        if 0 < days < 30:
            raise ValueError("NEWS_TEXT_RETENTION_DAYS must be 0 (keep) or at least 30")
        return days

    @field_validator("cors_origins", "news_rss_feeds", mode="before")
    @classmethod
    def _split_comma_list(cls, value: object) -> object:
        """Accept a comma-separated string (as in the env file) or a list."""
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("cors_origins")
    @classmethod
    def _reject_wildcard_origin(cls, origins: list[str]) -> list[str]:
        """The API allows credentials, so a wildcard would let any site call it as the user."""
        if "*" in origins:
            raise ValueError("CORS_ORIGINS must list exact origins; '*' is not allowed")
        return origins

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"


@lru_cache
def get_settings() -> Settings:
    """Settings for the running process, read once."""
    return Settings()
