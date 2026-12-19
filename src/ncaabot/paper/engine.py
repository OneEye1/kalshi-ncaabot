"""Paper-trading decision engine. Reads real Kalshi market data (GET only, through
``KalshiPublicClient``) and records SIMULATED orders and fills in the paper ledger.

One cycle:
1. expire stale recommendations; settle finished positions; mark equity; apply the
   drawdown halt;
2. unless paused / stopped / halted: for each upcoming, mapped game with a stored model
   prediction and no existing position or live recommendation, fetch both teams'
   markets and order books, pick the side with the best EV after fees, run the risk
   checks and size the position;
3. manual mode: store a recommendation (``pending_approval``), booked only after
   ``approve``; auto mode: simulate the fill immediately.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from typing import Any

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from ncaabot.db.models import (
    Game,
    JobRun,
    KalshiSeries,
    MarketGameLink,
    ModelPrediction,
    PaperFill,
    PaperOrder,
    ShadowEvaluation,
)
from ncaabot.db.repository import add_market_snapshot, add_orderbook_snapshot, upsert_market
from ncaabot.db.session import session_scope
from ncaabot.marketdata.kalshi_public import KalshiPublicClient
from ncaabot.marketdata.models import OrderBook, estimated_tip
from ncaabot.paper import ledger
from ncaabot.paper.config import TradingConfig
from ncaabot.paper.simulator import conservative_fill
from ncaabot.trading.ev import blend, ev_per_contract
from ncaabot.trading.fees import max_taker_fee_per_contract, taker_fee_per_contract
from ncaabot.trading.risk import RiskContext, check
from ncaabot.trading.sizing import SizingInputs, size_position

log = logging.getLogger(__name__)
ZERO = Decimal(0)
CENT = Decimal("0.01")
LIVE = ("pending_approval", "approved")  # approved = approved in the dashboard, not yet booked
HELD = ("filled", "partially_filled")


@dataclass
class Candidate:
    """Evaluation of buying YES on one team's market for one game."""

    ticker: str
    yes_team_id: int
    p_model: float
    book: OrderBook
    snapshot_id: int | None
    market_status: str | None
    kalshi_tip: datetime | None
    best_ask: Decimal | None = None
    best_ask_size: Decimal | None = None
    best_bid: Decimal | None = None
    p_trade: float | None = None
    ev: Decimal | None = None
    fails: list[str] = field(default_factory=list)


