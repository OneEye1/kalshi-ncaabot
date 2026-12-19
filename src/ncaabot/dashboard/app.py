"""Streamlit entry point: ``ncaabot dashboard`` (or ``streamlit run`` this file).

Paper trading only: the dashboard never calls Kalshi or any other service.
"""

from ncaabot.dashboard.navigation import main

main()
