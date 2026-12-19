"""Executive Overview: the state of the paper account in about a minute."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from ncaabot.dashboard import analytics, components, filters, queries, services
from ncaabot.dashboard.format import ET, NOT_AVAILABLE, money, pct, to_et
from ncaabot.dashboard.views.common import when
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
            "Prediction accuracy",
            NOT_AVAILABLE if acc is None else f"{pct(acc)} of {len(res)}",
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


def _day_records(view: dict, points: list[dict]) -> None:
    """Ledger entries on the day of the clicked point."""
    if not points:
        return
    day = str(points[0]["x"])[:10]
    ledger = view["ledger"]
    when_ = pd.to_datetime(ledger.time, utc=True).dt.tz_convert(ET).dt.strftime("%Y-%m-%d")
    rows = ledger[when_ == day]
    st.markdown(f"**Ledger entries on {day}**")
    if rows.empty:
        st.caption("Nothing was bought, sold or settled that day; only prices changed.")
    else:
        st.dataframe(to_et(rows, ["time"]), hide_index=True)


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
    points = components.chart(
        fig, f"{key}_value", "Value of the paper account each time it was recorded.", clickable=True
    )
    _day_records(view, points)
    fig = components.line_figure(
        curve.assign(pnl=curve.equity - start),
        "ts",
        {"pnl": "Realized + unrealized"},
        title="Cumulative profit / loss (simulated)",
        y_title="USD",
    )
    points = components.chart(
        fig, f"{key}_pnl", "Portfolio value minus the starting balance.", clickable=True
    )
    _day_records(view, points)


def returns_and_activity(view: dict) -> None:
    f = filters.current()
    curve = view["curve"]
    every = st.radio("Returns", ["Daily", "Weekly"], horizontal=True, key="f_returns")
    returns = pd.Series(dtype=float)
    if len(curve) > 1:
        series = curve.set_index(pd.to_datetime(curve.ts, utc=True).dt.tz_convert(ET)).equity
        rule = "D" if every == "Daily" else "W"
        returns = series.resample(rule).last().dropna().pct_change().dropna()
    if returns.empty:
        st.info("Returns need at least two periods of history.")
    else:
        values = pd.Series(returns.to_numpy() * 100, index=returns.index.strftime("%Y-%m-%d"))
        fig = components.time_bar_figure(values, title=f"{every} returns", y_title="Return (%)")
        components.chart(fig, "returns", "Change in value of the whole account per period.")
    trades = filters.apply(
        view["trades"], f, time="opened_at", sport="sport", teams=("game", "team")
    )
    if trades.empty:
        st.info("No simulated trades to chart for these filters.")
    else:
        days = pd.to_datetime(trades.opened_at, utc=True).dt.tz_convert(ET).dt.strftime("%Y-%m-%d")
        fig = components.time_bar_figure(
            days.value_counts().sort_index(), title="Trading activity", y_title="Trades opened"
        )
        components.chart(fig, "activity", "Simulated trades opened per day.")


def activity() -> None:
    st.subheader("Recent activity")
    with services.session() as s:
        orders = queries.orders(s, limit=100)
        jobs = queries.job_status(s)
        sports = analytics.position_sports(s, orders.ticker.tolist())
    orders = orders.assign(sport=orders.ticker.map(sports))
    orders = filters.apply(
        orders, filters.current(), time="created_at", sport="sport", teams=("game", "yes_team")
    ).head(8)
    for r in orders.itertuples():
        result = "" if pd.isna(r.pnl) else f", settled {money(r.pnl)}"
        a, b = st.columns([5, 1])
        a.markdown(f"Order #{r.id} {r.status}{result} - {r.game} ({when(r.created_at)})")
        if b.button("Open record", key=f"open{r.id}"):
            st.session_state.open_order = int(r.id)
            st.switch_page(components.PAGES["page_history"])
    for r in jobs[jobs.status == "error"].itertuples():
        st.warning(f"Job {r.job} failed ({when(r.started_at)}). See Risk & System Health.")
    if orders.empty:
        st.info("No paper orders to show.")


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
