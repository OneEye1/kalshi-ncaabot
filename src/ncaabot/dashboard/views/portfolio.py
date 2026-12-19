"""Portfolio & Positions."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from ncaabot.dashboard import analytics, components, services
from ncaabot.dashboard.format import money, pct, to_et
from ncaabot.dashboard.views.common import order_detail
from ncaabot.paper.config import load_config


def page_portfolio() -> None:
    st.title("Portfolio & Positions")
    components.section("Paper ledger", "paper")
    view = services.portfolio_view(load_config())
    p, pos = view["summary"], view["positions"]
    with services.session() as s:
        trades = analytics.trades(s)
        sports = analytics.position_sports(s, pos.ticker.tolist() if not pos.empty else [])
    rows = [
        [
            ("Initial balance", money(p["starting_balance"]), "initial_balance"),
            ("Ledger value", money(p["equity"]), "portfolio_value"),
            ("Cash", money(p["cash"]), "cash"),
            ("Committed", money(p["invested"]), "invested"),
        ],
        [
            ("Realized P&L", money(p["realized_pnl"]), "realized_pnl"),
            ("Unrealized P&L", money(p["unrealized_pnl"]), "unrealized_pnl"),
            ("Fees paid", money(p["fees_paid"]), "fees"),
            ("Total return", pct(p["total_return"], signed=True), "total_return"),
        ],
    ]
    for row in rows:
        for col, (label, value, key) in zip(st.columns(4), row, strict=True):
            with col:
                components.kpi_card(label, value, key)

    st.subheader("Open positions")
    st.caption("Prices are real Kalshi quotes, with the time each was recorded.")
    if pos.empty:
        st.info("No open paper positions.")
    else:
        pos = pos.assign(
            sport=pos.ticker.map(sports),
            return_pct=pos.unrealized / pos.cost_incl_fees * 100,
        )
        components.data_table(to_et(pos, ["tip", "quote_at"]), "positions")
        ids = trades[trades.contract.isin(pos.ticker)].id.tolist()
        if ids:
            oid = st.selectbox("Position decision record (order)", ids)
            with st.expander("Details"):
                order_detail(int(oid))
        allocation(pos, p)

    st.subheader("Completed positions")
    done = trades[trades.status == "settled"]
    if done.empty:
        st.info("No settled positions yet.")
        return
    components.data_table(to_et(done, ["opened_at"]), "completed")
    oid = st.selectbox("Investigate a completed position", done.id.tolist())
    with st.expander("Decision to result"):
        order_detail(int(oid))


def allocation(pos: pd.DataFrame, p: dict) -> None:
    st.subheader("Capital allocation")
    choice = st.radio("Sport", ["All", "Men's", "Women's"], horizontal=True)
    shown = pos if choice == "All" else pos[pos.sport == choice]
    if shown.empty:
        st.info("No open positions for this sport.")
    else:
        for column, title in (("game", "By game"), ("yes_team", "By team"), ("sport", "By sport")):
            fig = components.bar_figure(
                shown.groupby(column).cost_incl_fees.sum(), title=title, x_title="USD committed"
            )
            components.chart(fig, f"alloc_{column}", "Cost including fees of open positions.")
    fig = components.bar_figure(
        pd.Series({"Open exposure": float(p["invested"]), "Available cash": float(p["cash"])}),
        title="Exposure compared with cash (all sports)",
        x_title="USD",
    )
    components.chart(fig, "alloc_cash", "How much of the account is tied up.")
