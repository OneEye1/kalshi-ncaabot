"""Typed views of Kalshi public market data.

Prices are USD per contract as :class:`~decimal.Decimal` (Kalshi's ``*_dollars``
fields); contract counts are Decimal too (Kalshi's ``*_fp`` fixed-point fields).

Order-book convention (verified live 2026-12-18): ``GET /markets/{t}/orderbook``
returns **bids only** for each side, as ``[price, size]`` pairs sorted ascending.
A YES ask at price ``p`` is a NO bid at ``1 - p`` (and vice versa), so executable
ask ladders are derived from the opposite side's bids.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

ONE = Decimal("1")

# Empirical (Phase 3, 27.6k NCAA markets): Kalshi's expected_expiration_time (and, for
# unchanged games, occurrence_datetime) is the scheduled tip + 3h, i.e. an expected game
# END, not the tip. occurrence_datetime can also move (e.g. to the resolution time of a
# postponed game). Use ESPN's start time for the tip whenever a game mapping exists.
KALSHI_EXPIRATION_AFTER_TIP = timedelta(hours=3)


def estimated_tip(expected_expiration_time: datetime | None) -> datetime | None:
    """Kalshi-only tip estimate. Prefer the mapped ESPN start time where available."""
    if expected_expiration_time is None:
        return None
    return expected_expiration_time - KALSHI_EXPIRATION_AFTER_TIP


def _dec(v: Any) -> Decimal | None:
    if v is None or v == "":
        return None
    return Decimal(str(v))


class _Base(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class Series(_Base):
    ticker: str
    title: str = ""
    category: str = ""
    frequency: str = ""
    fee_type: str
    fee_multiplier: Decimal
    settlement_sources: list[dict[str, Any]] = Field(default_factory=list)
    contract_terms_url: str | None = None
    raw: dict[str, Any] = Field(default_factory=dict, exclude=True, repr=False)

    @field_validator("fee_multiplier", mode="before")
    @classmethod
    def _fm(cls, v: Any) -> Decimal:
        return Decimal(str(v))


class Event(_Base):
    event_ticker: str
    series_ticker: str
    title: str = ""
    sub_title: str = ""
    mutually_exclusive: bool | None = None
    competition: str | None = None
    raw: dict[str, Any] = Field(default_factory=dict, exclude=True, repr=False)


class Market(_Base):
    ticker: str
    event_ticker: str
    title: str = ""
    yes_sub_title: str = ""
    no_sub_title: str = ""
    status: str
    market_type: str = "binary"
    open_time: datetime | None = None
    close_time: datetime | None = None
    occurrence_datetime: datetime | None = None
    expected_expiration_time: datetime | None = None
    updated_time: datetime | None = None
    yes_bid: Decimal | None = None
    yes_bid_size: Decimal | None = None
    yes_ask: Decimal | None = None
    yes_ask_size: Decimal | None = None
    no_bid: Decimal | None = None
    no_ask: Decimal | None = None
    last_price: Decimal | None = None
    volume: Decimal | None = None
    volume_24h: Decimal | None = None
    open_interest: Decimal | None = None
    result: str = ""
    settlement_value: Decimal | None = None
    tick_size: Decimal | None = None
    kalshi_team_id: str | None = None
    rules_primary: str = ""
    raw: dict[str, Any] = Field(default_factory=dict, exclude=True, repr=False)

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> Market:
        ranges = d.get("price_ranges") or []
        tick = _dec(ranges[0].get("step")) if len(ranges) == 1 else None
        strike = d.get("custom_strike") or {}
        return cls(
            ticker=d["ticker"],
            event_ticker=d["event_ticker"],
            title=d.get("title", ""),
            yes_sub_title=d.get("yes_sub_title", ""),
            no_sub_title=d.get("no_sub_title", ""),
            status=d.get("status", ""),
            market_type=d.get("market_type", "binary"),
            open_time=d.get("open_time") or None,
            close_time=d.get("close_time") or None,
            occurrence_datetime=d.get("occurrence_datetime") or None,
            expected_expiration_time=d.get("expected_expiration_time") or None,
            updated_time=d.get("updated_time") or None,
            yes_bid=_dec(d.get("yes_bid_dollars")),
            yes_bid_size=_dec(d.get("yes_bid_size_fp")),
            yes_ask=_dec(d.get("yes_ask_dollars")),
            yes_ask_size=_dec(d.get("yes_ask_size_fp")),
            no_bid=_dec(d.get("no_bid_dollars")),
            no_ask=_dec(d.get("no_ask_dollars")),
            last_price=_dec(d.get("last_price_dollars")),
            volume=_dec(d.get("volume_fp")),
            volume_24h=_dec(d.get("volume_24h_fp")),
            open_interest=_dec(d.get("open_interest_fp")),
            result=d.get("result", "") or "",
            settlement_value=_dec(d.get("settlement_value_dollars")),
            tick_size=tick,
            kalshi_team_id=strike.get("basketball_team"),
            rules_primary=d.get("rules_primary", ""),
            raw=d,
        )


class PriceLevel(_Base):
    price: Decimal
    size: Decimal


class OrderBook(_Base):
    """A timestamped order-book snapshot for one market.

    ``yes_bids`` / ``no_bids`` are best-first (highest price first).
    """

    ticker: str
    fetched_at: datetime
    yes_bids: tuple[PriceLevel, ...]
    no_bids: tuple[PriceLevel, ...]

    @classmethod
    def from_api(cls, ticker: str, d: dict[str, Any], fetched_at: datetime) -> OrderBook:
        book = d.get("orderbook_fp")
        if book is None:
            raise ValueError(f"orderbook response for {ticker} has no 'orderbook_fp'")

        def levels(rows: list[list[str]] | None) -> tuple[PriceLevel, ...]:
            out = [PriceLevel(price=Decimal(p), size=Decimal(s)) for p, s in (rows or [])]
            out = [lv for lv in out if lv.size > 0]
            return tuple(sorted(out, key=lambda lv: lv.price, reverse=True))

        return cls(
            ticker=ticker,
            fetched_at=fetched_at,
            yes_bids=levels(book.get("yes_dollars")),
            no_bids=levels(book.get("no_dollars")),
        )

    @property
    def yes_asks(self) -> tuple[PriceLevel, ...]:
        """Executable prices to BUY YES, cheapest first (derived from NO bids)."""
        return tuple(PriceLevel(price=ONE - lv.price, size=lv.size) for lv in self.no_bids)

    @property
    def no_asks(self) -> tuple[PriceLevel, ...]:
        """Executable prices to BUY NO, cheapest first (derived from YES bids)."""
        return tuple(PriceLevel(price=ONE - lv.price, size=lv.size) for lv in self.yes_bids)

    @property
    def best_yes_bid(self) -> PriceLevel | None:
        return self.yes_bids[0] if self.yes_bids else None

    @property
    def best_yes_ask(self) -> PriceLevel | None:
        asks = self.yes_asks
        return asks[0] if asks else None

    @property
    def best_no_bid(self) -> PriceLevel | None:
        return self.no_bids[0] if self.no_bids else None

    @property
    def best_no_ask(self) -> PriceLevel | None:
        asks = self.no_asks
        return asks[0] if asks else None

    @property
    def yes_spread(self) -> Decimal | None:
        bid, ask = self.best_yes_bid, self.best_yes_ask
        return None if bid is None or ask is None else ask.price - bid.price

    def to_json(self) -> dict[str, Any]:
        """Compact JSON form used for snapshot storage (raw bid ladders, best-first)."""
        return {
            "yes_bids": [[str(lv.price), str(lv.size)] for lv in self.yes_bids],
            "no_bids": [[str(lv.price), str(lv.size)] for lv in self.no_bids],
        }


class Candlestick(_Base):
    end_period_ts: int
    yes_bid_open: Decimal | None = None
    yes_bid_high: Decimal | None = None
    yes_bid_low: Decimal | None = None
    yes_bid_close: Decimal | None = None
    yes_ask_open: Decimal | None = None
    yes_ask_high: Decimal | None = None
    yes_ask_low: Decimal | None = None
    yes_ask_close: Decimal | None = None
    price_close: Decimal | None = None
    price_mean: Decimal | None = None
    volume: Decimal | None = None
    open_interest: Decimal | None = None

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> Candlestick:
        """Accepts both field styles: the series endpoint uses fixed-point names
        (``close_dollars``, ``volume_fp``), the historical endpoint plain ones."""
        bid, ask, px = d.get("yes_bid") or {}, d.get("yes_ask") or {}, d.get("price") or {}

        def dollars(o: dict[str, Any], k: str) -> Decimal | None:
            return _dec(o.get(f"{k}_dollars", o.get(k)))

        def fp(k: str) -> Decimal | None:
            return _dec(d.get(f"{k}_fp", d.get(k)))

        return cls(
            end_period_ts=int(d["end_period_ts"]),
            yes_bid_open=dollars(bid, "open"),
            yes_bid_high=dollars(bid, "high"),
            yes_bid_low=dollars(bid, "low"),
            yes_bid_close=dollars(bid, "close"),
            yes_ask_open=dollars(ask, "open"),
            yes_ask_high=dollars(ask, "high"),
            yes_ask_low=dollars(ask, "low"),
            yes_ask_close=dollars(ask, "close"),
            price_close=dollars(px, "close"),
            price_mean=dollars(px, "mean"),
            volume=fp("volume"),
            open_interest=fp("open_interest"),
        )


class Trade(_Base):
    trade_id: str
    ticker: str
    created_time: datetime
    count: Decimal
    yes_price: Decimal
    no_price: Decimal
    taker_side: str

    @classmethod
    def from_api(cls, d: dict[str, Any]) -> Trade:
        return cls(
            trade_id=d["trade_id"],
            ticker=d["ticker"],
            created_time=d["created_time"],
            count=Decimal(d["count_fp"]),
            yes_price=Decimal(d["yes_price_dollars"]),
            no_price=Decimal(d["no_price_dollars"]),
            taker_side=d.get("taker_side", ""),
        )
