"""End-to-end: the real recorder, mapper, paper engine, dashboard actions and queries,
all against one fake Kalshi exchange behind the real guarded client.

A game goes from market listing to recorded order books, Kalshi-to-ESPN mapping, a
stored model prediction, a simulated fill, the market settling on Kalshi, and paper
settlement, with the ledger reconciled at every step. Engines are re-created between
steps to simulate process restarts. Offline: nothing leaves the process.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select

from ncaabot.dashboard import actions, queries
from ncaabot.db.models import (
    Base,
    Game,
    KalshiMarket,
    MarketGameLink,
    ModelPrediction,
    PaperFill,
    PaperOrder,
    PaperSettlement,
    Team,
)
from ncaabot.db.session import make_engine, session_scope
from ncaabot.marketdata.guard import GuardedTransport
from ncaabot.marketdata.kalshi_public import KalshiPublicClient
from ncaabot.marketdata.recorder import PriceRecorder
from ncaabot.paper import ledger
from ncaabot.paper.config import TradingConfig
from ncaabot.paper.engine import PaperEngine

D = Decimal
MBB, WBB = "KXNCAAMBGAME", "KXNCAAWBGAME"
EVENT = f"{MBB}-26DEC20WOMQUO"
HOME_T, AWAY_T = f"{EVENT}-QUO", f"{EVENT}-WOM"
CFG = TradingConfig(model_weight={"mbb": 1.0, "wbb": 1.0}, latency_s=0.01)


def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


class Exchange:
    """A tiny stand-in for Kalshi's public market-data API (GET only)."""

    def __init__(self, tip: datetime) -> None:
        exp = _iso(tip + timedelta(hours=3))
        rules = "If {} wins the Wombat Tech vs. Quokka State men's college basketball game"
        self.markets = {
            HOME_T: {
                "ticker": HOME_T,
                "event_ticker": EVENT,
                "status": "active",
                "expected_expiration_time": exp,
                "rules_primary": rules.format("Quokka State"),
                "yes_bid_dollars": "0.55",
                "yes_ask_dollars": "0.57",
            },
            AWAY_T: {
                "ticker": AWAY_T,
                "event_ticker": EVENT,
                "status": "active",
                "expected_expiration_time": exp,
                "rules_primary": rules.format("Wombat Tech"),
                "yes_bid_dollars": "0.42",
                "yes_ask_dollars": "0.44",
            },
        }
        self.books = {
            HOME_T: {
                "yes_dollars": [["0.55", "100"]],
                "no_dollars": [["0.43", "40"], ["0.40", "100"]],
            },
            AWAY_T: {"yes_dollars": [["0.42", "100"]], "no_dollars": [["0.44", "100"]]},
        }
        self.requests: list[httpx.Request] = []
        self.down = False

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if self.down:
            return httpx.Response(503)
        p = req.url.path.removeprefix("/trade-api/v2")
        if p.startswith("/series/"):
            fee = "quadratic_with_maker_fees" if p.endswith(MBB) else "quadratic"
            return httpx.Response(
                200,
                json={"series": {"ticker": p.split("/")[2], "fee_type": fee, "fee_multiplier": 1}},
            )
        if p == "/markets":
            st = req.url.params["series_ticker"]
            open_ = [m for m in self.markets.values() if m["status"] == "active" and st == MBB]
            return httpx.Response(200, json={"markets": open_, "cursor": ""})
        if p == "/events":
            st = req.url.params["series_ticker"]
            evs = [{"event_ticker": EVENT, "series_ticker": MBB}] if st == MBB else []
            return httpx.Response(200, json={"events": evs, "cursor": ""})
        if p.endswith("/orderbook"):
            return httpx.Response(200, json={"orderbook_fp": self.books[p.split("/")[2]]})
        if p.startswith("/markets/"):
            return httpx.Response(200, json={"market": self.markets[p.split("/")[2]]})
        raise AssertionError(f"unexpected path {p}")

    def settle(self, home_wins: bool) -> None:
        for t, won in ((HOME_T, home_wins), (AWAY_T, not home_wins)):
            m = self.markets[t]
            m["status"], m["result"] = "finalized", "yes" if won else "no"


