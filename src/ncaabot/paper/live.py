"""Live evaluation of the model against Kalshi's real pregame prices (Phase 8).

Built from the shadow log (``shadow_evaluations``): what the paper engine saw for every
game it evaluated, whether or not it traded. For each settled game the *decision point*
is the engine's last evaluation before the pre-tip cutoff: the prediction it had then
and the real best bid/ask of both teams' markets. Per sport, never pooled:

- forecast: model P(home) vs Kalshi's pregame price (mean of the home mid and 1 - the
  away mid; a mid is not executable, it is only a probability estimate) on the same games;
- shadow trades: one-contract taker buys at the real best ask, plus the taker fee, that
  the *pure model* (weight 1) would make at several EV thresholds, settled with Kalshi's
  official result; closing-line value (CLV) against the last recorded book before tip;
- the actual paper ledger.

Outcomes come only from Kalshi's official ``result`` on both markets of a game; games
whose two results are missing or inconsistent are left out and counted. Nothing here
calls any service.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import Engine, func, select, text

from ncaabot.db.models import JobRun, ModelPrediction, ShadowEvaluation
from ncaabot.db.session import session_scope
from ncaabot.models.metrics import bootstrap_diff, calibration_table, summary
from ncaabot.paper.config import TradingConfig
from ncaabot.paper.realism import _ladder
from ncaabot.paper.report import paper_status
from ncaabot.trading.fees import taker_fee_per_contract

THRESHOLDS = (0.0, 0.02, 0.03, 0.05, 0.08)
CLOSE_MAX_AGE = timedelta(minutes=60)
MIN_GAMES_FOR_CONCLUSION = 300
ET = "America/New_York"

_SHADOW_SQL = """
SELECT x.*, g.start_time AS final_tip, g.status AS game_status,
       mh.result AS home_result, ma.result AS away_result
