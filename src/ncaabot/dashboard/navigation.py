"""Page set-up, global header and routing."""

from __future__ import annotations

import logging

import streamlit as st

from ncaabot.dashboard import components, filters, services
from ncaabot.dashboard.views.games import page_games
from ncaabot.dashboard.views.glossary import page_glossary
from ncaabot.dashboard.views.history import page_history
from ncaabot.dashboard.views.models import page_model_performance
from ncaabot.dashboard.views.overview import page_overview
from ncaabot.dashboard.views.portfolio import page_portfolio
from ncaabot.dashboard.views.presentation import page_presentation
from ncaabot.dashboard.views.research import page_research
from ncaabot.dashboard.views.risk import page_risk
from ncaabot.paper.config import load_config

SECTIONS = [
    (page_overview, "Executive Overview", ":material/dashboard:"),
    (page_games, "Games & Opportunities", ":material/lightbulb:"),
    (page_portfolio, "Portfolio & Positions", ":material/account_balance:"),
    (page_model_performance, "Model Performance", ":material/monitoring:"),
    (page_history, "Trade History", ":material/history:"),
    (page_risk, "Risk & System Health", ":material/shield:"),
    (page_research, "Research & Technical", ":material/science:"),
    (page_glossary, "Glossary", ":material/menu_book:"),
]


def header() -> None:
    components.header(services.status(load_config()))
    active = filters.current().describe()
    if active and not st.session_state.get("presentation"):
        st.info(
            f"Active filters - {'; '.join(active)}. They apply to lists and analysis; "
            "account totals always cover the whole account."
        )


def sidebar() -> None:
    with st.sidebar:
        st.error(components.SIM_BANNER)
        st.toggle("Advisor Presentation Mode", key="presentation")
        if not st.session_state.get("presentation"):
            filters.controls()


def main() -> None:
    st.set_page_config(page_title="NCAA paper bot", page_icon=":basketball:", layout="wide")
    sidebar()
    if st.session_state.get("presentation"):
        pages = [st.Page(page_presentation, title="Presentation", default=True)]
    else:
        pages = [
            st.Page(fn, title=title, icon=icon, default=fn is page_overview)
            for fn, title, icon in SECTIONS
        ]
        components.PAGES.update(
            {fn.__name__: p for (fn, _, _), p in zip(SECTIONS, pages, strict=True)}
        )
    pg = st.navigation(pages)
    try:
        header()
        pg.run()
    except Exception as e:  # noqa: BLE001 - advisors see a plain message, details are logged
        logging.getLogger(__name__).exception("dashboard page failed")
        st.error("This page could not be shown. The data may be unavailable or incomplete.")
        with st.expander("Technical details"):
            st.code(repr(e))
