"""Randomized stress test of the paper engine's risk limits.

Several seeded runs, each with rounds of random games: random model edges, multi-level
books (fills can walk the book up to the limit), games already inside the pre-tip cutoff,
and random outcomes settled between rounds. After every cycle, every simulated fill is
checked against every hard limit using the equity, cash and exposure the engine recorded
when it decided, and the ledger must reconcile. Offline.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import select

from ncaabot.db.models import (
    Base,
    Game,
    KalshiEvent,
    KalshiMarket,
    KalshiSeries,
    MarketGameLink,
    ModelPrediction,
    PaperFill,
    PaperOrder,
    Team,
)
from ncaabot.db.session import make_engine, session_scope
from ncaabot.marketdata.kalshi_public import KalshiPublicClient
from ncaabot.paper import ledger
from ncaabot.paper.config import TradingConfig
from ncaabot.paper.engine import PaperEngine

D = Decimal
S = "KXNCAAMBGAME"
CENT = D("0.01")
CFG = TradingConfig(model_weight={"mbb": 1.0, "wbb": 1.0}, latency_s=0.01, min_liquidity=D(1))


def _p(x: float) -> str:
    return str(D(str(x)).quantize(CENT))


class Exchange:
    def __init__(self) -> None:
        self.markets: dict[str, dict] = {}
        self.books: dict[str, dict] = {}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        assert req.method == "GET"
        parts = req.url.path.split("/")
        t = parts[parts.index("markets") + 1]
        if req.url.path.endswith("/orderbook"):
            return httpx.Response(200, json={"orderbook_fp": self.books[t]})
        return httpx.Response(200, json={"market": self.markets[t]})


def _book(rng: random.Random, ask: float) -> dict:
    """YES asks from ``ask`` upward (as NO bids) and YES bids just below."""
    levels, price = [], ask
    for _ in range(rng.randint(1, 4)):
        levels.append([_p(1 - price), str(rng.randint(1, 60))])
        price = min(price + rng.choice([0.01, 0.02, 0.03]), 0.98)
    bid = max(ask - rng.choice([0.01, 0.02, 0.03]), 0.01)
    return {"yes_dollars": [[_p(bid), str(rng.randint(5, 80))]], "no_dollars": levels}


def _new_round(eng, ex: Exchange, rng: random.Random, rnd: int, n_games: int) -> list[str]:
    now = datetime.now(UTC)
    gids = []
    with session_scope(eng) as s:
        for g in range(n_games):
            gid = f"mbb:{rnd}{g:02d}"
            home, away = 2 * (rnd * 100 + g) + 1, 2 * (rnd * 100 + g) + 2
            s.add_all(
                [
                    Team(id=home, sport="mbb", espn_team_id=str(home)),
                    Team(id=away, sport="mbb", espn_team_id=str(away)),
                ]
            )
            # ~1 in 6 games already inside the 15-minute cutoff: must never be traded.
            tip = now + (
                timedelta(minutes=10)
                if rng.random() < 1 / 6
                else timedelta(hours=rng.uniform(1, 20))
            )
            s.flush()
            s.add(
                Game(
                    id=gid,
                    espn_game_id=gid[4:],
                    sport="mbb",
                    season=2027,
                    season_type=2,
                    start_time=tip,
                    status="scheduled",
                    home_team_id=home,
                    away_team_id=away,
                    source="test",
                )
            )
            ev = f"{S}-R{rnd}G{g:02d}"
            s.add(KalshiEvent(event_ticker=ev, series_ticker=S))
            s.flush()
            p_home = rng.uniform(0.2, 0.8)
            market_home = min(max(p_home - rng.uniform(-0.05, 0.15), 0.05), 0.95)
            exp = (tip + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
            for side, team, ask in (("H", home, market_home), ("A", away, 1 - market_home + 0.02)):
                t = f"{ev}-{side}"
                s.add(KalshiMarket(ticker=t, event_ticker=ev, series_ticker=S, status="active"))
                s.flush()
                s.add(MarketGameLink(ticker=t, status="mapped", game_id=gid, yes_team_id=team))
                ex.markets[t] = {
                    "ticker": t,
                    "event_ticker": ev,
                    "status": "active",
                    "expected_expiration_time": exp,
                }
                ex.books[t] = _book(rng, min(max(ask, 0.02), 0.97))
            s.add(
                ModelPrediction(
                    game_id=gid,
                    sport="mbb",
                    model_version="mbb/stress",
                    model_name="x",
                    p_home=p_home,
                    data_as_of=now - timedelta(days=1),
                    created_at=now - timedelta(minutes=5),
                )
            )
            gids.append(gid)
    return gids


def _settle_round(eng, ex: Exchange, rng: random.Random, gids: list[str]) -> None:
    with session_scope(eng) as s:
        for gid in gids:
            g = s.get(Game, gid)
            g.status = "final"
            home_won = rng.random() < 0.5
            for lk in s.scalars(select(MarketGameLink).where(MarketGameLink.game_id == gid)):
                won = (lk.yes_team_id == g.home_team_id) == home_won
                m = s.get(KalshiMarket, lk.ticker)
                m.status, m.result = "finalized", "yes" if won else "no"
                ex.markets[lk.ticker]["status"] = "finalized"


def _check_invariants(eng, cfg: TradingConfig, seen: set[int]) -> int:
    """Check every fill not seen before against the limits at its decision time."""
    new = 0
    with session_scope(eng) as s:
        assert ledger.reconcile(s, cfg) == []
        assert ledger.cash(s) >= 0
        held = {}
        for o in s.scalars(select(PaperOrder)):
            if o.status in ("filled", "partially_filled"):
                assert o.game_id not in held, f"two positions on {o.game_id}"
                held[o.game_id] = o.id
        for f in s.scalars(select(PaperFill)):
            if f.id in seen:
                continue
            seen.add(f.id)
            new += 1
            o = s.get(PaperOrder, f.order_id)
            game = s.get(Game, o.game_id)
            sz = o.decision["sizing"]
            eq, cash, oc = D(sz["equity"]), D(sz["cash"]), D(sz["open_cost"])
            total = f.cost + f.fee
            assert f.contracts <= o.contracts
            assert f.cost <= o.limit_price * f.contracts
            assert total <= cfg.max_position_frac * eq, (total, eq)
            assert oc + total <= cfg.max_exposure_frac * eq, (oc, total, eq)
            assert cash - total >= cfg.min_cash_reserve_frac * eq, (cash, total, eq)
            assert f.filled_at < game.start_time - timedelta(minutes=cfg.cutoff_before_tip_min)
            assert o.ev_per_contract >= cfg.min_ev
    return new


@pytest.mark.parametrize("seed", [1, 2, 3, 4])
def test_random_rounds_never_breach_limits(tmp_path, make_client, seed) -> None:
    rng = random.Random(seed)
    eng = make_engine(f"sqlite:///{(tmp_path / 's.db').as_posix()}")
    Base.metadata.create_all(eng)
    with session_scope(eng) as s:
        s.add(KalshiSeries(ticker=S, fee_type="quadratic_with_maker_fees", fee_multiplier=D(1)))
        ledger.ensure_initialized(s, CFG, datetime.now(UTC))
        ledger.controls(s).mode = "auto"
    ex = Exchange()
    client: KalshiPublicClient = make_client(ex)
    seen: set[int] = set()
    fills = 0
    halted_at = None
    for rnd in range(1, 7):
        gids = _new_round(eng, ex, rng, rnd, n_games=10)
        pe = PaperEngine(eng, client, CFG, sleep=lambda _: None)  # restart every round
        out = pe.cycle()
        assert out.get("skipped", {}).get("error", 0) == 0, out
        new = _check_invariants(eng, CFG, seen)
        fills += new
        if halted_at is not None:
            assert new == 0 and out["blocked"] == "halted"
        with session_scope(eng) as s:
            if ledger.controls(s).halted and halted_at is None:
                halted_at = rnd
        _settle_round(eng, ex, rng, gids)
    PaperEngine(eng, client, CFG, sleep=lambda _: None).cycle()  # settle the last round
    _check_invariants(eng, CFG, seen)
    with session_scope(eng) as s:
        assert ledger.open_positions(s) == {}
    assert fills > 5  # the run actually exercised the limits