FROM shadow_evaluations x
JOIN games g ON g.id = x.game_id
JOIN kalshi_markets mh ON mh.ticker = x.home_ticker
JOIN kalshi_markets ma ON ma.ticker = x.away_ticker
"""

_CLOSE_SQL = """
SELECT ticker, captured_at, orderbook FROM (
  SELECT s.ticker, s.captured_at, s.orderbook,
         ROW_NUMBER() OVER (PARTITION BY s.ticker ORDER BY s.captured_at DESC, s.id DESC) AS rn
  FROM market_snapshots s
  JOIN market_game_links l ON l.ticker = s.ticker AND l.status = 'mapped'
  JOIN games g ON g.id = l.game_id
  WHERE s.source = 'orderbook' AND s.captured_at < g.start_time
    AND s.ticker IN (SELECT home_ticker FROM shadow_evaluations
                     UNION SELECT away_ticker FROM shadow_evaluations)
) t WHERE rn = 1
"""


def _num(df: pd.DataFrame, cols: list[str]) -> None:
    for c in cols:
        df[c] = pd.to_numeric(df[c], errors="coerce")


def decision_points(engine: Engine, cfg: TradingConfig) -> tuple[pd.DataFrame, dict]:
    """One row per game: the last shadow evaluation before tip - cutoff, with outcome."""
    with engine.connect() as c:
        df = pd.read_sql(text(_SHADOW_SQL), c)
    counts: dict[str, int] = {"games_evaluated": int(df.game_id.nunique()) if len(df) else 0}
    if df.empty:
        return df, counts
    for col in ("evaluated_at", "final_tip"):
        df[col] = pd.to_datetime(df[col], utc=True, format="mixed")
    _num(
        df,
        [
            "home_bid",
            "home_ask",
            "home_ask_size",
            "away_bid",
            "away_ask",
            "away_ask_size",
            "fee_multiplier",
        ],
    )
    cutoff = df.final_tip - timedelta(minutes=cfg.cutoff_before_tip_min)
    df = df[(df.evaluated_at <= cutoff) & (df.evaluated_at >= df.final_tip - timedelta(hours=48))]
    df = df.sort_values(["game_id", "evaluated_at", "id"]).drop_duplicates("game_id", keep="last")
    counts["with_decision_point"] = len(df)
    res = df[["home_result", "away_result"]]
    settled = res.isin(["yes", "no"]).all(axis=1)
    consistent = settled & (res.home_result != res.away_result)
    counts["awaiting_result"] = int((~settled).sum())
    counts["inconsistent_result"] = int((settled & ~consistent).sum())
    df = df[consistent & df.p_home.notna()].copy()
    counts["scored"] = len(df)
    df["y_home"] = (df.home_result == "yes").astype(float)
    df["home_mid"] = (df.home_bid + df.home_ask) / 2
    df["away_mid"] = (df.away_bid + df.away_ask) / 2
    df["p_market"] = df[["home_mid"]].assign(a=1 - df.away_mid).mean(axis=1, skipna=True)
    df["day"] = df.final_tip.dt.tz_convert(ET).dt.date
    return df, counts


def closing_mids(engine: Engine) -> dict[str, tuple[float, datetime]]:
    """Last recorded pregame book mid per ticker, with its time."""
    with engine.connect() as c:
        rows = c.execute(text(_CLOSE_SQL)).all()
    out = {}
    for t, at, book in rows:
        book = book if isinstance(book, dict) else (json.loads(book) if book else {})
        asks, bids = _ladder(book)
        if asks and bids:
            out[t] = ((asks[0][0] + bids[0][0]) / 2, pd.to_datetime(at, utc=True))
    return out


def forecast(dp: pd.DataFrame) -> dict[str, Any]:
    d = dp[dp.p_market.notna()]
    if len(d) < 2:
        return {"n": len(d)}
    y, pm, pk = d.y_home.to_numpy(), d.p_home.to_numpy(), d.p_market.to_numpy()
    out: dict[str, Any] = {
        "n": len(d),
        "days": int(d.day.nunique()),
        "model": summary(y, pm),
        "market": summary(y, pk),
        "calibration_model": calibration_table(y, pm, bins=5),
        "calibration_market": calibration_table(y, pk, bins=5),
    }
    if d.day.nunique() >= 2:
        out["model_minus_market_logloss"] = bootstrap_diff(y, pm, pk, groups=d.day.to_numpy())
    return out


def _fee(ask: float, fee_type: str, mult: float) -> float:
    return float(
        taker_fee_per_contract(
            Decimal(str(round(ask, 4))), Decimal(1), fee_type, Decimal(str(mult))
        )
    )


def shadow_trades(
    dp: pd.DataFrame, cfg: TradingConfig, closes: dict[str, tuple[float, datetime]]
) -> tuple[list[dict], pd.DataFrame]:
    """Pure-model (weight 1) one-contract buys at the decision point's real ask."""
    rows = []
    for r in dp.itertuples(index=False):
        best = None
        for side, p, y in (("home", r.p_home, r.y_home), ("away", 1 - r.p_home, 1 - r.y_home)):
            ask, bid, size = (getattr(r, f"{side}_{k}") for k in ("ask", "bid", "ask_size"))
            if pd.isna(ask) or pd.isna(bid) or ask - bid > float(cfg.max_spread) + 1e-9:
                continue
            if pd.isna(size) or size < float(cfg.min_liquidity):
                continue
            fee = _fee(ask, r.fee_type, r.fee_multiplier)
            ev = p - ask - fee
            if best is None or ev > best["ev"]:
                ticker = getattr(r, f"{side}_ticker")
                close = closes.get(ticker)
                fresh = close is not None and r.final_tip - close[1] <= CLOSE_MAX_AGE
                best = {
                    "game_id": r.game_id,
                    "ticker": ticker,
                    "day": r.day,
                    "p": p,
                    "ask": ask,
                    "fee": fee,
                    "ev": ev,
                    "pnl": y - ask - fee,
                    "clv_c": 100 * (close[0] - ask) if fresh else np.nan,
                }
        if best is not None:
            rows.append(best)
    t = pd.DataFrame(rows)
    table = []
    for th in THRESHOLDS:
        x = t[t.ev >= th] if len(t) else t
        n = len(x)
        se = lambda v: float(v.std(ddof=1) / np.sqrt(v.count())) if v.count() > 1 else np.nan  # noqa: E731
        table.append(
            {
                "min_ev": th,
                "trades": n,
                "mean_ev_predicted": float(x.ev.mean()) if n else np.nan,
                "mean_pnl": float(x.pnl.mean()) if n else np.nan,
                "pnl_se": se(x.pnl) if n else np.nan,
                "roi_on_cost": float(x.pnl.sum() / (x.ask + x.fee).sum()) if n else np.nan,
                "win_rate": float((x.pnl > 0).mean()) if n else np.nan,
                "mean_clv_c": float(x.clv_c.mean()) if n else np.nan,
                "clv_se_c": se(x.clv_c) if n else np.nan,
                "clv_n": int(x.clv_c.count()) if n else 0,
            }
        )
    return table, t


