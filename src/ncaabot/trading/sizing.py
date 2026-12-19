"""Position sizing: fractional Kelly, then every cap from the trading config."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal

ZERO = Decimal(0)


@dataclass(frozen=True)
class SizingInputs:
    p: float  # probability the YES contract pays
    unit_cost: Decimal  # price + fee per contract
    equity: Decimal
    cash: Decimal
    open_cost: Decimal  # cost of all open positions
    kelly_fraction: Decimal
    max_position_frac: Decimal
    max_exposure_frac: Decimal
    min_cash_reserve_frac: Decimal
    step: Decimal = Decimal(1)
    # Worst cost per contract the order can pay (limit price + highest fee). Hard caps use
    # it, so a fill walking the book can never breach them. Defaults to unit_cost.
    worst_unit_cost: Decimal | None = None


@dataclass(frozen=True)
class Sizing:
    contracts: Decimal
    budget: Decimal
    binding: str  # which limit set the size
    kelly_stake: Decimal


def _floor(x: Decimal, step: Decimal) -> Decimal:
    return (x / step).to_integral_value(rounding=ROUND_FLOOR) * step


def size_position(x: SizingInputs) -> Sizing:
    """Fractional Kelly at the expected cost, then hard caps at the worst-case cost."""
    c = x.unit_cost
    w = x.worst_unit_cost if x.worst_unit_cost is not None else c
    if c <= 0 or c >= 1 or w < c or w >= 1 or x.equity <= 0:
        return Sizing(ZERO, ZERO, "invalid_price_or_equity", ZERO)
    p = Decimal(str(round(x.p, 6)))
    f_star = (p - c) / (Decimal(1) - c)  # Kelly fraction of bankroll for a binary contract
    if f_star <= 0:
        return Sizing(ZERO, ZERO, "no_edge", ZERO)
    kelly = x.kelly_fraction * f_star * x.equity
    caps = {
        "max_position": x.max_position_frac * x.equity,
        "max_exposure": x.max_exposure_frac * x.equity - x.open_cost,
        "cash_reserve": x.cash - x.min_cash_reserve_frac * x.equity,
        "cash": x.cash,
    }
    cap = min(caps, key=lambda k: caps[k])
    n_kelly = _floor(kelly / c, x.step)
    n_cap = _floor(max(caps[cap], ZERO) / w, x.step)
    if n_kelly <= n_cap:
        return Sizing(max(n_kelly, ZERO), kelly, "kelly", kelly)
    return Sizing(n_cap, max(caps[cap], ZERO), cap, kelly)
