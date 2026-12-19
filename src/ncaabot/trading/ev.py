"""Expected value of buying YES at an executable price, after fees."""

from __future__ import annotations

import math
from decimal import Decimal


def blend(p_model: float, mid: float, model_weight: float) -> float:
    """logit(p) = w * logit(p_model) + (1 - w) * logit(mid). w = 1 -> model only."""
    if model_weight >= 1.0:
        return p_model
    if model_weight <= 0.0:
        return mid

    def lg(p: float) -> float:
        p = min(max(p, 1e-6), 1 - 1e-6)
        return math.log(p / (1 - p))

    z = model_weight * lg(p_model) + (1 - model_weight) * lg(mid)
    return 1 / (1 + math.exp(-z))


def ev_per_contract(p: float, price: Decimal, fee_per_contract: Decimal) -> Decimal:
    """EV of one YES contract bought at ``price`` that pays $1 with probability ``p``."""
    return Decimal(str(round(p, 6))) - price - fee_per_contract