def operations(engine: Engine, now: datetime) -> dict[str, Any]:
    """Freshness of predictions, the shadow log and paper cycles (for monitoring)."""
    with session_scope(engine) as s:
        last_pred = dict(
            s.execute(
                select(ModelPrediction.sport, func.max(ModelPrediction.created_at)).group_by(
                    ModelPrediction.sport
                )
            ).all()
        )
        last_shadow = s.scalar(select(func.max(ShadowEvaluation.evaluated_at)))
        since = now - timedelta(hours=24)
        cycles = dict(
            s.execute(
                select(JobRun.status, func.count())
                .where(JobRun.job == "paper_cycle", JobRun.started_at >= since)
                .group_by(JobRun.status)
            ).all()
        )
    return {
        "last_prediction": {k: v.isoformat() for k, v in last_pred.items() if v},
        "last_shadow_evaluation": last_shadow.isoformat() if last_shadow else None,
        "paper_cycles_24h": cycles,
    }


def report(engine: Engine, cfg: TradingConfig, now: datetime) -> dict[str, Any]:
    dp, counts = decision_points(engine, cfg)
    closes = closing_mids(engine) if len(dp) else {}
    sports = {}
    for sport in ("mbb", "wbb"):
        d = dp[dp.sport == sport] if len(dp) else dp
        table, trades = shadow_trades(d, cfg, closes) if len(d) else ([], pd.DataFrame())
        sports[sport] = {
            "games": len(d),
            "forecast": forecast(d) if len(d) else {"n": 0},
            "shadow": table,
            "configured_weight": float(cfg.model_weight.get(sport, 1.0)),
        }
    with session_scope(engine) as s:
        ledger_view = paper_status(s, cfg, now)
    return {
        "generated_at": now.isoformat(),
        "counts": counts,
        "first_game": dp.final_tip.min().isoformat() if len(dp) else None,
        "last_game": dp.final_tip.max().isoformat() if len(dp) else None,
        "sports": sports,
        "ledger": ledger_view,
        "operations": operations(engine, now),
        "cfg": {
            "min_ev": float(cfg.min_ev),
            "max_spread": float(cfg.max_spread),
            "min_liquidity": float(cfg.min_liquidity),
            "cutoff_min": cfg.cutoff_before_tip_min,
            "approved": cfg.approved,
        },
    }


# ------------------------------------------------------------------------ rendering
def _f(v: Any, fmt: str = "{:.4f}") -> str:
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "-"
    return fmt.format(v)


def _table(rows: list[dict], cols: list[tuple[str, str, str]]) -> str:
    out = ["| " + " | ".join(h for _, h, _ in cols) + " |", "|" + "---|" * len(cols)]
    for r in rows:
        out.append("| " + " | ".join(_f(r.get(k), f) for k, _, f in cols) + " |")
    return "\n".join(out) + "\n"


def _calib(df: pd.DataFrame, bins: int = 5) -> str:
    rows = [
        {"bin": f"{b / bins:.1f}-{(b + 1) / bins:.1f}", "n": n, "p": p, "y": y}
        for b, n, p, y in zip(df["bin"], df["n"], df["p_mean"], df["y_mean"], strict=True)
    ]
    return _table(
        rows,
        [
            ("bin", "bin", "{}"),
            ("n", "games", "{}"),
            ("p", "mean forecast", "{:.3f}"),
            ("y", "home win rate", "{:.3f}"),
        ],
    )


