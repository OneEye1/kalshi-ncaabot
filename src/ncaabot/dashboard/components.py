"""Reusable building blocks: header, KPI cards, explanation panels, tables and charts."""

from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from ncaabot.dashboard import styles
from ncaabot.dashboard.explanations import EXPLANATIONS
from ncaabot.dashboard.format import ET, fmt_time
from ncaabot.dashboard.services import Status, now

APP_NAME = "NCAA Basketball Paper-Trading Bot"
PAGES: dict = {}  # page function name -> st.Page, filled by navigation for switch_page
SIM_BANNER = "PAPER TRADING - SIMULATED. No order is ever sent to any exchange."

SOURCES = {
    "paper": ("Paper ledger - simulated", "orange"),
    "market": ("Real Kalshi market data", "blue"),
    "model": ("Model estimates", "violet"),
    "backtest": ("Backtest results (historical, not live)", "gray"),
}


def header(status: Status) -> None:
    """Shown at the top of every page."""
    st.html(styles.CSS)
    st.markdown(f"**{APP_NAME}**")
    mode = {"manual": "Manual approval", "auto": "Automatic (simulated)"}.get(status.mode)
    st.markdown(
        f":red-badge[SIMULATED - NO REAL MONEY] "
        f":blue-badge[Mode: {mode or status.mode}] "
        f":gray-badge[Trading: {status.state}]"
    )
    st.caption(f"Latest market data recorded: {fmt_time(status.market_data_at, now())}")
    for level, message in status.warnings:
        (st.error if level == "error" else st.warning)(message)


def source_badge(kind: str) -> None:
    name, color = SOURCES[kind]
    st.badge(name, color=color)


def section(label: str, kind: str) -> None:
    """Every block says what kind of data it shows."""
    st.subheader(label)
    source_badge(kind)


def explain(
    key: str, *, data: pd.DataFrame | None = None, period: str = "", label: str = "What is this?"
) -> None:
    """Click-to-open explanation: simple, how it works, technical, then underlying records."""
    with st.popover(label):
        _explanation(key, data, period)


def _explanation(key: str, data: pd.DataFrame | None, period: str) -> None:
    e = EXPLANATIONS[key]
    st.markdown(f"**{e.title}**")
    st.markdown(e.what)
    if e.why:
        st.markdown(f"**Why it matters.** {e.why}")
    if e.how:
        st.markdown(f"**How it is calculated.** {e.how}")
    if e.interpret:
        st.markdown(f"**How to read it.** {e.interpret}")
    if period:
        st.caption(f"Reporting period: {period}")
    if e.technical:
        with st.expander("Technical details"):
            st.markdown(e.technical)
    if data is not None:
        with st.expander("Underlying records"):
            if data.empty:
                st.caption("No records yet.")
            else:
                st.dataframe(data, hide_index=True)


def card_label(label: str, value: str) -> str:
    """Two lines of popover label; ``$`` is escaped so it is not read as a formula."""
    safe = value.replace("$", "\\$")
    return f"{label}\n\n**{safe}**"


def kpi_card(
    label: str,
    value: str,
    key: str,
    *,
    data: pd.DataFrame | None = None,
    period: str = "",
) -> None:
    """The whole card is the button that opens its explanation."""
    slug = "".join(c if c.isalnum() else "_" for c in label)
    with st.container(key=f"kpi_{slug}"):
        with st.popover(card_label(label, value), width="stretch"):
            _explanation(key, data, period)


def search_rows(df: pd.DataFrame, text: str) -> pd.DataFrame:
    """Rows where any column contains ``text`` (case-insensitive, literal)."""
    text = text.strip()
    if not text or df.empty:
        return df
    hit = df.astype(str).apply(lambda c: c.str.contains(text, case=False, regex=False))
    return df[hit.any(axis=1)]


def page_of(df: pd.DataFrame, page: int, size: int) -> tuple[pd.DataFrame, int]:
    """The requested 1-based page (clamped to the valid range) and the number of pages."""
    pages = max(1, -(-len(df) // size))
    page = min(max(page, 1), pages)
    return df.iloc[(page - 1) * size : page * size], pages


def data_table(
    df: pd.DataFrame, key: str, *, page_size: int = 25, column_config: dict | None = None
) -> None:
    """Searchable, paginated table. Column headers sort the visible page."""
    found = search_rows(df, st.text_input("Search", key=f"{key}_search"))
    if found.empty:
        st.info("No rows match the search.")
        return
    pages = page_of(found, 1, page_size)[1]
    number = 1
    if pages > 1:
        number = st.number_input("Page", 1, pages, 1, key=f"{key}_page")
    shown, _ = page_of(found, int(number), page_size)
    st.dataframe(shown, hide_index=True, width="stretch", column_config=column_config)
    st.caption(f"{len(shown)} of {len(found)} rows - page {int(number)} of {pages}")


def _layout(fig: go.Figure, title: str, x_title: str, y_title: str) -> go.Figure:
    fig.update_layout(
        title={"text": title, "y": 0.98, "yanchor": "top"},
        xaxis_title=x_title,
        yaxis_title=y_title,
        margin={"l": 10, "r": 10, "t": 95, "b": 10},
        legend={"orientation": "h", "y": -0.25},
        colorway=styles.SERIES,
    )
    return fig


RANGE_BUTTONS = {
    "buttons": [
        {"count": 7, "label": "7 days", "step": "day", "stepmode": "backward"},
        {"count": 1, "label": "1 month", "step": "month", "stepmode": "backward"},
        {"step": "all", "label": "All"},
    ]
}


def line_figure(
    df: pd.DataFrame, x: str, series: dict[str, str], *, title: str, y_title: str
) -> go.Figure:
    """Time series with date-range buttons. ``series`` maps column name to legend label."""
    times = pd.to_datetime(df[x], utc=True).dt.tz_convert(ET)
    fig = go.Figure()
    for column, name in series.items():
        fig.add_scatter(x=times, y=df[column], name=name, mode="lines+markers")
    fig.update_xaxes(rangeselector=RANGE_BUTTONS)
    fig.update_yaxes(tickprefix="$", tickformat=",.2f")
    fig.update_layout(hovermode="x unified", showlegend=True)
    return _layout(fig, title, "Time (US Eastern)", y_title)


def bar_figure(values: pd.Series, *, title: str, x_title: str) -> go.Figure:
    """Horizontal bars, largest on top."""
    values = values.sort_values()
    fig = go.Figure(go.Bar(x=values.values, y=values.index, orientation="h"))
    return _layout(fig, title, x_title, "")


def time_bar_figure(values: pd.Series, *, title: str, y_title: str) -> go.Figure:
    """Bars over calendar periods (index = date strings) with date-range buttons."""
    fig = go.Figure(go.Bar(x=pd.to_datetime(values.index), y=values.to_numpy()))
    fig.update_xaxes(rangeselector=RANGE_BUTTONS)
    return _layout(fig, title, "Date", y_title)


def chart(fig: go.Figure, key: str, caption: str, *, clickable: bool = False) -> list[dict]:
    """Draw a chart. A ``clickable`` chart returns the points the viewer has selected."""
    if not clickable:
        st.plotly_chart(fig, key=key, width="stretch")
        st.caption(caption)
        return []
    event = st.plotly_chart(
        fig, key=key, width="stretch", on_select="rerun", selection_mode="points"
    )
    st.caption(f"{caption} Click a point or bar to see its records.")
    return list(event.selection.points) if event else []
