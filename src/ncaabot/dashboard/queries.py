"""Read-only queries behind the dashboard. Nothing here writes to the database or calls
any external service; every function reads what the engine and recorder stored.

Each value is labelled by where it comes from:
- *real market data*: Kalshi prices/books as recorded, with their snapshot timestamp;
- *paper (simulated)*: ledger, orders, fills, settlements;
- *model estimates*: stored predictions;
- *backtest*: model reports and saved replays.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from ncaabot.db.models import (
    Game,
    JobRun,
    KalshiMarket,
    LedgerEntry,
    MarketGameLink,
    MarketSnapshot,
    ModelPrediction,
    PaperEquity,
    PaperFill,
    PaperOrder,
    PaperSettlement,
    Team,
)
from ncaabot.paper import ledger
from ncaabot.paper.config import TradingConfig

ZERO = Decimal(0)


def _team_names(s: Session) -> dict[int, str]:
    return dict(s.execute(select(Team.id, Team.display_name)).all())


def _matchup(g: Game | None, names: dict[int, str]) -> str:
    if g is None:
        return ""
    return f"{names.get(g.away_team_id, '?')} @ {names.get(g.home_team_id, '?')}"


def latest_snapshot(s: Session, ticker: str, now: datetime) -> MarketSnapshot | None:
    return s.scalars(
        select(MarketSnapshot)
        .where(MarketSnapshot.ticker == ticker, MarketSnapshot.captured_at <= now)
        .order_by(MarketSnapshot.captured_at.desc())
        .limit(1)
    ).first()


# --------------------------------------------------------------------------- paper (simulated)


def portfolio(s: Session, cfg: TradingConfig, now: datetime) -> dict[str, Any]:
    eq = ledger.mark_equity(s, now, store=False)
    setts = list(s.scalars(select(PaperSettlement)))
    realized = sum((x.payout - x.cost_basis for x in setts), ZERO)
    peak = max(ledger.peak_equity(s) or eq.equity, eq.equity)
    return {
        "starting_balance": cfg.starting_balance,
        "cash": eq.cash,
        "invested": eq.open_cost,
        "positions_value": eq.positions_value,
        "equity": eq.equity,
        "realized_pnl": realized,
        "unrealized_pnl": eq.positions_value - eq.open_cost,
        "total_return": eq.equity / cfg.starting_balance - 1,
        "drawdown": (peak - eq.equity) / peak if peak > 0 else ZERO,
        "unmarked": eq.unmarked,
        "fees_paid": -sum(
            s.scalars(select(LedgerEntry.amount).where(LedgerEntry.kind == "fee")), ZERO
        ),
    }


def equity_curve(s: Session) -> pd.DataFrame:
    rows = s.execute(
        select(
            PaperEquity.ts, PaperEquity.equity, PaperEquity.cash, PaperEquity.open_cost
        ).order_by(PaperEquity.ts)
    ).all()
    df = pd.DataFrame(rows, columns=["ts", "equity", "cash", "invested"])
    for c in ("equity", "cash", "invested"):
        df[c] = df[c].astype(float)
    return df


def open_positions(s: Session, now: datetime) -> pd.DataFrame:
    names = _team_names(s)
    rows = []
    for t, pos in ledger.open_positions(s).items():
        snap = latest_snapshot(s, t, now)
        link = s.get(MarketGameLink, t)
        game = s.get(Game, link.game_id) if link and link.game_id else None
        bid = snap.yes_bid if snap and snap.yes_bid is not None else None
        rows.append(
            {
                "ticker": t,
                "game": _matchup(game, names),
                "yes_team": names.get(link.yes_team_id, "") if link else "",
                "tip": game.start_time if game else None,
                "game_status": game.status if game else None,
                "contracts": float(pos.contracts),
                "avg_price": float(pos.cost / pos.contracts),
                "cost_incl_fees": float(pos.basis),
                "yes_bid": float(bid) if bid is not None else None,
                "yes_ask": float(snap.yes_ask) if snap and snap.yes_ask is not None else None,
                "quote_at": snap.captured_at if snap else None,
                "marked_value": float(pos.contracts * bid) if bid is not None else None,
                "unrealized": float(pos.contracts * bid - pos.basis) if bid is not None else None,
            }
        )
    return pd.DataFrame(rows)


ORDER_COLUMNS = [
    "id",
    "created_at",
    "status",
    "mode",
    "game",
    "tip",
    "ticker",
    "yes_team",
    "contracts",
    "limit_price",
    "p_model",
    "p_trade",
    "ev_per_contract",
    "filled",
    "avg_fill",
    "fees",
    "pnl",
    "reason",
    "expires_at",
]


def orders(s: Session, statuses: list[str] | None = None, limit: int = 500) -> pd.DataFrame:
    names = _team_names(s)
    q = select(PaperOrder).order_by(PaperOrder.id.desc()).limit(limit)
    if statuses:
        q = q.where(PaperOrder.status.in_(statuses))
    settlements = {x.ticker: x for x in s.scalars(select(PaperSettlement))}
    rows = []
    for o in s.scalars(q):
        game = s.get(Game, o.game_id)
        link = s.get(MarketGameLink, o.ticker)
        fills = list(s.scalars(select(PaperFill).where(PaperFill.order_id == o.id)))
        n = sum((f.contracts for f in fills), ZERO)
        cost = sum((f.cost for f in fills), ZERO)
        fee = sum((f.fee for f in fills), ZERO)
        st = settlements.get(o.ticker)
        pnl = None
        if st is not None and n > 0:
            pnl = float(n * st.settlement_value - cost - fee)
        rows.append(
            {
                "id": o.id,
                "created_at": o.created_at,
                "status": o.status,
                "mode": o.mode,
                "game": _matchup(game, names),
                "tip": game.start_time if game else None,
                "ticker": o.ticker,
                "yes_team": names.get(link.yes_team_id, "") if link else "",
                "contracts": float(o.contracts),
                "limit_price": float(o.limit_price),
                "p_model": o.p_model,
                "p_trade": o.p_trade,
                "ev_per_contract": float(o.ev_per_contract)
                if o.ev_per_contract is not None
                else None,
                "filled": float(n),
                "avg_fill": float(cost / n) if n else None,
                "fees": float(fee),
                "pnl": pnl,
                "reason": o.reason,
                "expires_at": o.expires_at,
            }
        )
    return pd.DataFrame(rows, columns=ORDER_COLUMNS)


def order_detail(s: Session, order_id: int) -> dict[str, Any] | None:
    """Everything recorded about one paper order: decision rationale, prediction, the
    real order-book snapshots used, simulated fills, fees, ledger entries, settlement."""
    o = s.get(PaperOrder, order_id)
    if o is None:
        return None
    pred = s.get(ModelPrediction, o.prediction_id) if o.prediction_id else None
    fills = list(s.scalars(select(PaperFill).where(PaperFill.order_id == o.id)))
    snap_ids = (
        {o.snapshot_id} | {f.snapshot_id for f in fills} | {f.recheck_snapshot_id for f in fills}
    )
    snaps = {i: s.get(MarketSnapshot, i) for i in sorted(x for x in snap_ids if x is not None)}
    entries = list(s.scalars(select(LedgerEntry).where(LedgerEntry.order_id == o.id)))
    return {
        "order": o,
        "prediction": pred,
        "fills": fills,
        "snapshots": snaps,
        "ledger_entries": entries,
        "settlement": s.get(PaperSettlement, o.ticker),
        "market": s.get(KalshiMarket, o.ticker),
    }


def book_table(snap: MarketSnapshot) -> pd.DataFrame:
    """A stored order-book snapshot as a ladder: YES asks (from NO bids) and YES bids."""
    book = snap.orderbook or {}
    rows = [
        {"side": "YES ask", "price": 1 - float(p), "size": float(q)}
        for p, q in book.get("no_bids", [])
    ] + [
        {"side": "YES bid", "price": float(p), "size": float(q)}
        for p, q in book.get("yes_bids", [])
    ]
    df = pd.DataFrame(rows, columns=["side", "price", "size"])
    return df.sort_values("price", ascending=False).reset_index(drop=True)


def performance(s: Session) -> dict[str, Any]:
    """Settled paper trades: counts, win rate, P&L, ROI, fees; by sport."""
    rows = []
    for x in s.scalars(select(PaperSettlement)):
        o = s.scalars(
            select(PaperOrder).where(PaperOrder.ticker == x.ticker).order_by(PaperOrder.id)
        ).first()
        fee = sum(s.scalars(select(PaperFill.fee).where(PaperFill.ticker == x.ticker)), ZERO)
        rows.append(
            {
                "ticker": x.ticker,
                "sport": o.sport if o else "",
                "settled_at": x.settled_at,
                "contracts": float(x.contracts),
                "cost": float(x.cost_basis),
                "fees": float(fee),
                "payout": float(x.payout),
                "pnl": float(x.payout - x.cost_basis),
                "won": x.settlement_value >= Decimal("0.5"),
                "p_trade": o.p_trade if o else None,
            }
        )
    df = pd.DataFrame(
        rows,
        columns=[
            "ticker",
            "sport",
            "settled_at",
            "contracts",
            "cost",
            "fees",
            "payout",
            "pnl",
            "won",
            "p_trade",
        ],
    )

    def agg(d: pd.DataFrame) -> dict[str, Any]:
        if d.empty:
            return {"trades": 0}
        return {
            "trades": int(len(d)),
            "win_rate": float(d.won.mean()),
            "avg_p_trade": float(d.p_trade.mean()) if d.p_trade.notna().any() else None,
            "pnl": float(d.pnl.sum()),
            "staked": float(d.cost.sum()),
            "roi": float(d.pnl.sum() / d.cost.sum()) if d.cost.sum() else None,
            "fees": float(d.fees.sum()),
            "pnl_per_contract": float(d.pnl.sum() / d.contracts.sum()),
        }

    return {
        "all": agg(df),
        "by_sport": {sp: agg(d) for sp, d in df.groupby("sport")},
        "trades": df.sort_values("settled_at"),
    }


# --------------------------------------------------------------------------- model + market


def predictions_board(s: Session, now: datetime, hours: float = 48) -> pd.DataFrame:
    """Upcoming games: the latest stored model estimate next to the latest REAL Kalshi
    quote for each team's market (with its snapshot time)."""
    names = _team_names(s)
    games = s.scalars(
        select(Game)
        .where(
            Game.status == "scheduled",
            Game.start_time > now,
            Game.start_time <= now + timedelta(hours=hours),
        )
        .order_by(Game.start_time)
    ).all()
    rows = []
    for g in games:
        pred = s.scalars(
            select(ModelPrediction)
            .where(ModelPrediction.game_id == g.id)
            .order_by(ModelPrediction.created_at.desc())
            .limit(1)
        ).first()
        links = {
            lk.yes_team_id: lk
            for lk in s.scalars(
                select(MarketGameLink).where(
                    MarketGameLink.game_id == g.id, MarketGameLink.status == "mapped"
                )
            )
        }
        home = links.get(g.home_team_id)
        snap = latest_snapshot(s, home.ticker, now) if home else None
        bid = float(snap.yes_bid) if snap and snap.yes_bid is not None else None
        ask = float(snap.yes_ask) if snap and snap.yes_ask is not None else None
        p = pred.p_home if pred else None
        rows.append(
            {
                "tip": g.start_time,
                "sport": g.sport,
                "away": names.get(g.away_team_id, "?"),
                "home": names.get(g.home_team_id, "?"),
                "model_p_home": p,
                "model_version": pred.model_version if pred else None,
                "predicted_at": pred.created_at if pred else None,
                "home_ticker": home.ticker if home else None,
                "kalshi_home_bid": bid,
                "kalshi_home_ask": ask,
                "kalshi_mid": (bid + ask) / 2 if bid is not None and ask is not None else None,
                "quote_at": snap.captured_at if snap else None,
                "model_minus_mid": (p - (bid + ask) / 2)
                if p is not None and bid is not None and ask is not None
                else None,
                "markets_mapped": len(links),
            }
        )
    cols = [
        "tip",
        "sport",
        "away",
        "home",
        "model_p_home",
        "kalshi_mid",
        "model_minus_mid",
        "kalshi_home_bid",
        "kalshi_home_ask",
        "quote_at",
        "predicted_at",
        "model_version",
        "home_ticker",
        "markets_mapped",
    ]
    return pd.DataFrame(rows, columns=cols)