def render(r: dict[str, Any]) -> str:
    c = r["counts"]
    out = [
        "# Live paper trading: model vs Kalshi (real prices, simulated trades)\n",
        f"Generated {r['generated_at'][:16]} UTC. Nothing here was sent to any exchange.\n",
    ]
    if not c.get("games_evaluated"):
        out.append("No shadow evaluations yet. Run `ncaabot run --paper`.\n")
        return "\n".join(out)
    out.append(
        f"Games evaluated: {c['games_evaluated']}; with a decision point before the "
        f"{r['cfg']['cutoff_min']:.0f}-minute cutoff: {c.get('with_decision_point', 0)}; "
        f"awaiting Kalshi's result: {c.get('awaiting_result', 0)}; inconsistent results "
        f"(excluded): {c.get('inconsistent_result', 0)}; scored: {c.get('scored', 0)}"
        + (f" (tips {r['first_game'][:10]} to {r['last_game'][:10]})" if r["first_game"] else "")
        + ".\n"
    )
    for sport, x in r["sports"].items():
        out.append(f"## {sport.upper()} ({x['games']} scored games)\n")
        f = x["forecast"]
        if f.get("n", 0) < 2:
            out.append("Not enough settled games yet.\n")
            continue
        if f["n"] < MIN_GAMES_FOR_CONCLUSION:
            out.append(
                f"> **{f['n']} games over {f['days']} days is too few to conclude anything** "
                f"(need roughly {MIN_GAMES_FOR_CONCLUSION}+). Differences below are mostly noise.\n"
            )
        out.append("### Forecast at the decision point\n")
        out.append(
            _table(
                [{"who": "model", **f["model"]}, {"who": "Kalshi mid", **f["market"]}],
                [
                    ("who", "", "{}"),
                    ("n", "games", "{}"),
                    ("log_loss", "log loss", "{:.4f}"),
                    ("brier", "Brier", "{:.4f}"),
                    ("accuracy", "accuracy", "{:.3f}"),
                    ("ece", "calibration error", "{:.3f}"),
                ],
            )
        )
        b = f.get("model_minus_market_logloss")
        if b:
            out.append(
                f"Model minus Kalshi log loss: {b['mean']:+.4f} (95% CI {b['lo']:+.4f} to "
                f"{b['hi']:+.4f}, resampling whole days). Negative would mean the model "
                "forecasts better than the market.\n"
            )
        out.append("Model calibration:\n\n" + _calib(f["calibration_model"]))
        out.append(
            "### Shadow trades (pure model, 1 contract, real ask + taker fee)\n\n"
            f"What the engine would have bought at model weight 1; it trades at weight "
            f"{x['configured_weight']:g}. Spread <= {100 * r['cfg']['max_spread']:.0f}c and "
            f">= {r['cfg']['min_liquidity']:.0f} contracts at the ask. CLV: last recorded "
            "pregame mid of the bought market minus the price paid (positive = the market "
            "moved toward the model).\n"
        )
        out.append(
            _table(
                x["shadow"],
                [
                    ("min_ev", "min EV", "{:.2f}"),
                    ("trades", "trades", "{}"),
                    ("mean_ev_predicted", "predicted EV", "{:+.4f}"),
                    ("mean_pnl", "P&L / contract", "{:+.4f}"),
                    ("pnl_se", "± SE", "{:.4f}"),
                    ("roi_on_cost", "ROI", "{:+.2%}"),
                    ("win_rate", "win rate", "{:.0%}"),
                    ("mean_clv_c", "CLV (c)", "{:+.2f}"),
                    ("clv_se_c", "± SE", "{:.2f}"),
                    ("clv_n", "CLV n", "{}"),
                ],
            )
        )
    led = r["ledger"]
    out += [
        "## Paper ledger (simulated)\n",
        f"Equity {led['equity']} from {led['starting_balance']} ({led['total_return']}); "
        f"realized P&L {led['realized_pnl']}, open at cost {led['open_positions_at_cost']}. "
        f"Mode {led['controls']['mode']}; limits approved: {r['cfg']['approved']}.\n",
        "## Operations\n",
    ]
    op = r["operations"]
    preds = ", ".join(f"{k} {v[:16]}" for k, v in op["last_prediction"].items()) or "none"
    out.append(
        f"Last prediction: {preds}. Last shadow evaluation: "
        f"{(op['last_shadow_evaluation'] or 'none')[:16]}. Paper cycles in the last 24 h: "
        f"{op['paper_cycles_24h'] or 'none'}.\n"
    )
    return "\n".join(out)