class PaperEngine:
    def __init__(
        self,
        engine: Engine,
        client: KalshiPublicClient,
        cfg: TradingConfig,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], None] = time.sleep,
        cfg_loader: Callable[[], TradingConfig] | None = None,
    ) -> None:
        self.engine = engine
        self.client = client
        self.cfg = cfg
        self.cfg_loader = cfg_loader  # re-read before every cycle (dashboard edits apply)
        self.clock = clock
        self.sleep = sleep

    # ------------------------------------------------------------------ housekeeping
    def housekeeping(self, s: Session, now: datetime) -> dict[str, Any]:
        ledger.ensure_initialized(s, self.cfg, now)
        ctl = ledger.controls(s)
        expired = 0
        for o in s.scalars(select(PaperOrder).where(PaperOrder.status.in_(LIVE))):
            if ctl.emergency_stop or o.expires_at <= now:
                o.status = "expired"
                o.reason = "emergency_stop" if ctl.emergency_stop else "approval_window_passed"
                expired += 1
        settled = ledger.settle_positions(s, now)
        problems = ledger.reconcile(s, self.cfg)
        if problems and not ctl.halted:
            ctl.halted = True
            ctl.halt_reason = "ledger inconsistent: " + "; ".join(problems)[:200]
            log.error("paper trading halted: %s", ctl.halt_reason)
        eq = ledger.mark_equity(s, now)
        peak = ledger.peak_equity(s) or eq.equity
        if not ctl.halted and eq.equity < peak * (1 - self.cfg.max_drawdown_frac):
            ctl.halted = True
            ctl.halt_reason = (
                f"drawdown: equity {eq.equity} < {1 - self.cfg.max_drawdown_frac} x peak {peak}"
            )
            log.warning("paper trading halted: %s", ctl.halt_reason)
        return {
            "expired": expired,
            "settled": len(settled),
            "equity": str(eq.equity),
            "cash": str(eq.cash),
            "unmarked_positions": eq.unmarked,
            "ledger_problems": problems,
        }

    def _blocked(self, s: Session) -> str | None:
        ctl = ledger.controls(s)
        if ctl.emergency_stop:
            return "emergency_stop"
        if ctl.halted:
            return "halted"
        if ctl.paused:
            return "paused"
        return None

    # ------------------------------------------------------------------ discovery
    def upcoming_games(self, s: Session, now: datetime) -> list[Game]:
        lo = now + timedelta(minutes=self.cfg.cutoff_before_tip_min)
        hi = now + timedelta(hours=self.cfg.lookahead_h)
        mapped = select(MarketGameLink.game_id).where(MarketGameLink.status == "mapped")
        return list(
            s.scalars(
                select(Game)
                .where(
                    Game.status == "scheduled",
                    Game.start_time > lo,
                    Game.start_time <= hi,
                    Game.id.in_(mapped),
                )
                .order_by(Game.start_time)
            )
        )

    @staticmethod
    def latest_prediction(s: Session, game_id: str, now: datetime) -> ModelPrediction | None:
        return s.scalars(
            select(ModelPrediction)
            .where(ModelPrediction.game_id == game_id, ModelPrediction.created_at <= now)
            .order_by(ModelPrediction.created_at.desc())
            .limit(1)
        ).first()

    @staticmethod
    def game_busy(s: Session, game_id: str) -> bool:
        return bool(
            s.scalar(
                select(func.count())
                .select_from(PaperOrder)
                .where(PaperOrder.game_id == game_id, PaperOrder.status.in_(LIVE + HELD))
            )
        )

    # ------------------------------------------------------------------ evaluation
    def _fee_info(self, s: Session, series: str) -> tuple[str, Decimal]:
        row = s.get(KalshiSeries, series)
        if row is None or not row.fee_type:
            raise RuntimeError(f"no fee information for series {series}")
        return row.fee_type, Decimal(row.fee_multiplier)

    def _fetch(self, s: Session, link: MarketGameLink, p_model: float) -> Candidate:
        m = self.client.get_market(link.ticker)
        upsert_market(s, m, link.ticker.split("-")[0])
        add_market_snapshot(s, m, self.clock())
        book = self.client.get_orderbook(link.ticker, depth=25)
        snap = add_orderbook_snapshot(s, book, m.status)
        s.flush()
        c = Candidate(
            ticker=link.ticker,
            yes_team_id=link.yes_team_id,
            p_model=p_model,
            book=book,
            snapshot_id=snap.id,
            market_status=m.status,
            kalshi_tip=estimated_tip(m.expected_expiration_time),
        )
        ask, bid = book.best_yes_ask, book.best_yes_bid
        c.best_ask, c.best_ask_size = (ask.price, ask.size) if ask else (None, None)
        c.best_bid = bid.price if bid else None
        return c

    def _score(self, c: Candidate, sport: str, fee: tuple[str, Decimal]) -> None:
        cfg = self.cfg
        if c.best_ask is None or c.best_bid is None:
            c.fails.append("one_sided_book")
            return
        mid = float((c.best_ask + c.best_bid) / 2)
        c.p_trade = blend(c.p_model, mid, float(cfg.model_weight.get(sport, 1.0)))
        fee_pc = taker_fee_per_contract(c.best_ask, Decimal(1), *fee)
        c.ev = ev_per_contract(c.p_trade, c.best_ask, fee_pc)
        if c.best_ask - c.best_bid > cfg.max_spread:
            c.fails.append("spread_too_wide")
        if c.best_ask_size is None or c.best_ask_size < cfg.min_liquidity:
            c.fails.append("too_little_size_at_ask")
        if Decimal(str(round(c.p_trade, 6))) - c.best_ask < cfg.min_edge:
            c.fails.append("edge_below_min")
        if c.ev < cfg.min_ev:
            c.fails.append("ev_below_min")

    def _risk(
        self,
        s: Session,
        game: Game,
        link: MarketGameLink,
        c: Candidate,
        pred: ModelPrediction | None,
        now: datetime,
    ) -> list[str]:
        day0 = ledger.start_of_et_day(now)
        ctx = RiskContext(
            now=now,
            mode_blocked=self._blocked(s),
            espn_tip=game.start_time,
            espn_status=game.status,
            tip_time_valid=game.start_time_valid,
            kalshi_tip_estimate=c.kalshi_tip,
            link_status=link.status,
            market_status=c.market_status,
            book_fetched_at=c.book.fetched_at,
            prediction_created_at=pred.created_at if pred else None,
            prediction_data_as_of=pred.data_as_of if pred else None,
            game_has_position_or_order=self.game_busy(s, game.id),
            realized_pnl_today=ledger.realized_pnl_since(s, day0),
            equity_start_of_day=ledger.equity_at(s, day0) or ledger.cash(s),
        )
        return check(ctx, self.cfg)

    def _size(
        self, s: Session, c: Candidate, fee: tuple[str, Decimal], limit: Decimal, now: datetime
    ):
        """Size at the worst cost the order can pay: every contract at the limit price
        with the highest per-contract fee between the best ask and the limit. So the
        simulated fill can never exceed the per-game, exposure or cash-reserve caps."""
        eq = ledger.mark_equity(s, now, store=False)
        expected = c.best_ask + taker_fee_per_contract(c.best_ask, Decimal(1), *fee)
        unit = limit + max_taker_fee_per_contract(c.best_ask, limit, *fee)
        sizing = size_position(
            SizingInputs(
                p=c.p_trade,
                unit_cost=expected,
                worst_unit_cost=unit,
                equity=eq.equity,
                cash=eq.cash,
                open_cost=eq.open_cost,
                kelly_fraction=self.cfg.kelly_fraction,
                max_position_frac=self.cfg.max_position_frac,
                max_exposure_frac=self.cfg.max_exposure_frac,
                min_cash_reserve_frac=self.cfg.min_cash_reserve_frac,
                step=self.cfg.contract_step,
            )
        )
        return sizing, eq, unit

    def _limit_price(self, c: Candidate, fee: tuple[str, Decimal]) -> Decimal:
        """Highest price that still clears min_ev (fee estimated at the best ask)."""
        fee_pc = taker_fee_per_contract(c.best_ask, Decimal(1), *fee)
        lim = Decimal(str(round(c.p_trade, 6))) - self.cfg.min_ev - fee_pc
        return max(lim.quantize(CENT, rounding=ROUND_FLOOR), c.best_ask)

    def evaluate_game(self, s: Session, game: Game, now: datetime) -> tuple[dict, list[str]]:
        """Return (decision, fails). An empty ``fails`` means a tradeable candidate."""
        pred = self.latest_prediction(s, game.id, now)
        links = list(
            s.scalars(
                select(MarketGameLink).where(
                    MarketGameLink.game_id == game.id, MarketGameLink.status == "mapped"
                )
            )
        )
        if len(links) != 2 or len({lk.yes_team_id for lk in links}) != 2:
            return {}, ["markets_incomplete"]
        if pred is None:
            return {}, ["no_prediction"]
        fee = self._fee_info(s, links[0].ticker.split("-")[0])
        cands = []
        for lk in links:
            p = pred.p_home if lk.yes_team_id == game.home_team_id else 1 - pred.p_home
            c = self._fetch(s, lk, p)
            self._score(c, game.sport, fee)
            cands.append((lk, c))
        lk, best = max(cands, key=lambda t: t[1].ev if t[1].ev is not None else Decimal(-9))
        fails = list(best.fails) + self._risk(s, game, lk, best, pred, now)
        decision: dict[str, Any] = {
            "game_id": game.id,
            "tip": game.start_time.isoformat(),
            "ticker": best.ticker,
            "prediction_id": pred.id,
            "model_version": pred.model_version,
            "data_as_of": pred.data_as_of.isoformat(),
            "p_model": best.p_model,
            "p_trade": best.p_trade,
            "best_ask": str(best.best_ask),
            "best_bid": str(best.best_bid),
            "ask_size": str(best.best_ask_size),
            "ev_at_ask": str(best.ev),
            "fee": {"type": fee[0], "multiplier": str(fee[1])},
            "snapshot_id": best.snapshot_id,
            "other_side": {
                c.ticker: {"ev": str(c.ev), "fails": c.fails} for _, c in cands if c is not best
            },
            "sides": {
                ("home" if lk_.yes_team_id == game.home_team_id else "away"): _side(c)
                for lk_, c in cands
            },
            "p_home": pred.p_home,
            "model_weight": float(self.cfg.model_weight.get(game.sport, 1.0)),
        }
        if fails:
            return decision, fails
        limit = self._limit_price(best, fee)
        sz, eq, unit = self._size(s, best, fee, limit, now)
        decision["sizing"] = {
            "contracts": str(sz.contracts),
            "budget": str(sz.budget),
            "binding": sz.binding,
            "kelly_stake": str(sz.kelly_stake),
            "worst_unit_cost": str(unit),
            "equity": str(eq.equity),
            "cash": str(eq.cash),
            "open_cost": str(eq.open_cost),
        }
        if sz.contracts <= 0:
            return decision, [f"size_zero_{sz.binding}"]
        decision["limit_price"] = str(limit)
        decision["_candidate"] = best
        decision["_fee"] = fee
        return decision, []

    # ------------------------------------------------------------------ orders
    def _record_paper_order(
        self, s: Session, game: Game, d: dict, mode: str, now: datetime
    ) -> PaperOrder | None:
        n_prev = s.scalar(
            select(func.count()).select_from(PaperOrder).where(PaperOrder.game_id == game.id)
        )
        key = f"{game.id}:{n_prev}"
        c: Candidate = d["_candidate"]
        o = PaperOrder(
            client_key=key,
            created_at=now,
            ticker=c.ticker,
            game_id=game.id,
            sport=game.sport,
            mode=mode,
            strategy="model_ev",
            status="pending_approval" if mode == "manual" else "executing",
            limit_price=Decimal(d["limit_price"]),
            contracts=Decimal(d["sizing"]["contracts"]),
            prediction_id=d["prediction_id"],
            model_version=d["model_version"],
            p_model=c.p_model,
            p_trade=c.p_trade,
            ev_per_contract=c.ev,
            snapshot_id=c.snapshot_id,
            expires_at=min(
                now + timedelta(minutes=self.cfg.approval_ttl_min),
                game.start_time - timedelta(minutes=self.cfg.cutoff_before_tip_min),
            ),
            decision={k: v for k, v in d.items() if not k.startswith("_")},
        )
        s.add(o)
        s.flush()
        return o

    def _execute(
        self, s: Session, o: PaperOrder, c: Candidate, fee: tuple[str, Decimal]
    ) -> PaperOrder:
        """Simulate an IOC fill: decision book + a second book after the latency delay."""
        books = [c.book]
        recheck_id = None
        if self.cfg.latency_s > 0:
            self.sleep(self.cfg.latency_s)
            b2 = self.client.get_orderbook(o.ticker, depth=25)
            snap2 = add_orderbook_snapshot(s, b2, c.market_status)
            s.flush()
            books.append(b2)
            recheck_id = snap2.id
        fill = conservative_fill(
            books,
            o.limit_price,
            o.contracts,
            self.cfg.fill_fraction,
            fee[0],
            fee[1],
            self.cfg.contract_step,
        )
        now = self.clock()
        if fill.contracts <= 0:
            o.status, o.reason = "unfilled", "no size at or below the limit"
            return o
        ev = ev_per_contract(o.p_trade, fill.avg_price, fill.fee / fill.contracts)
        if ev < self.cfg.min_ev:
            o.status, o.reason = "rejected", f"EV at simulated fill {ev} < min_ev"
            return o
        ledger.record_fill(s, o, fill, now, o.snapshot_id, recheck_id)
        o.status = "filled" if fill.contracts == o.contracts else "partially_filled"
        o.reason = f"filled {fill.contracts} @ avg {fill.avg_price}, fee {fill.fee}"
        return o

    # ------------------------------------------------------------------ public API
    def cycle(self) -> dict[str, Any]:
        if self.cfg_loader is not None:
            self.cfg = self.cfg_loader()
        now = self.clock()
        with session_scope(self.engine) as s:
            run = JobRun(job="paper_cycle", started_at=now)
            s.add(run)
            s.flush()
            run_id = run.id
        try:
            summary = self._cycle(now)
        except Exception as e:
            with session_scope(self.engine) as s:
                r = s.get(JobRun, run_id)
                r.finished_at, r.status, r.detail = self.clock(), "error", {"error": repr(e)[:500]}
            raise
        with session_scope(self.engine) as s:
            r = s.get(JobRun, run_id)
            r.finished_at, r.status, r.detail = self.clock(), "ok", summary
        return summary

    def _cycle(self, now: datetime) -> dict[str, Any]:
        summary: dict[str, Any] = {"at": now.isoformat()}
        with session_scope(self.engine) as s:
            summary.update(self.housekeeping(s, now))
            blocked = self._blocked(s)
            mode = ledger.controls(s).mode
        reasons: Counter[str] = Counter()
        recorded = []
        if blocked is None:
            summary["approvals"] = self.process_approved()
            with session_scope(self.engine) as s:
                games = [g.id for g in self.upcoming_games(s, now)]
            for gid in games:
                try:
                    out = self._trade_game(gid, mode, reasons)
                except Exception as e:  # noqa: BLE001 - that game's transaction is rolled back
                    log.warning("paper: game %s failed, nothing recorded: %s", gid, e)
                    reasons["error"] += 1
                    continue
                if out is not None:
                    recorded.append(out)
            summary["games_considered"] = len(games)
        summary.update(
            {"blocked": blocked, "mode": mode, "orders": recorded, "skipped": dict(reasons)}
        )
        return summary

    def _trade_game(self, gid: str, mode: str, reasons: Counter[str]) -> dict | None:
        """Evaluate one game and, if it qualifies, record (and in auto mode simulate) the
        paper order, all in one transaction: an error anywhere records nothing."""
        with session_scope(self.engine) as s:
            game = s.get(Game, gid)
            # Games holding a position are still evaluated (for the shadow log); the risk
            # check's one_position_per_game keeps them from being traded again.
            d, fails = self.evaluate_game(s, game, self.clock())
            shadow = record_shadow(s, game, d, fails, self.clock()) if d else None
            if fails:
                reasons.update(fails)
                return None
            o = self._record_paper_order(s, game, d, mode, self.clock())
            if shadow is not None:
                shadow.order_id = o.id
            if mode == "auto":
                self._execute(s, o, d["_candidate"], d["_fee"])
            return {
                "order_id": o.id,
                "ticker": o.ticker,
                "status": o.status,
                "contracts": str(o.contracts),
                "limit": str(o.limit_price),
                "ev": str(o.ev_per_contract),
            }

    def approve(self, order_id: int) -> PaperOrder:
        """Manual approval: re-evaluate the game now with fresh data; book only if it
        still passes every check, at no more than the approved size."""
        with session_scope(self.engine) as s:
            o = s.get(PaperOrder, order_id)
            if o is None or o.status not in LIVE:
                raise ValueError(f"order {order_id} is not awaiting approval")
            if self._blocked(s):
                raise ValueError(f"paper trading is {self._blocked(s)}")
            now = self.clock()
            if o.expires_at <= now:
                o.status, o.reason = "expired", "approval_window_passed"
                return o
            game = s.get(Game, o.game_id)
            o.status = "approving"  # so the one-per-game check ignores this order itself
            s.flush()
            d, fails = self.evaluate_game(s, game, now)
            if fails or d.get("ticker") != o.ticker:
                o.status = "rejected"
                o.reason = "at approval: " + (", ".join(fails) or "best side changed")
                return o
            c: Candidate = d["_candidate"]
            o.contracts = min(o.contracts, Decimal(d["sizing"]["contracts"]))
            o.limit_price = min(o.limit_price, Decimal(d["limit_price"]))
            o.p_trade, o.ev_per_contract, o.snapshot_id = c.p_trade, c.ev, c.snapshot_id
            o.decision = {
                **o.decision,
                "at_approval": {k: v for k, v in d.items() if not k.startswith("_")},
            }
            return self._execute(s, o, c, d["_fee"])

    def process_approved(self) -> dict[str, Any]:
        """Book orders approved in the dashboard (status ``approved``). Each one is
        re-checked with fresh market data first. A failure (e.g. network) leaves the
        order approved, to be retried until it expires."""
        if self.cfg_loader is not None:
            self.cfg = self.cfg_loader()
        with session_scope(self.engine) as s:
            if self._blocked(s):
                return {"blocked": self._blocked(s)}
            ids = list(s.scalars(select(PaperOrder.id).where(PaperOrder.status == "approved")))
        out: dict[str, Any] = {}
        for oid in ids:
            try:
                o = self.approve(oid)
                out[str(oid)] = o.status
            except Exception as e:  # noqa: BLE001 - keep going; the order stays approved
                log.warning("paper: approved order %s not processed: %s", oid, e)
                out[str(oid)] = f"error: {e}"
        return out

    def reject(self, order_id: int, reason: str = "rejected by user") -> None:
        with session_scope(self.engine) as s:
            o = s.get(PaperOrder, order_id)
            if o is None or o.status not in LIVE:
                raise ValueError(f"order {order_id} is not awaiting approval")
            o.status, o.reason = "rejected", reason


