"""Celery application.

Run from apps/api (needs Redis: `pnpm infra:up`):
    uv run celery -A app.worker.celery_app worker --loglevel=info
    uv run celery -A app.worker.celery_app beat --loglevel=info
"""

from typing import Any

from celery import Celery
from celery.schedules import crontab
from celery.signals import setup_logging

from app.core.config import Settings, get_settings
from app.core.error_reporting import init_error_reporting
from app.core.logging import configure_logging
from app.risk.limits import get_risk_limits


def create_celery(settings: Settings) -> Celery:
    app = Celery(
        "aitp",
        broker=settings.celery_broker_url,
        backend=settings.celery_result_backend,
        include=["app.worker.tasks"],
    )
    app.conf.update(
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone="UTC",
        enable_utc=True,
        # Acknowledge after the task finishes, so a worker that is stopped mid-task hands
        # the task back instead of losing it. Tasks must therefore be safe to run twice.
        task_acks_late=True,
        # A task that kills its worker (e.g. out of memory) is NOT redelivered: with
        # acks_late it would otherwise crash workers in a loop. (Celery's default.)
        task_reject_on_worker_lost=False,
        # Redis redelivers an unacknowledged task after this many seconds. It must exceed
        # the longest task (backtests, training), or that task runs twice in parallel.
        broker_transport_options={"visibility_timeout": settings.task_visibility_timeout_seconds},
        worker_prefetch_multiplier=1,  # long analysis jobs: take one at a time
        result_expires=24 * 3600,
        broker_connection_retry_on_startup=True,
        worker_hijack_root_logger=False,  # keep our structlog setup
        worker_redirect_stdouts=False,  # else structlog's stdout lines would be logged twice
        beat_schedule={
            "heartbeat": {
                "task": "app.worker.tasks.heartbeat",
                "schedule": settings.heartbeat_interval_seconds,
            },
            "candle-retention": {
                "task": "app.worker.tasks.apply_candle_retention",
                "schedule": crontab(hour=3, minute=30),
            },
            # Removes article text older than NEWS_TEXT_RETENTION_DAYS.
            "news-retention": {
                "task": "app.worker.tasks.apply_news_retention",
                "schedule": crontab(hour=3, minute=45),
            },
            # Ten and forty minutes past each hour, after the candle update. The second run
            # catches a candle that was late the first time; both are safe (one signal per candle).
            "run-signals": {
                "task": "app.worker.tasks.run_signals",
                "schedule": crontab(minute="10,40"),
            },
            # Paper (simulated) fills and exits. Does nothing until a paper test is started.
            "run-paper": {
                "task": "app.worker.tasks.run_paper",
                "schedule": crontab(minute="*/5"),
            },
            # Offset from run-paper, so new fills are there. Off without Telegram settings.
            "send-alerts": {
                "task": "app.worker.tasks.send_alerts",
                "schedule": crontab(minute="3-59/5"),
            },
            "fetch-news": {
                "task": "app.worker.tasks.fetch_news",
                "schedule": crontab(minute=f"*/{settings.news_fetch_interval_minutes}"),
            },
            # Between news fetches. Does nothing without ANTHROPIC_API_KEY.
            "score-news": {
                "task": "app.worker.tasks.score_news",
                "schedule": crontab(minute="5,20,35,50"),
            },
            # Optional: does nothing without VOYAGE_API_KEY and the `ai` dependency group.
            "embed-news": {
                "task": "app.worker.tasks.embed_news",
                "schedule": crontab(minute="8,38"),
            },
            # After each signal run. Does nothing without ANTHROPIC_API_KEY.
            "explain-signals": {
                "task": "app.worker.tasks.explain_signals",
                "schedule": crontab(minute="15,45"),
            },
            # Two minutes past each hour, once the exchange has published the closed candle.
            "update-candles": {
                "task": "app.worker.tasks.update_candles",
                "schedule": crontab(minute=2),
            },
        },
    )
    return app


@setup_logging.connect
def _use_structlog(**_: Any) -> None:
    """Route Celery's logging through our structlog configuration."""
    configure_logging(get_settings())
    init_error_reporting(get_settings())
    get_risk_limits()  # a worker with an unsafe limit refuses to start, like the API


celery_app = create_celery(get_settings())
