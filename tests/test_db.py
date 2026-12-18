from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

from ncaabot.db import repository as repo
from ncaabot.db.models import Base, KalshiMarket, KalshiSeries
from ncaabot.db.session import make_engine, session_scope
from ncaabot.marketdata.models import Event, Market, OrderBook, PriceLevel, Series

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 18, 20, 0, tzinfo=UTC)


@pytest.fixture
def engine(tmp_path):
    eng = make_engine(f"sqlite:///{(tmp_path / 't.db').as_posix()}")
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


def _seed(s) -> None:
    repo.upsert_series(
        s,
        Series(
            ticker="KXNCAAMBGAME", fee_type="quadratic_with_maker_fees", fee_multiplier=Decimal("1")
        ),
    )
    repo.upsert_event(
        s,
        Event(
            event_ticker="KXNCAAMBGAME-26DEC22USWUNT",
            series_ticker="KXNCAAMBGAME",
            title="USW vs UNT",
        ),
    )
    repo.upsert_market(
        s,
        Market(
            ticker="KXNCAAMBGAME-26DEC22USWUNT-UNT",
            event_ticker="KXNCAAMBGAME-26DEC22USWUNT",
            status="active",
            occurrence_datetime=NOW + timedelta(days=4),
            tick_size=Decimal("0.01"),
        ),
        "KXNCAAMBGAME",
    )


def test_roundtrip_decimal_and_utc(engine) -> None:
    with session_scope(engine) as s:
        _seed(s)
    with session_scope(engine) as s:
        series = s.get(KalshiSeries, "KXNCAAMBGAME")
        assert series.fee_multiplier == Decimal("1")
        m = s.get(KalshiMarket, "KXNCAAMBGAME-26DEC22USWUNT-UNT")
        assert m.tick_size == Decimal("0.01")
        assert m.occurrence_datetime == NOW + timedelta(days=4)
        assert m.occurrence_datetime.tzinfo is not None


def test_upsert_is_idempotent(engine) -> None:
    for _ in range(2):
        with session_scope(engine) as s:
            _seed(s)
    with engine.connect() as c:
        assert c.execute(text("select count(*) from kalshi_markets")).scalar() == 1


def test_orderbook_snapshot_and_latest(engine) -> None:
    t = "KXNCAAMBGAME-26DEC22USWUNT-UNT"
    with session_scope(engine) as s:
        _seed(s)
        for i, bid in enumerate(["0.47", "0.49"]):
            book = OrderBook(
                ticker=t,
                fetched_at=NOW + timedelta(minutes=i),
                yes_bids=(PriceLevel(price=Decimal(bid), size=Decimal("88")),),
                no_bids=(PriceLevel(price=Decimal("0.48"), size=Decimal("5")),),
            )
            repo.add_orderbook_snapshot(s, book, "active")
    with session_scope(engine) as s:
        snap = repo.latest_snapshot(s, t, "orderbook")
        assert snap.yes_bid == Decimal("0.49")
        assert snap.yes_ask == Decimal("0.52")
        assert snap.yes_ask_size == Decimal("5")
        assert snap.orderbook["yes_bids"] == [["0.49", "88"]]
        assert snap.captured_at == NOW + timedelta(minutes=1)


def test_naive_datetime_rejected(engine) -> None:
    with pytest.raises(Exception, match="timezone-aware"), session_scope(engine) as s:
        _seed(s)
        s.flush()
        m = s.get(KalshiMarket, "KXNCAAMBGAME-26DEC22USWUNT-UNT")
        m.close_time = datetime(2026, 12, 24)  # noqa: DTZ001 - deliberately naive
        s.flush()


def test_foreign_keys_enforced(engine) -> None:
    with pytest.raises(Exception, match="FOREIGN KEY"), session_scope(engine) as s:
        repo.upsert_market(s, Market(ticker="X-1", event_ticker="NOPE", status="active"), "NOPE")
        s.flush()


def test_alembic_migrations_match_models(tmp_path) -> None:
    url = f"sqlite:///{(tmp_path / 'mig.db').as_posix()}"
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.attributes["db_url"] = url
    command.upgrade(cfg, "head")
    eng = make_engine(url)
    tables = set(inspect(eng).get_table_names())
    eng.dispose()
    assert {"kalshi_series", "kalshi_events", "kalshi_markets", "market_snapshots"} <= tables
    command.check(cfg)  # raises if models and migrations have drifted
    command.downgrade(cfg, "base")
