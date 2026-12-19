"""Paper execution simulator: immediate-or-cancel limit buys of YES against a REAL order
book snapshot. Deliberately pessimistic (docs/PHASE1_PLAN.md section 3):

- walk the YES asks (derived from NO bids) cheapest first, up to the limit price;
- take at most ``fill_fraction`` of the displayed size at each level;
- each level is a separate match, so the taker fee is rounded up per level;
- with a latency re-check, fill only the smaller quantity at the worse price.

Nothing rests: the unfilled remainder is simply not filled. Nothing is sent anywhere.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, Decimal

from ncaabot.marketdata.models import OrderBook
from ncaabot.trading.fees import taker_fee

ZERO = Decimal(0)


@dataclass(frozen=True)
class SimFill:
    contracts: Decimal
    cost: Decimal  # sum(price x size), before fees
    fee: Decimal
    levels: list[tuple[str, str]] = field(default_factory=list)  # (price, contracts)

    @property
    def avg_price(self) -> Decimal | None:
        return (self.cost / self.contracts).quantize(Decimal("0.0001")) if self.contracts else None

    @property
    def total(self) -> Decimal:
        return self.cost + self.fee


def _floor(x: Decimal, step: Decimal) -> Decimal:
    return (x / step).to_integral_value(rounding=ROUND_FLOOR) * step


def walk_yes_asks(
    book: OrderBook,
    limit_price: Decimal,
    max_contracts: Decimal,
    fill_fraction: Decimal,
    fee_type: str,
    fee_multiplier: Decimal,
    step: Decimal = Decimal(1),
) -> SimFill:
    remaining = _floor(max_contracts, step)
    cost = fee = got = ZERO
    levels: list[tuple[str, str]] = []
    for lv in book.yes_asks:  # cheapest first
        if remaining <= 0 or lv.price > limit_price:
            break
        take = min(remaining, _floor(lv.size * fill_fraction, step))
        if take <= 0:
            continue
        cost += lv.price * take
        fee += taker_fee(lv.price, take, fee_type, fee_multiplier)
        got += take
        remaining -= take
        levels.append((str(lv.price), str(take)))
    return SimFill(got, cost, fee, levels)


def conservative_fill(
    books: list[OrderBook],
    limit_price: Decimal,
    max_contracts: Decimal,
    fill_fraction: Decimal,
    fee_type: str,
    fee_multiplier: Decimal,
    step: Decimal = Decimal(1),
) -> SimFill:
    """Fill against each book (e.g. decision-time and after the latency delay); take the
    smallest quantity any book allows, at the most expensive of the books."""
    if not books:
        raise ValueError("no order book")
    first = [
        walk_yes_asks(b, limit_price, max_contracts, fill_fraction, fee_type, fee_multiplier, step)
        for b in books
    ]
    n = min(f.contracts for f in first)
    if n <= 0:
        return SimFill(ZERO, ZERO, ZERO, [])
    again = [
        walk_yes_asks(b, limit_price, n, fill_fraction, fee_type, fee_multiplier, step)
        for b in books
    ]
    return max(again, key=lambda f: (f.total, f.cost))