def _side(c: Candidate) -> dict[str, Any]:
    return {
        "ticker": c.ticker,
        "bid": None if c.best_bid is None else str(c.best_bid),
        "ask": None if c.best_ask is None else str(c.best_ask),
        "ask_size": None if c.best_ask_size is None else str(c.best_ask_size),
        "snapshot_id": c.snapshot_id,
    }


SHADOW_HEARTBEAT = timedelta(hours=1)


def _shadow_sig(x: ShadowEvaluation) -> tuple:
    return (
        x.prediction_id,
        x.home_bid,
        x.home_ask,
        x.home_ask_size,
        x.away_bid,
        x.away_ask,
        x.away_ask_size,
        tuple(sorted(x.fails)),
    )


def record_shadow(
    s: Session, game: Game, d: dict, fails: list[str], now: datetime
) -> ShadowEvaluation | None:
    """Log what the engine saw for this game, unless nothing changed in the last hour."""
    sides = d["sides"]
    if set(sides) != {"home", "away"}:
        return None
    dec = lambda v: None if v is None else Decimal(v)  # noqa: E731
    h, a = sides["home"], sides["away"]
    row = ShadowEvaluation(
        game_id=game.id,
        sport=game.sport,
        evaluated_at=now,
        tip=game.start_time,
        prediction_id=d["prediction_id"],
        model_version=d["model_version"],
        p_home=d["p_home"],
        home_ticker=h["ticker"],
        home_bid=dec(h["bid"]),
        home_ask=dec(h["ask"]),
        home_ask_size=dec(h["ask_size"]),
        home_snapshot_id=h["snapshot_id"],
        away_ticker=a["ticker"],
        away_bid=dec(a["bid"]),
        away_ask=dec(a["ask"]),
        away_ask_size=dec(a["ask_size"]),
        away_snapshot_id=a["snapshot_id"],
        fee_type=d["fee"]["type"],
        fee_multiplier=Decimal(d["fee"]["multiplier"]),
        model_weight=d["model_weight"],
        fails=list(fails),
    )
    last = s.scalars(
        select(ShadowEvaluation)
        .where(ShadowEvaluation.game_id == game.id)
        .order_by(ShadowEvaluation.evaluated_at.desc(), ShadowEvaluation.id.desc())
        .limit(1)
    ).first()
    if (
        last is not None
        and _shadow_sig(last) == _shadow_sig(row)
        and now - last.evaluated_at < SHADOW_HEARTBEAT
        and last.tip == row.tip
    ):
        return None
    s.add(row)
    s.flush()
    return row


def fills_for(s: Session, order_id: int) -> list[PaperFill]:
    return list(s.scalars(select(PaperFill).where(PaperFill.order_id == order_id)))
