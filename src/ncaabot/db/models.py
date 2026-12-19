"""ORM models.

Phase 2: Kalshi market data. Phase 3: teams, games, box scores, Kalshi<->ESPN mapping,
hourly Kalshi candles, job runs. Model and paper-ledger tables arrive in later phases.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    UniqueConstraint,
)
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


# --------------------------------------------------------------------------- Phase 3


class Team(Base):
    """A team as identified by ESPN, per sport ('mbb' / 'wbb')."""

    __tablename__ = "teams"
    __table_args__ = (UniqueConstraint("sport", "espn_team_id", name="uq_teams_sport_espn"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sport: Mapped[str] = mapped_column(String(8))
    espn_team_id: Mapped[str] = mapped_column(String(16))
    location: Mapped[str] = mapped_column(String(128), default="")
    nickname: Mapped[str] = mapped_column(String(128), default="")
    display_name: Mapped[str] = mapped_column(String(160), default="")
    short_name: Mapped[str] = mapped_column(String(128), default="")
    abbreviation: Mapped[str] = mapped_column(String(16), default="")
    # True if ESPN currently lists the team in Division I (groups=50). Historical
    # D1 membership is not tracked; see DEV_LOG limitations.
    is_d1: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class TeamAlias(Base):
    """Maps an external name/identifier to a team. Source examples: 'kalshi_name',
    'kalshi_uuid', 'odds_api'. Aliases are normalised (see data.team_mapping.normalize)."""

    __tablename__ = "team_aliases"
    __table_args__ = (UniqueConstraint("sport", "source", "alias", name="uq_team_aliases_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sport: Mapped[str] = mapped_column(String(8))
    source: Mapped[str] = mapped_column(String(32))
    alias: Mapped[str] = mapped_column(String(160))
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)
    method: Mapped[str] = mapped_column(String(32), default="manual")  # manual | learned
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


def game_key(sport: str, espn_game_id: str) -> str:
    """Primary key for games. ESPN reuses old-format game IDs across men's and women's."""
    return f"{sport}:{espn_game_id}"


class Game(Base):
    """A game from ESPN (schedule + result). ``id`` = ``game_key(sport, espn_game_id)``."""

    __tablename__ = "games"
    __table_args__ = (
        Index("ix_games_sport_start", "sport", "start_time"),
        UniqueConstraint("sport", "espn_game_id", name="uq_games_sport_espn"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    espn_game_id: Mapped[str] = mapped_column(String(16))
    sport: Mapped[str] = mapped_column(String(8))
    season: Mapped[int] = mapped_column(Integer, index=True)  # ESPN season = ending year
    season_type: Mapped[int] = mapped_column(Integer)  # 2 regular, 3 postseason
    start_time: Mapped[datetime] = mapped_column(UTCDateTime)
    start_time_valid: Mapped[bool] = mapped_column(Boolean, default=True)  # False = TBD
    status: Mapped[str] = mapped_column(
        String(16)
    )  # scheduled|in_progress|final|postponed|canceled|other
    status_detail: Mapped[str] = mapped_column(String(64), default="")
    neutral_site: Mapped[bool] = mapped_column(Boolean, default=False)
    conference_game: Mapped[bool] = mapped_column(Boolean, default=False)
    home_team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)
    away_team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), index=True)
    home_score: Mapped[int | None] = mapped_column(Integer)
    away_score: Mapped[int | None] = mapped_column(Integer)
    notes: Mapped[str] = mapped_column(String(256), default="")
    source: Mapped[str] = mapped_column(String(32))  # espn_api | sdv_schedule
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class TeamGameStats(Base):
    """Per-team box score totals for one game."""

    __tablename__ = "team_game_stats"

    game_id: Mapped[str] = mapped_column(ForeignKey("games.id"), primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), primary_key=True)
    is_home: Mapped[bool] = mapped_column(Boolean)
    points: Mapped[int] = mapped_column(Integer)
    fgm: Mapped[int] = mapped_column(Integer)
    fga: Mapped[int] = mapped_column(Integer)
    fg3m: Mapped[int] = mapped_column(Integer)
    fg3a: Mapped[int] = mapped_column(Integer)
    ftm: Mapped[int] = mapped_column(Integer)
    fta: Mapped[int] = mapped_column(Integer)
    orb: Mapped[int | None] = mapped_column(Integer)
    drb: Mapped[int | None] = mapped_column(Integer)
    trb: Mapped[int | None] = mapped_column(Integer)
    ast: Mapped[int | None] = mapped_column(Integer)
    stl: Mapped[int | None] = mapped_column(Integer)
    blk: Mapped[int | None] = mapped_column(Integer)
    tov: Mapped[int | None] = mapped_column(Integer)
    pf: Mapped[int | None] = mapped_column(Integer)
    source: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class MarketGameLink(Base):
    """Kalshi market -> ESPN game + the team the market's YES side refers to.

    Only links with status 'mapped' may ever be traded.
    """

    __tablename__ = "market_game_links"

    ticker: Mapped[str] = mapped_column(ForeignKey("kalshi_markets.ticker"), primary_key=True)
    status: Mapped[str] = mapped_column(
        String(16), index=True
    )  # mapped|ambiguous|unmapped|conflict
    game_id: Mapped[str | None] = mapped_column(ForeignKey("games.id"), index=True)
    yes_team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id"))
    method: Mapped[str] = mapped_column(String(32), default="")  # exact|alias|fuzzy|partial
    confidence: Mapped[float | None] = mapped_column(Float)
    # Kalshi-estimated tip (expected_expiration - 3h) minus ESPN start
    tip_diff_minutes: Mapped[float | None] = mapped_column(Float)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class KalshiCandle(Base):
    """Kalshi OHLC candle (real historical bid/ask), for backtesting."""

    __tablename__ = "kalshi_candles"

    ticker: Mapped[str] = mapped_column(ForeignKey("kalshi_markets.ticker"), primary_key=True)
    period_minutes: Mapped[int] = mapped_column(Integer, primary_key=True)
    end_period_ts: Mapped[int] = mapped_column(Integer, primary_key=True)
    yes_bid_open: Mapped[Decimal | None] = mapped_column(Price)
    yes_bid_high: Mapped[Decimal | None] = mapped_column(Price)
    yes_bid_low: Mapped[Decimal | None] = mapped_column(Price)
    yes_bid_close: Mapped[Decimal | None] = mapped_column(Price)
    yes_ask_open: Mapped[Decimal | None] = mapped_column(Price)
    yes_ask_high: Mapped[Decimal | None] = mapped_column(Price)
    yes_ask_low: Mapped[Decimal | None] = mapped_column(Price)
    yes_ask_close: Mapped[Decimal | None] = mapped_column(Price)
    price_close: Mapped[Decimal | None] = mapped_column(Price)
    price_mean: Mapped[Decimal | None] = mapped_column(Price)
    volume: Mapped[Decimal | None] = mapped_column(Qty)
    open_interest: Mapped[Decimal | None] = mapped_column(Qty)


class KalshiBackfillState(Base):
    """Tracks which markets have had their candle history backfilled (resumable)."""

    __tablename__ = "kalshi_backfill_state"

    ticker: Mapped[str] = mapped_column(ForeignKey("kalshi_markets.ticker"), primary_key=True)
    candles_done_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    n_candles: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(Text, default="")


class JobRun(Base):
    """One execution of an ingest/recording job (for monitoring and staleness checks)."""

    __tablename__ = "job_runs"
    __table_args__ = (Index("ix_job_runs_job_started", "job", "started_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job: Mapped[str] = mapped_column(String(64))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status: Mapped[str] = mapped_column(String(16), default="running")  # running|ok|error
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class ModelPrediction(Base):
    """A pre-game win probability as issued by a registered model (audit trail).

    ``data_as_of`` is the start time of the latest completed game the ratings had seen;
    the paper trader must only use predictions issued before the tip.
    """

    __tablename__ = "model_predictions"
    __table_args__ = (
        UniqueConstraint("game_id", "model_version", "data_as_of", name="uq_prediction"),
        Index("ix_model_predictions_game", "game_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    game_id: Mapped[str] = mapped_column(String(32), ForeignKey("games.id"))
    sport: Mapped[str] = mapped_column(String(8))
    model_version: Mapped[str] = mapped_column(String(64))  # "<sport>/<timestamp>"
    model_name: Mapped[str] = mapped_column(String(32))
    p_home: Mapped[float] = mapped_column(Float)
    data_as_of: Mapped[datetime] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    features: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


# --------------------------------------------------------------------------- Phase 5
# Paper trading. Everything below is SIMULATED: no order is ever sent anywhere.

Money = ExactDecimal(18, 4)  # USD amounts in the paper ledger


class PaperOrder(Base):
    """A simulated limit buy of YES on one team's market (a recommendation until approved).

    Status: pending_approval -> filled | partially_filled | unfilled | rejected | expired.
    Orders are immediate-or-cancel against the real book; nothing rests.
    """

    __tablename__ = "paper_orders"
    __table_args__ = (
        UniqueConstraint("client_key", name="uq_paper_orders_client_key"),
        Index("ix_paper_orders_game", "game_id"),
        Index("ix_paper_orders_status", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    client_key: Mapped[str] = mapped_column(String(128))  # duplicate-order prevention
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)
    ticker: Mapped[str] = mapped_column(ForeignKey("kalshi_markets.ticker"))
    game_id: Mapped[str] = mapped_column(ForeignKey("games.id"))
    sport: Mapped[str] = mapped_column(String(8))
    mode: Mapped[str] = mapped_column(String(16))  # manual | auto
    strategy: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(24))
    limit_price: Mapped[Decimal] = mapped_column(Price)
    contracts: Mapped[Decimal] = mapped_column(Qty)
    prediction_id: Mapped[int | None] = mapped_column(ForeignKey("model_predictions.id"))
    model_version: Mapped[str] = mapped_column(String(64), default="")
    p_model: Mapped[float | None] = mapped_column(Float)
    p_trade: Mapped[float | None] = mapped_column(Float)
    ev_per_contract: Mapped[Decimal | None] = mapped_column(Price)
    snapshot_id: Mapped[int | None] = mapped_column(ForeignKey("market_snapshots.id"))
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    reason: Mapped[str] = mapped_column(String(256), default="")
    decision: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class PaperFill(Base):
    """A simulated fill against a real recorded order book."""

    __tablename__ = "paper_fills"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("paper_orders.id"), index=True)
    filled_at: Mapped[datetime] = mapped_column(UTCDateTime)
    ticker: Mapped[str] = mapped_column(ForeignKey("kalshi_markets.ticker"), index=True)
    contracts: Mapped[Decimal] = mapped_column(Qty)
    cost: Mapped[Decimal] = mapped_column(Money)  # sum of price x size, before fees
    fee: Mapped[Decimal] = mapped_column(Money)
    liquidity: Mapped[str] = mapped_column(String(8), default="taker")
    snapshot_id: Mapped[int | None] = mapped_column(ForeignKey("market_snapshots.id"))
    recheck_snapshot_id: Mapped[int | None] = mapped_column(ForeignKey("market_snapshots.id"))
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # levels taken


class LedgerEntry(Base):
    """Append-only cash journal. Cash = sum(amount)."""

    __tablename__ = "ledger_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    kind: Mapped[str] = mapped_column(String(16))  # deposit | trade | fee | settlement
    amount: Mapped[Decimal] = mapped_column(Money)
    ticker: Mapped[str | None] = mapped_column(String(128))
    order_id: Mapped[int | None] = mapped_column(ForeignKey("paper_orders.id"))
    fill_id: Mapped[int | None] = mapped_column(ForeignKey("paper_fills.id"))
    note: Mapped[str] = mapped_column(String(256), default="")


class PaperSettlement(Base):
    """Settlement of a paper position from Kalshi's official result (once per ticker)."""

    __tablename__ = "paper_settlements"

    ticker: Mapped[str] = mapped_column(ForeignKey("kalshi_markets.ticker"), primary_key=True)
    settled_at: Mapped[datetime] = mapped_column(UTCDateTime)
    result: Mapped[str] = mapped_column(String(16))
    settlement_value: Mapped[Decimal] = mapped_column(Price)  # payout per YES contract
    contracts: Mapped[Decimal] = mapped_column(Qty)
    payout: Mapped[Decimal] = mapped_column(Money)
    cost_basis: Mapped[Decimal] = mapped_column(Money)  # cost + fees of the position


