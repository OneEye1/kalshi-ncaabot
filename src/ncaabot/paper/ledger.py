"""Paper ledger: cash journal, positions, settlement, marking and reconciliation.

Cash is the sum of ``ledger_entries``; positions are derived from fills minus
settlements, so there is no second copy of state to drift. All amounts are Decimal.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ncaabot.db.models import (
    KalshiMarket,
    LedgerEntry,
    MarketSnapshot,
    PaperEquity,
    PaperFill,
    PaperOrder,
    PaperSettlement,
    TradingControl,
)
from ncaabot.paper.config import TradingConfig
from ncaabot.paper.simulator import SimFill

log = logging.getLogger(__name__)
ZERO = Decimal(0)
ET = ZoneInfo("America/New_York")
SETTLED_STATUSES = ("settled", "finalized")
# Statuses that exist only inside one engine transaction; never committed.
TRANSIENT_STATUSES = ("executing", "approving")


class LedgerError(RuntimeError):
    pass


@dataclass(frozen=True)
class Position:
    ticker: str
    contracts: Decimal
    cost: Decimal  # price x size
    fees: Decimal

    @property
    def basis(self) -> Decimal:
        return self.cost + self.fees


def controls(s: Session) -> TradingControl:
    c = s.get(TradingControl, 1)
    if c is None:
        c = TradingControl(id=1)
        s.add(c)
        s.flush()
    return c


def ensure_initialized(s: Session, cfg: TradingConfig, now: datetime) -> None:
    """Create the controls row and the starting-balance deposit (once)."""
    controls(s)
    if s.scalar(select(func.count()).select_from(LedgerEntry)) == 0:
        s.add(
            LedgerEntry(
                ts=now, kind="deposit", amount=cfg.starting_balance, note="starting paper balance"
            )
        )
        s.flush()


def cash(s: Session) -> Decimal:
    return sum((e for e in s.scalars(select(LedgerEntry.amount))), ZERO)


def open_positions(s: Session) -> dict[str, Position]:
    settled = set(s.scalars(select(PaperSettlement.ticker)))
    agg: dict[str, list[Decimal]] = defaultdict(lambda: [ZERO, ZERO, ZERO])
    for f in s.scalars(select(PaperFill)):
        if f.ticker in settled:
            continue
        a = agg[f.ticker]
        a[0] += f.contracts
        a[1] += f.cost
        a[2] += f.fee
    return {t: Position(t, *v) for t, v in agg.items() if v[0] > 0}


def open_cost(s: Session) -> Decimal:
    return sum((p.basis for p in open_positions(s).values()), ZERO)


def record_fill(
    s: Session,
    order: PaperOrder,
    fill: SimFill,
    now: datetime,
    snapshot_id: int | None,
    recheck_snapshot_id: int | None,
) -> PaperFill | None:
    """Book a simulated fill: one fill row, a trade debit and a fee debit."""
    if fill.contracts <= 0:
        return None
    available = cash(s)
    if fill.total > available:
        raise LedgerError(f"insufficient paper cash: need {fill.total}, have {available}")
    pf = PaperFill(
        order_id=order.id,
        filled_at=now,
        ticker=order.ticker,
        contracts=fill.contracts,
        cost=fill.cost,
        fee=fill.fee,
        snapshot_id=snapshot_id,
        recheck_snapshot_id=recheck_snapshot_id,
        detail={"levels": fill.levels, "avg_price": str(fill.avg_price)},
    )
    s.add(pf)
    s.flush()
    s.add(
        LedgerEntry(
            ts=now,
            kind="trade",
            amount=-fill.cost,
            ticker=order.ticker,
            order_id=order.id,
            fill_id=pf.id,
            note=f"buy {fill.contracts} YES @ avg {fill.avg_price}",
        )
    )
    if fill.fee:
        s.add(
            LedgerEntry(
                ts=now,
                kind="fee",
                amount=-fill.fee,
                ticker=order.ticker,
                order_id=order.id,
                fill_id=pf.id,
                note="Kalshi taker fee (simulated)",
            )
        )
    s.flush()
    return pf


def settlement_value(m: KalshiMarket) -> Decimal | None:
    """Payout per YES contract from Kalshi's official result, or None if not final."""
    if m.status not in SETTLED_STATUSES:
        return None
    if m.result == "yes":
        return Decimal(1)
    if m.result == "no":
        return ZERO
    if m.result == "scalar" and m.settlement_value is not None:
        return m.settlement_value  # fair-price settlement
    return None


