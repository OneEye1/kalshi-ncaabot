"""Dashboard actions. They only change rows in the local database (and the local trading
config file); the paper engine acts on them. Nothing here calls Kalshi or any other
service, and no action can send an order anywhere.

- approve: marks a recommendation ``approved``. The engine re-checks it with fresh real
  market data and only then simulates the fill (it may still reject it);
- reject, mode, pause/resume, emergency stop, clear drawdown halt;
- save_config: validates and writes ``config/trading.json``.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ncaabot.db.models import PaperOrder
from ncaabot.paper import ledger
from ncaabot.paper.config import TradingConfig, config_path, load_config


class ActionError(ValueError):
    pass


def approve(s: Session, order_id: int, now: datetime) -> PaperOrder:
    o = s.get(PaperOrder, order_id)
    if o is None or o.status != "pending_approval":
        raise ActionError(f"order {order_id} is not awaiting approval")
    ctl = ledger.controls(s)
    if ctl.emergency_stop or ctl.halted or ctl.paused:
        raise ActionError("paper trading is stopped, halted or paused")
    if o.expires_at <= now:
        o.status, o.reason = "expired", "approval_window_passed"
        raise ActionError(f"order {order_id} expired at {o.expires_at:%H:%M} UTC")
    o.status, o.reason = "approved", f"approved in dashboard at {now:%Y-%m-%d %H:%M:%S} UTC"
    return o


def reject(s: Session, order_id: int) -> PaperOrder:
    o = s.get(PaperOrder, order_id)
    if o is None or o.status not in ("pending_approval", "approved"):
        raise ActionError(f"order {order_id} is not awaiting approval")
    o.status, o.reason = "rejected", "rejected in dashboard"
    return o


def set_mode(s: Session, mode: str) -> None:
    if mode not in ("manual", "auto"):
        raise ActionError("mode must be manual or auto")
    ledger.controls(s).mode = mode


def pause(s: Session) -> None:
    ledger.controls(s).paused = True


def resume(s: Session) -> None:
    """Clears pause and emergency stop. A drawdown halt needs ``clear_halt``."""
    c = ledger.controls(s)
    c.paused = False
    c.emergency_stop = False


def emergency_stop(s: Session) -> int:
    """Blocks new paper orders at once and cancels every recommendation awaiting
    approval or execution. Returns how many were cancelled."""
    c = ledger.controls(s)
    c.emergency_stop = True
    n = 0
    for o in s.scalars(
        select(PaperOrder).where(PaperOrder.status.in_(("pending_approval", "approved")))
    ):
        o.status, o.reason = "cancelled", "emergency stop"
        n += 1
    return n


def clear_halt(s: Session) -> None:
    c = ledger.controls(s)
    c.halted, c.halt_reason = False, ""


def save_config(values: dict[str, Any], path: Path | None = None) -> TradingConfig:
    """Validate and write the trading config. The file is only replaced if the new
    values load cleanly."""
    path = path or config_path()
    current = load_config(path)
    merged = {**current.to_dict(), **values}
    tmp = path.with_suffix(".json.tmp")
    note = {}
    if path.exists():
        old = json.loads(path.read_text(encoding="utf-8"))
        if "_note" in old:
            note = {"_note": old["_note"]}
    tmp.write_text(json.dumps({**note, **merged}, indent=2) + "\n", encoding="utf-8")
    try:
        cfg = load_config(tmp)
        _validate(cfg)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(path)
    return cfg


def _validate(cfg: TradingConfig) -> None:
    fracs = (
        "kelly_fraction",
        "max_position_frac",
        "max_exposure_frac",
        "min_cash_reserve_frac",
        "daily_loss_stop_frac",
        "max_drawdown_frac",
        "fill_fraction",
    )
    for k in fracs:
        v = getattr(cfg, k)
        if not 0 < v <= 1:
            raise ActionError(f"{k} must be in (0, 1], got {v}")
    if cfg.min_ev < 0 or cfg.min_edge < 0 or cfg.min_liquidity < 0 or cfg.max_spread <= 0:
        raise ActionError("min_ev, min_edge, min_liquidity must be >= 0 and max_spread > 0")
    if cfg.starting_balance <= 0 or cfg.contract_step <= 0:
        raise ActionError("starting_balance and contract_step must be positive")
    if cfg.cutoff_before_tip_min < 15:
        raise ActionError("cutoff_before_tip_min may not be below 15 minutes")
    if cfg.max_snapshot_age_s <= 0 or cfg.max_snapshot_age_s > 300:
        raise ActionError("max_snapshot_age_s must be in (0, 300]")