class PaperEquity(Base):
    """Equity snapshot: cash + open positions marked to the real YES bid."""

    __tablename__ = "paper_equity"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    cash: Mapped[Decimal] = mapped_column(Money)
    positions_value: Mapped[Decimal] = mapped_column(Money)
    equity: Mapped[Decimal] = mapped_column(Money)
    open_cost: Mapped[Decimal] = mapped_column(Money)
    unmarked: Mapped[int] = mapped_column(Integer, default=0)  # positions without a bid


class TradingControl(Base):
    """Single-row switchboard (id = 1): mode, pause, emergency stop, drawdown halt."""

    __tablename__ = "trading_controls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    mode: Mapped[str] = mapped_column(String(16), default="manual")  # manual | auto
    paused: Mapped[bool] = mapped_column(Boolean, default=False)
    emergency_stop: Mapped[bool] = mapped_column(Boolean, default=False)
    halted: Mapped[bool] = mapped_column(Boolean, default=False)  # drawdown halt
    halt_reason: Mapped[str] = mapped_column(String(256), default="")
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


# --------------------------------------------------------------------------- Phase 8
class ShadowEvaluation(Base):
    """What the paper engine saw when it evaluated a game, traded or not (read-only data).

    One row per evaluation whose inputs changed (prediction, either side's best bid/ask
    or size, or the reasons it was not traded), and at least hourly otherwise. Never
    touches the ledger: it exists to score the model against Kalshi's real executable
    prices live, including at model weights the engine is not trading at.
    """

    __tablename__ = "shadow_evaluations"
    __table_args__ = (Index("ix_shadow_evaluations_game", "game_id", "evaluated_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    game_id: Mapped[str] = mapped_column(ForeignKey("games.id"))
    sport: Mapped[str] = mapped_column(String(8))
    evaluated_at: Mapped[datetime] = mapped_column(UTCDateTime)
    tip: Mapped[datetime] = mapped_column(UTCDateTime)  # ESPN start time when evaluated
    prediction_id: Mapped[int | None] = mapped_column(ForeignKey("model_predictions.id"))
    model_version: Mapped[str] = mapped_column(String(64), default="")
    p_home: Mapped[float | None] = mapped_column(Float)
    home_ticker: Mapped[str] = mapped_column(ForeignKey("kalshi_markets.ticker"))
    home_bid: Mapped[Decimal | None] = mapped_column(Price)
    home_ask: Mapped[Decimal | None] = mapped_column(Price)
    home_ask_size: Mapped[Decimal | None] = mapped_column(Qty)
    home_snapshot_id: Mapped[int | None] = mapped_column(ForeignKey("market_snapshots.id"))
    away_ticker: Mapped[str] = mapped_column(ForeignKey("kalshi_markets.ticker"))
    away_bid: Mapped[Decimal | None] = mapped_column(Price)
    away_ask: Mapped[Decimal | None] = mapped_column(Price)
    away_ask_size: Mapped[Decimal | None] = mapped_column(Qty)
    away_snapshot_id: Mapped[int | None] = mapped_column(ForeignKey("market_snapshots.id"))
    fee_type: Mapped[str] = mapped_column(String(48))
    fee_multiplier: Mapped[Decimal] = mapped_column(Price)
    model_weight: Mapped[float] = mapped_column(Float)  # configured weight at the time
    fails: Mapped[list[str]] = mapped_column(JSON, default=list)
    order_id: Mapped[int | None] = mapped_column(ForeignKey("paper_orders.id"))
