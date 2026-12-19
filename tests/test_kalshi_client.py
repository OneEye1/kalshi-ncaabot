from __future__ import annotations

from decimal import Decimal

import httpx
import pytest

from ncaabot.marketdata.kalshi_public import KalshiAPIError

T = "KXNCAAMBGAME-26DEC22USWUNT-UNT"

MARKET = {
    "ticker": T,
    "event_ticker": "KXNCAAMBGAME-26DEC22USWUNT",
    "title": "North Texas wins",
    "yes_sub_title": "North Texas",
    "no_sub_title": "North Texas",
    "status": "active",
    "market_type": "binary",
    "open_time": "2026-12-18T19:12:00Z",
    "close_time": "2026-12-24T19:00:00Z",
    "occurrence_datetime": "2026-12-22T22:00:00Z",
    "expected_expiration_time": "2026-12-22T22:00:00Z",
    "yes_bid_dollars": "0.9900",
    "yes_bid_size_fp": "75906.00",
    "yes_ask_dollars": "1.0000",
    "yes_ask_size_fp": "0.00",
    "no_bid_dollars": "0.0000",
    "no_ask_dollars": "0.0100",
    "last_price_dollars": "0.9900",
    "volume_fp": "2676.00",
    "open_interest_fp": "2676.00",
    "result": "",
    "price_ranges": [{"start": "0.0000", "end": "1.0000", "step": "0.0100"}],
    "custom_strike": {"basketball_team": "14ef3ee9-f9a2-4e50-907a-1777fdb8b611"},
    "rules_primary": "If North Texas wins ...",
}


def test_market_parsing(make_client) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.method == "GET"
        assert req.url.path == f"/trade-api/v2/markets/{T}"
        return httpx.Response(200, json={"market": MARKET})

    m = make_client(handler).get_market(T)
    assert m.yes_bid == Decimal("0.99")
    assert m.yes_ask_size == Decimal("0")
    assert m.tick_size == Decimal("0.01")
    assert m.kalshi_team_id == "14ef3ee9-f9a2-4e50-907a-1777fdb8b611"
    assert m.occurrence_datetime is not None and m.occurrence_datetime.tzinfo is not None
    assert m.settlement_value is None


def test_orderbook_derives_asks_from_opposite_bids(make_client) -> None:
    book_json = {
        "orderbook_fp": {
            "yes_dollars": [["0.4700", "88.00"], ["0.4900", "208.00"], ["0.5000", "0.00"]],
            "no_dollars": [["0.4500", "10.00"], ["0.4800", "5.00"]],
        }
    }

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path.endswith(f"/markets/{T}/orderbook")
        return httpx.Response(200, json=book_json)

    book = make_client(handler).get_orderbook(T)
    # bids best-first; zero-size level dropped
    assert [lv.price for lv in book.yes_bids] == [Decimal("0.49"), Decimal("0.47")]
    # YES ask = 1 - NO bid, cheapest first
    assert [(lv.price, lv.size) for lv in book.yes_asks] == [
        (Decimal("0.52"), Decimal("5")),
        (Decimal("0.55"), Decimal("10")),
    ]
    assert book.best_yes_bid.price == Decimal("0.49")
    assert book.best_yes_ask.price == Decimal("0.52")
    assert book.best_no_ask.price == Decimal("0.51")
    assert book.yes_spread == Decimal("0.03")
    assert book.fetched_at.tzinfo is not None


def test_empty_orderbook_side(make_client) -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"orderbook_fp": {"yes_dollars": [["0.1", "1"]], "no_dollars": None}}
        )

    book = make_client(handler).get_orderbook(T)
    assert book.best_yes_ask is None
    assert book.yes_spread is None


def test_malformed_orderbook_raises(make_client) -> None:
    book = make_client(lambda _r: httpx.Response(200, json={"orderbook": {}}))
    with pytest.raises(ValueError):
        book.get_orderbook(T)


def test_pagination_follows_cursor(make_client) -> None:
    pages = {
        None: {"markets": [MARKET | {"ticker": "A-1"}, MARKET | {"ticker": "A-2"}], "cursor": "c2"},
        "c2": {"markets": [MARKET | {"ticker": "A-3"}], "cursor": ""},
    }
    seen_params = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_params.append(dict(req.url.params))
        return httpx.Response(200, json=pages[req.url.params.get("cursor")])

    tickers = [
        m.ticker
        for m in make_client(handler).iter_markets(series_ticker="KXNCAAMBGAME", status="open")
    ]
    assert tickers == ["A-1", "A-2", "A-3"]
    assert seen_params[0]["series_ticker"] == "KXNCAAMBGAME"
    assert seen_params[0]["status"] == "open"
    assert "cursor" not in seen_params[0]
    assert seen_params[1]["cursor"] == "c2"


