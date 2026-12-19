"""Shared paper-trading test fixtures: a temp database with one upcoming mapped game and
a fake Kalshi server behind the real guarded client. Offline; nothing is sent anywhere."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from ncaabot.db.models import (
    Base,
    Game,
    KalshiEvent,
    KalshiMarket,
    KalshiSeries,
    MarketGameLink,
    ModelPrediction,
    PaperOrder,
    Team,
)
from ncaabot.db.session import make_engine, session_scope
from ncaabot.paper import ledger
from ncaabot.paper.config import TradingConfig
from ncaabot.paper.engine import PaperEngine
from ncaabot.paper.simulator import SimFill

D = Decimal
S = "KXNCAAMBGAME"
EV_ = f"{S}-26JAN10AAABBB"
HOME_T, AWAY_T = f"{EV_}-AAA", f"{EV_}-BBB"
FEE = ("quadratic_with_maker_fees", D(1))


@pytest.fixture
def now() -> datetime:
    return datetime.now(UTC)


@pytest.fixture
def engine(tmp_path, now):
    eng = make_engine(f"sqlite:///{(tmp_path / 'p.db').as_posix()}")
    Base.metadata.create_all(eng)
    tip = now + timedelta(hours=3)
    with session_scope(eng) as s:
        s.add(KalshiSeries(ticker=S, fee_type=FEE[0], fee_multiplier=FEE[1]))
        s.add_all([Team(sport="mbb", espn_team_id=str(i), display_name=f"T{i}") for i in (1, 2)])
        s.flush()
        s.add(
            Game(
                id="mbb:1",
                espn_game_id="1",
                sport="mbb",
                season=2027,
                season_type=2,
                start_time=tip,
                status="scheduled",
                home_team_id=1,
                away_team_id=2,
                source="test",
            )
        )
        s.add(KalshiEvent(event_ticker=EV_, series_ticker=S))
        s.flush()
        for t, team in ((HOME_T, 1), (AWAY_T, 2)):
            s.add(KalshiMarket(ticker=t, event_ticker=EV_, series_ticker=S, status="active"))
            s.flush()
            s.add(
                MarketGameLink(
                    ticker=t,
                    status="mapped",
                    game_id="mbb:1",
                    yes_team_id=team,
                    tip_diff_minutes=0.0,
                )
            )
        s.add(
            ModelPrediction(
                game_id="mbb:1",
                sport="mbb",
                model_version="mbb/test",
                model_name="full_gbm",
                p_home=0.70,
                data_as_of=now - timedelta(days=1),
                created_at=now - timedelta(hours=1),
            )
        )
    return eng


class FakeKalshi:
    """Serves market and order-book JSON through the real guarded client."""

    def __init__(self, tip: datetime) -> None:
        self.tip = tip
        self.status = "active"
        self.books = {  # ticker -> (yes bids, no bids)
            HOME_T: ([["0.55", "100"]], [["0.43", "40"], ["0.40", "100"]]),
            AWAY_T: ([["0.42", "100"]], [["0.44", "100"]]),
        }
        self.requests: list[httpx.Request] = []
        self.book_calls: dict[str, int] = {}
        self.on_book_call: dict[tuple[str, int], tuple[list, list]] = {}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        parts = req.url.path.split("/")
        t = parts[parts.index("markets") + 1]
        if req.url.path.endswith("/orderbook"):
            n = self.book_calls[t] = self.book_calls.get(t, 0) + 1
            yes, no = self.on_book_call.get((t, n), self.books[t])
            return httpx.Response(
                200, json={"orderbook_fp": {"yes_dollars": yes, "no_dollars": no}}
            )
        exp = (self.tip + timedelta(hours=3)).isoformat().replace("+00:00", "Z")
        return httpx.Response(
            200,
            json={
                "market": {
                    "ticker": t,
                    "event_ticker": EV_,
                    "status": self.status,
                    "expected_expiration_time": exp,
                }
            },
        )


def cfg_for_tests(**kw) -> TradingConfig:
    return replace(TradingConfig(), model_weight={"mbb": 1.0, "wbb": 1.0}, latency_s=0.01, **kw)


@pytest.fixture
def kalshi(now) -> FakeKalshi:
    return FakeKalshi(now + timedelta(hours=3))


@pytest.fixture
def paper(engine, kalshi, make_client):
    def _make(**kw) -> PaperEngine:
        return PaperEngine(engine, make_client(kalshi), cfg_for_tests(**kw), sleep=lambda _: None)

    return _make


def _set_mode(engine, mode: str) -> None:
    with session_scope(engine) as s:
        ledger.ensure_initialized(s, TradingConfig(), datetime.now(UTC))
        ledger.controls(s).mode = mode


def _fill(engine, ticker, n="10", price="0.40", fee="0.17") -> None:
    with session_scope(engine) as s:
        now = datetime.now(UTC)
        ledger.ensure_initialized(s, TradingConfig(), now)
        o = PaperOrder(
            client_key=f"t:{ticker}",
            ticker=ticker,
            game_id="mbb:1",
            sport="mbb",
            mode="auto",
            strategy="test",
            status="filled",
            limit_price=D(price),
            contracts=D(n),
            expires_at=now,
        )
        s.add(o)
        s.flush()
        ledger.record_fill(s, o, SimFill(D(n), D(price) * D(n), D(fee)), now, None, None)
