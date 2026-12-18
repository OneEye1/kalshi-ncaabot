"""Persistence helpers for Kalshi market data (portable across SQLite/PostgreSQL)."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ncaabot.db.models import KalshiEvent, KalshiMarket, KalshiSeries, MarketSnapshot, utcnow
from ncaabot.marketdata.models import Event, Market, OrderBook, Series


def upsert_series(s: Session, series: Series) -> KalshiSeries:
    row = s.get(KalshiSeries, series.ticker) or KalshiSeries(ticker=series.ticker)
    row.title = series.title
    row.category = series.category
    row.fee_type = series.fee_type
    row.fee_multiplier = series.fee_multiplier
    row.settlement_sources = series.settlement_sources
    row.raw = series.raw
    row.fetched_at = utcnow()
    s.add(row)
    return row


def upsert_event(s: Session, event: Event) -> KalshiEvent:
    row = s.get(KalshiEvent, event.event_ticker) or KalshiEvent(event_ticker=event.event_ticker)
    row.series_ticker = event.series_ticker
    row.title = event.title
    row.sub_title = event.sub_title
    row.competition = event.competition
    row.raw = event.raw
    s.add(row)
    return row


def upsert_market(s: Session, m: Market, series_ticker: str) -> KalshiMarket:
    row = s.get(KalshiMarket, m.ticker) or KalshiMarket(ticker=m.ticker)
    row.event_ticker = m.event_ticker
    row.series_ticker = series_ticker
    row.title = m.title
    row.yes_sub_title = m.yes_sub_title
    row.no_sub_title = m.no_sub_title
    row.kalshi_team_id = m.kalshi_team_id
    row.status = m.status
    row.open_time = m.open_time
    row.close_time = m.close_time
    row.occurrence_datetime = m.occurrence_datetime
    row.expected_expiration_time = m.expected_expiration_time
    row.tick_size = m.tick_size
    row.result = m.result
    row.settlement_value = m.settlement_value
    row.rules_primary = m.rules_primary
    row.raw = m.raw
    s.add(row)
    return row


def add_orderbook_snapshot(
    s: Session, book: OrderBook, market_status: str | None
) -> MarketSnapshot:
    by, ya = book.best_yes_bid, book.best_yes_ask
    nb, na = book.best_no_bid, book.best_no_ask
    snap = MarketSnapshot(
        ticker=book.ticker,
        captured_at=book.fetched_at,
        source="orderbook",
        market_status=market_status,
        yes_bid=by and by.price,
        yes_bid_size=by and by.size,
        yes_ask=ya and ya.price,
        yes_ask_size=ya and ya.size,
        no_bid=nb and nb.price,
        no_bid_size=nb and nb.size,
        no_ask=na and na.price,
        no_ask_size=na and na.size,
        orderbook=book.to_json(),
    )
    s.add(snap)
    return snap


def add_market_snapshot(s: Session, m: Market, captured_at: datetime) -> MarketSnapshot:
    """Top-of-book snapshot from a /markets listing (no depth)."""
    snap = MarketSnapshot(
        ticker=m.ticker,
        captured_at=captured_at,
        source="market",
        market_status=m.status,
        yes_bid=m.yes_bid,
        yes_bid_size=m.yes_bid_size,
        yes_ask=m.yes_ask,
        yes_ask_size=m.yes_ask_size,
        no_bid=m.no_bid,
        no_ask=m.no_ask,
        last_price=m.last_price,
        volume=m.volume,
        open_interest=m.open_interest,
    )
    s.add(snap)
    return snap


def latest_snapshot(s: Session, ticker: str, source: str | None = None) -> MarketSnapshot | None:
    q = select(MarketSnapshot).where(MarketSnapshot.ticker == ticker)
    if source:
        q = q.where(MarketSnapshot.source == source)
    return s.scalars(q.order_by(MarketSnapshot.captured_at.desc()).limit(1)).first()
