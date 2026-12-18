"""Live checks against the real Kalshi public API. Skipped by default; run: pytest -m live"""

from __future__ import annotations

import time

import pytest

from ncaabot.marketdata import MBB_SERIES, WBB_SERIES, KalshiAPIError, KalshiPublicClient

pytestmark = pytest.mark.live


@pytest.fixture(scope="module")
def k():
    with KalshiPublicClient(max_rps=4) as c:
        yield c


@pytest.mark.parametrize("series", [MBB_SERIES, WBB_SERIES])
def test_series_has_fee_info(k, series) -> None:
    s = k.get_series(series)
    assert s.fee_type
    assert s.fee_multiplier > 0


def test_open_markets_and_orderbook(k) -> None:
    markets = list(k.iter_markets(series_ticker=MBB_SERIES, status="open", max_items=50))
    assert markets, "no open men's NCAA markets (off-season?)"
    m = markets[0]
    assert m.event_ticker.startswith(MBB_SERIES)
    book = k.get_orderbook(m.ticker)
    for lv in book.yes_bids + book.no_bids:
        assert 0 < lv.price < 1 and lv.size > 0


def test_historical_archive(k) -> None:
    [m] = list(k.iter_historical_markets(series_ticker=MBB_SERIES, max_items=1))
    assert m.result in {"yes", "no", ""}
    end = int(m.close_time.timestamp()) if m.close_time else int(time.time())
    candles = k.get_historical_candlesticks(m.ticker, end - 3 * 86400, end, 60)
    assert isinstance(candles, list)


def test_account_endpoints_are_unreachable_from_client(k) -> None:
    from ncaabot.marketdata import ForbiddenRequestError

    with pytest.raises(ForbiddenRequestError):
        k._http.get("/portfolio/balance")
    # sanity: a bogus market 404s rather than doing anything else
    with pytest.raises(KalshiAPIError):
        k.get_market("KXNCAAMBGAME-00JAN01NOPE-NOPE")
