"""Shared visual style. Colour never carries meaning alone: every status also has a label."""

from __future__ import annotations

# Chart and status colours.
POSITIVE = "#2e8b57"
NEGATIVE = "#c0392b"
CAUTION = "#d4880f"
NEUTRAL = "#4a6fa5"
MUTED = "#8a8f98"
SERIES = [NEUTRAL, MUTED, CAUTION, POSITIVE]

CSS = """
<style>
.block-container { padding-top: 2.5rem; max-width: 1400px; }
[data-testid="stMetricValue"] { font-size: 1.9rem; font-variant-numeric: tabular-nums; }
[data-testid="stMetricLabel"] p { font-size: 0.95rem; }
button:focus-visible { outline: 3px solid #4a6fa5; outline-offset: 2px; }
[class*="st-key-kpi_"] button {
  justify-content: space-between; text-align: left; padding: 0.9rem 1rem; min-height: 6.5rem;
}
[class*="st-key-kpi_"] button p { font-size: 1rem; }
[class*="st-key-kpi_"] button strong { font-size: 1.9rem; font-variant-numeric: tabular-nums; }
</style>
"""
