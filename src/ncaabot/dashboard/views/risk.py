"""Risk & System Health: exposure against limits, health, and trading controls."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from ncaabot.dashboard import actions, components, queries, services
from ncaabot.dashboard.format import ago, money, pct, to_et
from ncaabot.dashboard.views.common import do, when
from ncaabot.paper import ledger
from ncaabot.paper.config import config_path, load_config


def page_risk() -> None:
    st.title("Risk & System Health")
    risk, health, controls = st.tabs(["Portfolio risk", "System health", "Trading controls"])
    with risk:
        risk_section()
    with health:
        system_section()
    with controls:
        controls_section()


def _limit_row(name: str, used: float, limit: float, at_least: bool = False) -> dict:
    breach = used < limit if at_least else used > limit
    return {
        "measure": name,
        "current": f"{used:.1%}",
        "limit": f"{'at least' if at_least else 'at most'} {limit:.1%}",
        "status": "LIMIT BREACHED" if breach else "Within limit",
    }


def risk_section() -> None:
    cfg = load_config()
    view = services.portfolio_view(cfg)
    p, pos, curve = view["summary"], view["positions"], view["curve"]
    with services.session() as s:
        today = ledger.realized_pnl_since(s, ledger.start_of_et_day(view["as_of"]))
    equity = float(p["equity"])
    largest = float(pos.cost_incl_fees.max()) if not pos.empty else 0.0
    worst = None
    if not curve.empty:
        peak = curve.equity.cummax()
        worst = float(((peak - curve.equity) / peak).max())
    components.source_badge("paper")
    c = st.columns(3)
    with c[0]:
        components.kpi_card("Open exposure", money(p["invested"]), "exposure", data=pos)
    with c[1]:
        components.kpi_card("Largest position", money(largest), "position_limit")
    with c[2]:
        components.kpi_card(
            "Maximum drawdown", pct(worst), "max_drawdown", period="Since the ledger started"
        )
    c = st.columns(3)
    c[0].metric("Available cash", money(p["cash"]))
    c[1].metric("Realized P&L today (ET)", money(today))
    c[2].metric("Current drawdown", pct(p["drawdown"]))
    if equity > 0:
        st.markdown("**Current values against configured limits** (share of portfolio value)")
        rows = [
            _limit_row("Largest position", largest / equity, float(cfg.max_position_frac)),
            _limit_row(
                "Total exposure", float(p["invested"]) / equity, float(cfg.max_exposure_frac)
            ),
            _limit_row(
                "Cash reserve",
                float(p["cash"]) / equity,
                float(cfg.min_cash_reserve_frac),
                at_least=True,
            ),
            _limit_row(
                "Loss today", max(0.0, -float(today)) / equity, float(cfg.daily_loss_stop_frac)
            ),
            _limit_row("Drawdown", float(p["drawdown"]), float(cfg.max_drawdown_frac)),
        ]
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        st.caption(
            "Limits are enforced by the engine when it opens a trade. A position can drift over "
            "a share limit later if the portfolio value falls."
        )
    if not pos.empty:
        for column, title in (("game", "Exposure by game"), ("yes_team", "Exposure by team")):
            fig = components.bar_figure(
                pos.groupby(column).cost_incl_fees.sum(), title=title, x_title="USD at risk"
            )
            components.chart(fig, f"risk_{column}", "Cost including fees of open positions.")
    components.explain("fractional_kelly", label="How are trades sized?")
    components.explain("daily_loss_limit", label="What is the daily loss limit?")


def system_section() -> None:
    cfg = load_config()
    st.subheader("Data and engine")
    status = services.status(cfg)
    with services.session() as s:
        fresh = queries.market_data_freshness(s)
        jobs = queries.job_status(s)
        problems = ledger.reconcile(s, cfg)
        pending = queries.orders(s, ["pending_approval", "approved"])
        failed = queries.orders(s, ["rejected", "unfilled", "expired"], limit=25)
    data = {"fresh": "Operating normally", "stale": "Data issue detected", "never": "No data"}
    engine = {"fresh": "Operating normally", "stale": "Not seen recently", "never": "Never run"}
    c = st.columns(3)
    c[0].metric("Market data", data[status.market_data])
    c[0].caption(when(status.market_data_at))
    c[1].metric("Paper engine", engine[status.engine])
    c[1].caption(when(status.engine_cycle_at))
    c[2].metric("Database", "Readable")
    c[2].caption("This page's queries succeeded.")
    at = services.now()
    c = st.columns(3)
    for col, label, key in (
        (c[0], "Last real order book", "last_order_book"),
        (c[1], "Last market listing", "last_listing"),
        (c[2], "Last model prediction", "last_prediction"),
    ):
        col.metric(label, ago(fresh[key], at))
        col.caption(when(fresh[key]))
    st.caption(
        "The dashboard never contacts Kalshi or ESPN itself, so it reports the age of what the "
        "recorder stored rather than a live connection test."
    )
    st.subheader("Jobs (latest run of each)")
    st.dataframe(to_et(jobs, ["started_at", "finished_at"]), hide_index=True, width="stretch")
    st.subheader(f"Pending orders: {len(pending)}")
    if not pending.empty:
        st.dataframe(to_et(pending, ["created_at", "tip", "expires_at"]), hide_index=True)
    st.subheader("Recently rejected, unfilled or expired orders")
    if failed.empty:
        st.caption("None.")
    else:
        st.dataframe(failed[["id", "status", "game", "reason"]], hide_index=True, width="stretch")
    components.section("Ledger reconciliation", "paper")
    if problems:
        st.error("Ledger inconsistent:\n- " + "\n- ".join(problems))
    else:
        st.success("Ledger consistent: cash = deposits - fills - fees + settlements.")


def controls_section() -> None:
    st.error(components.SIM_BANNER)
    with services.session() as s:
        ctl = ledger.controls(s)
        mode, paused, stopped = ctl.mode, ctl.paused, ctl.emergency_stop
        halted, reason = ctl.halted, ctl.halt_reason

    st.subheader("Trading state")
    c = st.columns(2)
    if c[0].button("Start / resume", disabled=not (paused or stopped), width="stretch"):
        do(actions.resume, "Paper trading resumed.")
    c[0].caption("Lets the engine propose or simulate new paper orders again.")
    if c[1].button("Pause", disabled=paused, width="stretch"):
        do(actions.pause, "Paper trading paused: no new paper orders.")
    c[1].caption("No new paper orders. Open positions are kept and still settle.")
    with st.container(border=True):
        confirm = st.checkbox("Confirm emergency stop")
        if st.button(
            "EMERGENCY STOP", type="primary", disabled=not confirm or stopped, width="stretch"
        ):
            do(
                actions.emergency_stop,
                "Emergency stop: new paper orders blocked, pending cancelled.",
            )
    st.caption(
        "Emergency stop blocks new paper orders at once and cancels every recommendation "
        "awaiting approval. It does not sell open positions. Start / resume clears it."
    )
    if halted:
        st.warning(f"Drawdown halt: {reason}")
        if st.button("Clear drawdown halt"):
            do(actions.clear_halt, "Drawdown halt cleared.")
    new_mode = st.radio(
        "Mode",
        ["manual", "auto"],
        index=0 if mode == "manual" else 1,
        horizontal=True,
        help="manual: the engine recommends and waits for approval. "
        "auto: qualifying paper trades are simulated immediately.",
    )
    if new_mode != mode:
        st.warning(f"Change mode from {mode} to {new_mode}?")
        if st.button("Confirm mode change"):
            do(lambda s: actions.set_mode(s, new_mode), f"Mode set to {new_mode}.")

    settings_form()


def settings_form() -> None:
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
