"""Simulator realism report on synthetic recorded books (offline)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from ncaabot.db.models import KalshiCandle, MarketSnapshot
from ncaabot.db.session import session_scope
from ncaabot.paper import realism
from ncaabot.paper.config import TradingConfig
from paper_fixtures import HOME_T, _set_mode


def _snap(s, at, no_bids, yes_bids):
    s.add(
        MarketSnapshot(
            ticker=HOME_T,
            captured_at=at,
            source="orderbook",
            orderbook={"no_bids": no_bids, "yes_bids": yes_bids},
        )
    )


def test_depth_and_movement(engine, now) -> None:
    tip = now + timedelta(hours=3)
    with session_scope(engine) as s:
        # 30 min before tip: ask 0.57 x 40, spread 2c; 10 min later the ask moved to 0.58
        _snap(s, tip - timedelta(minutes=30), [["0.43", "40"], ["0.42", "100"]], [["0.55", "9"]])
        _snap(s, tip - timedelta(minutes=20), [["0.42", "15"]], [["0.55", "9"]])
        _snap(s, tip - timedelta(hours=5), [["0.40", "8"]], [])  # one-sided, 3-24 h
        _snap(s, tip + timedelta(minutes=5), [["0.10", "9"]], [["0.85", "9"]])  # after tip
    df = realism.load_books(engine)
    assert len(df) == 3  # post-tip book excluded
    dt = realism.depth_table(df, TradingConfig()).set_index("time_to_tip")
    near = dt.loc["<1 h"]
    assert near.books == 2 and near.one_sided_pct == 0
    assert near.median_spread_c == pytest.approx(2.5)
    # fill fraction 50%: 40 -> 20 at best (10 fills, 20 fills); 15 -> 7 (only 5 fills)
    assert near.fills_5_at_best_pct == 100 and near.fills_10_at_best_pct == 50
    assert near.median_size_within_2c == pytest.approx((140 + 15) / 2)
    assert dt.loc["3-24 h"].one_sided_pct == 100
    mv = realism.movement_table(df).set_index("time_to_tip").loc["<1 h"]
    assert mv.pairs == 1 and mv.ask_changes_per_hour == pytest.approx(6.0)
    assert mv.median_move_c_when_changed == pytest.approx(1.0)


def test_candle_vs_book_and_render(engine, now) -> None:
    tip = now + timedelta(hours=3)
    with session_scope(engine) as s:
        for i in range(31):
            at = tip - timedelta(hours=2, minutes=i * 2)
            _snap(s, at, [["0.43", "40"]], [["0.55", "9"]])
            s.flush()
            s.add(
                KalshiCandle(
                    ticker=HOME_T,
                    period_minutes=60,
                    end_period_ts=int(at.timestamp()) + 120,
                    yes_bid_close="0.55",
                    yes_ask_close="0.56",
                )
            )
    df = realism.load_books(engine)
    c = realism.candle_vs_book(engine, df)
    assert c["pairs"] == 31 and c["mean_candle_minus_book_c"] == pytest.approx(-1.0)
    assert c["candle_cheaper_pct"] == 100
    md = realism.render(realism.report(engine, TradingConfig(), now))
    assert "candle closing ask minus recorded best ask averages -1.00c" in md
    assert "Small sample" in md


def test_paper_fill_usage(engine, paper) -> None:
    _set_mode(engine, "auto")
    paper().cycle()  # fills 6 of the 40 displayed at 0.57
    u = realism.paper_fill_usage(engine)
    assert u["levels"] == 1 and u["median_share"] == pytest.approx(6 / 40)


def test_empty_database(engine) -> None:
    assert "No recorded pregame order books" in realism.render(
        realism.report(engine, TradingConfig(), datetime.now(UTC))
    )
