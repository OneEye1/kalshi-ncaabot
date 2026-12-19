"""Research & Technical Details."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from ncaabot.config import get_settings
from ncaabot.dashboard import analytics, components, queries, services

NOT_USED = [
    "Player availability and injuries (no reliable source)",
    "Roster, lineup and coaching changes",
    "Travel distance",
]


def _model(sport: str, m: dict) -> None:
    report, fit = m.get("report", {}), m.get("fit", {})
    st.markdown(
        f"**Type:** `{m.get('model')}` - **version:** {m['version']} - "
        f"**code commit:** `{m.get('git_commit', '?')}`"
    )
    seasons = fit.get("fit_seasons") or []
    fitted = f"Final model fitted on seasons {min(seasons)}-{max(seasons)}. " if seasons else ""
    st.markdown(
        f"{fitted}Games fitted: {fit.get('n_fit', '?')}. Test seasons, never fitted on: "
        f"{', '.join(report.get('test_by_season', {}))}. Games per split: {report.get('n')}."
    )
    st.markdown(f"**Selection rule:** {report.get('selection_rule', 'not recorded')}")
    st.markdown("**Inputs used by this model**")
    st.code(", ".join(m.get("features", [])), wrap_lines=True)
    imp = report.get(f"importance_valid_{m.get('model')}") or report.get(
        "importance_valid_full_logit"
    )
    if imp:
        fig = components.bar_figure(
            pd.DataFrame(imp).set_index("group").delta_log_loss,
            title="Feature-group importance (validation)",
            x_title="Increase in log loss when scrambled",
        )
        components.chart(fig, f"imp_{sport}", "What the model relies on. Not proof of cause.")
    with st.expander("Rating parameters"):
        st.json(m.get("params", {}))
    with st.expander("Validation results for every candidate (not test results)"):
        st.dataframe(pd.DataFrame(report.get("valid", {})).T, width="stretch")
    with st.expander("Model update history"):
        st.markdown("\n".join(f"- {v}" for v in m["history"]))


def _replays() -> None:
    components.section("Replays of the paper rules", "backtest")
    reps = queries.saved_replays(get_settings().data_dir / "backtests")
    if not reps:
        st.info("No saved replays. Run `ncaabot paper backtest both --weight 1.0 --save`.")
        return
    rows = [
        {
            "file": r["file"],
            "sport": r["sport"],
            "model": r["model"],
            **{k: v for k, v in r["summary"].items() if k != "limitations"},
        }
        for r in reps
    ]
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    st.caption("Limitations: " + "; ".join(reps[0]["summary"].get("limitations", [])))


def page_research() -> None:
    st.title("Research & Technical Details")
    models, data, replays = st.tabs(["Models", "Data quality", "Replays"])
    manifests = analytics.manifests(get_settings().data_dir / "models")
    with models:
        if not manifests:
            st.info("No registered models.")
        for sport, m in manifests.items():
            st.subheader(analytics.SPORTS[sport])
            _model(sport, m)
        st.markdown("**Not used by the current models**")
        st.markdown("\n".join(f"- {x}" for x in NOT_USED))
        st.caption(
            "Per-game feature contributions, input distributions, missing-value statistics and "
            "drift monitoring are not recorded yet, so they are not shown."
        )
        a, b = st.columns(2)
        with a:
            components.explain("feature_importance", label="Feature importance?")
        with b:
            components.explain("out_of_sample", label="Out-of-sample testing?")
    with data:
        st.markdown("Sources: ESPN (schedules and results) and Kalshi public market data.")
        with services.session() as s:
            coverage = analytics.data_coverage(s)
            fresh = queries.market_data_freshness(s)
            jobs = queries.job_status(s)
        if coverage.empty:
            st.info("No games stored.")
        else:
            components.data_table(coverage, "coverage")
        st.markdown("**Last updates**")
        st.json({k: str(v) for k, v in fresh.items()})
        st.dataframe(jobs, hide_index=True)
    with replays:
        _replays()
