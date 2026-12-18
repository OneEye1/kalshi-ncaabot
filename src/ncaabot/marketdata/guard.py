"""Safety guard for all outbound Kalshi traffic.

This module is the enforcement point for the project's core rule: the bot can only
*read* public Kalshi market data. Every request the Kalshi client makes passes
through :class:`GuardedTransport`, which rejects anything that is not

* an HTTPS ``GET`` request,
* to an allow-listed Kalshi host and API prefix,
* on an allow-listed public market-data path,
* without any authentication headers.

The checks live at the transport layer, so they also apply if someone bypasses the
client's public methods and uses the underlying ``httpx.Client`` directly.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

import httpx

ALLOWED_HOSTS: frozenset[str] = frozenset({"external-api.kalshi.com", "api.elections.kalshi.com"})
API_PREFIX = "/trade-api/v2"
ALLOWED_METHODS: frozenset[str] = frozenset({"GET"})

# Kalshi tickers: upper-case letters, digits, and . _ - separators.
_T = r"[A-Z0-9][A-Z0-9._-]{0,127}"

# Public market-data paths, relative to API_PREFIX. Anchored full matches only.
ALLOWED_PATH_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p)
    for p in (
        r"/exchange/status",
        r"/series",
        rf"/series/{_T}",
        rf"/series/{_T}/markets/{_T}/candlesticks",
        r"/events",
        rf"/events/{_T}",
        r"/markets",
        rf"/markets/{_T}",
        rf"/markets/{_T}/orderbook",
        r"/markets/trades",
        r"/historical/cutoff",
        r"/historical/markets",
        rf"/historical/markets/{_T}",
        rf"/historical/markets/{_T}/candlesticks",
        r"/historical/trades",
    )
)

# Defence in depth: path segments that indicate account or trading functionality.
# Any of these anywhere in the path is rejected even if a pattern above matched.
FORBIDDEN_SEGMENTS: frozenset[str] = frozenset(
    {
        "portfolio",
        "orders",
        "order",
        "fills",
        "positions",
        "balance",
        "api_keys",
        "communications",
        "rfqs",
        "quotes",
        "order_groups",
        "settlements",
        "deposits",
        "withdrawals",
        "transfers",
        "subaccounts",
    }
)

# Any header that could carry credentials. The client never sets these.
FORBIDDEN_HEADER_PREFIXES: tuple[str, ...] = (
    "authorization",
    "kalshi-access",
    "cookie",
    "x-api-key",
)


class ForbiddenRequestError(RuntimeError):
    """Raised when a request would violate the read-only market-data policy."""


def validate_base_url(base_url: str) -> str:
    """Return the normalised base URL, or raise if it is not an allow-listed Kalshi API."""
    parts = urlsplit(base_url)
    if parts.scheme != "https":
        raise ForbiddenRequestError(f"Kalshi base URL must use https: {base_url!r}")
    if parts.hostname not in ALLOWED_HOSTS:
        raise ForbiddenRequestError(f"Kalshi host not allow-listed: {parts.hostname!r}")
    if parts.path.rstrip("/") != API_PREFIX:
        raise ForbiddenRequestError(f"Kalshi base URL must end with {API_PREFIX}: {base_url!r}")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ForbiddenRequestError("Kalshi base URL must not carry credentials, query or fragment")
    return f"https://{parts.hostname}{API_PREFIX}"


def is_allowed_path(api_path: str) -> bool:
    """True if ``api_path`` (relative to the API prefix, no query) is public market data."""
    segments = [s for s in api_path.lower().split("/") if s]
    if any(s in FORBIDDEN_SEGMENTS for s in segments):
        return False
    return any(p.fullmatch(api_path) for p in ALLOWED_PATH_PATTERNS)


def check_request(request: httpx.Request) -> None:
    """Raise :class:`ForbiddenRequestError` unless ``request`` is a permitted read."""
    if request.method.upper() not in ALLOWED_METHODS:
        raise ForbiddenRequestError(f"HTTP method not allowed: {request.method}")
    url = request.url
    if url.scheme != "https":
        raise ForbiddenRequestError(f"Only https is allowed: {url}")
    if url.host not in ALLOWED_HOSTS:
        raise ForbiddenRequestError(f"Host not allow-listed: {url.host!r}")
    if url.userinfo:
        raise ForbiddenRequestError("Credentials in URL are not allowed")
    path = url.path
    if not path.startswith(API_PREFIX + "/"):
        raise ForbiddenRequestError(f"Path outside {API_PREFIX}: {path!r}")
    api_path = path[len(API_PREFIX) :]
    if not is_allowed_path(api_path):
        raise ForbiddenRequestError(f"Path not on the public market-data allow-list: {api_path!r}")
    for name in request.headers:
        if name.lower().startswith(FORBIDDEN_HEADER_PREFIXES):
            raise ForbiddenRequestError(f"Authentication header not allowed: {name}")
    if request.content:
        raise ForbiddenRequestError("Request bodies are not allowed")


class GuardedTransport(httpx.BaseTransport):
    """An httpx transport that validates every request before sending it."""

    def __init__(self, inner: httpx.BaseTransport | None = None) -> None:
        self._inner = inner if inner is not None else httpx.HTTPTransport(retries=0)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        check_request(request)
        return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()
