"""Advisor Presentation Mode: the same data, fewer controls, one topic at a time."""

from __future__ import annotations

import streamlit as st

from ncaabot.config import get_settings
from ncaabot.dashboard import analytics, components
from ncaabot.dashboard.format import ET, money, pct
from ncaabot.dashboard.views import overview

STEPS = [
    "What this system does",
    "The portfolio today",
    "How opportunities are found",
    "How good the predictions are",
    "How the trades have done",
    "How risk is managed",
    "What still needs testing",
]

CSS = """
<style>
html { font-size: 120%; }
[data-testid="stMetricValue"] { font-size: 2.6rem; }
</style>
"""


def _move(by: int) -> None:
    st.session_state.step = min(max(st.session_state.get("step", 0) + by, 0), len(STEPS) - 1)


def _predictions(view: dict) -> None:
    components.source_badge("backtest")
    manifests = analytics.manifests(get_settings().data_dir / "models")
    if not manifests:
        st.info("No model results available.")
    for sport, m in manifests.items():
        test = m.get("report", {}).get("test", {}).get(m.get("model"))
        if not test:
            continue
        st.subheader(analytics.SPORTS[sport])
        x, y = st.columns(2)
        x.metric("Winners picked correctly", pct(test["accuracy"]))
        y.metric("Games tested", f"{test['n']:,}")
        k = (m["report"].get("kalshi") or {}).get("all", {}).get("selected")
        if k:
            st.markdown(
                f"On {k['n_games']:,} games with market prices: model log loss "
                f"{k['model']['log_loss']}, market {k['market_mid']['log_loss']} "
                "(lower is better)."
            )
    st.warning("The project's testing so far found no edge over the market price.")
    components.explain("log_loss", label="What is log loss?")
    st.caption(f"Live predictions scored so far: {len(view['results'])}")


def page_presentation() -> None:
    st.html(CSS)
    step = st.session_state.get("step", 0)
    a, b, c = st.columns([1, 4, 1])
    a.button("Back", on_click=_move, args=(-1,), disabled=step == 0, width="stretch")
    c.button("Next", on_click=_move, args=(1,), disabled=step == len(STEPS) - 1, width="stretch")
    b.progress((step + 1) / len(STEPS), text=f"{step + 1} of {len(STEPS)}")
    st.title(STEPS[step])
    view = overview.headline()
    stats = view["stats"]
    if step == 0:
        st.markdown(
            "A statistical model estimates who will win NCAA Division I basketball games. Those "
            "estimates are compared with prices on Kalshi. Every trade is **simulated**: no real "
            "money is used and no order is ever sent to an exchange."
        )
        components.explain("model_probability", label="What is a model probability?")
    elif step == 1:
        components.source_badge("paper")
        overview.cards(view)
        overview.portfolio_charts(view, "present")
    elif step == 2:
        st.markdown(
            "1. The model estimates each team's chance of winning.\n"
            "2. The market price suggests the market's own estimate.\n"
            "3. Expected value after fees is calculated at the price you would actually pay.\n"
            "4. A trade needs enough value, enough liquidity and to pass every risk limit."
        )
        components.explain("expected_value", label="What is expected value?")
        components.explain("probability_difference", label="Why can the model and Kalshi differ?")
    elif step == 3:
        _predictions(view)
    elif step == 4:
        components.source_badge("paper")
        x, y, z = st.columns(3)
        x.metric("Simulated trades", stats["trades"])
        y.metric("Profitable / finished", f"{stats['profitable']} / {stats['settled']}")
        z.metric("Settled profit / loss", money(stats["pnl"]))
        overview.summary_text(view)
    elif step == 5:
        st.markdown(
            "The engine limits the size of each trade and the total at risk, keeps cash in "
            "reserve, and stops after a large daily loss or drawdown. There is an emergency "
            "stop button."
        )
        st.metric("Money currently at risk (simulated)", money(view["summary"]["invested"]))
        components.explain("fractional_kelly", label="How are trades sized?")
        components.explain("max_drawdown", label="What is maximum drawdown?")
    else:
        st.markdown(
            f"- **Evidence is thin:** {len(view['results'])} live predictions scored, "
            f"{stats['settled']} trades settled.\n"
            "- Past tests did not show the model beating the market price.\n"
            "- Fills are simulated; real trading could be worse.\n"
            "- Injuries and lineup changes are not included."
        )
    st.caption(f"Data read {view['as_of'].astimezone(ET):%Y-%m-%d %H:%M} ET. Simulated ledger.")
