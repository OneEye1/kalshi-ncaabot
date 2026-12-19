"""Model Performance: predictive skill, kept apart from trading results."""

from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from ncaabot.config import get_settings
from ncaabot.dashboard import analytics, components, filters, services
from ncaabot.dashboard.format import ET
from ncaabot.models.metrics import calibration_table, summary
from ncaabot.paper.config import load_config
from ncaabot.paper.live import MIN_GAMES_FOR_CONCLUSION, decision_points, forecast


def calibration_figure(table: pd.DataFrame, title: str) -> go.Figure:
    fig = go.Figure()
    fig.add_scatter(x=[0, 1], y=[0, 1], mode="lines", name="Perfect", line={"dash": "dot"})
    fig.add_scatter(
        x=table.p_mean,
        y=table.y_mean,
        mode="markers+text",
        text=[f"n={int(n)}" for n in table.n],
        textposition="top center",
        name="Model",
        marker={"size": 10},
    )
    fig.update_layout(
        title=title,
        xaxis_title="Predicted home win probability",
        yaxis_title="How often the home team won",
        xaxis_range=[0, 1],
        yaxis_range=[0, 1.08],
    )
    return fig


def _filtered(sport: str, d: pd.DataFrame) -> pd.DataFrame:
    d = filters.apply(d, filters.current(), time="start", teams=("home", "away"))
    c = st.columns(3)
    season = c[0].multiselect("Season", sorted(d.season.unique()), key=f"f_se{sport}")
    version = c[1].multiselect(
        "Model version", sorted(d.model_version.unique()), key=f"f_mv{sport}"
    )
    lo, hi = c[2].slider("Probability range", 0.0, 1.0, (0.0, 1.0), 0.05, key=f"f_pr{sport}")
    if season:
        d = d[d.season.isin(season)]
    if version:
        d = d[d.model_version.isin(version)]
    return d[d.p_home.between(lo, hi)]


def live_section(sport: str, results: pd.DataFrame) -> None:
    components.section("Predictions made before real games", "model")
    d = results[results.sport == sport]
    if not d.empty:
        d = _filtered(sport, d)
    if d.empty:
        st.info("No finished games with a pre-game prediction yet (for these filters).")
        return
    y, p = d.home_won.to_numpy(), d.p_home.to_numpy()
    x = summary(y, p)
    correct = int(((p >= 0.5) == (y == 1)).sum())
    c = st.columns(4)
    c[0].metric("Games evaluated", x["n"])
    c[1].metric("Accuracy", f"{x['accuracy']:.1%}", f"{correct} correct", delta_color="off")
    c[2].metric("Brier score", f"{x['brier']:.4f}")
    c[3].metric("Log loss", f"{x['log_loss']:.4f}")
    st.caption(
        f"Baselines on the same games: always pick home {y.mean():.1%} accuracy; always say 50% "
        "Brier 0.2500, log loss 0.6931."
    )
    components.chart(
        calibration_figure(calibration_table(y, p), "Calibration (live predictions)"),
        f"cal_live_{sport}",
        "When the model says 70%, how often does that team win? Small groups are unreliable.",
    )
    d = d.sort_values("start")
    so_far = ((d.p_home >= 0.5) == (d.home_won == 1)).expanding().mean() * 100
    times = pd.to_datetime(d.start, utc=True).dt.tz_convert(ET)
    fig = go.Figure(go.Scatter(x=times, y=so_far, mode="lines+markers"))
    fig.update_xaxes(rangeselector=components.RANGE_BUTTONS)
    fig.update_layout(title="Accuracy so far (running)", yaxis_title="Accuracy (%)")
    components.chart(fig, f"acc_{sport}", "Share of winners picked, in date order.")


def market_section(sport: str) -> None:
    """Model and Kalshi price scored on the same games, from the engine's shadow log."""
    components.section("Live: model compared with the market price", "market")
    with services.session() as s:
        dp, _ = decision_points(s.get_bind(), load_config())
    d = dp[dp.sport == sport] if len(dp) else dp
    f = forecast(d) if len(d) else {"n": 0}
    if "model" not in f:
        st.info("Not enough settled games with a market price yet.")
        return
    st.dataframe(pd.DataFrame({"model": f["model"], "Kalshi price": f["market"]}).T)
    if f["n"] < MIN_GAMES_FOR_CONCLUSION:
        st.warning(f"Only {f['n']} games: too few to conclude anything.")


def backtest_section(sport: str, manifest: dict) -> None:
    components.section("Test on seasons the model never saw", "backtest")
    report = manifest.get("report", {})
    test = report.get("test", {})
    if not test:
        st.info("This model's manifest has no test results.")
        return
    st.dataframe(pd.DataFrame(test).T, width="stretch")
    st.caption("`elo_logit` is the simple rating baseline. Lower Brier and log loss are better.")
    by_season = pd.DataFrame(report.get("test_by_season", {})).T
    if not by_season.empty:
        st.markdown("**By test season**")
        st.dataframe(by_season, width="stretch")
    cal = pd.DataFrame(report.get("test_calibration", []))
    if not cal.empty:
        components.chart(
            calibration_figure(cal, "Calibration (test seasons)"),
            f"cal_test_{sport}",
            "Number beside each point: games in that probability band.",
        )
    k = (report.get("kalshi") or {}).get("all", {}).get("selected")
    if k:
        st.markdown(f"**Against the Kalshi price** - {k['n_games']:,} games")
        rows = pd.DataFrame({"model": k["model"], "Kalshi mid": k["market_mid"]}).T
        st.dataframe(rows[["log_loss", "brier", "accuracy"]], width="stretch")
        diff = k.get("model_minus_market_logloss") or {}
        if diff:
            st.caption(
                f"Model minus market log loss: {diff.get('mean', float('nan')):+.4f} (95% CI "
                f"{diff.get('lo', float('nan')):+.4f} to {diff.get('hi', float('nan')):+.4f}); "
                "positive = market better."
            )


def page_model_performance() -> None:
    st.title("Model Performance")
    st.markdown(
        "Is the model good at predicting games? That is **not** the same as making money. "
        "Men's and women's models are reported separately."
    )
    keys = ["prediction_accuracy", "brier_score", "log_loss", "calibration"]
    for col, key in zip(st.columns(4), keys, strict=True):
        with col:
            components.explain(key, label=key.replace("_", " ").capitalize())
    with services.session() as s:
        results = analytics.prediction_results(s)
    manifests = analytics.manifests(get_settings().data_dir / "models")
    tabs = st.tabs(list(analytics.SPORTS.values()))
    chosen = filters.current().sport
    for tab, (sport, name) in zip(tabs, analytics.SPORTS.items(), strict=True):
        with tab:
            if chosen not in ("All", name):
                st.info(f"Hidden by the sport filter ({chosen}).")
                continue
            m = manifests.get(sport)
            if m:
                st.markdown(f"**{name} model:** `{m.get('model')}` ({m['version']})")
            else:
                st.info("No registered model.")
            live_section(sport, results)
            market_section(sport)
            if m:
                backtest_section(sport, m)
