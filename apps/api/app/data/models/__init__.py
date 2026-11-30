"""ORM models. Import every model module here so Alembic autogenerate can see it."""

from app.data.models.ai import AiCall, SignalExplanation
from app.data.models.alerts import AlertDelivery
from app.data.models.auth import AuthEvent, AuthSession, Role, User
from app.data.models.backtests import BacktestRun, OosLock
from app.data.models.market import AssetClass, Candle, Instrument, Timeframe
from app.data.models.news import NewsEmbedding, NewsFetchState, NewsItem, NewsScore
from app.data.models.paper import PaperFill, PaperOrder, PaperTest, PaperVerdict
from app.data.models.risk import KillSwitchEvent
from app.data.models.signals import Signal, SignalAction

__all__ = [
    "AiCall",
    "AlertDelivery",
    "AssetClass",
    "AuthEvent",
    "AuthSession",
    "BacktestRun",
    "Candle",
    "Instrument",
    "KillSwitchEvent",
    "NewsEmbedding",
    "NewsFetchState",
    "NewsItem",
    "NewsScore",
    "OosLock",
    "PaperFill",
    "PaperOrder",
    "PaperTest",
    "PaperVerdict",
    "Role",
    "Signal",
    "SignalAction",
    "SignalExplanation",
    "Timeframe",
    "User",
]
