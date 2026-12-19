"""Pregame Kalshi quote selection: only candles closing at or before the ESPN tip count."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from ncaabot.backtest.kalshi import chronological_blend, compare, pregame_quotes
from ncaabot.db.models import (
    Base,
    Game,
    KalshiCandle,
    KalshiEvent,
    KalshiMarket,
    KalshiSeries,
    MarketGameLink,
    Team,
)
from ncaabot.db.session import make_engine, session_scope
from ncaabot.sports import Sport

TIP = datetime(2026, 1, 10, 0, 0, tzinfo=UTC)
S = "KXNCAAWBGAME"


@pytest.fixture
def engine(tmp_path):
    eng = make_engine(f"sqlite:///{(tmp_path / 'k.db').as_posix()}")
    Base.metadata.create_all(eng)
    with session_scope(eng) as s:
        s.add(KalshiSeries(ticker=S, fee_type="quadratic", fee_multiplier=Decimal(1)))
        s.add_all([Team(sport="wbb", espn_team_id=str(i), display_name=f"T{i}") for i in (1, 2)])
        s.flush()
        s.add(
            Game(
                id="wbb:1",
                espn_game_id="1",
                sport="wbb",
                season=2026,
                season_type=2,
                start_time=TIP,
                status="final",
                home_team_id=1,
                away_team_id=2,
                home_score=70,
                away_score=60,
                source="test",
            )
        )
        s.add(KalshiEvent(event_ticker=f"{S}-E1", series_ticker=S))
        s.flush()
        cases = {  # ticker suffix -> (yes team, tip diff, candles: (offset_h, bid, ask))
            "A": (1, 0.0, [(-3, "0.55", "0.57"), (0, "0.60", "0.62"), (1, "0.95", "0.97")]),
            "B": (2, 0.0, [(-8, "0.30", "0.33")]),  # only a stale quote
            "C": (2, 0.0, [(-1, "0.00", "0.40")]),  # one-sided
            "D": (2, 45.0, [(-1, "0.38", "0.40")]),  # Kalshi/ESPN tip disagreement
            "E": (2, 0.0, [(-1, "0.20", "0.45")]),  # wide spread
            "F": (2, 0.0, [(2, "0.01", "0.03")]),  # candles only after tip
            "G": (2, 0.0, [(-1, None, None)]),  # candle without prices
        }
        for suf, (team, diff, candles) in cases.items():
            t = f"{S}-E1-{suf}"
            s.add(
                KalshiMarket(
                    ticker=t,
                    event_ticker=f"{S}-E1",
                    series_ticker=S,
                    status="finalized",
                    result="yes" if team == 1 else "no",
                )
            )
            s.flush()
            s.add(
                MarketGameLink(
                    ticker=t,
                    status="mapped",
                    game_id="wbb:1",
                    yes_team_id=team,
                    tip_diff_minutes=diff,
                )
            )
            s.flush()  # candles reference the market
            for off, bid, ask in candles:
                ts = int((TIP + timedelta(hours=off)).timestamp())
                s.add(
                    KalshiCandle(
                        ticker=t,
                        period_minutes=60,
                        end_period_ts=ts,
                        yes_bid_close=bid and Decimal(bid),
                        yes_ask_close=ask and Decimal(ask),
                    )
                )
    yield eng
    eng.dispose()


def test_pregame_quote_uses_last_candle_at_or_before_tip(engine):
    q = pregame_quotes(engine, Sport.WBB).set_index("ticker")
    a = q.loc[f"{S}-E1-A"]
    assert a.usable and a.yes_bid_close == pytest.approx(0.60)  # not the post-tip 0.95
    assert a.mid == pytest.approx(0.61) and a.is_home and a.y == 1.0
    reasons = {t.rsplit("-", 1)[1]: r for t, r in q.reason.items()}
    assert reasons == {
        "A": "usable",
        "B": "quote_older_than_6h",
        "C": "one_sided",
        "D": "tip_mismatch",
        "E": "spread_over_10c",
        "F": "no_candle_before_tip",
        "G": "no_price_in_candle",
    }
    assert q.attrs["fee_type"] == "quadratic" and q.attrs["fee_multiplier"] == Decimal(1)


def test_compare_one_market_per_game(engine):
    q = pregame_quotes(engine, Sport.WBB)
    out = compare(q, pd.Series({"wbb:1": 0.7}))
    assert out["n_games"] == 1 and out["fee"]["type"] == "quadratic"


def test_chronological_blend_out_of_sample():
    rng = np.random.default_rng(0)
    n = 2000
    truth = rng.uniform(0.1, 0.9, n)
    y = (rng.random(n) < truth).astype(float)
    q = pd.DataFrame(
        {
            "tip": pd.date_range("2026-01-01", periods=n, freq="h", tz="UTC"),
            "p_model": np.clip(truth + rng.normal(0, 0.05, n), 0.02, 0.98),
            "mid": np.clip(truth + rng.normal(0, 0.15, n), 0.02, 0.98),
            "y": y,
            "yes_bid_close": 0.5,
            "yes_ask_close": 0.52,
        }
    )
    q.attrs.update({"fee_type": "quadratic", "fee_multiplier": Decimal(1)})
    out = chronological_blend(q)
    assert out["w_model"] >= 0.6  # the less noisy forecast gets the weight
    assert out["later_half"]["n"] == n // 2
