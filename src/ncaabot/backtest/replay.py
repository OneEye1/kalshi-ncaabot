"""Chronological replay of the paper-trading rules on historical Kalshi quotes.

Uses the same EV (``trading.ev``), sizing (``trading.sizing``), fees and portfolio limits
as the live paper engine, starting from the configured paper balance. Each game is
decided on the last 60-minute candle before tip (``backtest.kalshi.pregame_quotes``) and
settled from Kalshi's recorded result.

Limitations (stated in every result): candles carry no depth, so fills assume the full
size was available at the candle's closing ask (optimistic; the live simulator walks the
real book and takes at most ``fill_fraction`` of each level), and the min-liquidity rule
cannot be applied. Open positions are carried at cost (no intra-game marks).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pandas as pd

from ncaabot.paper.config import TradingConfig
from ncaabot.trading.ev import blend, ev_per_contract
from ncaabot.trading.fees import taker_fee, taker_fee_per_contract
from ncaabot.trading.sizing import SizingInputs, size_position

ZERO = Decimal(0)
SETTLE_AFTER_TIP = timedelta(hours=3)
LIMITATIONS = [
    "candles have no depth: fills assume full size at the closing ask (optimistic)",
    "min_liquidity rule not applied (no displayed size in candles)",
    "open positions carried at cost; drawdown measured on cash + cost",
]


def _d(x: float) -> Decimal:
    return Decimal(str(round(float(x), 4)))


@dataclass
class _Open:
    ticker: str
    settle_at: pd.Timestamp
    contracts: Decimal
    basis: Decimal
    y: float


@dataclass
class ReplayResult:
    trades: list[dict] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)
    summary: dict[str, Any] = field(default_factory=dict)


def replay(
    quotes: pd.DataFrame, p_home: pd.Series, cfg: TradingConfig, model_weight: float
) -> ReplayResult:
    """``quotes``: output of ``pregame_quotes`` (any subset of seasons); ``p_home``: model
    P(home win) indexed by game_id, out of sample for every game replayed."""
    fee_type = quotes.attrs["fee_type"]
    mult = Decimal(str(quotes.attrs["fee_multiplier"]))
    q = quotes[quotes.usable].copy()
    q["p_home"] = q.game_id.map(p_home)
    q = q[q.p_home.notna()]
    q["p_model"] = q.p_home.where(q.is_home, 1 - q.p_home)
    q["t"] = pd.to_datetime(q.end_period_ts, unit="s", utc=True)

    res = ReplayResult()
    skip: dict[str, int] = {}
    cash = cfg.starting_balance
    peak = cash
    max_dd = ZERO
    open_: list[_Open] = []
    realized_by_day: dict[Any, Decimal] = {}
    day_start_equity: dict[Any, Decimal] = {}
    halted_at = None

    def settle_until(t: pd.Timestamp) -> None:
        nonlocal cash
        for p in [p for p in open_ if p.settle_at <= t]:
            payout = p.contracts * _d(p.y)
            cash += payout
            day = p.settle_at.tz_convert("America/New_York").date()
            realized_by_day[day] = realized_by_day.get(day, ZERO) + payout - p.basis
            open_.remove(p)

    for gid, grp in q.sort_values("tip").groupby("game_id", sort=False):
        t = grp.t.max()
        settle_until(t)
        open_cost = sum((p.basis for p in open_), ZERO)
        equity = cash + open_cost
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak)
        day = grp.tip.iloc[0].tz_convert("America/New_York").date()
        day_start_equity.setdefault(day, equity)
        if halted_at is None and equity < peak * (1 - cfg.max_drawdown_frac):
            halted_at = str(day)
        if halted_at is not None:
            skip["halted"] = skip.get("halted", 0) + 1
            continue
        if realized_by_day.get(day, ZERO) <= -cfg.daily_loss_stop_frac * day_start_equity[day]:
            skip["daily_loss_stop"] = skip.get("daily_loss_stop", 0) + 1
            continue
        best = None
        for r in grp.itertuples():
            ask, bid = _d(r.yes_ask_close), _d(r.yes_bid_close)
            p = blend(float(r.p_model), float((ask + bid) / 2), model_weight)
            fee_pc = taker_fee_per_contract(ask, Decimal(1), fee_type, mult)
            ev = ev_per_contract(p, ask, fee_pc)
            if best is None or ev > best[0]:
                best = (ev, r, ask, bid, p, fee_pc)
        ev, r, ask, bid, p, fee_pc = best
        fails = []
        if ask - bid > cfg.max_spread:
            fails.append("spread_too_wide")
        if _d(p) - ask < cfg.min_edge:
            fails.append("edge_below_min")
        if ev < cfg.min_ev:
            fails.append("ev_below_min")
        if fails:
            for f in fails:
                skip[f] = skip.get(f, 0) + 1
            continue
        sz = size_position(
            SizingInputs(
                p=p,
                unit_cost=ask + fee_pc,
                equity=equity,
                cash=cash,
                open_cost=open_cost,
                kelly_fraction=cfg.kelly_fraction,
                max_position_frac=cfg.max_position_frac,
                max_exposure_frac=cfg.max_exposure_frac,
                min_cash_reserve_frac=cfg.min_cash_reserve_frac,
                step=cfg.contract_step,
            )
        )
        if sz.contracts <= 0:
            k = f"size_zero_{sz.binding}"
            skip[k] = skip.get(k, 0) + 1
            continue
        n = sz.contracts
        fee = taker_fee(ask, n, fee_type, mult)
        basis = ask * n + fee
        cash -= basis
        open_.append(_Open(r.ticker, r.tip + SETTLE_AFTER_TIP, n, basis, float(r.y)))
        res.trades.append(
            {
                "game_id": gid,
                "ticker": r.ticker,
                "tip": r.tip.isoformat(),
                "p_trade": round(p, 4),
                "ask": str(ask),
                "contracts": str(n),
                "fee": str(fee),
                "cost": str(basis),
                "ev_per_contract": str(ev),
                "won": bool(r.y == 1.0),
                "pnl": str(n * _d(r.y) - basis),
                "binding": sz.binding,
            }
        )
    settle_until(pd.Timestamp.max.tz_localize("UTC"))
    pnl = cash - cfg.starting_balance
    staked = sum((Decimal(t["cost"]) for t in res.trades), ZERO)
    contracts = sum((Decimal(t["contracts"]) for t in res.trades), ZERO)
    res.skipped = dict(sorted(skip.items(), key=lambda kv: -kv[1]))
    res.summary = {
        "games": int(q.game_id.nunique()),
        "trades": len(res.trades),
        "wins": sum(t["won"] for t in res.trades),
        "contracts": str(contracts),
        "staked": str(staked),
        "fees": str(sum((Decimal(t["fee"]) for t in res.trades), ZERO)),
        "start": str(cfg.starting_balance),
        "end": str(cash),
        "pnl": str(pnl),
        "return": f"{pnl / cfg.starting_balance:.2%}",
        "pnl_per_contract": str((pnl / contracts).quantize(Decimal("0.0001")))
        if contracts
        else None,
        "max_drawdown": f"{max_dd:.2%}",
        "halted_on": halted_at,
        "model_weight": model_weight,
        "limitations": LIMITATIONS,
    }
    return res


def unseen_inputs(engine, sport, models_dir) -> tuple[pd.DataFrame, pd.Series, str]:
    """Quotes and current-model P(home) for the seasons the model was not fitted on
    (test and live splits)."""
    from ncaabot.backtest.kalshi import pregame_quotes
    from ncaabot.features.build import build_features
    from ncaabot.features.efficiency import EffParams
    from ncaabot.features.elo import EloParams
    from ncaabot.models.dataset import EFFICIENCY_FIRST_SEASON, load_games
    from ncaabot.models.train import load_current

    model, manifest = load_current(models_dir, str(sport))
    g = load_games(engine, sport).games
    f = build_features(
        g,
        EloParams(**manifest["params"]["elo"]),
        EffParams(**manifest["params"]["efficiency"]),
        EFFICIENCY_FIRST_SEASON[sport],
    )
    unseen = f.split.isin(["test", "live"]) & f.home_d1 & f.away_d1
    p_home = pd.Series(model.predict(f.loc[unseen]), index=f.loc[unseen, "game_id"]).dropna()
    quotes = pregame_quotes(engine, sport)
    attrs = dict(quotes.attrs)
    quotes = quotes[quotes.game_id.isin(p_home.index)].copy()
    quotes.attrs.update(attrs)
    return quotes, p_home, f"{sport}/{manifest['created_at']}"


def save_result(result: dict, out_dir) -> Any:
    """Write a replay result (summary, skips, trades) as JSON for the dashboard."""
    import json
    from datetime import UTC, datetime
    from pathlib import Path

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    w = str(result["summary"]["model_weight"]).replace(".", "p")
    path = out_dir / f"replay_{result['sport']}_w{w}_{ts}.json"
    result = {**result, "created_at": ts}
    path.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    return path
