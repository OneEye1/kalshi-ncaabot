"""ORM models. Phase 2 covers Kalshi market-data storage only; team, game, model,
and paper-ledger tables arrive in later phases via Alembic migrations."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, Integer, MetaData, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from ncaabot.db.types import ExactDecimal, UTCDateTime

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


Price = ExactDecimal(10, 4)  # USD per contract
Qty = ExactDecimal(18, 2)  # contract counts (Kalshi *_fp fields)


class KalshiSeries(Base):
    """A Kalshi series (e.g. KXNCAAMBGAME). Fee parameters are read at runtime and stored here."""

    __tablename__ = "kalshi_series"

    ticker: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(256), default="")
    category: Mapped[str] = mapped_column(String(64), default="")
    fee_type: Mapped[str] = mapped_column(String(64))
    fee_multiplier: Mapped[Decimal] = mapped_column(ExactDecimal(10, 4))
    settlement_sources: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    raw: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    fetched_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class KalshiEvent(Base):
    """A Kalshi event: one game (two mutually exclusive team markets)."""

    __tablename__ = "kalshi_events"

    event_ticker: Mapped[str] = mapped_column(String(128), primary_key=True)
    series_ticker: Mapped[str] = mapped_column(ForeignKey("kalshi_series.ticker"), index=True)
    title: Mapped[str] = mapped_column(String(256), default="")
    sub_title: Mapped[str] = mapped_column(String(256), default="")
    competition: Mapped[str | None] = mapped_column(String(128))
    raw: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    markets: Mapped[list[KalshiMarket]] = relationship(back_populates="event")


class KalshiMarket(Base):
    """A Kalshi market: 'Team X wins'. Latest known state; history lives in snapshots."""

    __tablename__ = "kalshi_markets"

    ticker: Mapped[str] = mapped_column(String(128), primary_key=True)
    event_ticker: Mapped[str] = mapped_column(ForeignKey("kalshi_events.event_ticker"), index=True)
    series_ticker: Mapped[str] = mapped_column(ForeignKey("kalshi_series.ticker"), index=True)
    title: Mapped[str] = mapped_column(String(256), default="")
    yes_sub_title: Mapped[str] = mapped_column(String(256), default="")
    no_sub_title: Mapped[str] = mapped_column(String(256), default="")
    kalshi_team_id: Mapped[str | None] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(32), index=True)
    open_time: Mapped[datetime | None] = mapped_column(UTCDateTime)
    close_time: Mapped[datetime | None] = mapped_column(UTCDateTime)
    occurrence_datetime: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    expected_expiration_time: Mapped[datetime | None] = mapped_column(UTCDateTime)
    tick_size: Mapped[Decimal | None] = mapped_column(Price)
    result: Mapped[str] = mapped_column(String(16), default="")
    settlement_value: Mapped[Decimal | None] = mapped_column(Price)
    rules_primary: Mapped[str] = mapped_column(Text, default="")
    raw: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    event: Mapped[KalshiEvent] = relationship(back_populates="markets")


class MarketSnapshot(Base):
    """A timestamped observation of a market's prices and (optionally) full order book.

    These are REAL Kalshi market data, used later for simulated fills and backtests.
    """

    __tablename__ = "market_snapshots"
    __table_args__ = (
        UniqueConstraint("ticker", "captured_at", "source", name="uq_market_snapshots_obs"),
        Index("ix_market_snapshots_ticker_captured", "ticker", "captured_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticker: Mapped[str] = mapped_column(ForeignKey("kalshi_markets.ticker"))
    captured_at: Mapped[datetime] = mapped_column(UTCDateTime)
    source: Mapped[str] = mapped_column(String(16))  # "orderbook" | "market"
    market_status: Mapped[str | None] = mapped_column(String(32))
    yes_bid: Mapped[Decimal | None] = mapped_column(Price)
    yes_bid_size: Mapped[Decimal | None] = mapped_column(Qty)
    yes_ask: Mapped[Decimal | None] = mapped_column(Price)
    yes_ask_size: Mapped[Decimal | None] = mapped_column(Qty)
    no_bid: Mapped[Decimal | None] = mapped_column(Price)
    no_bid_size: Mapped[Decimal | None] = mapped_column(Qty)
    no_ask: Mapped[Decimal | None] = mapped_column(Price)
    no_ask_size: Mapped[Decimal | None] = mapped_column(Qty)
    last_price: Mapped[Decimal | None] = mapped_column(Price)
    volume: Mapped[Decimal | None] = mapped_column(Qty)
    open_interest: Mapped[Decimal | None] = mapped_column(Qty)
    orderbook: Mapped[dict[str, Any] | None] = mapped_column(JSON)
