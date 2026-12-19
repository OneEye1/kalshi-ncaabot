"""Paper-trading configuration (risk limits, simulator assumptions, strategy).

Defaults are the proposals in docs/PHASE1_PLAN.md sections 3 and 6. They are read from
``config/trading.json``; values there override the defaults. All money is Decimal.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from decimal import Decimal
from pathlib import Path
from typing import Any

from ncaabot.config import PROJECT_ROOT

CONFIG_FILE = PROJECT_ROOT / "config" / "trading.json"


@dataclass(frozen=True)
class TradingConfig:
    # Ledger
    starting_balance: Decimal = Decimal("83.54")
    # Strategy: p_trade = sigmoid(w*logit(p_model) + (1-w)*logit(mid)); w=1 -> model only
    model_weight: dict[str, float] = field(default_factory=lambda: {"mbb": 0.0, "wbb": 0.0})
    min_ev: Decimal = Decimal("0.03")  # per contract, after fees
    min_edge: Decimal = Decimal("0.03")  # p_trade - ask, probability points
    min_liquidity: Decimal = Decimal("10")  # contracts displayed at the best ask
    max_spread: Decimal = Decimal("0.05")
    # Sizing / risk (fractions of equity unless noted)
    kelly_fraction: Decimal = Decimal("0.25")
    max_position_frac: Decimal = Decimal("0.05")  # cost per game, one side per game
    max_exposure_frac: Decimal = Decimal("0.30")  # all open positions at cost
    min_cash_reserve_frac: Decimal = Decimal("0.50")
    daily_loss_stop_frac: Decimal = Decimal("0.08")  # realized, per ET day
    max_drawdown_frac: Decimal = Decimal("0.25")  # from peak equity -> halt
    contract_step: Decimal = Decimal("1")
    # Simulator
    fill_fraction: Decimal = Decimal("0.5")  # of displayed size per level
    max_snapshot_age_s: float = 60.0
    latency_s: float = 2.0
    # Pregame guard / timing
    cutoff_before_tip_min: float = 15.0
    max_tip_disagreement_min: float = 30.0
    lookahead_h: float = 24.0
    max_prediction_age_h: float = 24.0
    approval_ttl_min: float = 30.0
    approved: bool = False  # PHASE1_PLAN decision 8 (approved 2026-12-19 in config/trading.json)

    def to_dict(self) -> dict[str, Any]:
        return {k: (str(v) if isinstance(v, Decimal) else v) for k, v in asdict(self).items()}


def config_path() -> Path:
    from ncaabot.config import get_settings

    return get_settings().trading_config


def load_config(path: Path | None = None) -> TradingConfig:
    path = path or config_path()
    if not path.exists():
        return TradingConfig()
    raw = json.loads(path.read_text(encoding="utf-8"))
    known = {f.name: f for f in fields(TradingConfig)}
    unknown = set(raw) - set(known) - {"_note"}
    if unknown:
        raise ValueError(f"unknown trading config keys: {sorted(unknown)}")
    kw: dict[str, Any] = {}
    defaults = TradingConfig()
    for k, v in raw.items():
        if k == "_note":
            continue
        kw[k] = Decimal(str(v)) if isinstance(getattr(defaults, k), Decimal) else v
    cfg = TradingConfig(**kw)
    for k in ("model_weight",):
        w = getattr(cfg, k)
        if not all(0.0 <= float(x) <= 1.0 for x in w.values()):
            raise ValueError("model_weight values must be in [0, 1]")
    return cfg
