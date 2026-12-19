"""Kalshi trading fees (for simulation only).

The fee *type* and *multiplier* come from the series (``/series/{ticker}``, stored in
``kalshi_series``) at runtime. The formula per fee type follows Kalshi's published fee
schedule (see docs/PHASE1_PLAN.md):

    taker fee = ceil_to_cent(0.07 x multiplier x C x P x (1 - P))

for an order of C contracts filled at price P (dollars). Unknown fee types raise, so a
schedule change cannot be silently mispriced. Maker fees (resting orders on series with
``quadratic_with_maker_fees``) are not implemented yet: the simulator must not rest
orders on such series until they are.
"""

from __future__ import annotations

from decimal import ROUND_CEILING, Decimal

CENT = Decimal("0.01")
TAKER_COEFF = {
    "quadratic": Decimal("0.07"),
    "quadratic_with_maker_fees": Decimal("0.07"),
}


class UnknownFeeType(ValueError):
    pass


def taker_fee(price: Decimal, contracts: Decimal, fee_type: str, multiplier: Decimal) -> Decimal:
    """Fee in dollars for a taker order of ``contracts`` filled at ``price``."""
    if fee_type not in TAKER_COEFF:
        raise UnknownFeeType(f"unknown Kalshi fee_type {fee_type!r}")
    if not (Decimal(0) <= price <= Decimal(1)) or contracts < 0:
        raise ValueError(f"bad price/contracts: {price}, {contracts}")
    raw = TAKER_COEFF[fee_type] * multiplier * contracts * price * (Decimal(1) - price)
    return raw.quantize(CENT, rounding=ROUND_CEILING)


def taker_fee_per_contract(
    price: Decimal, contracts: Decimal, fee_type: str, multiplier: Decimal
) -> Decimal:
    """Average fee per contract for an order of ``contracts`` (rounding is per order)."""
    if contracts <= 0:
        raise ValueError("contracts must be positive")
    return taker_fee(price, contracts, fee_type, multiplier) / contracts


def max_taker_fee_per_contract(
    lo: Decimal, hi: Decimal, fee_type: str, multiplier: Decimal
) -> Decimal:
    """Upper bound on the fee per contract for any fill at prices in ``[lo, hi]``.

    The fee is rounded up per price level, and ``ceil(n * x) <= n * ceil(x)``, so the
    one-contract fee at the price in the range closest to 0.50 (where P x (1 - P) peaks)
    bounds every level's fee per contract.
    """
    half = Decimal("0.5")
    worst = half if lo <= half <= hi else (hi if hi < half else lo)
    return taker_fee(worst, Decimal(1), fee_type, multiplier)
