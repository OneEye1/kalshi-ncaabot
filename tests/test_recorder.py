"""Recorder tests against a mocked Kalshi API (no network)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select

from ncaabot.db.models import Base, JobRun, MarketSnapshot
from ncaabot.db.session import make_engine, session_scope
from ncaabot.marketdata.kalshi_public import KalshiPublicClient
from ncaabot.marketdata.recorder import PriceRecorder, RecorderConfig

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def _mkt(ticker, event, series, exp, yes_bid="0.40"):
    return {
        "ticker": ticker,
        "event_ticker": event,
        "status": "active",
        "title": ticker,
        "expected_expiration_time": exp.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "yes_bid_dollars": yes_bid,
        "yes_ask_dollars": "0.42",
        "volume_fp": "10.00",
        "rules_primary": "If A wins the A vs B men's college basketball game",
    }


class FakeKalshi:
    def __init__(self) -> None:
        soon = NOW + timedelta(hours=5)  # tip = NOW + 2h -> within book window
        later = NOW + timedelta(days=9)  # tip far away -> no order book
        self.markets = {
            "KXNCAAMBGAME": [
                _mkt("KXNCAAMBGAME-X-A", "KXNCAAMBGAME-X", "KXNCAAMBGAME", soon),
                _mkt("KXNCAAMBGAME-Y-A", "KXNCAAMBGAME-Y", "KXNCAAMBGAME", later),
            ],
            "KXNCAAWBGAME": [],
        }
        self.book = {"yes_dollars": [["0.40", "5.00"]], "no_dollars": [["0.58", "3.00"]]}
        self.calls: list[str] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        assert req.method == "GET"
        p = req.url.path.removeprefix("/trade-api/v2")
        self.calls.append(p)
        if p.startswith("/series/"):
            return httpx.Response(
                200,
                json={
                    "series": {
                        "ticker": p.split("/")[2],
                        "fee_type": "quadratic",
                        "fee_multiplier": 1,
                    }
                },
            )
        if p == "/markets":
            st = req.url.params["series_ticker"]
            return httpx.Response(200, json={"markets": self.markets[st], "cursor": ""})
        if p == "/events":
            st = req.url.params["series_ticker"]
            evs = [
                {"event_ticker": m["event_ticker"], "series_ticker": st} for m in self.markets[st]
            ]
            return httpx.Response(200, json={"events": evs, "cursor": ""})
        if p.endswith("/orderbook"):
            return httpx.Response(200, json={"orderbook_fp": self.book})
        raise AssertionError(f"unexpected path {p}")


@pytest.fixture
def setup(tmp_path):
    eng = make_engine(f"sqlite:///{(tmp_path / 'r.db').as_posix()}")
    Base.metadata.create_all(eng)
    fake = FakeKalshi()
    k = KalshiPublicClient(transport=httpx.MockTransport(fake), sleep=lambda _s: None, max_rps=1000)
    clock = {"now": NOW}
    rec = PriceRecorder(k, eng, RecorderConfig(), clock=lambda: clock["now"])
    yield rec, eng, fake, clock
    k.close()
    eng.dispose()


def _count(eng, source):
    with session_scope(eng) as s:
        return s.scalar(
            select(func.count()).select_from(MarketSnapshot).where(MarketSnapshot.source == source)
        )


def test_first_tick_records_listing_and_near_books(setup) -> None:
    rec, eng, fake, _ = setup
    out = rec.tick()
    assert out["listing"]["KXNCAAMBGAME"] == {"open": 2, "snapshots": 2}
    assert _count(eng, "market") == 2
    # only the market tipping within the lookahead gets an order book
    assert _count(eng, "orderbook") == 1
    assert sum(c.endswith("/orderbook") for c in fake.calls) == 1
    with session_scope(eng) as s:
        snap = s.scalars(select(MarketSnapshot).where(MarketSnapshot.source == "orderbook")).one()
        assert snap.yes_ask == Decimal("0.42") and snap.ticker == "KXNCAAMBGAME-X-A"
        job = s.scalars(select(JobRun)).one()
        assert job.status == "ok" and job.job == "record_listing"


def test_unchanged_data_is_not_stored_again_until_heartbeat(setup) -> None:
    rec, eng, fake, clock = setup
    rec.tick()
    clock["now"] = NOW + timedelta(minutes=10)  # listing + book due (tip within 3h -> 5 min)
    rec.tick()
    assert _count(eng, "market") == 2 and _count(eng, "orderbook") == 1
    fake.book = {"yes_dollars": [["0.41", "5.00"]], "no_dollars": [["0.58", "3.00"]]}
    fake.markets["KXNCAAMBGAME"][0]["yes_bid_dollars"] = "0.41"
    clock["now"] = NOW + timedelta(minutes=20)
    rec.tick()
    assert _count(eng, "market") == 3 and _count(eng, "orderbook") == 2


def test_book_cadence_respects_tiers(setup) -> None:
    rec, _eng, fake, clock = setup
    rec.tick()
    clock["now"] = NOW + timedelta(minutes=2)  # < 5 min tier -> no new fetch
    rec.tick()
    assert sum(c.endswith("/orderbook") for c in fake.calls) == 1


def test_errors_are_logged_as_job_runs(setup) -> None:
    rec, eng, fake, _ = setup
    fake.markets = None  # breaks the listing
    with pytest.raises(Exception):  # noqa: B017
        rec.tick()
    with session_scope(eng) as s:
        assert s.scalars(select(JobRun)).one().status == "error"


def test_periodic_job_failure_does_not_stop_recording(setup) -> None:
    rec, eng, _fake, _ = setup

    def boom():
        raise RuntimeError("ESPN down")

    rec.periodic["update_games"] = (3600, boom)
    out = rec.tick()
    assert "error" in out["update_games"]
    assert _count(eng, "market") == 2
