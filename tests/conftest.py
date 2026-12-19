from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest

from ncaabot.marketdata.kalshi_public import KalshiPublicClient

# Shared paper-trading fixtures (engine, kalshi, now, paper).
pytest_plugins = ["paper_fixtures"]

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
def make_client() -> Callable[[Handler], KalshiPublicClient]:
    """Build a client whose (guarded) transport is backed by a mock handler. No network."""
    clients: list[KalshiPublicClient] = []

    def _make(handler: Handler, **kw: object) -> KalshiPublicClient:
        c = KalshiPublicClient(
            transport=httpx.MockTransport(handler), sleep=lambda _s: None, max_rps=1000, **kw
        )
        clients.append(c)
        return c

    yield _make
    for c in clients:
        c.close()
