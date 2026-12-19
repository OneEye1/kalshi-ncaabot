"""Executive Overview: the state of the paper account in about a minute."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from ncaabot.dashboard import analytics, components, queries, services
from ncaabot.dashboard.format import NOT_AVAILABLE, money, pct
from ncaabot.dashboard.views.common import order_detail, when
from ncaabot.models.metrics import accuracy
from ncaabot.paper.config import load_config

SINCE = "Since the paper ledger started"


def headline() -> dict:
    """Everything the overview and presentation mode show."""
    view = services.portfolio_view(load_config())
    with services.session() as s:
        view["ledger"] = analytics.ledger_entries(s)
        view["trades"] = analytics.trades(s)
        view["results"] = analytics.prediction_results(s)
    view["stats"] = analytics.trade_stats(view["trades"])
    return view


def _accuracy(res: pd.DataFrame) -> float | None:
    if res.empty:
        return None
    return accuracy(res.home_won.to_numpy(), res.p_home.to_numpy())


def cards(view: dict) -> None:
    p, res = view["summary"], view["results"]
    acc = _accuracy(res)
    breakdown = pd.DataFrame(
        {
            "part": ["Starting balance", "Realized P&L", "Unrealized P&L", "Portfolio value"],
            "amount": [
                money(p["starting_balance"]),
                money(p["realized_pnl"]),
                money(p["unrealized_pnl"]),
                money(p["equity"]),
            ],
        }
    )
    c = st.columns(3)
    with c[0]:
        components.kpi_card(
            "Portfolio value", money(p["equity"]), "portfolio_value", data=breakdown, period=SINCE
        )
    with c[1]:
        components.kpi_card(
            "Total profit / loss",
            money(p["equity"] - p["starting_balance"]),
            "total_pnl",
            data=view["ledger"],
            period=SINCE,
        )
    with c[2]:
        components.kpi_card(
            "Total return", pct(p["total_return"], signed=True), "total_return", period=SINCE
        )
    c = st.columns(3)
    with c[0]:
        components.kpi_card("Available cash", money(p["cash"]), "cash", data=view["ledger"])
    with c[1]:
        components.kpi_card(
            "Open positions", str(len(view["positions"])), "open_positions", data=view["positions"]
        )
    with c[2]:
        components.kpi_card(
            f"Prediction accuracy (games: {len(res)})",
            NOT_AVAILABLE if acc is None else pct(acc),
            "prediction_accuracy",
            data=res,
            period="Finished games that had a prediction before tip",
        )
    if p["unmarked"]:
        st.warning(
            f"{p['unmarked']} position(s) have no real quote in the last 2 h and are valued at $0."
        )


def summary_text(view: dict) -> None:
    res, stats, p = view["results"], view["stats"], view["summary"]
    lines = [
        f"- **Predictions evaluated:** {len(res)}",
        f"- **Simulated trades made:** {stats['trades']} ({stats['settled']} finished)",
        f"- **Profitable finished trades:** {stats['profitable']} of {stats['settled']}",
        f"- **Overall return:** {pct(p['total_return'], signed=True)}",
    ]
    model = _accuracy(res)
    if model is None:
        lines.append("- **Against the baseline:** no evaluated predictions yet.")
    else:
        home = float(res.home_won.mean())
        word = "better than" if model > home else "not better than"
        lines.append(
            f"- **Against the baseline:** the model picked {pct(model)} of winners, {word} always "
            f"picking the home team ({pct(home)})."
        )
    st.markdown("\n".join(lines))
    if len(res) < 300 or stats["settled"] < 100:
        st.warning(
            "Too few observations to draw firm conclusions "
            "(the project asks for at least 300 scored games)."
        )
    st.caption("A winning trade and a correct prediction are different measurements.")


def portfolio_charts(view: dict, key: str) -> None:
    curve, start = view["curve"], float(view["summary"]["starting_balance"])
    if len(curve) < 2:
        st.info("Not enough history yet to draw a chart. The engine records value as it runs.")
        return
    fig = components.line_figure(
        curve,
        "ts",
        {"equity": "Portfolio value", "cash": "Cash"},
        title="Portfolio value over time (simulated)",
        y_title="USD",
    )
    fig.add_hline(y=start, line_dash="dot", annotation_text="Starting balance")
    components.chart(fig, f"{key}_value", "Value of the paper account each time it was recorded.")
    fig = components.line_figure(
        curve.assign(pnl=curve.equity - start),
        "ts",
        {"pnl": "Realized + unrealized"},
        title="Cumulative profit / loss (simulated)",
        y_title="USD",
    )
    components.chart(fig, f"{key}_pnl", "Portfolio value minus the starting balance.")


def returns_and_activity(view: dict) -> None:
    curve, trades = view["curve"], view["trades"]
    every = st.radio("Returns", ["Daily", "Weekly"], horizontal=True)
    returns = pd.Series(dtype=float)
    if len(curve) > 1:
        series = curve.set_index(pd.to_datetime(curve.ts, utc=True)).equity
        rule = "D" if every == "Daily" else "W"
        returns = series.resample(rule).last().dropna().pct_change().dropna()
    if returns.empty:
        st.info("Returns need at least two periods of history.")
    else:
        values = pd.Series(returns.to_numpy() * 100, index=returns.index.strftime("%Y-%m-%d"))
        st.bar_chart(values, y_label="Return (%)", x_label=f"{every} period")
        st.caption("Change in portfolio value from one period to the next.")
    st.markdown("**Trading activity** - simulated trades opened per day")
    sport = st.radio("Activity for", ["All", "Men's", "Women's"], horizontal=True)
    t = trades if sport == "All" else trades[trades.sport == sport]
    if t.empty:
        st.info("No simulated trades yet.")
    else:
        days = pd.to_datetime(t.opened_at, utc=True).dt.strftime("%Y-%m-%d")
        st.bar_chart(days.value_counts().sort_index(), y_label="Trades", x_label="Day")


def activity() -> None:
    st.subheader("Recent activity")
    with services.session() as s:
        orders = queries.orders(s, limit=8)
        jobs = queries.job_status(s)
    for r in orders.itertuples():
        result = "" if pd.isna(r.pnl) else f", settled {money(r.pnl)}"
        with st.expander(f"Order #{r.id} {r.status}{result} - {r.game} ({when(r.created_at)})"):
            order_detail(r.id)
    for r in jobs[jobs.status == "error"].itertuples():
        st.warning(f"Job {r.job} failed ({when(r.started_at)}). See Risk & System Health.")
    if orders.empty:
        st.info("No paper orders yet.")


def page_overview() -> None:
    st.title("Executive Overview")
    st.markdown(
        "A model estimates who will win college basketball games and compares that with Kalshi "
        "market prices. Trades are **simulated only**, to test whether the model has any edge."
    )
    components.source_badge("paper")
    view = headline()
    cards(view)
    portfolio_charts(view, "overview")
    returns_and_activity(view)
    st.subheader("Strategy performance")
    summary_text(view)
    activity()
