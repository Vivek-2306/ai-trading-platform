"""What each role may do. The one place that says so."""

import enum

from app.data.models import Role


class Permission(enum.StrEnum):
    MARKET_READ = "market:read"  # prices, charts, signals, backtests, data quality
    PORTFOLIO_READ = "portfolio:read"  # capital, position sizes, amounts, paper trading
    RISK_OPERATE = "risk:operate"  # the kill switch
    USERS_MANAGE = "users:manage"


_ADMIN = frozenset({Permission.MARKET_READ, Permission.PORTFOLIO_READ, Permission.RISK_OPERATE})
ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.SUPER_ADMIN: frozenset(Permission),
    Role.ADMIN: _ADMIN,
    Role.VIEWER: frozenset({Permission.MARKET_READ}),
}


def permissions_for(role: str) -> frozenset[Permission]:
    """Nothing for a role this code does not know."""
    try:
        return ROLE_PERMISSIONS[Role(role)]
    except ValueError:
        return frozenset()
