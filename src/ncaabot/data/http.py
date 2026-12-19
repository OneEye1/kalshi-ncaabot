"""Small GET-only HTTP helper for third-party data providers (ESPN, sportsdataverse).

Not used for Kalshi (which has its own guarded client). Hosts are allow-listed per
provider; only GET is exposed. Retries with backoff on 429/5xx and transport errors.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

import httpx

log = logging.getLogger(__name__)
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


def _is_kalshi(host: str) -> bool:
    return "kalshi" in host.lower()


class ProviderHTTPError(RuntimeError):
    def __init__(self, status_code: int, url: str) -> None:
        super().__init__(f"HTTP {status_code} for {url}")
        self.status_code = status_code
        self.url = url


class ProviderHttp:
    def __init__(
        self,
        allowed_hosts: frozenset[str],
        *,
        max_rps: float = 3.0,
        timeout_s: float = 30.0,
        max_retries: int = 4,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        follow_redirect_hosts: frozenset[str] = frozenset(),
    ) -> None:
        if any(_is_kalshi(h) for h in allowed_hosts | follow_redirect_hosts):
            raise PermissionError("Kalshi is reachable only through KalshiPublicClient")
        self._allowed = allowed_hosts
        self._redirect_hosts = follow_redirect_hosts
        self._interval = 1.0 / max_rps
        self._next = 0.0
        self._lock = threading.Lock()
        self._sleep = sleep
        self._max_retries = max_retries
        self._http = httpx.Client(
            timeout=timeout_s,
            transport=transport,
            # httpx's standard User-Agent: ESPN rejects agents containing "bot".
            follow_redirects=False,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> ProviderHttp:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _throttle(self) -> None:
        with self._lock:
            now = time.monotonic()
            if now < self._next:
                self._sleep(self._next - now)
                now = self._next
            self._next = now + self._interval

    def _check(self, url: httpx.URL, allowed: frozenset[str]) -> None:
        if url.scheme != "https" or url.host not in allowed:
            raise PermissionError(f"host not allow-listed for this provider: {url}")
        if _is_kalshi(url.host):
            raise PermissionError("Kalshi is reachable only through KalshiPublicClient")

    def get(self, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
        """GET with retries. Follows redirects only to explicitly allowed hosts."""
        target = httpx.URL(url, params=params)
        self._check(target, self._allowed)
        attempt = 0
        while True:
            self._throttle()
            try:
                resp = self._http.get(target)
                hops = 0
                while resp.is_redirect and hops < 5:
                    nxt = resp.next_request
                    assert nxt is not None
                    self._check(nxt.url, self._allowed | self._redirect_hosts)
                    resp = self._http.get(nxt.url)
                    hops += 1
            except httpx.TransportError as e:
                if attempt >= self._max_retries:
                    raise
                delay = min(2.0**attempt, 30.0)
                log.warning("GET %s transport error (%s); retry in %.0fs", target, e, delay)
            else:
                if resp.status_code == 200:
                    return resp
                if resp.status_code not in _RETRY_STATUS or attempt >= self._max_retries:
                    raise ProviderHTTPError(resp.status_code, str(target))
                delay = min(2.0**attempt, 30.0)
                log.warning("GET %s -> %s; retry in %.0fs", target, resp.status_code, delay)
            attempt += 1
            self._sleep(delay)

    def get_json(self, url: str, params: dict[str, Any] | None = None) -> Any:
        return self.get(url, params).json()
