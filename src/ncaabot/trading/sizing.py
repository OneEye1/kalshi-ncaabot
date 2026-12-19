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


@dataclass(frozen=True)
class Sizing:
    contracts: Decimal
    budget: Decimal
    binding: str  # which limit set the size
    kelly_stake: Decimal


def size_position(x: SizingInputs) -> Sizing:
    c = x.unit_cost
    if c <= 0 or c >= 1 or x.equity <= 0:
        return Sizing(ZERO, ZERO, "invalid_price_or_equity", ZERO)
    p = Decimal(str(round(x.p, 6)))
    f_star = (p - c) / (Decimal(1) - c)  # Kelly fraction of bankroll for a binary contract
    if f_star <= 0:
        return Sizing(ZERO, ZERO, "no_edge", ZERO)
    limits = {
        "kelly": x.kelly_fraction * f_star * x.equity,
        "max_position": x.max_position_frac * x.equity,
        "max_exposure": x.max_exposure_frac * x.equity - x.open_cost,
        "cash_reserve": x.cash - x.min_cash_reserve_frac * x.equity,
        "cash": x.cash,
    }
    binding = min(limits, key=lambda k: limits[k])
    budget = max(limits[binding], ZERO)
    n = (budget / c / x.step).to_integral_value(rounding=ROUND_FLOOR) * x.step
    return Sizing(n, budget, binding, limits["kelly"])
