"""Read-only Kalshi market data. Nothing in this package can place orders."""

from ncaabot.marketdata.guard import ForbiddenRequestError
from ncaabot.marketdata.kalshi_public import (
    MBB_SERIES,
    NCAA_SERIES,
    WBB_SERIES,
    KalshiAPIError,
    KalshiPublicClient,
)

__all__ = [
    "MBB_SERIES",
    "NCAA_SERIES",
    "WBB_SERIES",
    "ForbiddenRequestError",
    "KalshiAPIError",
    "KalshiPublicClient",
]
