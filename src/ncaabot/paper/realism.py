"""Simulator realism checks on REAL recorded Kalshi order books.

Answers, from the books the recorder stored before tip:
- how wide spreads are and how often a book is one-sided;
- how much size sits at the best YES ask, i.e. whether the simulator's typical order
  (``fill_fraction`` of displayed size per level) can fill at the best price;
- how often the best ask moves near tip (latency risk);
- how far the hourly candle quotes used by the replay backtest are from the real book
  (candle-replay optimism), where both exist;
- for paper fills: how much of the displayed size each simulated fill took.

Everything is computed from stored data; nothing here calls any service.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd
from sqlalchemy import Engine, select, text

from ncaabot.db.models import MarketSnapshot, PaperFill
from ncaabot.db.session import session_scope
from ncaabot.paper.config import TradingConfig

BUCKETS = [(0, 1, "<1 h"), (1, 3, "1-3 h"), (3, 24, "3-24 h"), (24, 1e9, ">24 h")]
MIN_SAMPLE = 30

_SQL = """
SELECT s.id, s.ticker, s.captured_at, s.orderbook, g.start_time AS tip, g.sport
FROM market_snapshots s
JOIN market_game_links l ON l.ticker = s.ticker AND l.status = 'mapped'
JOIN games g ON g.id = l.game_id
WHERE s.source = 'orderbook' AND s.captured_at < g.start_time
"""


def _ladder(book: dict | None) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
    """(YES asks cheapest first, YES bids best first) from a stored snapshot."""
    book = book or {}
    asks = sorted((1 - float(p), float(q)) for p, q in book.get("no_bids", []))
    bids = sorted(((float(p), float(q)) for p, q in book.get("yes_bids", [])), reverse=True)
    return asks, bids


def load_books(engine: Engine) -> pd.DataFrame:
    with engine.connect() as c:
        df = pd.read_sql(text(_SQL), c)
    if df.empty:
        return df
    df["captured_at"] = pd.to_datetime(df.captured_at, utc=True, format="mixed")
    df["tip"] = pd.to_datetime(df.tip, utc=True, format="mixed")
    df["hours_to_tip"] = (df.tip - df.captured_at).dt.total_seconds() / 3600
    rows = []
    for b in df.orderbook:
        b = b if isinstance(b, dict) else (json.loads(b) if b else {})
        asks, bids = _ladder(b)
        ask, ask_sz = asks[0] if asks else (np.nan, 0.0)
        bid = bids[0][0] if bids else np.nan
        within2 = sum(q for p, q in asks if asks and p <= asks[0][0] + 0.02 + 1e-9)
        rows.append((ask, ask_sz, bid, within2, len(asks)))
    df[["ask", "ask_size", "bid", "size_within_2c", "ask_levels"]] = pd.DataFrame(
        rows, index=df.index
    )
    df["spread"] = df.ask - df.bid
    df["one_sided"] = df.ask.isna() | df.bid.isna()
    df["bucket"] = pd.cut(
        df.hours_to_tip,
        [b[0] for b in BUCKETS] + [BUCKETS[-1][1]],
        labels=[b[2] for b in BUCKETS],
        right=False,
    )
    return df.drop(columns=["orderbook"])


def depth_table(df: pd.DataFrame, cfg: TradingConfig, sizes=(5, 10, 20)) -> pd.DataFrame:
    """Per time-to-tip bucket: spreads and whether typical orders fill at the best ask."""
    ff = float(cfg.fill_fraction)
    out = []
    for label, d in df.groupby("bucket", observed=True):
        two = d[~d.one_sided]
        row: dict[str, Any] = {
            "time_to_tip": label,
            "books": len(d),
            "markets": d.ticker.nunique(),
            "one_sided_pct": 100 * d.one_sided.mean(),
            "median_spread_c": 100 * two.spread.median() if len(two) else np.nan,
            "spread_le_max_pct": 100 * (two.spread <= float(cfg.max_spread) + 1e-9).mean()
            if len(two)
            else np.nan,
            "median_size_at_ask": two.ask_size.median() if len(two) else np.nan,
            "median_size_within_2c": two.size_within_2c.median() if len(two) else np.nan,
        }
        for n in sizes:
            row[f"fills_{n}_at_best_pct"] = (
                100 * (two.ask_size * ff >= n).mean() if len(two) else np.nan
            )
        out.append(row)
    return pd.DataFrame(out)


def movement_table(df: pd.DataFrame, max_gap_min: float = 20) -> pd.DataFrame:
    """Best-ask changes per hour observed, from consecutive stored books of a market.

    The recorder stores a book only when it changes (plus an hourly heartbeat) and
    fetches every 2-15 minutes near tip, so this is a lower bound on how often the
    price moves; gaps longer than ``max_gap_min`` are not counted as observed time."""
    out = []
    d = df.sort_values(["ticker", "captured_at"])
    d = d.assign(
        gap_min=d.groupby("ticker").captured_at.diff().dt.total_seconds() / 60,
        ask_changed=d.groupby("ticker").ask.diff().abs() > 1e-9,
        ask_move_c=100 * d.groupby("ticker").ask.diff().abs(),
    )
    d = d[d.gap_min.notna() & (d.gap_min <= max_gap_min)]
    for label, g in d.groupby("bucket", observed=True):
        hours = g.gap_min.sum() / 60
        out.append(
            {
                "time_to_tip": label,
                "pairs": len(g),
                "observed_hours": hours,
                "ask_changes_per_hour": g.ask_changed.sum() / hours if hours else np.nan,
                "median_move_c_when_changed": g.loc[g.ask_changed, "ask_move_c"].median(),
            }
        )
    return pd.DataFrame(out)


def candle_vs_book(engine: Engine, df: pd.DataFrame, window_min: int = 5) -> dict[str, Any]:
    """Compare recorded best asks with the hourly candle closing ask (as used by the
    replay) where a candle closes within ``window_min`` after the snapshot."""
    if df.empty:
        return {"pairs": 0}
    with engine.connect() as c:
        cd = pd.read_sql(
            text(
                "SELECT ticker, end_period_ts, yes_ask_close FROM kalshi_candles "
                "WHERE ticker IN (SELECT DISTINCT ticker FROM market_snapshots "
                "WHERE source = 'orderbook')"
            ),
            c,
        )
    if cd.empty:
        return {"pairs": 0}
    cd["yes_ask_close"] = pd.to_numeric(cd.yes_ask_close)
    snaps = df[~df.one_sided].copy()
    snaps["ts"] = snaps.captured_at.astype("int64") // 10**9
    m = pd.merge_asof(
        snaps.sort_values("ts"),
        cd.sort_values("end_period_ts"),
        left_on="ts",
        right_on="end_period_ts",
        by="ticker",
        direction="forward",
        tolerance=window_min * 60,
    ).dropna(subset=["yes_ask_close"])
    if m.empty:
        return {"pairs": 0}
    diff = 100 * (m.yes_ask_close - m.ask)
    return {
        "pairs": int(len(m)),
        "markets": int(m.ticker.nunique()),
        "mean_candle_minus_book_c": float(diff.mean()),
        "median_abs_diff_c": float(diff.abs().median()),
        "candle_cheaper_pct": float(100 * (diff < -1e-9).mean()),
    }


def paper_fill_usage(engine: Engine) -> dict[str, Any]:
    """Share of the displayed size at each taken level used by simulated fills."""
    rows = []
    with session_scope(engine) as s:
        for f in s.scalars(select(PaperFill)):
            snap = s.get(MarketSnapshot, f.snapshot_id) if f.snapshot_id else None
            if snap is None:
                continue
            asks = dict((round(p, 4), q) for p, q in _ladder(snap.orderbook)[0])
            for price, n in f.detail.get("levels", []):
                shown = asks.get(round(float(price), 4))
                if shown:
                    rows.append(float(Decimal(n)) / shown)
    if not rows:
        return {"levels": 0}
    a = np.array(rows)
    return {"levels": len(a), "median_share": float(np.median(a)), "max_share": float(a.max())}


def report(engine: Engine, cfg: TradingConfig, now: datetime) -> dict[str, Any]:
    df = load_books(engine)
    if df.empty:
        return {"books": 0}
    return {
        "generated_at": now.isoformat(),
        "books": int(len(df)),
        "markets": int(df.ticker.nunique()),
        "first": df.captured_at.min().isoformat(),
        "last": df.captured_at.max().isoformat(),
        "depth": depth_table(df, cfg),
        "movement": movement_table(df),
        "candle_vs_book": candle_vs_book(engine, df),
        "paper_fills": paper_fill_usage(engine),
        "fill_fraction": float(cfg.fill_fraction),
        "max_spread": float(cfg.max_spread),
    }


def _fmt(df: pd.DataFrame) -> str:
    if df.empty:
        return "_no data_\n"
    cols = list(df.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in df.itertuples(index=False):
        cells = []
        for v in r:
            if isinstance(v, float):
                cells.append("-" if np.isnan(v) else f"{v:,.1f}")
            else:
                cells.append(str(v))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def render(r: dict[str, Any]) -> str:
    if not r.get("books"):
        return "# Simulator realism\n\nNo recorded pregame order books yet. Run `ncaabot run`.\n"
    thin = r["books"] < 500
    out = [
        "# Simulator realism check (real recorded Kalshi order books)\n",
        f"Generated {r['generated_at'][:16]} UTC from {r['books']:,} pregame order books of "
        f"{r['markets']:,} markets, recorded {r['first'][:16]} to {r['last'][:16]} UTC. "
        f"Simulator: fill fraction {r['fill_fraction']:.0%} of displayed size per level, "
        f"max spread {100 * r['max_spread']:.0f}c.\n",
    ]
    if thin:
        out.append(
            "> **Small sample.** These numbers come from a short recording window; keep "
            "`ncaabot run` running to grow it before drawing conclusions.\n"
        )
    out += [
        "## Spread and depth at the best YES ask\n",
        "`fills_N_at_best_pct`: share of two-sided books where an order of N contracts fills "
        "entirely at the best ask under the simulator's fill fraction.\n",
        _fmt(r["depth"]),
        "## Price movement (latency risk)\n",
        "Best-ask changes per observed hour between consecutive stored books (a lower bound: "
        "books are fetched every 2-15 minutes near tip).\n",
        _fmt(r["movement"]),
        "## Hourly candles vs the real book\n",
    ]
    c = r["candle_vs_book"]
    if c.get("pairs", 0) < MIN_SAMPLE:
        out.append(
            f"Only {c.get('pairs', 0)} snapshot/candle pairs so far (need {MIN_SAMPLE}). Candles "
            "are backfilled after markets settle (`ncaabot backfill-kalshi`).\n"
        )
    else:
        out.append(
            f"{c['pairs']} pairs ({c['markets']} markets): candle closing ask minus recorded best "
            f"ask averages {c['mean_candle_minus_book_c']:+.2f}c (median absolute "
            f"{c['median_abs_diff_c']:.2f}c); the candle was cheaper in "
            f"{c['candle_cheaper_pct']:.0f}% of pairs.\n"
        )
    p = r["paper_fills"]
    out.append("## Simulated paper fills\n")
    if not p.get("levels"):
        out.append("No paper fills yet.\n")
    else:
        out.append(
            f"{p['levels']} price levels taken; median share of displayed size "
            f"{p['median_share']:.0%}, max {p['max_share']:.0%}.\n"
        )
    return "\n".join(out)
