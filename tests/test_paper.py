"""Paper trading: simulator, sizing, risk checks, ledger, settlement, engine and replay.

Everything is offline: Kalshi responses come from a mock transport behind the real
guarded client. Nothing here (or in the code under test) can send an order anywhere.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pandas as pd
import pytest
from sqlalchemy import func, select

from ncaabot.backtest.replay import replay
from ncaabot.db.models import (
    KalshiMarket,
    LedgerEntry,
    PaperFill,
    PaperOrder,
)
from ncaabot.db.session import session_scope
from ncaabot.marketdata.models import OrderBook, PriceLevel
from ncaabot.paper import ledger
from ncaabot.paper.config import TradingConfig, load_config
from ncaabot.paper.engine import PaperEngine
from ncaabot.paper.simulator import conservative_fill, walk_yes_asks
from ncaabot.trading.ev import blend, ev_per_contract
from ncaabot.trading.risk import RiskContext, check
from ncaabot.trading.sizing import SizingInputs, size_position
from paper_fixtures import (
    FEE,
    HOME_T,
    D,
    _fill,
    _set_mode,
)


def book(no_bids, yes_bids, at=None) -> OrderBook:
    lv = lambda rows: tuple(PriceLevel(price=D(p), size=D(s)) for p, s in rows)  # noqa: E731
    return OrderBook(
        ticker=HOME_T,
        fetched_at=at or datetime.now(UTC),
        yes_bids=lv(yes_bids),
        no_bids=lv(no_bids),
    )


# --------------------------------------------------------------------------- simulator


def test_walk_takes_fill_fraction_per_level_up_to_limit() -> None:
    b = book(no_bids=[("0.43", "40"), ("0.40", "100"), ("0.30", "500")], yes_bids=[("0.55", "9")])
    f = walk_yes_asks(b, D("0.60"), D("100"), D("0.5"), *FEE)
    assert f.levels == [("0.57", "20"), ("0.60", "50")]  # 0.70 level is above the limit
    assert f.contracts == D(70)
    assert f.cost == D("0.57") * 20 + D("0.60") * 50
    # fee rounded up per level: ceil(0.07*20*.57*.43)=0.35, ceil(0.07*50*.6*.4)=0.84
    assert f.fee == D("0.35") + D("0.84")


def test_walk_respects_max_and_step_and_empty_book() -> None:
    b = book(no_bids=[("0.43", "41")], yes_bids=[])
    assert walk_yes_asks(b, D("0.60"), D("5"), D("0.5"), *FEE).contracts == D(5)
    assert walk_yes_asks(b, D("0.60"), D("100"), D("0.5"), *FEE).contracts == D(20)  # floor 20.5
    assert walk_yes_asks(book([], []), D("0.99"), D("10"), D("0.5"), *FEE).contracts == 0
    assert walk_yes_asks(b, D("0.56"), D("10"), D("0.5"), *FEE).contracts == 0  # ask 0.57


def test_conservative_fill_uses_smaller_size_and_worse_price() -> None:
    b1 = book(no_bids=[("0.43", "100")], yes_bids=[])
    b2 = book(no_bids=[("0.41", "10")], yes_bids=[])  # moved against us, thinner
    f = conservative_fill([b1, b2], D("0.65"), D("30"), D("0.5"), *FEE)
    assert f.contracts == D(5)
    assert f.avg_price == D("0.59")


# --------------------------------------------------------------------------- EV / sizing


def test_ev_and_blend() -> None:
    assert ev_per_contract(0.70, D("0.57"), D("0.02")) == D("0.11")
    assert blend(0.7, 0.5, 1.0) == 0.7 and blend(0.7, 0.5, 0.0) == 0.5
    assert 0.5 < blend(0.7, 0.5, 0.5) < 0.7


def _sz(**kw) -> SizingInputs:
    base = dict(
        p=0.70,
        unit_cost=D("0.59"),
        equity=D("83.54"),
        cash=D("83.54"),
        open_cost=D(0),
        kelly_fraction=D("0.25"),
        max_position_frac=D("0.05"),
        max_exposure_frac=D("0.30"),
        min_cash_reserve_frac=D("0.50"),
    )
    return SizingInputs(**{**base, **kw})


def test_sizing_caps() -> None:
    s = size_position(_sz())
    assert s.binding == "max_position" and s.contracts == D(7)  # floor(4.177 / 0.59)
    s = size_position(_sz(max_position_frac=D("1")))
    assert s.binding == "kelly"
    s = size_position(_sz(open_cost=D("24")))
    assert s.binding == "max_exposure" and s.contracts == D(1)  # 25.06 - 24 = 1.06
    s = size_position(_sz(cash=D("42"), open_cost=D("0")))
    assert s.binding == "cash_reserve" and s.contracts == D(0)
    assert size_position(_sz(p=0.55)).binding == "no_edge"
    assert size_position(_sz(unit_cost=D("1.00"))).contracts == 0


# --------------------------------------------------------------------------- risk


def _ctx(now, **kw) -> RiskContext:
    tip = now + timedelta(hours=3)
    base = dict(
        now=now,
        mode_blocked=None,
        espn_tip=tip,
        espn_status="scheduled",
        tip_time_valid=True,
        kalshi_tip_estimate=tip,
        link_status="mapped",
        market_status="active",
        book_fetched_at=now,
        prediction_created_at=now - timedelta(hours=1),
        prediction_data_as_of=now - timedelta(days=1),
        game_has_position_or_order=False,
        realized_pnl_today=D(0),
        equity_start_of_day=D("83.54"),
    )
    return RiskContext(**{**base, **kw})


def test_risk_passes_clean_context() -> None:
    assert check(_ctx(datetime.now(UTC)), TradingConfig()) == []


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"mode_blocked": "emergency_stop"}, "trading_emergency_stop"),
        ({"espn_tip": None}, "tip_unknown"),
        ({"tip_time_valid": False}, "tip_unknown"),
        ({"espn_status": "in_progress"}, "game_status_in_progress"),
        ({"link_status": "ambiguous"}, "market_not_mapped"),
        ({"market_status": "closed"}, "market_status_closed"),
        ({"market_status": None}, "market_status_None"),
        ({"kalshi_tip_estimate": None}, "kalshi_tip_unknown"),
        ({"book_fetched_at": None}, "order_book_stale"),
        ({"prediction_created_at": None}, "no_prediction"),
        ({"game_has_position_or_order": True}, "one_position_per_game"),
        ({"realized_pnl_today": D("-6.69")}, "daily_loss_stop"),
    ],
)
def test_risk_fails_closed(change, expected) -> None:
    assert expected in check(_ctx(datetime.now(UTC), **change), TradingConfig())


def test_pregame_guard_timing() -> None:
    now = datetime.now(UTC)
    cfg = TradingConfig()
    tip = now + timedelta(minutes=14)
    assert "too_close_to_tip" in check(_ctx(now, espn_tip=tip, kalshi_tip_estimate=tip), cfg)
    late = now + timedelta(hours=3, minutes=31)
    assert "tip_sources_disagree" in check(_ctx(now, kalshi_tip_estimate=late), cfg)
    assert "order_book_stale" in check(_ctx(now, book_fetched_at=now - timedelta(seconds=61)), cfg)
    assert "prediction_stale" in check(
        _ctx(now, prediction_created_at=now - timedelta(hours=25)), cfg
    )
    assert "prediction_after_tip" in check(
        _ctx(now, prediction_data_as_of=now + timedelta(hours=4)), cfg
    )


# --------------------------------------------------------------------------- engine


def test_auto_cycle_fills_from_real_book_and_reconciles(engine, paper, kalshi) -> None:
    _set_mode(engine, "auto")
    out = paper().cycle()
    assert len(out["orders"]) == 1, out
    o = out["orders"][0]
    assert o["ticker"] == HOME_T and o["status"] == "filled" and o["contracts"] == "6"
    with session_scope(engine) as s:
        f = s.scalars(select(PaperFill)).one()
        assert f.contracts == D(6) and f.cost == D("3.42") and f.fee == D("0.11")
        assert f.snapshot_id is not None and f.recheck_snapshot_id is not None
        assert ledger.cash(s) == D("83.54") - D("3.42") - D("0.11")
        order = s.get(PaperOrder, o["order_id"])
        assert order.decision["sizing"]["binding"] == "max_position"
        assert order.model_version == "mbb/test" and order.prediction_id is not None
        assert ledger.reconcile(s, TradingConfig()) == []
    # Only GETs to public market-data paths were made.
    assert {r.method for r in kalshi.requests} == {"GET"}
    assert all("/markets/" in r.url.path for r in kalshi.requests)


def test_no_duplicate_orders_for_a_game(engine, paper) -> None:
    _set_mode(engine, "auto")
    pe = paper()
    pe.cycle()
    out = pe.cycle()
    assert out["orders"] == [] and out["skipped"].get("one_position_per_game") == 1
    with session_scope(engine) as s:
        assert s.scalar(select(func.count()).select_from(PaperOrder)) == 1


def test_manual_mode_records_recommendation_until_approved(engine, paper) -> None:
    pe = paper()
    out = pe.cycle()
    oid = out["orders"][0]["order_id"]
    assert out["orders"][0]["status"] == "pending_approval"
    with session_scope(engine) as s:
        assert s.scalar(select(func.count()).select_from(PaperFill)) == 0
        assert ledger.cash(s) == D("83.54")
    o = pe.approve(oid)
    assert o.status == "filled"
    with pytest.raises(ValueError):
        pe.approve(oid)


def test_approval_rechecks_with_fresh_data(engine, paper, kalshi) -> None:
    pe = paper()
    oid = pe.cycle()["orders"][0]["order_id"]
    kalshi.books[HOME_T] = ([["0.66", "100"]], [["0.32", "100"]])  # price ran away
    o = pe.approve(oid)
    assert o.status == "rejected" and "ev_below_min" in o.reason
    with session_scope(engine) as s:
        assert s.scalar(select(func.count()).select_from(PaperFill)) == 0


def test_emergency_stop_blocks_and_expires_recommendations(engine, paper) -> None:
    pe = paper()
    oid = pe.cycle()["orders"][0]["order_id"]
    with session_scope(engine) as s:
        ledger.controls(s).emergency_stop = True
    out = pe.cycle()
    assert out["blocked"] == "emergency_stop" and out["expired"] == 1
    with session_scope(engine) as s:
        assert s.get(PaperOrder, oid).status == "expired"


def test_market_not_active_or_default_weight_means_no_trade(engine, paper, kalshi, make_client):
    kalshi.status = "closed"
    out = paper().cycle()
    assert out["orders"] == [] and out["skipped"].get("market_status_closed") == 1
    kalshi.status = "active"
    pe = PaperEngine(engine, make_client(kalshi), load_config(), sleep=lambda _: None)
    out = pe.cycle()  # shipped config: model weight 0 -> p_trade = mid -> never an edge
    assert out["orders"] == [] and out["skipped"].get("ev_below_min") == 1


def test_latency_recheck_against_moved_book(engine, paper, kalshi) -> None:
    _set_mode(engine, "auto")
    kalshi.on_book_call[(HOME_T, 2)] = ([["0.55", "100"]], [])  # asks gone after latency
    out = paper().cycle()
    assert out["orders"][0]["status"] == "unfilled"
    with session_scope(engine) as s:
        assert ledger.cash(s) == D("83.54")
        assert s.scalar(select(func.count()).select_from(PaperFill)) == 0


# --------------------------------------------------------------------------- settlement


@pytest.mark.parametrize(
    ("result", "value", "payout"),
    [("yes", None, "10"), ("no", None, "0"), ("scalar", "0.55", "5.5")],
)
def test_settlement_from_kalshi_result(engine, result, value, payout) -> None:
    _fill(engine, HOME_T)
    with session_scope(engine) as s:
        assert ledger.settle_positions(s, datetime.now(UTC)) == []  # still active
        m = s.get(KalshiMarket, HOME_T)
        m.status, m.result = "finalized", result
        m.settlement_value = D(value) if value else None
    with session_scope(engine) as s:
        (st,) = ledger.settle_positions(s, datetime.now(UTC))
        assert st.payout == D(payout) and st.cost_basis == D("4.17")
        assert ledger.cash(s) == D("83.54") - D("4.17") + D(payout)
        assert ledger.open_positions(s) == {}
        assert ledger.settle_positions(s, datetime.now(UTC)) == []  # once only
        assert ledger.reconcile(s, TradingConfig()) == []
        assert ledger.realized_pnl_since(s, datetime.now(UTC) - timedelta(hours=1)) == (
            D(payout) - D("4.17")
        )


def test_unknown_result_does_not_settle(engine) -> None:
    _fill(engine, HOME_T)
    with session_scope(engine) as s:
        m = s.get(KalshiMarket, HOME_T)
        m.status, m.result = "finalized", "scalar"  # no settlement value -> wait
        assert ledger.settle_positions(s, datetime.now(UTC)) == []


def test_ledger_refuses_overspend_and_detects_tampering(engine) -> None:
    with pytest.raises(ledger.LedgerError):
        _fill(engine, HOME_T, n="300", price="0.40", fee="1")
    _fill(engine, HOME_T)
    with session_scope(engine) as s:
        s.add(LedgerEntry(ts=datetime.now(UTC), kind="trade", amount=D("1"), note="bogus"))
    with session_scope(engine) as s:
        assert ledger.reconcile(s, TradingConfig()) != []


def test_mark_to_bid_and_drawdown_halt(engine, paper) -> None:
    from ncaabot.db.models import MarketSnapshot

    _fill(engine, HOME_T, n="100", price="0.40", fee="0")  # 40 of 83.54 at cost
    with session_scope(engine) as s:
        s.add(
            MarketSnapshot(
                ticker=HOME_T,
                captured_at=datetime.now(UTC) - timedelta(seconds=10),
                source="orderbook",
                yes_bid=D("0.50"),
            )
        )
    with session_scope(engine) as s:
        assert ledger.mark_equity(s, datetime.now(UTC)).equity == D("93.54")
    with session_scope(engine) as s:
        s.add(
            MarketSnapshot(
                ticker=HOME_T,
                captured_at=datetime.now(UTC) - timedelta(seconds=5),
                source="orderbook",
                yes_bid=D("0.01"),
            )
        )
    out = paper().cycle()  # equity 44.54 < 0.75 x peak 93.54
    assert out["blocked"] == "halted"
    with session_scope(engine) as s:
        assert ledger.controls(s).halted


# --------------------------------------------------------------------------- replay / config


def test_replay_uses_rules_and_settles() -> None:
    tip = pd.Timestamp("2026-01-10T00:00Z")
    rows = []
    for i, (y, ask) in enumerate([(1.0, 0.50), (0.0, 0.50), (1.0, 0.80)]):
        t = tip + timedelta(days=i)
        rows.append(
            {
                "game_id": f"g{i}",
                "ticker": f"T{i}",
                "tip": t,
                "usable": True,
                "end_period_ts": int(t.timestamp()) - 600,
                "is_home": True,
                "y": y,
                "yes_bid_close": ask - 0.02,
                "yes_ask_close": ask,
            }
        )
    q = pd.DataFrame(rows)
    q.attrs.update(fee_type="quadratic", fee_multiplier=Decimal(1))
    p = pd.Series({"g0": 0.65, "g1": 0.65, "g2": 0.65})
    r = replay(q, p, TradingConfig(), model_weight=1.0)
    assert r.summary["trades"] == 2 and r.skipped == {"edge_below_min": 1, "ev_below_min": 1}
    # 8 contracts each at 0.50 + fee ceil(0.07*8*.25)=0.14 -> win 8, lose 0
    assert Decimal(r.summary["end"]) == D("83.54") + D("8") - 2 * D("4.14")
    assert replay(q, p, TradingConfig(), model_weight=0.0).summary["trades"] == 0


# Decision 8 as approved by the owner on 2026-12-19. Changing a limit or model_weight
# needs the owner's say-so: update this test only together with that approval.
APPROVED_LIMITS = {
    "starting_balance": D("83.54"),
    "model_weight": {"mbb": 0.0, "wbb": 0.0},
    "min_ev": D("0.03"),
    "min_edge": D("0.03"),
    "min_liquidity": D("10"),
    "max_spread": D("0.05"),
    "kelly_fraction": D("0.25"),
    "max_position_frac": D("0.05"),
    "max_exposure_frac": D("0.30"),
    "min_cash_reserve_frac": D("0.50"),
    "daily_loss_stop_frac": D("0.08"),
    "max_drawdown_frac": D("0.25"),
    "contract_step": D("1"),
    "fill_fraction": D("0.5"),
    "max_snapshot_age_s": 60.0,
    "latency_s": 2.0,
    "cutoff_before_tip_min": 15.0,
    "max_tip_disagreement_min": 30.0,
    "lookahead_h": 24.0,
    "max_prediction_age_h": 24.0,
    "approval_ttl_min": 30.0,
}


def test_shipped_config_is_the_approved_one(tmp_path) -> None:
    cfg = load_config()
    assert cfg.approved
    assert {k: getattr(cfg, k) for k in APPROVED_LIMITS} == APPROVED_LIMITS
    bad = tmp_path / "t.json"
    bad.write_text(json.dumps({"max_leverage": 3}), encoding="utf-8")
    with pytest.raises(ValueError):
        load_config(bad)


def test_fee_bound_covers_every_level_in_range() -> None:
    from ncaabot.trading.fees import max_taker_fee_per_contract, taker_fee

    for lo, hi in [("0.30", "0.45"), ("0.45", "0.60"), ("0.57", "0.65"), ("0.90", "0.97")]:
        bound = max_taker_fee_per_contract(D(lo), D(hi), *FEE)
        p = D(lo)
        while p <= D(hi):
            for n in (1, 3, 7, 40):
                assert taker_fee(p, D(n), *FEE) <= bound * n, (p, n)
            p += D("0.01")


def test_caps_use_worst_case_cost_and_kelly_the_expected_cost() -> None:
    s = size_position(_sz(unit_cost=D("0.59"), worst_unit_cost=D("0.67")))
    assert s.binding == "max_position" and s.contracts == D(6)  # floor(4.177 / 0.67)
    assert 6 * D("0.67") <= D("0.05") * D("83.54")
    s = size_position(_sz(unit_cost=D("0.59"), worst_unit_cost=D("0.67"), max_position_frac=D("1")))
    assert s.binding == "kelly" and s.contracts == D(9)  # floor(5.60 / 0.59)
    assert size_position(_sz(unit_cost=D("0.59"), worst_unit_cost=D("0.58"))).contracts == 0
