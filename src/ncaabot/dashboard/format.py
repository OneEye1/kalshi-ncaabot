"""Display formatting shared by every dashboard view. No data access, no Streamlit."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pandas as pd

ET = ZoneInfo("America/New_York")
NOT_AVAILABLE = "Not available"


def money(x: Decimal | float | None) -> str:
    if x is None:
        return NOT_AVAILABLE
    v = float(x)
    return f"-${-v:,.2f}" if round(v, 2) < 0 else f"${abs(v):,.2f}"


def pct(x: Decimal | float | None, signed: bool = False) -> str:
    if x is None:
        return NOT_AVAILABLE
    return f"{float(x):+.2%}" if signed else f"{float(x):.1%}"


def ago(t: datetime | None, now: datetime) -> str:
    if t is None:
        return "never"
    mins = int((now - t).total_seconds() // 60)
    if mins < 0:
        return f"in {-mins} min"
    return f"{mins} min ago" if mins < 120 else f"{mins // 60} h ago"


def fmt_time(t: datetime | None, now: datetime) -> str:
    if t is None:
        return "never"
    return f"{t.astimezone(ET):%a %m-%d %H:%M} ET ({ago(t, now)})"


def to_et(df: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    df = df.copy()
    for c in cols:
        if c in df.columns:
            df[c] = pd.to_datetime(df[c], utc=True).dt.tz_convert(ET).dt.strftime("%a %m-%d %H:%M")
    return df