def test_max_items_stops_early(make_client) -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"markets": [MARKET] * 5, "cursor": "more"})

    assert len(list(make_client(handler).iter_markets(max_items=3))) == 3


def test_retries_on_429_then_succeeds(make_client) -> None:
    n = {"calls": 0}

    def handler(_req: httpx.Request) -> httpx.Response:
        n["calls"] += 1
        if n["calls"] < 3:
            return httpx.Response(429, headers={"Retry-After": "1"}, text="slow down")
        return httpx.Response(200, json={"market": MARKET})

    assert make_client(handler).get_market(T).ticker == T
    assert n["calls"] == 3


def test_gives_up_after_max_retries(make_client) -> None:
    client = make_client(lambda _r: httpx.Response(503, text="down"), max_retries=2)
    with pytest.raises(KalshiAPIError) as ei:
        client.get_market(T)
    assert ei.value.status_code == 503


def test_404_not_retried(make_client) -> None:
    n = {"calls": 0}

    def handler(_req: httpx.Request) -> httpx.Response:
        n["calls"] += 1
        return httpx.Response(404, text="not found")

    with pytest.raises(KalshiAPIError):
        make_client(handler).get_market(T)
    assert n["calls"] == 1


def test_series_fee_fields(make_client) -> None:
    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "series": {
                    "ticker": "KXNCAAWBGAME",
                    "title": "W",
                    "fee_type": "quadratic",
                    "fee_multiplier": 1,
                    "settlement_sources": [{"name": "ESPN"}],
                }
            },
        )

    s = make_client(handler).get_series("KXNCAAWBGAME")
    assert s.fee_type == "quadratic"
    assert s.fee_multiplier == Decimal("1")


def test_candlesticks_parsing(make_client) -> None:
    candle = {
        "end_period_ts": 1775210400,
        "open_interest": "24.00",
        "volume": "7.00",
        "price": {"close": "0.4900", "mean": "0.5129"},
        "yes_ask": {"open": "0.57", "high": "0.57", "low": "0.56", "close": "0.57"},
        "yes_bid": {"open": "0.47", "high": "0.51", "low": "0.47", "close": "0.50"},
    }

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.params["period_interval"] == "60"
        return httpx.Response(200, json={"candlesticks": [candle]})

    [c] = make_client(handler).get_historical_candlesticks(T, 1, 2)
    assert c.yes_bid_close == Decimal("0.50")
    assert c.yes_ask_low == Decimal("0.56")
    assert c.price_close == Decimal("0.49")


def test_candlesticks_parsing_fixed_point_fields(make_client) -> None:
    """The /series/.../candlesticks endpoint uses *_dollars and *_fp field names."""
    candle = {
        "end_period_ts": 1793556000,
        "open_interest_fp": "235816.38",
        "volume_fp": "9794.70",
        "price": {"close_dollars": "0.9900", "mean_dollars": "0.9800"},
        "yes_ask": {"open_dollars": "1.0000", "close_dollars": "0.6200", "low_dollars": "0.61"},
        "yes_bid": {"open_dollars": "0.9900", "close_dollars": "0.6000"},
    }

    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"candlesticks": [candle]})

    [c] = make_client(handler).get_candlesticks("KXNCAAMBGAME", T, 1, 2)
    assert c.yes_bid_close == Decimal("0.60") and c.yes_ask_close == Decimal("0.62")
    assert c.yes_ask_low == Decimal("0.61") and c.price_mean == Decimal("0.98")
    assert c.volume == Decimal("9794.70") and c.open_interest == Decimal("235816.38")


def test_rate_limiter_spaces_requests() -> None:
    from ncaabot.marketdata.kalshi_public import _RateLimiter

    t = {"now": 0.0}
    slept: list[float] = []

    def sleep(s: float) -> None:
        slept.append(s)
        t["now"] += s

    lim = _RateLimiter(4.0, clock=lambda: t["now"], sleep=sleep)
    for _ in range(3):
        lim.wait()
    assert slept == [pytest.approx(0.25), pytest.approx(0.25)]