@pytest.fixture
def world(tmp_path):
    now = datetime.now(UTC)
    tip = now + timedelta(hours=3)
    eng = make_engine(f"sqlite:///{(tmp_path / 'e2e.db').as_posix()}")
    Base.metadata.create_all(eng)
    with session_scope(eng) as s:
        s.add_all(
            [
                Team(
                    id=1,
                    sport="mbb",
                    espn_team_id="901",
                    location="Quokka State",
                    nickname="Hoppers",
                    display_name="Quokka State Hoppers",
                    is_d1=True,
                ),
                Team(
                    id=2,
                    sport="mbb",
                    espn_team_id="902",
                    location="Wombat Tech",
                    nickname="Diggers",
                    display_name="Wombat Tech Diggers",
                    is_d1=True,
                ),
            ]
        )
        s.flush()
        s.add(
            Game(
                id="mbb:777",
                espn_game_id="777",
                sport="mbb",
                season=2027,
                season_type=2,
                start_time=tip,
                status="scheduled",
                home_team_id=1,
                away_team_id=2,
                source="espn_api",
            )
        )
    ex = Exchange(tip)
    clients: list[KalshiPublicClient] = []

    def client() -> KalshiPublicClient:  # a fresh client per "process"
        c = KalshiPublicClient(
            transport=httpx.MockTransport(ex), sleep=lambda _: None, max_rps=1000
        )
        clients.append(c)
        return c

    yield {"engine": eng, "ex": ex, "client": client, "now": now, "tip": tip}
    for c in clients:
        c.close()
    eng.dispose()


def _paper(w, clock=None) -> PaperEngine:
    kw = {"clock": clock} if clock else {}
    return PaperEngine(w["engine"], w["client"](), CFG, sleep=lambda _: None, **kw)


def _predict(w, p_home: float = 0.70) -> None:
    with session_scope(w["engine"]) as s:
        s.add(
            ModelPrediction(
                game_id="mbb:777",
                sport="mbb",
                model_version="mbb/e2e",
                model_name="full_gbm",
                p_home=p_home,
                data_as_of=w["now"] - timedelta(days=1),
                created_at=w["now"] - timedelta(minutes=30),
            )
        )


def _reconciled(w) -> None:
    with session_scope(w["engine"]) as s:
        assert ledger.reconcile(s, CFG) == []
        assert not ledger.controls(s).halted


def test_full_lifecycle_auto_mode(world) -> None:
    w, eng, ex = world, world["engine"], world["ex"]

    # 1. Recorder: series fees, listing, mapping to the ESPN game, order books.
    rec = PriceRecorder(w["client"](), eng)
    rec.tick()
    with session_scope(eng) as s:
        links = {lk.ticker: lk for lk in s.scalars(select(MarketGameLink))}
        assert {t: (lk.status, lk.yes_team_id) for t, lk in links.items()} == {
            HOME_T: ("mapped", 1),
            AWAY_T: ("mapped", 2),
        }
        assert all(lk.game_id == "mbb:777" for lk in links.values())

    # 2. Model estimate, then one auto-mode paper cycle in a fresh "process".
    _predict(w)
    with session_scope(eng) as s:
        ledger.ensure_initialized(s, CFG, w["now"])
        actions.set_mode(s, "auto")
    out = _paper(w).cycle()
    assert [(o["ticker"], o["status"], o["contracts"]) for o in out["orders"]] == [
        (HOME_T, "filled", "6")
    ]
    _reconciled(w)
    with session_scope(eng) as s:
        fill = s.scalars(select(PaperFill)).one()
        assert (fill.cost, fill.fee) == (D("3.42"), D("0.11"))
        pos = queries.open_positions(s, datetime.now(UTC))
        assert pos.iloc[0].yes_bid == pytest.approx(0.55)  # marked to the real bid

    # 3. Restart: a new engine sees the position and does not trade the game again.
    out = _paper(w).cycle()
    assert out["orders"] == [] and out["games_considered"] == 1
    assert out["skipped"] == {"one_position_per_game": 1}

    # 4. The game is played; Kalshi settles; the recorder refreshes the market.
    with session_scope(eng) as s:
        g = s.get(Game, "mbb:777")
        g.status, g.home_score, g.away_score = "final", 70, 61
    ex.settle(home_wins=True)
    later = {"now": w["tip"] + timedelta(hours=4)}
    rec2 = PriceRecorder(w["client"](), eng, clock=lambda: later["now"])
    assert rec2.settle_cycle(later["now"]) == 2
    with session_scope(eng) as s:
        assert s.get(KalshiMarket, HOME_T).result == "yes"

    # 5. Next paper cycle settles the position from Kalshi's result.
    out = _paper(w).cycle()
    assert out["settled"] == 1
    with session_scope(eng) as s:
        st = s.get(PaperSettlement, HOME_T)
        assert st.payout == D("6") and st.cost_basis == D("3.53")
        assert ledger.cash(s) == D("83.54") - D("3.53") + D("6")
        perf = queries.performance(s)["all"]
        assert perf["trades"] == 1 and perf["pnl"] == pytest.approx(2.47)
    _reconciled(w)

    # 6. Only GETs, and only to public market-data paths, were ever sent.
    assert {r.method for r in ex.requests} == {"GET"}
    paths = {r.url.path.removeprefix("/trade-api/v2").split("/")[1] for r in ex.requests}
    assert paths <= {"series", "markets", "events"}


