"""Trade History."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from ncaabot.dashboard import analytics, components, queries, services
from ncaabot.dashboard.format import ET, NOT_AVAILABLE, money, pct, to_et
from ncaabot.dashboard.views.common import order_detail

STATUSES = [
    "filled",
    "partially_filled",
    "unfilled",
    "rejected",
    "expired",
    "cancelled",
    "pending_approval",
    "approved",
]


def _filtered(df: pd.DataFrame) -> pd.DataFrame:
    c = st.columns(3)
    sport = c[0].selectbox("Sport", ["All", "Men's", "Women's"])
    result = c[1].selectbox("Profitability", ["All", "Profitable", "Unprofitable", "Open"])
    dates = c[2].date_input("Opened between (ET)", value=())
    if sport != "All":
        df = df[df.sport == sport]
    if result == "Profitable":
        df = df[df.pnl.astype(float) > 0]
    elif result == "Unprofitable":
        df = df[df.pnl.astype(float) <= 0]
    elif result == "Open":
        df = df[df.status == "open"]
    if len(dates) == 2 and not df.empty:
        day = pd.to_datetime(df.opened_at, utc=True).dt.tz_convert(ET).dt.date
        df = df[(day >= dates[0]) & (day <= dates[1])]
    return df


def _stats(df: pd.DataFrame) -> None:
    x = analytics.trade_stats(df)
    c = st.columns(4)
    c[0].metric("Trades", x["trades"])
    c[1].metric("Profitable / unprofitable", f"{x['profitable']} / {x['unprofitable']}")
    c[2].metric("P&L (settled)", money(x["pnl"]))
    c[3].metric("ROI on cost", pct(x["roi"]))
    c = st.columns(4)
    c[0].metric("Average per trade", money(x["average"]))
    c[1].metric("Average win", money(x["average_win"]))
    c[2].metric("Average loss", money(x["average_loss"]))
    factor = x["profit_factor"]
    c[3].metric("Profit factor", NOT_AVAILABLE if factor is None else f"{factor:.2f}")
    hours = x["average_hours"]
    held = NOT_AVAILABLE if hours is None else f"{hours:.1f} hours"
    st.caption(f"Average holding period: {held}. A few dozen trades say little about edge.")
    for col, key, label in zip(
        st.columns(3),
        ["roi", "win_rate", "profit_factor"],
        ["ROI?", "Winning trades?", "Profit factor?"],
        strict=True,
    ):
        with col:
            components.explain(key, label=label)


def _charts(df: pd.DataFrame) -> None:
    settled = df[df.status == "settled"].sort_values("opened_at")
    if settled.empty:
        return
    for column, title in (("sport", "by sport"), ("model_version", "by model version")):
        fig = components.bar_figure(
            settled.groupby(column).pnl.sum(), title=f"P&L {title}", x_title="USD"
        )
        components.chart(fig, f"hist_{column}", "Settled simulated trades only.")
    if len(settled) > 1:
        fig = components.line_figure(
            settled.assign(total=settled.pnl.cumsum()),
            "opened_at",
            {"total": "Cumulative settled P&L"},
            title="Contribution of each trade (simulated)",
            y_title="USD",
        )
        components.chart(fig, "hist_cum", "Each point is one settled trade.")


def page_history() -> None:
    st.title("Trade History")
    components.section("Simulated trades", "paper")
    with services.session() as s:
        trades = analytics.trades(s)
    df = _filtered(trades)
    _stats(df)
    if df.empty:
        st.info("No simulated trades match these filters.")
    else:
        components.data_table(to_et(df, ["opened_at"]), "trades")
        st.download_button("Download CSV", df.to_csv(index=False), "paper_trades.csv", "text/csv")
        _charts(df)

    st.subheader("All orders, including those never filled")
    statuses = st.multiselect("Status", STATUSES, default=["filled", "partially_filled"])
    with services.session() as s:
        orders = queries.orders(s, statuses or None)
    if orders.empty:
        st.info("No paper orders with these statuses.")
        return
    components.data_table(to_et(orders, ["created_at", "tip", "expires_at"]), "orders")
    oid = st.selectbox("Explain order", orders.id.tolist())
    if oid is not None:
        order_detail(int(oid))
