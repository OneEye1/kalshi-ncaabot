"""teams games mapping candles

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-18 19:49:16.013942
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

import ncaabot.db.types

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:

    op.create_table(
        "job_runs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("job", sa.String(length=64), nullable=False),
        sa.Column("started_at", ncaabot.db.types.UTCDateTime(timezone=True), nullable=False),
        sa.Column("finished_at", ncaabot.db.types.UTCDateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job_runs")),
    )
    with op.batch_alter_table("job_runs", schema=None) as batch_op:
        batch_op.create_index("ix_job_runs_job_started", ["job", "started_at"], unique=False)

    op.create_table(
        "teams",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("sport", sa.String(length=8), nullable=False),
        sa.Column("espn_team_id", sa.String(length=16), nullable=False),
        sa.Column("location", sa.String(length=128), nullable=False),
        sa.Column("nickname", sa.String(length=128), nullable=False),
        sa.Column("display_name", sa.String(length=160), nullable=False),
        sa.Column("short_name", sa.String(length=128), nullable=False),
        sa.Column("abbreviation", sa.String(length=16), nullable=False),
        sa.Column("is_d1", sa.Boolean(), nullable=False),
        sa.Column("updated_at", ncaabot.db.types.UTCDateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_teams")),
        sa.UniqueConstraint("sport", "espn_team_id", name="uq_teams_sport_espn"),
    )
    op.create_table(
        "games",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("espn_game_id", sa.String(length=16), nullable=False),
        sa.Column("sport", sa.String(length=8), nullable=False),
        sa.Column("season", sa.Integer(), nullable=False),
        sa.Column("season_type", sa.Integer(), nullable=False),
        sa.Column("start_time", ncaabot.db.types.UTCDateTime(timezone=True), nullable=False),
        sa.Column("start_time_valid", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("status_detail", sa.String(length=64), nullable=False),
        sa.Column("neutral_site", sa.Boolean(), nullable=False),
        sa.Column("conference_game", sa.Boolean(), nullable=False),
        sa.Column("home_team_id", sa.Integer(), nullable=False),
        sa.Column("away_team_id", sa.Integer(), nullable=False),
        sa.Column("home_score", sa.Integer(), nullable=True),
        sa.Column("away_score", sa.Integer(), nullable=True),
        sa.Column("notes", sa.String(length=256), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("updated_at", ncaabot.db.types.UTCDateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["away_team_id"], ["teams.id"], name=op.f("fk_games_away_team_id_teams")
        ),
        sa.ForeignKeyConstraint(
            ["home_team_id"], ["teams.id"], name=op.f("fk_games_home_team_id_teams")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_games")),
        sa.UniqueConstraint("sport", "espn_game_id", name="uq_games_sport_espn"),
    )
    with op.batch_alter_table("games", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_games_away_team_id"), ["away_team_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_games_home_team_id"), ["home_team_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_games_season"), ["season"], unique=False)
        batch_op.create_index("ix_games_sport_start", ["sport", "start_time"], unique=False)

    op.create_table(
        "team_aliases",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("sport", sa.String(length=8), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("alias", sa.String(length=160), nullable=False),
        sa.Column("team_id", sa.Integer(), nullable=False),
        sa.Column("method", sa.String(length=32), nullable=False),
        sa.Column("created_at", ncaabot.db.types.UTCDateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["team_id"], ["teams.id"], name=op.f("fk_team_aliases_team_id_teams")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_team_aliases")),
        sa.UniqueConstraint("sport", "source", "alias", name="uq_team_aliases_key"),
    )
    with op.batch_alter_table("team_aliases", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_team_aliases_team_id"), ["team_id"], unique=False)

    op.create_table(
        "team_game_stats",
        sa.Column("game_id", sa.String(length=32), nullable=False),
        sa.Column("team_id", sa.Integer(), nullable=False),
        sa.Column("is_home", sa.Boolean(), nullable=False),
        sa.Column("points", sa.Integer(), nullable=False),
        sa.Column("fgm", sa.Integer(), nullable=False),
        sa.Column("fga", sa.Integer(), nullable=False),
        sa.Column("fg3m", sa.Integer(), nullable=False),
        sa.Column("fg3a", sa.Integer(), nullable=False),
        sa.Column("ftm", sa.Integer(), nullable=False),
        sa.Column("fta", sa.Integer(), nullable=False),
        sa.Column("orb", sa.Integer(), nullable=True),
        sa.Column("drb", sa.Integer(), nullable=True),
        sa.Column("trb", sa.Integer(), nullable=True),
        sa.Column("ast", sa.Integer(), nullable=True),
        sa.Column("stl", sa.Integer(), nullable=True),
        sa.Column("blk", sa.Integer(), nullable=True),
        sa.Column("tov", sa.Integer(), nullable=True),
        sa.Column("pf", sa.Integer(), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("updated_at", ncaabot.db.types.UTCDateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["game_id"], ["games.id"], name=op.f("fk_team_game_stats_game_id_games")
        ),
        sa.ForeignKeyConstraint(
            ["team_id"], ["teams.id"], name=op.f("fk_team_game_stats_team_id_teams")
        ),
        sa.PrimaryKeyConstraint("game_id", "team_id", name=op.f("pk_team_game_stats")),
    )
    op.create_table(
        "kalshi_backfill_state",
        sa.Column("ticker", sa.String(length=128), nullable=False),
        sa.Column("candles_done_at", ncaabot.db.types.UTCDateTime(timezone=True), nullable=True),
        sa.Column("n_candles", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["ticker"],
            ["kalshi_markets.ticker"],
            name=op.f("fk_kalshi_backfill_state_ticker_kalshi_markets"),
        ),
        sa.PrimaryKeyConstraint("ticker", name=op.f("pk_kalshi_backfill_state")),
    )
    op.create_table(
        "kalshi_candles",
        sa.Column("ticker", sa.String(length=128), nullable=False),
        sa.Column("period_minutes", sa.Integer(), nullable=False),
        sa.Column("end_period_ts", sa.Integer(), nullable=False),
        sa.Column("yes_bid_open", ncaabot.db.types.ExactDecimal(10, 4), nullable=True),
        sa.Column("yes_bid_high", ncaabot.db.types.ExactDecimal(10, 4), nullable=True),
        sa.Column("yes_bid_low", ncaabot.db.types.ExactDecimal(10, 4), nullable=True),
        sa.Column("yes_bid_close", ncaabot.db.types.ExactDecimal(10, 4), nullable=True),
        sa.Column("yes_ask_open", ncaabot.db.types.ExactDecimal(10, 4), nullable=True),
        sa.Column("yes_ask_high", ncaabot.db.types.ExactDecimal(10, 4), nullable=True),
        sa.Column("yes_ask_low", ncaabot.db.types.ExactDecimal(10, 4), nullable=True),
        sa.Column("yes_ask_close", ncaabot.db.types.ExactDecimal(10, 4), nullable=True),
        sa.Column("price_close", ncaabot.db.types.ExactDecimal(10, 4), nullable=True),
        sa.Column("price_mean", ncaabot.db.types.ExactDecimal(10, 4), nullable=True),
        sa.Column("volume", ncaabot.db.types.ExactDecimal(18, 2), nullable=True),
        sa.Column("open_interest", ncaabot.db.types.ExactDecimal(18, 2), nullable=True),
        sa.ForeignKeyConstraint(
            ["ticker"],
            ["kalshi_markets.ticker"],
            name=op.f("fk_kalshi_candles_ticker_kalshi_markets"),
        ),
        sa.PrimaryKeyConstraint(
            "ticker", "period_minutes", "end_period_ts", name=op.f("pk_kalshi_candles")
        ),
    )
    op.create_table(
        "market_game_links",
        sa.Column("ticker", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("game_id", sa.String(length=32), nullable=True),
        sa.Column("yes_team_id", sa.Integer(), nullable=True),
        sa.Column("method", sa.String(length=32), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("tip_diff_minutes", sa.Float(), nullable=True),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("updated_at", ncaabot.db.types.UTCDateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["game_id"], ["games.id"], name=op.f("fk_market_game_links_game_id_games")
        ),
        sa.ForeignKeyConstraint(
            ["ticker"],
            ["kalshi_markets.ticker"],
            name=op.f("fk_market_game_links_ticker_kalshi_markets"),
        ),
        sa.ForeignKeyConstraint(
            ["yes_team_id"], ["teams.id"], name=op.f("fk_market_game_links_yes_team_id_teams")
        ),
        sa.PrimaryKeyConstraint("ticker", name=op.f("pk_market_game_links")),
    )
    with op.batch_alter_table("market_game_links", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_market_game_links_game_id"), ["game_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_market_game_links_status"), ["status"], unique=False)


def downgrade() -> None:

    with op.batch_alter_table("market_game_links", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_market_game_links_status"))
        batch_op.drop_index(batch_op.f("ix_market_game_links_game_id"))

    op.drop_table("market_game_links")
    op.drop_table("kalshi_candles")
    op.drop_table("kalshi_backfill_state")
    op.drop_table("team_game_stats")
    with op.batch_alter_table("team_aliases", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_team_aliases_team_id"))

    op.drop_table("team_aliases")
    with op.batch_alter_table("games", schema=None) as batch_op:
        batch_op.drop_index("ix_games_sport_start")
        batch_op.drop_index(batch_op.f("ix_games_season"))
        batch_op.drop_index(batch_op.f("ix_games_home_team_id"))
        batch_op.drop_index(batch_op.f("ix_games_away_team_id"))

    op.drop_table("games")
    op.drop_table("teams")
    with op.batch_alter_table("job_runs", schema=None) as batch_op:
        batch_op.drop_index("ix_job_runs_job_started")

    op.drop_table("job_runs")
