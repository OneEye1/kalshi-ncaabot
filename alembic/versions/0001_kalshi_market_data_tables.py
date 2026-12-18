"""kalshi market data tables

Revision ID: 0001
Revises:
Create Date: 2026-12-18 14:45:26.842933
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import ncaabot.db.types

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:

    op.create_table(
        "kalshi_series",
        sa.Column("ticker", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=256), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=False),
        sa.Column("fee_type", sa.String(length=64), nullable=False),
        sa.Column("fee_multiplier", ncaabot.db.types.ExactDecimal(10, 4), nullable=False),
        sa.Column("settlement_sources", sa.JSON(), nullable=False),
        sa.Column("raw", sa.JSON(), nullable=False),
        sa.Column("fetched_at", ncaabot.db.types.UTCDateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("ticker", name=op.f("pk_kalshi_series")),
    )
    op.create_table(
        "kalshi_events",
        sa.Column("event_ticker", sa.String(length=128), nullable=False),
        sa.Column("series_ticker", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=256), nullable=False),
        sa.Column("sub_title", sa.String(length=256), nullable=False),
        sa.Column("competition", sa.String(length=128), nullable=True),
        sa.Column("raw", sa.JSON(), nullable=False),
        sa.Column("first_seen_at", ncaabot.db.types.UTCDateTime(timezone=True), nullable=False),
        sa.Column("updated_at", ncaabot.db.types.UTCDateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["series_ticker"],
            ["kalshi_series.ticker"],
            name=op.f("fk_kalshi_events_series_ticker_kalshi_series"),
        ),
        sa.PrimaryKeyConstraint("event_ticker", name=op.f("pk_kalshi_events")),
    )
    with op.batch_alter_table("kalshi_events", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_kalshi_events_series_ticker"), ["series_ticker"], unique=False
        )

    op.create_table(
        "kalshi_markets",
        sa.Column("ticker", sa.String(length=128), nullable=False),
        sa.Column("event_ticker", sa.String(length=128), nullable=False),
        sa.Column("series_ticker", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=256), nullable=False),
        sa.Column("yes_sub_title", sa.String(length=256), nullable=False),
        sa.Column("no_sub_title", sa.String(length=256), nullable=False),
        sa.Column("kalshi_team_id", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("open_time", ncaabot.db.types.UTCDateTime(timezone=True), nullable=True),
        sa.Column("close_time", ncaabot.db.types.UTCDateTime(timezone=True), nullable=True),
        sa.Column(
            "occurrence_datetime", ncaabot.db.types.UTCDateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "expected_expiration_time", ncaabot.db.types.UTCDateTime(timezone=True), nullable=True
        ),
        sa.Column("tick_size", ncaabot.db.types.ExactDecimal(10, 4), nullable=True),
        sa.Column("result", sa.String(length=16), nullable=False),
        sa.Column("settlement_value", ncaabot.db.types.ExactDecimal(10, 4), nullable=True),
        sa.Column("rules_primary", sa.Text(), nullable=False),
        sa.Column("raw", sa.JSON(), nullable=False),
        sa.Column("first_seen_at", ncaabot.db.types.UTCDateTime(timezone=True), nullable=False),
        sa.Column("updated_at", ncaabot.db.types.UTCDateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["event_ticker"],
            ["kalshi_events.event_ticker"],
            name=op.f("fk_kalshi_markets_event_ticker_kalshi_events"),
        ),
        sa.ForeignKeyConstraint(
            ["series_ticker"],
            ["kalshi_series.ticker"],
            name=op.f("fk_kalshi_markets_series_ticker_kalshi_series"),
        ),
        sa.PrimaryKeyConstraint("ticker", name=op.f("pk_kalshi_markets")),
    )
    with op.batch_alter_table("kalshi_markets", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_kalshi_markets_event_ticker"), ["event_ticker"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_kalshi_markets_kalshi_team_id"), ["kalshi_team_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_kalshi_markets_occurrence_datetime"),
            ["occurrence_datetime"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_kalshi_markets_series_ticker"), ["series_ticker"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_kalshi_markets_status"), ["status"], unique=False)

    op.create_table(
        "market_snapshots",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("ticker", sa.String(length=128), nullable=False),
        sa.Column("captured_at", ncaabot.db.types.UTCDateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("market_status", sa.String(length=32), nullable=True),
        sa.Column("yes_bid", ncaabot.db.types.ExactDecimal(10, 4), nullable=True),
        sa.Column("yes_bid_size", ncaabot.db.types.ExactDecimal(18, 2), nullable=True),
        sa.Column("yes_ask", ncaabot.db.types.ExactDecimal(10, 4), nullable=True),
        sa.Column("yes_ask_size", ncaabot.db.types.ExactDecimal(18, 2), nullable=True),
        sa.Column("no_bid", ncaabot.db.types.ExactDecimal(10, 4), nullable=True),
        sa.Column("no_bid_size", ncaabot.db.types.ExactDecimal(18, 2), nullable=True),
        sa.Column("no_ask", ncaabot.db.types.ExactDecimal(10, 4), nullable=True),
        sa.Column("no_ask_size", ncaabot.db.types.ExactDecimal(18, 2), nullable=True),
        sa.Column("last_price", ncaabot.db.types.ExactDecimal(10, 4), nullable=True),
        sa.Column("volume", ncaabot.db.types.ExactDecimal(18, 2), nullable=True),
        sa.Column("open_interest", ncaabot.db.types.ExactDecimal(18, 2), nullable=True),
        sa.Column("orderbook", sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(
            ["ticker"],
            ["kalshi_markets.ticker"],
            name=op.f("fk_market_snapshots_ticker_kalshi_markets"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_market_snapshots")),
        sa.UniqueConstraint("ticker", "captured_at", "source", name="uq_market_snapshots_obs"),
    )
    with op.batch_alter_table("market_snapshots", schema=None) as batch_op:
        batch_op.create_index(
            "ix_market_snapshots_ticker_captured", ["ticker", "captured_at"], unique=False
        )


def downgrade() -> None:

    with op.batch_alter_table("market_snapshots", schema=None) as batch_op:
        batch_op.drop_index("ix_market_snapshots_ticker_captured")

    op.drop_table("market_snapshots")
    with op.batch_alter_table("kalshi_markets", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_kalshi_markets_status"))
        batch_op.drop_index(batch_op.f("ix_kalshi_markets_series_ticker"))
        batch_op.drop_index(batch_op.f("ix_kalshi_markets_occurrence_datetime"))
        batch_op.drop_index(batch_op.f("ix_kalshi_markets_kalshi_team_id"))
        batch_op.drop_index(batch_op.f("ix_kalshi_markets_event_ticker"))

    op.drop_table("kalshi_markets")
    with op.batch_alter_table("kalshi_events", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_kalshi_events_series_ticker"))

    op.drop_table("kalshi_events")
    op.drop_table("kalshi_series")
