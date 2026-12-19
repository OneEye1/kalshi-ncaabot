"""Read-only queries added for the seven-section dashboard. Nothing here writes, and the
only calculations are descriptive; trading rules stay in the engine."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ncaabot.dashboard.queries import _team_names, latest_snapshot
from ncaabot.db.models import (
    Game,
    LedgerEntry,
    MarketGameLink,
    ModelPrediction,
    PaperFill,
    PaperOrder,
    PaperSettlement,
    ShadowEvaluation,
)
from ncaabot.trading.ev import ev_per_contract
from ncaabot.trading.fees import UnknownFeeType, taker_fee_per_contract

SPORTS = {"mbb": "Men's", "wbb": "Women's"}
OPEN_ORDER = ("pending_approval", "approved", "filled", "partially_filled")


def _f(x: Any) -> float | None:
    return None if x is None else float(x)


def ledger_entries(s: Session) -> pd.DataFrame:
    rows = s.execute(
        select(LedgerEntry.ts, LedgerEntry.kind, LedgerEntry.amount, LedgerEntry.note).order_by(
            LedgerEntry.id
        )
    ).all()
    df = pd.DataFrame(rows, columns=["time", "kind", "amount", "note"])
    df["amount"] = df.amount.astype(float)
    return df


def position_sports(s: Session, tickers: list[str]) -> dict[str, str]:
    q = (
        select(MarketGameLink.ticker, Game.sport)
        .join(Game, Game.id == MarketGameLink.game_id)
        .where(MarketGameLink.ticker.in_(tickers))
    )
    return {t: SPORTS.get(sp, sp) for t, sp in s.execute(q).all()}


def trades(s: Session) -> pd.DataFrame:
    """One row per paper order that got at least one simulated fill."""
    names = _team_names(s)
    settlements = {x.ticker: x for x in s.scalars(select(PaperSettlement))}
    fills: dict[int, list[PaperFill]] = {}
    for f in s.scalars(select(PaperFill).order_by(PaperFill.id)):
        fills.setdefault(f.order_id, []).append(f)
    rows = []
    for o in s.scalars(select(PaperOrder).order_by(PaperOrder.id)):
        got = fills.get(o.id)
        if not got:
            continue
        g = s.get(Game, o.game_id)
        link = s.get(MarketGameLink, o.ticker)
        n = sum((f.contracts for f in got), Decimal(0))
        cost = sum((f.cost for f in got), Decimal(0))
        fee = sum((f.fee for f in got), Decimal(0))
        st = settlements.get(o.ticker)
        pnl = n * st.settlement_value - cost - fee if st else None
        correct = None
        if g and link and g.status == "final" and g.home_score is not None:
            winner = g.home_team_id if g.home_score > g.away_score else g.away_team_id
            correct = winner == link.yes_team_id
        rows.append(
            {
                "id": o.id,
                "opened_at": got[0].filled_at,
                "game": f"{names.get(g.away_team_id)} @ {names.get(g.home_team_id)}" if g else "",
                "sport": SPORTS.get(o.sport, o.sport),
                "team": names.get(link.yes_team_id, "") if link else "",
                "contract": o.ticker,
                "side": "YES",
                "entry_price": float(cost / n),
                "contracts": float(n),
                "fees": float(fee),
                "total_cost": float(cost + fee),
                "payout": _f(n * st.settlement_value) if st else None,
                "pnl": _f(pnl),
                "return": _f(pnl / (cost + fee)) if st else None,
                "status": "settled" if st else "open",
                "picked_winner": correct,
                "model_version": o.model_version,
                "hours_held": (st.settled_at - got[0].filled_at).total_seconds() / 3600
                if st
                else None,
            }
        )
    cols = [
        "id", "opened_at", "game", "sport", "team", "contract", "side", "entry_price",
        "contracts", "fees", "total_cost", "payout", "pnl", "return", "status",
        "picked_winner", "model_version", "hours_held",
    ]  # fmt: skip
    return pd.DataFrame(rows, columns=cols)


def trade_stats(df: pd.DataFrame) -> dict[str, Any]:
    """Statistics over settled trades; ``None`` where a figure is not defined."""
    d = df[df.status == "settled"]
    wins, losses = d[d.pnl > 0].pnl, d[d.pnl <= 0].pnl
    cost = d.total_cost.sum()
    return {
        "trades": len(df),
        "settled": len(d),
        "profitable": len(wins),
        "unprofitable": len(losses),
        "pnl": float(d.pnl.sum()) if len(d) else None,
        "roi": float(d.pnl.sum() / cost) if cost else None,
        "average": float(d.pnl.mean()) if len(d) else None,
        "average_win": float(wins.mean()) if len(wins) else None,
        "average_loss": float(losses.mean()) if len(losses) else None,
        "profit_factor": float(wins.sum() / -losses.sum()) if losses.sum() < 0 else None,
        "average_hours": float(d.hours_held.mean()) if len(d) else None,
    }


def prediction_results(s: Session) -> pd.DataFrame:
    """For each finished game, the last stored prediction made BEFORE its start."""
    q = (
        select(ModelPrediction, Game)
        .join(Game, Game.id == ModelPrediction.game_id)
        .where(Game.status == "final", ModelPrediction.created_at < Game.start_time)
        .order_by(ModelPrediction.created_at, ModelPrediction.id)
    )
    names = _team_names(s)
    latest = {}
    for pred, game in s.execute(q).all():
        if game.home_score is not None and game.away_score is not None:
            latest[game.id] = (pred, game)
    rows = [
        {
            "start": g.start_time,
            "sport": g.sport,
            "season": g.season,
            "model_version": p.model_version,
            "p_home": p.p_home,
            "home_won": int(g.home_score > g.away_score),
            "home": names.get(g.home_team_id, "?"),
            "away": names.get(g.away_team_id, "?"),
        }
        for p, g in latest.values()
    ]
    cols = ["start", "sport", "season", "model_version", "p_home", "home_won", "home", "away"]
    return pd.DataFrame(rows, columns=cols)


def _side(s: Session, link: MarketGameLink | None, now: datetime) -> dict[str, Any]:
    snap = latest_snapshot(s, link.ticker, now) if link else None
    return {
        "ticker": link.ticker if link else None,
        "bid": _f(snap.yes_bid) if snap else None,
        "ask": _f(snap.yes_ask) if snap else None,
        "ask_size": _f(snap.yes_ask_size) if snap else None,
        "quote_at": snap.captured_at if snap else None,
    }


def _ev(p: float | None, ask: float | None, ev: ShadowEvaluation | None) -> float | None:
    """Model-only EV of one contract at the ask, using the project's EV and fee functions
    and the fee terms the engine recorded for this game."""
    if p is None or ask is None or ev is None or not 0 < ask < 1:
        return None
    price = Decimal(str(ask))
    try:
        fee = taker_fee_per_contract(price, Decimal(1), ev.fee_type, ev.fee_multiplier)
    except UnknownFeeType:
        return None
    return float(ev_per_contract(p, price, fee))


def opportunity_status(mapped: bool, p: float | None, asks: list, order, fails) -> str:
    """A model/market difference alone is never an opportunity: only an engine order is."""
    if order is not None and order in OPEN_ORDER:
        return "Potential opportunity"
    if not mapped:
        return "Market unavailable"
    if p is None or all(a is None for a in asks):
        return "Insufficient information"
    if fails:
        return "No qualifying opportunity"
    return "Monitoring"


def _latest_by_game(s: Session, model: Any, ids: list[str]) -> dict[str, Any]:
    """The newest row (highest id) per game, in one query."""
    newest = select(func.max(model.id)).where(model.game_id.in_(ids)).group_by(model.game_id)
    return {x.game_id: x for x in s.scalars(select(model).where(model.id.in_(newest)))}


def matchups(s: Session, now: datetime, hours: float) -> list[dict[str, Any]]:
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
    ids = [g.id for g in games]
    preds = {
        x.game_id: x
        for x in s.scalars(
            select(ModelPrediction)
            .where(ModelPrediction.game_id.in_(ids))
            .order_by(ModelPrediction.created_at, ModelPrediction.id)
        )
    }  # later rows overwrite earlier ones: the latest prediction wins
    game_links: dict[str, dict[int, MarketGameLink]] = {}
    for x in s.scalars(
        select(MarketGameLink).where(
            MarketGameLink.game_id.in_(ids), MarketGameLink.status == "mapped"
        )
    ):
        game_links.setdefault(x.game_id, {})[x.yes_team_id] = x
    evals = _latest_by_game(s, ShadowEvaluation, ids)
    orders = _latest_by_game(s, PaperOrder, ids)
    out = []
    for g in games:
        pred, ev, order = preds.get(g.id), evals.get(g.id), orders.get(g.id)
        links = game_links.get(g.id, {})
        p = pred.p_home if pred else None
        sides = []
        for team, prob in (
            (g.home_team_id, p),
            (g.away_team_id, None if p is None else 1 - p),
        ):
            side = _side(s, links.get(team), now)
            bid, ask = side["bid"], side["ask"]
            mid = (bid + ask) / 2 if bid is not None and ask is not None else None
            side |= {
                "team": names.get(team, "?"),
                "model": prob,
                "mid": mid,
                "difference": prob - mid if prob is not None and mid is not None else None,
                "ev": _ev(prob, ask, ev),
            }
            sides.append(side)
        fails = list(ev.fails) if ev else []
        out.append(
            {
                "game_id": g.id,
                "tip": g.start_time,
                "sport": SPORTS.get(g.sport, g.sport),
                "game": f"{sides[1]['team']} @ {sides[0]['team']}",
                "conference_game": g.conference_game,
                "neutral_site": g.neutral_site,
                "predicted_at": pred.created_at if pred else None,
                "model_version": pred.model_version if pred else None,
                "sides": sides,
                "fails": fails,
                "evaluated_at": ev.evaluated_at if ev else None,
                "order_id": order.id if order else None,
                "order_status": order.status if order else None,
                "status": opportunity_status(
                    bool(links),
                    p,
                    [x["ask"] for x in sides],
                    order.status if order else None,
                    fails,
                ),
            }
        )
    return out


def order_fee_terms(s: Session, game_id: str) -> tuple[str, Decimal] | None:
    ev = s.scalars(
        select(ShadowEvaluation)
        .where(ShadowEvaluation.game_id == game_id)
        .order_by(ShadowEvaluation.evaluated_at.desc(), ShadowEvaluation.id.desc())
        .limit(1)
    ).first()
    return (ev.fee_type, ev.fee_multiplier) if ev else None


def data_coverage(s: Session) -> pd.DataFrame:
    rows = s.execute(
        select(Game.sport, Game.season, func.count(), func.count(Game.home_score))
        .group_by(Game.sport, Game.season)
        .order_by(Game.sport, Game.season.desc())
    ).all()
    df = pd.DataFrame(rows, columns=["sport", "season", "games", "with_score"])
    df["sport"] = df.sport.map(SPORTS)
    return df


def manifests(models_dir: Path) -> dict[str, dict[str, Any]]:
    out = {}
    for sport in SPORTS:
        cur = models_dir / sport / "current.json"
        if not cur.exists():
            continue
        version = json.loads(cur.read_text(encoding="utf-8"))["version"]
        path = models_dir / sport / version / "manifest.json"
        history = sorted(p.parent.name for p in (models_dir / sport).glob("*/manifest.json"))
        out[sport] = json.loads(path.read_text(encoding="utf-8")) | {
            "version": version,
            "history": history,
        }
    return out
