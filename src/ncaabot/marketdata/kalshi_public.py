"""Read-only client for Kalshi's public market-data API.

STRUCTURALLY INCAPABLE OF TRADING:

* holds no credentials and has no request-signing code;
* exposes only read methods, all of which issue ``GET`` requests;
* routes every request through :class:`~ncaabot.marketdata.guard.GuardedTransport`,
  which rejects non-GET methods, non-allow-listed hosts/paths, auth headers and
  request bodies - even if the underlying ``httpx.Client`` is used directly.

Do not add order, portfolio or account functionality here or anywhere else in the
project. ``tests/test_safety.py`` enforces this.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import httpx

from ncaabot import __version__
from ncaabot.marketdata.guard import GuardedTransport, validate_base_url
from ncaabot.marketdata.models import Candlestick, Event, Market, OrderBook, Series, Trade

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://external-api.kalshi.com/trade-api/v2"
MBB_SERIES = "KXNCAAMBGAME"
WBB_SERIES = "KXNCAAWBGAME"
NCAA_SERIES = (MBB_SERIES, WBB_SERIES)

_TICKER_RE = re.compile(r"[A-Z0-9][A-Z0-9._-]{0,127}")
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
_MAX_PAGE_LIMIT = 1000


class KalshiAPIError(RuntimeError):
    def __init__(self, status_code: int, path: str, body: str) -> None:
        super().__init__(f"Kalshi API {status_code} on GET {path}: {body[:300]}")
        self.status_code = status_code
        self.path = path


def _ticker(t: str) -> str:
    if not isinstance(t, str) or not _TICKER_RE.fullmatch(t):
        raise ValueError(f"invalid Kalshi ticker: {t!r}")
    return t


class _RateLimiter:
    """Minimum-interval limiter (thread-safe)."""

    def __init__(self, max_rps: float, clock: Callable[[], float], sleep: Callable[[float], None]):
        self._interval = 1.0 / max_rps
        self._clock, self._sleep = clock, sleep
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self) -> None:
        with self._lock:
            now = self._clock()
            if now < self._next:
                self._sleep(self._next - now)
                now = self._next
            self._next = now + self._interval


class KalshiPublicClient:
    """GET-only client for Kalshi public market data. Use as a context manager."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        *,
        max_rps: float = 8.0,
        timeout_s: float = 15.0,
        max_retries: int = 4,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base_url = validate_base_url(base_url)
        self._max_retries = max_retries
        self._sleep = sleep
        self._limiter = _RateLimiter(max_rps, clock, sleep)
        self._http = httpx.Client(
            base_url=self.base_url,
            transport=GuardedTransport(transport),
            timeout=timeout_s,
            headers={"Accept": "application/json", "User-Agent": f"ncaabot-research/{__version__}"},
            follow_redirects=False,
        )

    @classmethod
    def from_settings(cls, settings: Any = None) -> KalshiPublicClient:
        if settings is None:
            from ncaabot.config import get_settings

            settings = get_settings()
        return cls(
            settings.kalshi_base_url,
            max_rps=settings.kalshi_max_rps,
            timeout_s=settings.kalshi_timeout_s,
            max_retries=settings.kalshi_max_retries,
        )

    # -- lifecycle -----------------------------------------------------------------
    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> KalshiPublicClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- transport -----------------------------------------------------------------
    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        attempt = 0
        while True:
            self._limiter.wait()
            try:
                resp = self._http.get(path, params=clean)
            except httpx.TransportError as e:
                if attempt >= self._max_retries:
                    raise
                delay = min(2.0**attempt, 30.0)
                log.warning("Kalshi GET %s transport error (%s); retry in %.1fs", path, e, delay)
            else:
                if resp.status_code == 200:
                    return resp.json()
                if resp.status_code not in _RETRY_STATUS or attempt >= self._max_retries:
                    raise KalshiAPIError(resp.status_code, path, resp.text)
                delay = min(2.0**attempt, 30.0)
                retry_after = resp.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    delay = max(delay, float(retry_after))
                log.warning("Kalshi GET %s -> %s; retry in %.1fs", path, resp.status_code, delay)
            attempt += 1
            self._sleep(delay)

    def _paginate(
        self, path: str, key: str, params: dict[str, Any], max_items: int | None
    ) -> Iterator[dict[str, Any]]:
        params = dict(params)
        params.setdefault(
            "limit", _MAX_PAGE_LIMIT if max_items is None else min(max_items, _MAX_PAGE_LIMIT)
        )
        seen = 0
        cursor: str | None = None
        while True:
            data = self._get(path, {**params, "cursor": cursor})
            for item in data.get(key) or []:
                yield item
                seen += 1
                if max_items is not None and seen >= max_items:
                    return
            cursor = data.get("cursor") or None
            if not cursor:
                return

    # -- exchange / series / events -----------------------------------------------
    def get_exchange_status(self) -> dict[str, Any]:
        return self._get("/exchange/status")

    def get_series(self, series_ticker: str) -> Series:
        d = self._get(f"/series/{_ticker(series_ticker)}")["series"]
        return Series(**d, raw=d)

    def get_event(self, event_ticker: str) -> tuple[Event, list[Market]]:
        d = self._get(f"/events/{_ticker(event_ticker)}")
        e = d["event"]
        meta = e.get("product_metadata") or {}
        event = Event(**e, competition=meta.get("competition"), raw=e)
        return event, [Market.from_api(m) for m in d.get("markets") or []]

    def iter_events(
        self,
        *,
        series_ticker: str | None = None,
        status: str | None = None,
        max_items: int | None = None,
    ) -> Iterator[Event]:
        """Iterate events (games). ``status`` is one of open/closed/settled."""
        params = {"series_ticker": series_ticker and _ticker(series_ticker), "status": status}
        params["limit"] = 200 if max_items is None else min(max_items, 200)  # /events max is 200
        for e in self._paginate("/events", "events", params, max_items):
            meta = e.get("product_metadata") or {}
            yield Event(**e, competition=meta.get("competition"), raw=e)

    # -- markets ------------------------------------------------------------------
    def iter_markets(
        self,
        *,
        series_ticker: str | None = None,
        event_ticker: str | None = None,
        status: str | None = None,
        min_close_ts: int | None = None,
        max_close_ts: int | None = None,
        max_items: int | None = None,
    ) -> Iterator[Market]:
        """Iterate markets. ``status`` is one of unopened/open/closed/settled (query filter)."""
        params = {
            "series_ticker": series_ticker and _ticker(series_ticker),
            "event_ticker": event_ticker and _ticker(event_ticker),
            "status": status,
            "min_close_ts": min_close_ts,
            "max_close_ts": max_close_ts,
        }
        for m in self._paginate("/markets", "markets", params, max_items):
            yield Market.from_api(m)

    def get_market(self, ticker: str) -> Market:
        return Market.from_api(self._get(f"/markets/{_ticker(ticker)}")["market"])

    def get_orderbook(self, ticker: str, depth: int | None = None) -> OrderBook:
        fetched_at = datetime.now(UTC)
        d = self._get(f"/markets/{_ticker(ticker)}/orderbook", {"depth": depth})
        return OrderBook.from_api(ticker, d, fetched_at)

    def get_candlesticks(
        self, series_ticker: str, ticker: str, start_ts: int, end_ts: int, period_interval: int = 60
    ) -> list[Candlestick]:
        """OHLC of yes_bid / yes_ask / trade price. ``period_interval`` in minutes (1, 60, 1440)."""
        d = self._get(
            f"/series/{_ticker(series_ticker)}/markets/{_ticker(ticker)}/candlesticks",
            {"start_ts": start_ts, "end_ts": end_ts, "period_interval": period_interval},
        )
        return [Candlestick.from_api(c) for c in d.get("candlesticks") or []]

    def iter_trades(
        self,
        ticker: str,
        *,
        min_ts: int | None = None,
        max_ts: int | None = None,
        max_items: int | None = None,
    ) -> Iterator[Trade]:
        params = {"ticker": _ticker(ticker), "min_ts": min_ts, "max_ts": max_ts}
        for t in self._paginate("/markets/trades", "trades", params, max_items):
            yield Trade.from_api(t)

    # -- historical archive (markets settled before the cutoff) -------------------
    def get_historical_cutoff(self) -> dict[str, Any]:
        return self._get("/historical/cutoff")

    def iter_historical_markets(
        self,
        *,
        series_ticker: str | None = None,
        event_ticker: str | None = None,
        max_items: int | None = None,
    ) -> Iterator[Market]:
        params = {
            "series_ticker": series_ticker and _ticker(series_ticker),
            "event_ticker": event_ticker and _ticker(event_ticker),
        }
        for m in self._paginate("/historical/markets", "markets", params, max_items):
            yield Market.from_api(m)

    def get_historical_market(self, ticker: str) -> Market:
        return Market.from_api(self._get(f"/historical/markets/{_ticker(ticker)}")["market"])

    def get_historical_candlesticks(
        self, ticker: str, start_ts: int, end_ts: int, period_interval: int = 60
    ) -> list[Candlestick]:
        d = self._get(
            f"/historical/markets/{_ticker(ticker)}/candlesticks",
            {"start_ts": start_ts, "end_ts": end_ts, "period_interval": period_interval},
        )
        return [Candlestick.from_api(c) for c in d.get("candlesticks") or []]

    def iter_historical_trades(
        self,
        ticker: str,
        *,
        min_ts: int | None = None,
        max_ts: int | None = None,
        max_items: int | None = None,
    ) -> Iterator[Trade]:
        params = {"ticker": _ticker(ticker), "min_ts": min_ts, "max_ts": max_ts}
        for t in self._paginate("/historical/trades", "trades", params, max_items):
            yield Trade.from_api(t)