def settle_positions(s: Session, now: datetime) -> list[PaperSettlement]:
    out = []
    for pos in open_positions(s).values():
        m = s.get(KalshiMarket, pos.ticker)
        value = settlement_value(m) if m is not None else None
        if value is None:
            continue
        payout = (pos.contracts * value).quantize(Decimal("0.0001"))
        st = PaperSettlement(
            ticker=pos.ticker,
            settled_at=now,
            result=m.result,
            settlement_value=value,
            contracts=pos.contracts,
            payout=payout,
            cost_basis=pos.basis,
        )
        s.add(st)
        if payout:
            s.add(
                LedgerEntry(
                    ts=now,
                    kind="settlement",
                    amount=payout,
                    ticker=pos.ticker,
                    note=f"settled {m.result} @ {value}",
                )
            )
        out.append(st)
        log.info(
            "paper settlement %s: %s x %s = %s (basis %s)",
            pos.ticker,
            pos.contracts,
            value,
            payout,
            pos.basis,
        )
    s.flush()
    return out


def latest_bid(s: Session, ticker: str, max_age: timedelta, now: datetime) -> Decimal | None:
    snap = s.scalars(
        select(MarketSnapshot)
        .where(MarketSnapshot.ticker == ticker, MarketSnapshot.captured_at <= now)
        .order_by(MarketSnapshot.captured_at.desc())
        .limit(1)
    ).first()
    if snap is None or now - snap.captured_at > max_age:
        return None
    return snap.yes_bid if snap.yes_bid is not None else ZERO


def mark_equity(
    s: Session,
    now: datetime,
    max_quote_age: timedelta = timedelta(hours=2),
    store: bool = True,
) -> PaperEquity:
    """Mark open positions to the real YES bid (liquidation value). A position without a
    recent quote is marked at 0 and counted in ``unmarked`` (conservative). With
    ``store=False`` the snapshot is computed but not saved (read-only views)."""
    value = ZERO
    unmarked = 0
    positions = open_positions(s)
    for pos in positions.values():
        bid = latest_bid(s, pos.ticker, max_quote_age, now)
        if bid is None:
            unmarked += 1
            continue
        value += pos.contracts * bid
    c = cash(s)
    eq = PaperEquity(
        ts=now,
        cash=c,
        positions_value=value,
        equity=c + value,
        open_cost=sum((p.basis for p in positions.values()), ZERO),
        unmarked=unmarked,
    )
    if store:
        s.add(eq)
        s.flush()
    return eq


def realized_pnl_since(s: Session, since: datetime) -> Decimal:
    rows = s.scalars(select(PaperSettlement).where(PaperSettlement.settled_at >= since))
    return sum((r.payout - r.cost_basis for r in rows), ZERO)


def start_of_et_day(now: datetime) -> datetime:
    d = now.astimezone(ET)
    return d.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(now.tzinfo)


def equity_at(s: Session, t: datetime) -> Decimal | None:
    e = s.scalars(
        select(PaperEquity).where(PaperEquity.ts <= t).order_by(PaperEquity.ts.desc()).limit(1)
    ).first()
    return e.equity if e else None


def peak_equity(s: Session) -> Decimal | None:
    return s.scalar(select(func.max(PaperEquity.equity)))


def reconcile(s: Session, cfg: TradingConfig) -> list[str]:
    """Internal consistency of the ledger. Returns problems (empty = consistent)."""
    problems = []
    fills = list(s.scalars(select(PaperFill)))
    setts = list(s.scalars(select(PaperSettlement)))
    deposits = sum(
        (e.amount for e in s.scalars(select(LedgerEntry).where(LedgerEntry.kind == "deposit"))),
        ZERO,
    )
    expected = (
        deposits - sum((f.cost + f.fee for f in fills), ZERO) + sum((x.payout for x in setts), ZERO)
    )
    if cash(s) != expected:
        problems.append(f"cash {cash(s)} != deposits - fills + settlements {expected}")
    if cash(s) < 0:
        problems.append(f"negative cash {cash(s)}")
    for f in fills:
        n = s.scalar(
            select(func.count())
            .select_from(LedgerEntry)
            .where(LedgerEntry.fill_id == f.id, LedgerEntry.kind == "trade")
        )
        if n != 1:
            problems.append(f"fill {f.id} has {n} trade entries")
    by_ticker: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for f in fills:
        by_ticker[f.ticker] += f.contracts
    for x in setts:
        if by_ticker.get(x.ticker, ZERO) != x.contracts:
            problems.append(
                f"settlement {x.ticker}: {x.contracts} != filled {by_ticker.get(x.ticker)}"
            )
    for o in s.scalars(select(PaperOrder)):
        got = sum((f.contracts for f in fills if f.order_id == o.id), ZERO)
        if got > o.contracts:
            problems.append(f"order {o.id} overfilled: {got} > {o.contracts}")
        if o.status in TRANSIENT_STATUSES:
            problems.append(f"order {o.id} left in transient status {o.status!r}")
        if got > 0 and o.status not in ("filled", "partially_filled"):
            problems.append(f"order {o.id} has fills but status {o.status!r}")
    return problems
