"""Filters shared by every section. Widget keys start with ``f_`` so one button resets all.

Account totals (cards, ledger value, risk limits) are never filtered: a filtered balance
would be a number that does not exist. Lists and analysis are filtered.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

import pandas as pd
import streamlit as st

from ncaabot.dashboard.analytics import SPORTS
from ncaabot.dashboard.format import ET


@dataclass(frozen=True)
class Filters:
    sport: str = "All"
    team: str = ""
    start: date | None = None
    end: date | None = None

    def describe(self) -> list[str]:
        out = []
        if self.sport != "All":
            out.append(f"sport: {self.sport}")
        if self.team:
            out.append(f"team contains '{self.team}'")
        if self.start and self.end:
            out.append(f"dates: {self.start} to {self.end}")
        return out


def current() -> Filters:
    dates = st.session_state.get("f_dates") or ()
    start, end = dates if len(dates) == 2 else (None, None)
    return Filters(
        st.session_state.get("f_sport", "All"),
        st.session_state.get("f_team", "").strip(),
        start,
        end,
    )


def apply(
    df: pd.DataFrame,
    f: Filters,
    *,
    time: str | None = None,
    sport: str | None = None,
    teams: tuple[str, ...] = (),
) -> pd.DataFrame:
    """Rows matching the filters. A filter is skipped if the table has no column for it."""
    if df.empty:
        return df
    keep = pd.Series(True, index=df.index)
    if sport and f.sport != "All":
        keep &= df[sport].map(lambda v: SPORTS.get(v, v)) == f.sport
    if teams and f.team:
        hit = pd.Series(False, index=df.index)
        for c in teams:
            hit |= df[c].astype(str).str.contains(f.team, case=False, regex=False)
        keep &= hit
    if time and f.start and f.end:
        day = pd.to_datetime(df[time], utc=True).dt.tz_convert(ET).dt.date
        keep &= day.map(lambda d: pd.notna(d) and f.start <= d <= f.end)
    return df[keep]


def reset() -> None:
    for key in [k for k in st.session_state if str(k).startswith("f_")]:
        del st.session_state[key]


def controls() -> None:
    """Sidebar widgets; call on every run so the choices survive page changes."""
    st.markdown("**Filters**")
    st.selectbox("Sport", ["All", *SPORTS.values()], key="f_sport")
    st.text_input("Team", key="f_team")
    st.date_input("Date range (ET)", value=(), key="f_dates")
    st.button("Reset filters", on_click=reset, width="stretch")