# --------------------------------------------------------------------------- system status


def job_status(s: Session) -> pd.DataFrame:
    sub = select(JobRun.job, func.max(JobRun.id).label("id")).group_by(JobRun.job).subquery()
    jr = aliased(JobRun)
    rows = s.execute(
        select(jr.job, jr.started_at, jr.finished_at, jr.status).join(sub, sub.c.id == jr.id)
    ).all()
    return pd.DataFrame(rows, columns=["job", "started_at", "finished_at", "status"])


def last_cycle(s: Session) -> JobRun | None:
    return s.scalars(
        select(JobRun).where(JobRun.job == "paper_cycle").order_by(JobRun.id.desc()).limit(1)
    ).first()


def market_data_freshness(s: Session) -> dict[str, Any]:
    last_book = s.scalar(
        select(func.max(MarketSnapshot.captured_at)).where(MarketSnapshot.source == "orderbook")
    )
    last_listing = s.scalar(
        select(func.max(MarketSnapshot.captured_at)).where(MarketSnapshot.source == "market")
    )
    last_pred = s.scalar(select(func.max(ModelPrediction.created_at)))
    return {
        "last_order_book": last_book,
        "last_listing": last_listing,
        "last_prediction": last_pred,
    }


# --------------------------------------------------------------------------- backtests


def model_reports(models_dir: Path) -> dict[str, dict[str, Any]]:
    """Kalshi comparison from each sport's current model manifest (backtest results)."""
    out = {}
    for sport in ("mbb", "wbb"):
        cur = models_dir / sport / "current.json"
        if not cur.exists():
            continue
        version = json.loads(cur.read_text(encoding="utf-8"))["version"]
        m = json.loads((models_dir / sport / version / "manifest.json").read_text(encoding="utf-8"))
        out[sport] = {"version": version, "model": m.get("model"), "report": m.get("report", {})}
    return out


def saved_replays(backtest_dir: Path) -> list[dict[str, Any]]:
    if not backtest_dir.exists():
        return []
    out = []
    for p in sorted(backtest_dir.glob("replay_*.json"), reverse=True):
        d = json.loads(p.read_text(encoding="utf-8"))
        d["file"] = p.name
        out.append(d)
    return out
