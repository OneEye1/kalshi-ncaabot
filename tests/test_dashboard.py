"""Dashboard: actions (DB-only), the approval hand-off to the engine, config editing,
read-only queries and every page rendered with Streamlit's AppTest. Offline."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from sqlalchemy import func, select

from ncaabot.backtest.replay import save_result
from ncaabot.config import get_settings
from ncaabot.dashboard import actions, queries
from ncaabot.db.models import JobRun, KalshiMarket, MarketSnapshot, PaperFill, PaperOrder
from ncaabot.db.session import session_scope
from ncaabot.paper import ledger
from ncaabot.paper.config import TradingConfig, load_config
from ncaabot.paper.engine import PaperEngine
from paper_fixtures import HOME_T, D, _fill, cfg_for_tests

# --------------------------------------------------------------------------- approvals


def _pending(paper) -> tuple[PaperEngine, int]:
    pe = paper()
    out = pe.cycle()
    return pe, out["orders"][0]["order_id"]


def test_dashboard_approval_is_booked_by_engine_after_recheck(engine, paper) -> None:
    pe, oid = _pending(paper)
    with session_scope(engine) as s:
        assert actions.approve(s, oid, datetime.now(UTC)).status == "approved"
    with session_scope(engine) as s:  # nothing booked by the dashboard itself
        assert s.scalar(select(func.count()).select_from(PaperFill)) == 0
    assert pe.process_approved() == {str(oid): "filled"}
    with session_scope(engine) as s:
        assert s.get(PaperOrder, oid).status == "filled"
        assert ledger.reconcile(s, TradingConfig()) == []


def test_approved_order_failing_recheck_is_rejected(engine, paper, kalshi) -> None:
    pe, oid = _pending(paper)
    with session_scope(engine) as s:
        actions.approve(s, oid, datetime.now(UTC))
    kalshi.books[HOME_T] = ([["0.66", "100"]], [["0.32", "100"]])
    assert pe.process_approved() == {str(oid): "rejected"}


def test_approved_order_survives_network_failure(engine, paper, kalshi) -> None:
    pe, oid = _pending(paper)
    with session_scope(engine) as s:
        actions.approve(s, oid, datetime.now(UTC))
    orig = kalshi.__class__.__call__
    kalshi.__class__.__call__ = lambda self, req: httpx.Response(503)
    try:
        out = pe.process_approved()
    finally:
        kalshi.__class__.__call__ = orig
    assert out[str(oid)].startswith("error")
    with session_scope(engine) as s:
        assert s.get(PaperOrder, oid).status == "approved"  # retried on the next tick
        assert s.scalar(select(func.count()).select_from(PaperFill)) == 0


def test_approve_refused_when_paused_expired_or_not_pending(engine, paper) -> None:
    _, oid = _pending(paper)
    with session_scope(engine) as s:
        actions.pause(s)
    with session_scope(engine) as s, pytest.raises(actions.ActionError):
        actions.approve(s, oid, datetime.now(UTC))
    with session_scope(engine) as s:
        actions.resume(s)
    with session_scope(engine) as s, pytest.raises(actions.ActionError):
        actions.approve(s, oid, datetime.now(UTC) + timedelta(hours=1))  # past expiry
    with session_scope(engine) as s:
        assert s.get(PaperOrder, oid).status == "expired"
    with session_scope(engine) as s, pytest.raises(actions.ActionError):
        actions.approve(s, oid, datetime.now(UTC))


def test_emergency_stop_cancels_and_blocks(engine, paper) -> None:
    pe, oid = _pending(paper)
    with session_scope(engine) as s:
        actions.approve(s, oid, datetime.now(UTC))
    with session_scope(engine) as s:
        assert actions.emergency_stop(s) == 1
    with session_scope(engine) as s:
        assert s.get(PaperOrder, oid).status == "cancelled"
    assert pe.process_approved() == {"blocked": "emergency_stop"}
    out = pe.cycle()
    assert out["blocked"] == "emergency_stop" and out["orders"] == []
    with session_scope(engine) as s:
        actions.resume(s)
        assert not ledger.controls(s).emergency_stop


def test_mode_and_halt_controls(engine) -> None:
    with session_scope(engine) as s:
        actions.set_mode(s, "auto")
        ledger.controls(s).halted = True
    with session_scope(engine) as s:
        assert ledger.controls(s).mode == "auto"
        actions.resume(s)
        assert ledger.controls(s).halted  # resume does not clear a drawdown halt
        actions.clear_halt(s)
        assert not ledger.controls(s).halted
        with pytest.raises(actions.ActionError):
            actions.set_mode(s, "yolo")


def test_engine_rereads_config_every_cycle(engine, kalshi, make_client) -> None:
    current = {"cfg": cfg_for_tests()}
    pe = PaperEngine(engine, make_client(kalshi), current["cfg"], sleep=lambda _: None,
                     cfg_loader=lambda: current["cfg"])  # fmt: skip
    current["cfg"] = cfg_for_tests(min_ev=Decimal("0.50"))
    out = pe.cycle()
    assert out["orders"] == [] and out["skipped"].get("ev_below_min") == 1


# --------------------------------------------------------------------------- config


def test_save_config_validates_and_keeps_note(tmp_path) -> None:
    path = tmp_path / "trading.json"
    path.write_text(json.dumps({"_note": "keep me", **TradingConfig().to_dict()}), "utf-8")
    cfg = actions.save_config({"min_ev": "0.05", "approved": True}, path)
    assert cfg.min_ev == D("0.05") and cfg.approved
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["_note"] == "keep me" and stored["min_ev"] == "0.05"
    before = path.read_text(encoding="utf-8")
    for bad in ({"kelly_fraction": "1.5"}, {"cutoff_before_tip_min": 5}, {"max_leverage": 2},
                {"model_weight": {"mbb": 2.0, "wbb": 0}}):  # fmt: skip
        with pytest.raises(ValueError):
            actions.save_config(bad, path)
        assert path.read_text(encoding="utf-8") == before
    assert not (tmp_path / "trading.json.tmp").exists()


# --------------------------------------------------------------------------- queries


def _settled_trade(engine) -> None:
    _fill(engine, HOME_T, n="10", price="0.40", fee="0.17")
    with session_scope(engine) as s:
        m = s.get(KalshiMarket, HOME_T)
        m.status, m.result = "finalized", "yes"
        ledger.settle_positions(s, datetime.now(UTC))
        ledger.mark_equity(s, datetime.now(UTC))


def test_queries_portfolio_orders_performance(engine, now) -> None:
    _settled_trade(engine)
    with session_scope(engine) as s:
        p = queries.portfolio(s, TradingConfig(), now)
        assert p["equity"] == D("83.54") - D("4.17") + D("10")
        assert p["realized_pnl"] == D("5.83") and p["fees_paid"] == D("0.17")
        n_eq = s.scalar(select(func.count()).select_from(ledger.PaperEquity))
        queries.portfolio(s, TradingConfig(), now)  # read-only: no new equity rows
        assert s.scalar(select(func.count()).select_from(ledger.PaperEquity)) == n_eq
        df = queries.orders(s)
        assert df.iloc[0].pnl == pytest.approx(5.83) and df.iloc[0].game == "T2 @ T1"
        perf = queries.performance(s)
        assert perf["all"]["trades"] == 1 and perf["all"]["win_rate"] == 1.0
        assert perf["by_sport"]["mbb"]["pnl"] == pytest.approx(5.83)
        assert queries.open_positions(s, now).empty


def test_queries_open_position_and_order_detail(engine, paper) -> None:
    from paper_fixtures import _set_mode

    _set_mode(engine, "auto")
    out = paper().cycle()
    oid = out["orders"][0]["order_id"]
    with session_scope(engine) as s:
        pos = queries.open_positions(s, datetime.now(UTC))
        assert pos.iloc[0].contracts == 6 and pos.iloc[0].yes_bid == pytest.approx(0.55)
        d = queries.order_detail(s, oid)
        assert d["prediction"].p_home == 0.70 and len(d["fills"]) == 1
        assert len(d["snapshots"]) == 2  # decision book + latency re-check book
        book = queries.book_table(next(iter(d["snapshots"].values())))
        assert list(book.side) == ["YES ask", "YES ask", "YES bid"]
        assert book.price.tolist() == pytest.approx([0.60, 0.57, 0.55])
        assert queries.order_detail(s, 999) is None


def test_predictions_board_shows_model_and_real_quote(engine, now) -> None:
    with session_scope(engine) as s:
        s.add(MarketSnapshot(ticker=HOME_T, captured_at=now - timedelta(minutes=1),
                             source="orderbook", yes_bid=D("0.55"), yes_ask=D("0.57")))  # fmt: skip
    with session_scope(engine) as s:
        b = queries.predictions_board(s, now, hours=24)
    r = b.iloc[0]
    assert r.model_p_home == 0.70 and r.kalshi_mid == pytest.approx(0.56)
    assert r.model_minus_mid == pytest.approx(0.14) and r.markets_mapped == 2


def test_backtest_sources(tmp_path) -> None:
    m = tmp_path / "models" / "mbb"
    (m / "20260101T000000Z").mkdir(parents=True)
    (m / "current.json").write_text(json.dumps({"version": "20260101T000000Z"}), "utf-8")
    (m / "20260101T000000Z" / "manifest.json").write_text(
        json.dumps({"model": "full_gbm", "report": {"kalshi": {}}}), "utf-8"
    )
    assert queries.model_reports(tmp_path / "models")["mbb"]["model"] == "full_gbm"
    save_result({"sport": "mbb", "model": "x", "summary": {"model_weight": 1.0}, "skipped": {}},
                tmp_path / "bt")  # fmt: skip
    reps = queries.saved_replays(tmp_path / "bt")
    assert len(reps) == 1 and reps[0]["file"].startswith("replay_mbb_w1p0_")
    assert queries.saved_replays(tmp_path / "missing") == []


# --------------------------------------------------------------------------- pages (AppTest)

PAGES = ["page_overview", "page_games", "page_portfolio", "page_model_performance",
         "page_history", "page_risk", "page_research", "page_glossary",
         "page_presentation"]  # fmt: skip


def _run_page(name: str) -> None:
    from ncaabot.dashboard import navigation

    navigation.sidebar()
    navigation.header()
    getattr(navigation, name)()


@pytest.fixture
def dash_env(engine, tmp_path, monkeypatch):
    """Point the dashboard at the temp database, data dir and trading config."""
    cfg = tmp_path / "trading.json"
    cfg.write_text(json.dumps(TradingConfig().to_dict()), encoding="utf-8")
    monkeypatch.setenv("NCAABOT_DB_URL", str(engine.url))
    monkeypatch.setenv("NCAABOT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NCAABOT_TRADING_CONFIG", str(cfg))
    get_settings.cache_clear()
    yield cfg
    get_settings.cache_clear()


def _app(name: str):
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_function(_run_page, args=(name,), default_timeout=30)
    return at.run()


@pytest.mark.parametrize("name", PAGES)
def test_pages_render_empty_and_populated(engine, paper, dash_env, name) -> None:
    at = _app(name)
    assert not at.exception, at.exception
    assert any("SIMULATED" in e.value for e in at.sidebar.error)
    _settled_trade(engine)
    paper().cycle()  # adds a pending recommendation, a cycle summary, snapshots
    at = _app(name)
    assert not at.exception, at.exception


def test_page_approve_button_queues_order(engine, paper, dash_env) -> None:
    _, oid = _pending(paper)
    at = _app("page_games")
    assert at.button(key=f"ap{oid}").disabled  # needs confirmation
    at.checkbox(key=f"ok{oid}").check().run()
    at.button(key=f"ap{oid}").click().run()
    assert not at.exception
    with session_scope(engine) as s:
        assert s.get(PaperOrder, oid).status == "approved"


def test_page_emergency_stop_needs_confirmation(engine, paper, dash_env) -> None:
    _, oid = _pending(paper)
    at = _app("page_risk")
    stop = next(b for b in at.button if b.label == "EMERGENCY STOP")
    assert stop.disabled
    at.checkbox[0].check().run()
    next(b for b in at.button if b.label == "EMERGENCY STOP").click().run()
    with session_scope(engine) as s:
        assert ledger.controls(s).emergency_stop
        assert s.get(PaperOrder, oid).status == "cancelled"


def test_page_settings_form_saves_to_configured_file(dash_env) -> None:
    at = _app("page_risk")
    approve_box = next(c for c in at.checkbox if "approve these limits" in c.label)
    approve_box.check()
    next(b for b in at.button if b.label == "Save settings").click().run()
    assert not at.exception
    assert load_config(dash_env).approved
    assert json.loads(dash_env.read_text(encoding="utf-8"))["approved"] is True


def test_last_cycle_is_shown(engine, paper, dash_env) -> None:
    paper().cycle()
    with session_scope(engine) as s:
        assert s.scalar(select(func.count()).select_from(JobRun)) >= 1
    at = _app("page_games")
    assert any("games considered" in c.value for c in at.caption)


@pytest.mark.parametrize("step", range(7))
def test_presentation_steps_render(engine, paper, dash_env, step) -> None:
    from streamlit.testing.v1 import AppTest

    _settled_trade(engine)
    at = AppTest.from_function(_run_page, args=("page_presentation",), default_timeout=30)
    at.session_state["step"] = step
    at.run()
    assert not at.exception, at.exception


def test_status_never_claims_running_without_a_recent_cycle(engine, paper, dash_env) -> None:
    from ncaabot.dashboard import services

    status = services.status(load_config())
    assert status.state == "Engine not running" and status.market_data == "never"


def test_explanations_and_glossary() -> None:
    from ncaabot.dashboard.explanations import EXPLANATIONS
    from ncaabot.dashboard.views.glossary import matches

    assert all(e.title and e.what for e in EXPLANATIONS.values())
    assert [e.title for e in matches("BRIER")] == ["Brier score"]
    assert len(matches("")) == len(EXPLANATIONS)


def test_table_search_and_paging() -> None:
    import pandas as pd

    from ncaabot.dashboard.components import page_of, search_rows

    df = pd.DataFrame({"team": ["Duke", "UConn", "Iowa (W)"], "n": [1, 2, 3]})
    assert search_rows(df, "uconn").n.tolist() == [2]
    assert search_rows(df, "(w").n.tolist() == [3]  # literal, not a regex
    shown, pages = page_of(df, 9, 2)
    assert pages == 2 and shown.n.tolist() == [3]


def test_opportunity_status_needs_an_engine_order() -> None:
    from ncaabot.dashboard.analytics import opportunity_status

    assert opportunity_status(True, 0.9, [0.1], None, []) == "Monitoring"
    assert opportunity_status(True, 0.9, [0.1], "pending_approval", []) == "Potential opportunity"
    assert opportunity_status(False, 0.9, [None], None, []) == "Market unavailable"
    assert opportunity_status(True, None, [0.5], None, []) == "Insufficient information"
    assert opportunity_status(True, 0.9, [0.5], "rejected", ["x"]) == "No qualifying opportunity"


def test_trade_stats_do_not_invent_values() -> None:
    import pandas as pd

    from ncaabot.dashboard.analytics import trade_stats

    empty = pd.DataFrame(columns=["status", "pnl", "total_cost", "hours_held"])
    stats = trade_stats(empty)
    assert stats["pnl"] is None and stats["roi"] is None and stats["profit_factor"] is None
    df = pd.DataFrame(
        {"status": ["settled"] * 2, "pnl": [3.0, -1.0], "total_cost": [5.0, 5.0],
         "hours_held": [2.0, 4.0]}
    )  # fmt: skip
    stats = trade_stats(df)
    assert stats["profit_factor"] == 3.0 and stats["roi"] == 0.2


def test_dashboard_import_never_loads_the_engine() -> None:
    """Transitive check: no view may pull in the paper engine (which fetches books)."""
    import subprocess
    import sys

    code = "import sys, ncaabot.dashboard.navigation; print('ncaabot.paper.engine' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


def test_shared_filters() -> None:
    from datetime import date

    import pandas as pd

    from ncaabot.dashboard.filters import Filters, apply

    df = pd.DataFrame(
        {
            "at": ["2026-01-05T03:00:00Z", "2026-01-09T18:00:00Z"],
            "sport": ["mbb", "Women's"],  # codes and labels both work
            "game": ["Duke @ Iowa", "UConn @ Ohio"],
        }
    )

    def games(f):
        return apply(df, f, time="at", sport="sport", teams=("game",)).game.tolist()

    assert len(games(Filters())) == 2
    assert games(Filters(sport="Men's")) == ["Duke @ Iowa"]
    assert games(Filters(team="uconn")) == ["UConn @ Ohio"]
    # 03:00 UTC on the 5th is the evening of the 4th in US Eastern.
    assert games(Filters(start=date(2026, 1, 4), end=date(2026, 1, 4))) == ["Duke @ Iowa"]


def test_reset_filters_button(dash_env) -> None:
    at = _app("page_overview")
    at.text_input(key="f_team").input("duke").run()
    assert any("Active filters" in i.value for i in at.info)
    next(b for b in at.button if b.label == "Reset filters").click().run()
    assert not at.exception
    assert at.text_input(key="f_team").value == ""
    assert not any("Active filters" in i.value for i in at.info)


def test_activity_entry_opens_the_order_record(engine, paper, dash_env) -> None:
    from pathlib import Path

    from streamlit.testing.v1 import AppTest

    _, oid = _pending(paper)
    app = Path(__file__).parents[1] / "src" / "ncaabot" / "dashboard" / "app.py"
    at = AppTest.from_file(str(app), default_timeout=60).run()
    at.button(key=f"open{oid}").click().run()
    assert not at.exception, at.exception
    assert any(f"order #{oid}" in h.value for h in at.subheader)


def test_card_label_escapes_dollars() -> None:
    from ncaabot.dashboard.components import card_label

    assert card_label("Cash", "$83.54") == "Cash\n\n**\\$83.54**"
