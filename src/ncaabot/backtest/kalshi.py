"""Compare model probabilities with real pregame Kalshi quotes on settled, mapped markets.

This is a *forecast* comparison, not a trading backtest:
- The market probability is the mid of the last hourly candle closing at or before the
  ESPN tip (and at most ``MAX_QUOTE_AGE`` before it). The mid is not executable.
- The edge table buys at the candle's closing ask (YES) or 1 - bid (NO), i.e. prices
  that were executable at that moment, and charges the taker fee for the series' fee
  type (an order of ``contracts`` contracts). It ignores displayed depth, latency and
  queueing, and uses one quote per game. The Phase 5 simulator, with recorded order
  books, is the stricter test.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import numpy as np
import pandas as pd
from sqlalchemy import Engine, text

from ncaabot.models.metrics import bootstrap_diff, summary
from ncaabot.sports import SPORTS, Sport
from ncaabot.trading.fees import taker_fee_per_contract

MAX_QUOTE_AGE = timedelta(hours=6)
MAX_SPREAD = 0.10

_SQL = """
select l.ticker, l.game_id, l.yes_team_id, m.result, g.start_time, g.home_team_id,
       g.away_team_id, l.tip_diff_minutes
from market_game_links l
join kalshi_markets m on m.ticker = l.ticker
join games g on g.id = l.game_id
where l.status = 'mapped' and m.series_ticker = :series and m.result in ('yes', 'no')
"""

_SERIES_SQL = "select fee_type, fee_multiplier from kalshi_series where ticker = :series"

_CANDLE_SQL = """
select ticker, end_period_ts, yes_bid_close, yes_ask_close from kalshi_candles
where period_minutes = 60 and ticker in (select ticker from market_game_links
  where status = 'mapped' and ticker like :prefix)
