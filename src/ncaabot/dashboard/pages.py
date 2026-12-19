"""Streamlit dashboard pages for the paper-trading bot.

Run with ``ncaabot dashboard`` (binds to 127.0.0.1 only). The dashboard reads the local
database and writes only control rows and the local trading config; it never calls
Kalshi or any other service, and nothing it does can send an order anywhere. Approvals
are picked up by the paper engine (``ncaabot run --paper``), which re-checks each one
against fresh, real market data before simulating the fill.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from ncaabot.config import get_settings
from ncaabot.dashboard import actions, queries
from ncaabot.db.session import make_engine, session_scope
from ncaabot.paper import ledger
from ncaabot.paper.config import TradingConfig, config_path, load_config

ET = ZoneInfo("America/New_York")
SIM_BANNER = "PAPER TRADING - SIMULATED. No order is ever sent to any exchange."


@st.cache_resource
def _engine(url: str):
    return make_engine(url)


def engine():
    return _engine(get_settings().db_url)


def now() -> datetime:
    return datetime.now(UTC)


def to_et(df: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    df = df.copy()
    for c in cols:
        if c in df.columns:
            df[c] = pd.to_datetime(df[c], utc=True).dt.tz_convert(ET).dt.strftime("%a %m-%d %H:%M")
    return df


def ago(t: datetime | None) -> str:
    if t is None:
        return "never"
    mins = int((now() - t).total_seconds() // 60)
    if mins < 0:
        return f"in {-mins} min"
    return f"{mins} min ago" if mins < 120 else f"{mins // 60} h ago"


def fmt_time(t: datetime | None) -> str:
    if t is None:
        return "never"
    return f"{t.astimezone(ET):%a %m-%d %H:%M} ET ({ago(t)})"


def money(x: Decimal | float) -> str:
    return f"${float(x):,.2f}"


def section(label: str, kind: str) -> None:
    """Every block says what kind of data it shows."""
    colors = {"paper": "orange", "market": "blue", "model": "violet", "backtest": "gray"}
    names = {
        "paper": "Paper ledger - simulated",
        "market": "Real Kalshi market data",
        "model": "Model estimates",
        "backtest": "Backtest results (historical, not live)",
    }
    st.subheader(label)
    st.badge(names[kind], color=colors[kind])


# --------------------------------------------------------------------------- sidebar


def sidebar(cfg: TradingConfig) -> None:
    with st.sidebar:
        st.error(SIM_BANNER)
        with session_scope(engine()) as s:
            ctl = ledger.controls(s)
            state = (
                "EMERGENCY STOP"
                if ctl.emergency_stop
                else "HALTED (drawdown)"
                if ctl.halted
                else "PAUSED"
                if ctl.paused
                else "running"
            )
            mode = ctl.mode
            cyc = queries.last_cycle(s)
        st.metric("Paper trading", state)
        st.caption(f"Mode: **{mode}**")
        st.caption(f"Last engine cycle: {fmt_time(cyc.started_at if cyc else None)}")
        if not cfg.approved:
            st.warning("Risk limits not yet approved (Controls page).")


# --------------------------------------------------------------------------- pages


def page_portfolio() -> None:
    cfg = load_config()
    st.title("Portfolio")
    section("Paper ledger", "paper")
    with session_scope(engine()) as s:
        ledger.ensure_initialized(s, cfg, now())
        p = queries.portfolio(s, cfg, now())
        curve = queries.equity_curve(s)
        pos = queries.open_positions(s, now())
    c = st.columns(4)
    c[0].metric(
        "Ledger value",
        money(p["equity"]),
        f"{float(p['total_return']):+.2%} vs start",
        help="Simulated: cash + open positions marked to the real Kalshi YES bid.",
    )
    c[1].metric("Cash", money(p["cash"]))
    c[2].metric("Invested", money(p["invested"]), help="Open positions at cost incl. fees.")
    c[3].metric("Starting balance", money(p["starting_balance"]))
    c = st.columns(4)
    c[0].metric("Realized P&L", money(p["realized_pnl"]))
    c[1].metric(
        "Unrealized P&L",
        money(p["unrealized_pnl"]),
        help="Open positions marked to the latest real Kalshi YES bid, minus cost.",
    )
    c[2].metric("Fees paid", money(p["fees_paid"]))
    c[3].metric("Drawdown from peak", f"{float(p['drawdown']):.1%}")
    if p["unmarked"]:
        st.warning(
            f"{p['unmarked']} position(s) have no real quote in the last 2 h and are marked at $0."
        )
    if len(curve) > 1:
        st.line_chart(curve.set_index("ts")[["equity", "cash"]], y_label="USD (simulated)")
    st.markdown("**Open positions** - prices are real Kalshi quotes with their snapshot time")
    if pos.empty:
        st.info("No open paper positions.")
    else:
        st.dataframe(to_et(pos, ["tip", "quote_at"]), hide_index=True, width="stretch")


def page_opportunities() -> None:
    st.title("Opportunities and approvals")
    with session_scope(engine()) as s:
        ctl = ledger.controls(s)
        pending = queries.orders(s, ["pending_approval", "approved"])
        cyc = queries.last_cycle(s)
        detail = cyc.detail if cyc else {}
        blocked = ctl.emergency_stop or ctl.halted or ctl.paused
    section("Recommendations awaiting approval", "paper")
    st.caption(
        "Approving queues the order. The engine re-checks it with fresh real market data "
        "and every risk rule, then simulates the fill. It may still reject it."
    )
    if pending.empty:
        st.info("Nothing awaiting approval.")
    for r in pending.itertuples():
        with st.container(border=True):
            st.markdown(
                f"**#{r.id} - {r.game}** - buy YES **{r.yes_team}** "
                f"(`{r.ticker}`), tip {fmt_time(r.tip)}"
            )
            c = st.columns(5)
            c[0].metric("Contracts", f"{r.contracts:g}")
            c[1].metric("Limit", f"${r.limit_price:.2f}")
            c[2].metric("p (trade)", f"{r.p_trade:.3f}" if r.p_trade is not None else "-")
            c[3].metric("EV / contract", f"${r.ev_per_contract:.3f}")
            c[4].metric("Expires", f"{pd.Timestamp(r.expires_at).tz_convert(ET):%H:%M} ET")
            if r.status == "approved":
                st.success("Approved - waiting for the engine to re-check and simulate the fill.")
            b = st.columns([1, 1, 6])
            if r.status == "pending_approval" and b[0].button(
                "Approve", key=f"ap{r.id}", type="primary", disabled=blocked
            ):
                _do(lambda s, i=r.id: actions.approve(s, i, now()), f"Order #{r.id} approved.")
            if b[1].button("Reject", key=f"rj{r.id}"):
                _do(lambda s, i=r.id: actions.reject(s, i), f"Order #{r.id} rejected.")
            with st.expander("Why"):
                _order_detail(r.id)
    section("Last engine cycle", "paper")
    if not detail:
        st.info("The engine has not run yet. Start it with `ncaabot run --paper`.")
        return
    st.caption(
        f"{fmt_time(cyc.started_at)} - {detail.get('games_considered', 0)} games "
        f"considered, {len(detail.get('orders', []))} recommendation(s)"
    )
    skipped = detail.get("skipped") or {}
    if skipped:
        st.markdown("**Why games were not traded** (a game can fail several rules)")
        st.bar_chart(pd.Series(skipped, name="games").sort_values(), horizontal=True)


def _do(fn, ok: str) -> None:
    try:
        with session_scope(engine()) as s:
            fn(s)
        st.toast(ok)
    except actions.ActionError as e:
        st.error(str(e))
        return
    st.rerun()


def _order_detail(order_id: int) -> None:
    with session_scope(engine()) as s:
        d = queries.order_detail(s, order_id)
        if d is None:
            st.warning("No such order.")
            return
        o = d["order"]
        st.markdown(
            f"**Status:** {o.status} - {o.reason or ''}  \n"
            f"**Model:** `{o.model_version}` - p_model {o.p_model} - p_trade {o.p_trade}  \n"
            f"**Created:** {fmt_time(o.created_at)}"
        )
        pred = d["prediction"]
        if pred is not None:
            st.caption(
                f"Model estimate (P home win {pred.p_home:.3f}) made {fmt_time(pred.created_at)}"
                f" on data up to {fmt_time(pred.data_as_of)}"
            )
        st.markdown("**Decision rationale** (as recorded)")
        st.json(o.decision, expanded=False)
        for sid, snap in d["snapshots"].items():
            st.markdown(f"**Real order book used** - snapshot #{sid}, {fmt_time(snap.captured_at)}")
            st.dataframe(queries.book_table(snap), hide_index=True, height=200)
        if d["fills"]:
            st.markdown("**Simulated fills**")
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "filled_at": f.filled_at,
                            "contracts": float(f.contracts),
                            "cost": float(f.cost),
                            "fee": float(f.fee),
                            "levels": f.detail.get("levels"),
                        }
                        for f in d["fills"]
                    ]
                ),
                hide_index=True,
            )
        if d["ledger_entries"]:
            st.markdown("**Ledger entries**")
            st.dataframe(
                pd.DataFrame(
                    [
                        {"ts": e.ts, "kind": e.kind, "amount": float(e.amount), "note": e.note}
                        for e in d["ledger_entries"]
                    ]
                ),
                hide_index=True,
            )
        if d["settlement"] is not None:
            x = d["settlement"]
            st.markdown(
                f"**Settled** {fmt_time(x.settled_at)}: Kalshi result `{x.result}`, "
                f"payout {money(x.payout)} on cost {money(x.cost_basis)}"
            )


def page_history() -> None:
    st.title("Trade history")
    section("Paper orders and fills", "paper")
    statuses = st.multiselect(
        "Status",
        [
            "filled",
            "partially_filled",
            "unfilled",
            "rejected",
            "expired",
            "cancelled",
            "pending_approval",
            "approved",
        ],
        default=["filled", "partially_filled"],
    )
    with session_scope(engine()) as s:
        df = queries.orders(s, statuses or None)
    if df.empty:
        st.info("No paper orders with these statuses.")
        return
    st.dataframe(to_et(df, ["created_at", "tip", "expires_at"]), hide_index=True, width="stretch")
    oid = st.selectbox("Explain order", df.id.tolist())
    if oid is not None:
        _order_detail(int(oid))


def page_predictions() -> None:
    st.title("Model predictions vs Kalshi")
    hours = st.slider("Games starting within (hours)", 6, 96, 48, step=6)
    sport = st.radio("Sport", ["both", "mbb", "wbb"], horizontal=True)
    with session_scope(engine()) as s:
        df = queries.predictions_board(s, now(), hours)
        fresh = queries.market_data_freshness(s)
    if sport != "both" and not df.empty:
        df = df[df.sport == sport]
    st.badge("Model estimates", color="violet")
    st.badge("Real Kalshi market data", color="blue")
    st.caption(
        "Model P(home win) next to the latest recorded real Kalshi quote for the home team's "
        f"market. Last order book recorded {fmt_time(fresh['last_order_book'])}. "
        "The mid is not an executable price. Phase 4 found the Kalshi mid more accurate than "
        "the model on unseen seasons."
    )
    if df.empty:
        st.info("No upcoming games in this window.")
        return
    st.dataframe(
        to_et(df, ["tip", "predicted_at", "quote_at"]),
        hide_index=True,
        width="stretch",
        column_config={
            "model_p_home": st.column_config.NumberColumn(format="%.3f"),
            "kalshi_mid": st.column_config.NumberColumn(format="%.3f"),
            "model_minus_mid": st.column_config.NumberColumn(format="%+.3f"),
        },
    )


def page_performance() -> None:
    st.title("Performance")
    section("Settled paper trades", "paper")
    with session_scope(engine()) as s:
        perf = queries.performance(s)
    a = perf["all"]
    if not a.get("trades"):
        st.info("No settled paper trades yet.")
    else:
        c = st.columns(5)
        c[0].metric("Trades", a["trades"])
        c[1].metric(
            "Win rate",
            f"{a['win_rate']:.1%}",
            f"avg p {a['avg_p_trade']:.1%}" if a["avg_p_trade"] else None,
        )
        c[2].metric("P&L (simulated)", money(a["pnl"]))
        c[3].metric("ROI on cost", f"{a['roi']:.1%}" if a["roi"] is not None else "-")
        c[4].metric("Fees", money(a["fees"]))
        st.dataframe(pd.DataFrame(perf["by_sport"]).T, width="stretch")
        t = perf["trades"].copy()
        t["cum_pnl"] = t.pnl.cumsum()
        st.line_chart(t.set_index("settled_at")["cum_pnl"], y_label="cumulative P&L (simulated)")
        st.caption("Small samples: P&L over a few dozen trades says little about edge.")

    section("Model vs Kalshi on unseen seasons", "backtest")
    reports = queries.model_reports(get_settings().data_dir / "models")
    if not reports:
        st.info("No registered models.")
    for sport, r in reports.items():
        k = (r["report"].get("kalshi") or {}).get("all", {}).get("selected")
        if not k:
            continue
        st.markdown(f"**{sport}** - `{r['model']}` ({r['version']}), {k['n_games']:,} games")
        rows = {
            "model": k["model"],
            "Kalshi mid": k["market_mid"],
        }
        st.dataframe(pd.DataFrame(rows).T[["log_loss", "brier", "accuracy"]], width="stretch")
        diff = k.get("model_minus_market_logloss") or {}
        if diff:
            st.caption(
                f"Model minus market log loss: {diff.get('mean', float('nan')):+.4f} "
                f"(95% CI {diff.get('lo', float('nan')):+.4f} to "
                f"{diff.get('hi', float('nan')):+.4f}); positive = market better"
            )

    section("Replays of the paper rules", "backtest")
    reps = queries.saved_replays(get_settings().data_dir / "backtests")
    if not reps:
        st.info("No saved replays. Run `ncaabot paper backtest both --weight 1.0 --save`.")
    else:
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "file": r["file"],
                        "sport": r["sport"],
                        "model": r["model"],
                        **{k: v for k, v in r["summary"].items() if k != "limitations"},
                    }
                    for r in reps
                ]
            ),
            hide_index=True,
            width="stretch",
        )
        st.caption("Limitations: " + "; ".join(reps[0]["summary"].get("limitations", [])))


def page_controls() -> None:
    st.title("Controls and settings")
    st.error(SIM_BANNER)
    with session_scope(engine()) as s:
        ctl = ledger.controls(s)
        mode, paused, stopped = ctl.mode, ctl.paused, ctl.emergency_stop
        halted, reason = ctl.halted, ctl.halt_reason

    st.subheader("Trading state")
    c = st.columns(2)
    if c[0].button("Start / resume", disabled=not (paused or stopped), width="stretch"):
        _do(actions.resume, "Paper trading resumed.")
    if c[1].button("Pause", disabled=paused, width="stretch"):
        _do(actions.pause, "Paper trading paused: no new paper orders.")
    with st.container(border=True):
        confirm = st.checkbox("Confirm emergency stop")
        if st.button(
            "EMERGENCY STOP", type="primary", disabled=not confirm or stopped, width="stretch"
        ):
            _do(
                actions.emergency_stop,
                "Emergency stop: new paper orders blocked, pending cancelled.",
            )
    st.caption(
        "Emergency stop blocks new paper orders at once and cancels every "
        "recommendation awaiting approval. Start / resume clears it."
    )
    if halted:
        st.warning(f"Drawdown halt: {reason}")
        if st.button("Clear drawdown halt"):
            _do(actions.clear_halt, "Drawdown halt cleared.")
    new_mode = st.radio(
        "Mode",
        ["manual", "auto"],
        index=0 if mode == "manual" else 1,
        horizontal=True,
        help="manual: the engine recommends and waits for approval here. "
        "auto: qualifying paper trades are simulated immediately.",
    )
    if new_mode != mode:
        _do(lambda s: actions.set_mode(s, new_mode), f"Mode set to {new_mode}.")

    st.subheader("Risk limits, strategy and simulator assumptions")
    cfg = load_config()
    st.caption(f"Stored in `{config_path()}`. The engine re-reads it before every cycle.")
    with st.form("config"):
        st.markdown("**Strategy**")
        c = st.columns(2)
        w_m = c[0].slider(
            "Model weight, men's",
            0.0,
            1.0,
            float(cfg.model_weight.get("mbb", 0)),
            0.05,
            help="0 = trust the Kalshi price (no trades); 1 = model only. "
            "Phase 4/5 found no out-of-sample edge for the model.",
        )
        w_w = c[1].slider(
            "Model weight, women's", 0.0, 1.0, float(cfg.model_weight.get("wbb", 0)), 0.05
        )
        st.markdown("**Entry rules**")
        c = st.columns(4)
        min_ev = c[0].number_input(
            "Min EV / contract ($)", 0.0, 0.5, float(cfg.min_ev), 0.005, format="%.3f"
        )
        min_edge = c[1].number_input(
            "Min edge (prob.)", 0.0, 0.5, float(cfg.min_edge), 0.005, format="%.3f"
        )
        min_liq = c[2].number_input(
            "Min contracts at ask", 0.0, 10000.0, float(cfg.min_liquidity), 1.0
        )
        max_spread = c[3].number_input("Max spread ($)", 0.01, 0.5, float(cfg.max_spread), 0.01)
        st.markdown("**Sizing and risk limits** (fractions of equity)")
        c = st.columns(3)
        kelly = c[0].number_input("Kelly fraction", 0.01, 1.0, float(cfg.kelly_fraction), 0.05)
        max_pos = c[1].number_input(
            "Max position per game", 0.005, 1.0, float(cfg.max_position_frac), 0.005, format="%.3f"
        )
        max_exp = c[2].number_input(
            "Max aggregate exposure", 0.01, 1.0, float(cfg.max_exposure_frac), 0.05
        )
        c = st.columns(3)
        reserve = c[0].number_input(
            "Min cash reserve", 0.01, 1.0, float(cfg.min_cash_reserve_frac), 0.05
        )
        daily = c[1].number_input(
            "Daily realized loss stop", 0.01, 1.0, float(cfg.daily_loss_stop_frac), 0.01
        )
        dd = c[2].number_input("Max drawdown halt", 0.01, 1.0, float(cfg.max_drawdown_frac), 0.01)
        st.markdown("**Simulator assumptions**")
        c = st.columns(4)
        fill = c[0].number_input(
            "Fill fraction of displayed size", 0.05, 1.0, float(cfg.fill_fraction), 0.05
        )
        age = c[1].number_input(
            "Max order-book age (s)", 5.0, 300.0, float(cfg.max_snapshot_age_s), 5.0
        )
        lat = c[2].number_input("Latency re-check (s)", 0.0, 30.0, float(cfg.latency_s), 0.5)
        cutoff = c[3].number_input(
            "No new orders within (min of tip)", 15.0, 240.0, float(cfg.cutoff_before_tip_min), 5.0
        )
        approved = st.checkbox("I have reviewed and approve these limits", value=cfg.approved)
        if st.form_submit_button("Save settings"):
            values = {
                "model_weight": {"mbb": w_m, "wbb": w_w},
                "min_ev": str(round(min_ev, 4)),
                "min_edge": str(round(min_edge, 4)),
                "min_liquidity": str(min_liq),
                "max_spread": str(round(max_spread, 4)),
                "kelly_fraction": str(round(kelly, 4)),
                "max_position_frac": str(round(max_pos, 4)),
                "max_exposure_frac": str(round(max_exp, 4)),
                "min_cash_reserve_frac": str(round(reserve, 4)),
                "daily_loss_stop_frac": str(round(daily, 4)),
                "max_drawdown_frac": str(round(dd, 4)),
                "fill_fraction": str(round(fill, 4)),
                "max_snapshot_age_s": age,
                "latency_s": lat,
                "cutoff_before_tip_min": cutoff,
                "approved": approved,
            }
            try:
                actions.save_config(values)
                st.success("Saved. The engine applies it from its next cycle.")
            except (actions.ActionError, ValueError) as e:
                st.error(f"Not saved: {e}")
    st.markdown("**Fixed assumptions**")
    st.markdown(
        "- Orders are immediate-or-cancel limit buys of YES; a view against a team is a buy of "
        "the opponent's YES. Nothing rests on the book.\n"
        "- Fills walk the real recorded order book (YES asks = 1 - NO bids), taking at most the "
        "fill fraction of each level; Kalshi's taker fee is charged per price level.\n"
        "- After the latency delay a second real book is fetched; the fill uses the smaller "
        "size at the worse price.\n"
        "- Positions are marked to the real YES bid; settlement uses Kalshi's official result.\n"
        f"- Starting balance {money(cfg.starting_balance)} (fixed once trading starts)."
    )


def page_system() -> None:
    st.title("System status")
    section("Data freshness", "market")
    with session_scope(engine()) as s:
        fresh = queries.market_data_freshness(s)
        jobs = queries.job_status(s)
        problems = ledger.reconcile(s, load_config())
    c = st.columns(3)
    for col, label, key in (
        (c[0], "Last real order book", "last_order_book"),
        (c[1], "Last market listing", "last_listing"),
        (c[2], "Last model prediction", "last_prediction"),
    ):
        col.metric(label, ago(fresh[key]))
        col.caption(fmt_time(fresh[key]))
    st.subheader("Jobs (latest run of each)")
    st.dataframe(to_et(jobs, ["started_at", "finished_at"]), hide_index=True, width="stretch")
    section("Ledger reconciliation", "paper")
    if problems:
        st.error("Ledger inconsistent:\n- " + "\n- ".join(problems))
    else:
        st.success("Ledger consistent: cash = deposits - fills - fees + settlements.")


def main() -> None:
    st.set_page_config(page_title="NCAA paper bot", page_icon=":basketball:", layout="wide")
    sidebar(load_config())
    pg = st.navigation(
        [
            st.Page(
                page_portfolio, title="Portfolio", icon=":material/account_balance:", default=True
            ),
            st.Page(page_opportunities, title="Opportunities", icon=":material/lightbulb:"),
            st.Page(page_history, title="Trade history", icon=":material/history:"),
            st.Page(page_predictions, title="Predictions", icon=":material/insights:"),
            st.Page(page_performance, title="Performance", icon=":material/monitoring:"),
            st.Page(page_controls, title="Controls", icon=":material/tune:"),
            st.Page(page_system, title="System", icon=":material/dns:"),
        ]
    )
    pg.run()
