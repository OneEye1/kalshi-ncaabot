"""Pre-trade risk checks, including the pregame guard. Fail closed: any missing input is a
failure. ``check`` returns the list of failed rules (empty = allowed)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from ncaabot.paper.config import TradingConfig


@dataclass(frozen=True)
class RiskContext:
    now: datetime
    # controls
    mode_blocked: str | None  # "paused" | "emergency_stop" | "halted" | None
    # game / market timing (pregame guard)
    espn_tip: datetime | None
    espn_status: str | None
    tip_time_valid: bool
    kalshi_tip_estimate: datetime | None  # live market expected_expiration_time - 3 h
    link_status: str | None
    market_status: str | None
    # data freshness
    book_fetched_at: datetime | None
    prediction_created_at: datetime | None
    prediction_data_as_of: datetime | None
    # portfolio
    game_has_position_or_order: bool
    realized_pnl_today: Decimal
    equity_start_of_day: Decimal


def check(ctx: RiskContext, cfg: TradingConfig) -> list[str]:
    fails: list[str] = []
    now = ctx.now
    if ctx.mode_blocked:
        fails.append(f"trading_{ctx.mode_blocked}")
    # --- pregame guard
    if ctx.link_status != "mapped":
        fails.append("market_not_mapped")
    if ctx.espn_tip is None or not ctx.tip_time_valid:
        fails.append("tip_unknown")
    elif now >= ctx.espn_tip - timedelta(minutes=cfg.cutoff_before_tip_min):
        fails.append("too_close_to_tip")
    if ctx.espn_status != "scheduled":
        fails.append(f"game_status_{ctx.espn_status}")
    if ctx.kalshi_tip_estimate is None or ctx.espn_tip is None:
        fails.append("kalshi_tip_unknown")
    elif abs((ctx.kalshi_tip_estimate - ctx.espn_tip).total_seconds()) > (
        cfg.max_tip_disagreement_min * 60
    ):
        fails.append("tip_sources_disagree")
    if ctx.market_status != "active":
        fails.append(f"market_status_{ctx.market_status}")
    # --- freshness
    if ctx.book_fetched_at is None or (now - ctx.book_fetched_at).total_seconds() > (
        cfg.max_snapshot_age_s
    ):
        fails.append("order_book_stale")
    if ctx.prediction_created_at is None or ctx.prediction_data_as_of is None:
        fails.append("no_prediction")
    else:
        if now - ctx.prediction_created_at > timedelta(hours=cfg.max_prediction_age_h):
            fails.append("prediction_stale")
        if ctx.espn_tip is not None and ctx.prediction_data_as_of >= ctx.espn_tip:
            fails.append("prediction_after_tip")
    # --- portfolio
    if ctx.game_has_position_or_order:
        fails.append("one_position_per_game")
    if ctx.realized_pnl_today <= -cfg.daily_loss_stop_frac * ctx.equity_start_of_day:
        fails.append("daily_loss_stop")
    return fails