def test_manual_approval_through_dashboard_and_restart(world) -> None:
    w, eng = world, world["engine"]
    PriceRecorder(w["client"](), eng).tick()
    _predict(w)
    out = _paper(w).cycle()  # manual is the default
    oid = out["orders"][0]["order_id"]
    with session_scope(eng) as s:
        actions.approve(s, oid, datetime.now(UTC))
    # The engine process restarts before picking the approval up.
    assert _paper(w).process_approved() == {str(oid): "filled"}
    _reconciled(w)


def test_exchange_outage_records_nothing_and_recovers(world) -> None:
    w, eng, ex = world, world["engine"], world["ex"]
    PriceRecorder(w["client"](), eng).tick()
    _predict(w)
    with session_scope(eng) as s:
        ledger.ensure_initialized(s, CFG, w["now"])
        actions.set_mode(s, "auto")
    ex.down = True
    out = _paper(w).cycle()
    assert out["orders"] == [] and out["skipped"] == {"error": 1}
    with session_scope(eng) as s:
        assert s.scalar(select(func.count()).select_from(PaperOrder)) == 0
    ex.down = False
    out = _paper(w).cycle()
    assert out["orders"][0]["status"] == "filled"
    _reconciled(w)


def test_failure_after_fill_rolls_back_the_whole_game(world, monkeypatch) -> None:
    """A crash between booking the fill and finishing the order leaves no trace."""
    w, eng = world, world["engine"]
    PriceRecorder(w["client"](), eng).tick()
    _predict(w)
    with session_scope(eng) as s:
        ledger.ensure_initialized(s, CFG, w["now"])
        actions.set_mode(s, "auto")
    real = ledger.record_fill

    def crash(*a, **kw):
        real(*a, **kw)
        raise RuntimeError("simulated crash after the fill was written")

    monkeypatch.setattr(ledger, "record_fill", crash)
    out = _paper(w).cycle()
    assert out["skipped"] == {"error": 1}
    with session_scope(eng) as s:
        for model in (PaperOrder, PaperFill):
            assert s.scalar(select(func.count()).select_from(model)) == 0
        assert ledger.cash(s) == D("83.54")
    monkeypatch.setattr(ledger, "record_fill", real)
    assert _paper(w).cycle()["orders"][0]["status"] == "filled"
    _reconciled(w)


def test_tampered_ledger_halts_trading(world) -> None:
    w, eng = world, world["engine"]
    PriceRecorder(w["client"](), eng).tick()
    _predict(w)
    with session_scope(eng) as s:
        ledger.ensure_initialized(s, CFG, w["now"])
        s.add(ledger.LedgerEntry(ts=w["now"], kind="trade", amount=D("5"), note="bogus"))
    out = _paper(w).cycle()
    assert out["blocked"] == "halted" and out["ledger_problems"]
    with session_scope(eng) as s:
        assert "ledger inconsistent" in ledger.controls(s).halt_reason


def test_client_cannot_be_pointed_at_orders(world) -> None:
    """Even the raw httpx client inside KalshiPublicClient refuses anything that is not a
    GET to a public market-data path; nothing reaches the exchange."""
    c = world["client"]()
    http = c._http  # noqa: SLF001 - checking the real safety boundary
    assert isinstance(http._transport, GuardedTransport)  # noqa: SLF001
    attempts = [
        ("POST", "/portfolio/orders"),
        ("GET", "/portfolio/balance"),
        ("DELETE", "/portfolio/orders/x"),
        ("PUT", "/markets/X"),
        ("POST", "/markets"),
    ]
    for method, path in attempts:
        with pytest.raises(Exception):  # noqa: B017 - any refusal type
            http.request(method, path)
    assert world["ex"].requests == []