"""


def pregame_quotes(engine: Engine, sport: Sport) -> pd.DataFrame:
    series = SPORTS[sport].kalshi_series
    with engine.connect() as c:
        mk = pd.read_sql(text(_SQL), c, params={"series": series})
        cd = pd.read_sql(text(_CANDLE_SQL), c, params={"prefix": f"{series}-%"})
        fee = c.execute(text(_SERIES_SQL), {"series": series}).one_or_none()
    if fee is None or fee.fee_type is None:
        raise RuntimeError(f"no fee information stored for series {series}")
    mk["tip"] = pd.to_datetime(mk.start_time, utc=True)
    mk["tip_ts"] = mk.tip.astype("int64") // 10**9
    for col in ("yes_bid_close", "yes_ask_close"):
        cd[col] = pd.to_numeric(cd[col])
    cd = cd.sort_values("end_period_ts")
    mk = mk.sort_values("tip_ts")
    q = pd.merge_asof(
        mk, cd, left_on="tip_ts", right_on="end_period_ts", by="ticker", direction="backward"
    )
    age = q.tip_ts - q.end_period_ts
    q["quote_age_min"] = age / 60
    ok = (
        q.end_period_ts.notna()
        & (age <= MAX_QUOTE_AGE.total_seconds())
        & (q.yes_bid_close > 0)
        & (q.yes_ask_close < 1)
        & (q.yes_ask_close - q.yes_bid_close <= MAX_SPREAD)
        & (q.tip_diff_minutes.abs() <= 30)
    )
    q["usable"] = ok
    # First failing check, for reporting (order matters).
    reason = np.select(
        [
            q.tip_diff_minutes.abs() > 30,
            q.end_period_ts.isna(),
            age > MAX_QUOTE_AGE.total_seconds(),
            q.yes_bid_close.isna() | q.yes_ask_close.isna(),
            (q.yes_bid_close <= 0) | (q.yes_ask_close >= 1),
            q.yes_ask_close - q.yes_bid_close > MAX_SPREAD,
        ],
        [
            "tip_mismatch",
            "no_candle_before_tip",
            "quote_older_than_6h",
            "no_price_in_candle",
            "one_sided",
            "spread_over_10c",
        ],
        default="usable",
    )
    q["reason"] = reason
    if not (q.reason == "usable").eq(q.usable).all():
        raise AssertionError("usable flag and reason disagree")
    q["y"] = (q.result == "yes").astype(float)
    q["mid"] = (q.yes_bid_close + q.yes_ask_close) / 2
    q["is_home"] = q.yes_team_id == q.home_team_id
    q.attrs["fee_type"] = fee.fee_type
    q.attrs["fee_multiplier"] = Decimal(str(fee.fee_multiplier))
    return q


def compare(quotes: pd.DataFrame, p_home: pd.Series) -> dict:
    """``p_home``: model P(home win) indexed by game_id."""
    attrs = dict(quotes.attrs)
    q = quotes[quotes.usable].copy()
    q["p_home"] = q.game_id.map(p_home)
    q = q[q.p_home.notna()]
    q["p_model"] = np.where(q.is_home, q.p_home, 1 - q.p_home)
    # One market per game (prefer the home team's), so games aren't double counted.
    q = q.sort_values(["game_id", "is_home"], ascending=[True, False]).drop_duplicates("game_id")
    q.attrs.update(attrs)
    y, pm, pk = q.y.to_numpy(), q.p_model.to_numpy(), q.mid.to_numpy()
    out: dict = {"n_games": int(len(q)), "model": summary(y, pm), "market_mid": summary(y, pk)}
    days = q.tip.dt.tz_convert("America/New_York").dt.date.to_numpy()
    out["model_minus_market_logloss"] = bootstrap_diff(y, pm, pk, groups=days)
    lg = lambda p: np.log(np.clip(p, 1e-6, 1 - 1e-6) / (1 - np.clip(p, 1e-6, 1 - 1e-6)))  # noqa: E731
    best = None
    for w in np.linspace(0, 1, 11):
        pb = 1 / (1 + np.exp(-(w * lg(pm) + (1 - w) * lg(pk))))
        ll = summary(y, pb)["log_loss"]
        if best is None or ll < best[1]:
            best = (round(float(w), 1), ll)
    out["best_blend_model_weight_in_sample"] = {"w": best[0], "log_loss": best[1]}
    out["blend_chronological"] = chronological_blend(q)
    out["edge_after_fees"] = edge_table(q)
    out["fee"] = {"type": q.attrs["fee_type"], "multiplier": str(q.attrs["fee_multiplier"])}
    return out


def _logit(p: np.ndarray) -> np.ndarray:
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return np.log(p / (1 - p))


def chronological_blend(q: pd.DataFrame) -> dict:
    """Fit the model weight w of logit(p) = w*logit(model) + (1-w)*logit(mid) on the
    earlier half of games (by tip) and score it on the later half, out of sample."""
    q = q.sort_values("tip")
    half = len(q) // 2
    if half < 200:
        return {"note": "too few games"}
    a, b = q.iloc[:half], q.iloc[half:]
    grid = np.linspace(0, 1, 21)

    def blend(d: pd.DataFrame, w: float) -> np.ndarray:
        z = w * _logit(d.p_model.to_numpy()) + (1 - w) * _logit(d.mid.to_numpy())
        return 1 / (1 + np.exp(-z))

    lls = [summary(a.y.to_numpy(), blend(a, w))["log_loss"] for w in grid]
    w = float(grid[int(np.argmin(lls))])
    yb = b.y.to_numpy()
    pb = blend(b, w)
    days = b.tip.dt.tz_convert("America/New_York").dt.date.to_numpy()
    b2 = b.copy()
    b2["p_model"] = pb
    b2.attrs.update(q.attrs)
    return {
        "fit_until": str(a.tip.max()),
        "w_model": round(w, 2),
        "later_half": {
            "n": int(len(b)),
            "model": summary(yb, b.p_model.to_numpy()),
            "market_mid": summary(yb, b.mid.to_numpy()),
            "blend": summary(yb, pb),
            "blend_minus_market": bootstrap_diff(yb, pb, b.mid.to_numpy(), groups=days),
            "edge_after_fees_blend": edge_table(b2),
        },
    }


def _fee(prices: np.ndarray, fee_type: str, mult: Decimal, contracts: int) -> np.ndarray:
    c = Decimal(contracts)
    return np.array(
        [
            float(taker_fee_per_contract(Decimal(str(round(p, 4))), c, fee_type, mult))
            for p in prices
        ]
    )


def edge_table(
    q: pd.DataFrame, thresholds=(0.0, 0.02, 0.04, 0.06, 0.08, 0.10), contracts: int = 10
) -> list[dict]:
    """Hypothetical taker trades whenever model EV after fees >= threshold (one side per
    game, ``contracts`` per trade). P&L per contract after fees."""
    fee_type, mult = q.attrs["fee_type"], q.attrs["fee_multiplier"]
    ask_yes = q.yes_ask_close.to_numpy()
    ask_no = 1 - q.yes_bid_close.to_numpy()
    fee_yes, fee_no = (
        _fee(ask_yes, fee_type, mult, contracts),
        _fee(ask_no, fee_type, mult, contracts),
    )
    pm, y = q.p_model.to_numpy(), q.y.to_numpy()
    ev_yes = pm - ask_yes - fee_yes
    ev_no = (1 - pm) - ask_no - fee_no
    rows = []
    for t in thresholds:
        buy_yes = (ev_yes >= t) & (ev_yes >= ev_no)
        buy_no = (ev_no >= t) & ~buy_yes
        pnl = np.r_[
            y[buy_yes] - ask_yes[buy_yes] - fee_yes[buy_yes],
            (1 - y[buy_no]) - ask_no[buy_no] - fee_no[buy_no],
        ]
        ev = np.r_[ev_yes[buy_yes], ev_no[buy_no]]
        cost = np.r_[ask_yes[buy_yes] + fee_yes[buy_yes], ask_no[buy_no] + fee_no[buy_no]]
        n = len(pnl)
        se = float(pnl.std(ddof=1) / np.sqrt(n)) if n > 1 else None
        rows.append(
            {
                "min_ev": t,
                "trades": n,
                "mean_ev_predicted": round(float(ev.mean()), 4) if n else None,
                "mean_pnl_per_contract": round(float(pnl.mean()), 4) if n else None,
                "pnl_se": round(se, 4) if se is not None else None,
                "roi_on_cost": round(float(pnl.sum() / cost.sum()), 4) if n else None,
                "win_rate": round(float((pnl > 0).mean()), 3) if n else None,
            }
        )
    return rows
