"""Paper ledger summary. Every figure comes from the recorded ledger (simulated)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ncaabot.db.models import PaperOrder, PaperSettlement
from ncaabot.paper import ledger
from ncaabot.paper.config import TradingConfig

LABEL = "Paper ledger - simulated (no orders are sent to any exchange)"


def paper_status(s: Session, cfg: TradingConfig, now: datetime) -> dict[str, Any]:
    ctl = ledger.controls(s)
    eq = ledger.mark_equity(s, now, store=False)
    setts = list(s.scalars(select(PaperSettlement)))
    realized = sum((x.payout - x.cost_basis for x in setts), Decimal(0))
    unrealized = eq.positions_value - eq.open_cost
    pending = list(s.scalars(select(PaperOrder).where(PaperOrder.status == "pending_approval")))
    recent = list(s.scalars(select(PaperOrder).order_by(PaperOrder.id.desc()).limit(10)))
    return {
        "label": LABEL,
        "config_approved": cfg.approved,
        "controls": {
            "mode": ctl.mode,
            "paused": ctl.paused,
            "emergency_stop": ctl.emergency_stop,
            "halted": ctl.halted,
            "halt_reason": ctl.halt_reason,
        },
        "starting_balance": str(cfg.starting_balance),
        "cash": str(eq.cash),
        "open_positions_at_cost": str(eq.open_cost),
        "open_positions_marked_to_bid": str(eq.positions_value),
        "unmarked_positions": eq.unmarked,
        "equity": str(eq.equity),
        "realized_pnl": str(realized),
        "unrealized_pnl": str(unrealized),
        "total_return": f"{(eq.equity / cfg.starting_balance - 1):.2%}",
        "positions": {
            t: {"contracts": str(p.contracts), "cost": str(p.cost), "fees": str(p.fees)}
            for t, p in ledger.open_positions(s).items()
        },
        "pending_approval": [
            {
                "id": o.id,
                "ticker": o.ticker,
                "contracts": str(o.contracts),
                "limit": str(o.limit_price),
                "ev": str(o.ev_per_contract),
                "expires_at": o.expires_at.isoformat(),
            }
            for o in pending
        ],
        "recent_orders": [
            {"id": o.id, "ticker": o.ticker, "status": o.status, "reason": o.reason} for o in recent
        ],
    }
