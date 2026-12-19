"""Games & Trading Opportunities."""

from __future__ import annotations

from decimal import Decimal

import pandas as pd
import streamlit as st

from ncaabot.dashboard import actions, analytics, components, filters, queries, services
from ncaabot.dashboard.format import ET, money, to_et
from ncaabot.dashboard.views.common import do, order_detail, when
from ncaabot.db.models import PaperOrder
from ncaabot.paper import ledger
from ncaabot.trading.fees import UnknownFeeType, max_taker_fee_per_contract


def page_games() -> None:
    st.title("Games & Trading Opportunities")
    hours = st.sidebar.slider("Games starting within (hours)", 6, 96, 48, step=6, key="f_hours")
    approvals, games, compare = st.tabs(["Approvals", "Upcoming games", "Compare"])
    with services.session() as s:
        matchups = analytics.matchups(s, services.now(), hours)
    with approvals:
        approvals_section()
    with games:
        shown = filtered(matchups)
        games_section(shown)
    with compare:
        compare_section(shown)


def _ticket(r) -> None:
    """What approving would commit: price, quantity, fees and the most that can be lost."""
    with services.session() as s:
        terms = analytics.order_fee_terms(s, s.get(PaperOrder, r.id).game_id)
    cost = r.limit_price * r.contracts
    fee = None
    if terms:
        try:
            limit = Decimal(str(r.limit_price))
            fee = float(max_taker_fee_per_contract(Decimal("0.01"), limit, *terms)) * r.contracts
        except UnknownFeeType:
            pass
    worst = f"{money(cost)} plus fees" if fee is None else money(cost + fee)
    st.markdown(
        f"Contract `{r.ticker}`, side **YES**, up to {r.contracts:g} contracts. "
        f"Fees at most: **{money(fee)}**. Maximum possible loss: **{worst}**."
    )


def approvals_section() -> None:
    with services.session() as s:
        ctl = ledger.controls(s)
        pending = queries.orders(s, ["pending_approval", "approved"])
        cyc = queries.last_cycle(s)
        detail = cyc.detail if cyc else {}
        blocked = ctl.emergency_stop or ctl.halted or ctl.paused
    components.section("Recommendations awaiting approval", "paper")
    st.caption(
        "Approving queues the order. The engine re-checks it with fresh real market data "
        "and every risk rule, then simulates the fill. It may still reject it."
    )
    if pending.empty:
        st.info("Nothing awaiting approval.")
    for r in pending.itertuples():
        with st.container(border=True):
            st.markdown(
                f"**#{r.id} - {r.game}** - buy YES **{r.yes_team}** (`{r.ticker}`), "
                f"tip {when(r.tip)}"
            )
            c = st.columns(5)
            c[0].metric("Contracts", f"{r.contracts:g}")
            c[1].metric("Limit", f"${r.limit_price:.2f}")
            c[2].metric("p (trade)", f"{r.p_trade:.3f}" if r.p_trade is not None else "-")
            c[3].metric("EV / contract", f"${r.ev_per_contract:.3f}")
            c[4].metric("Expires", f"{pd.Timestamp(r.expires_at).tz_convert(ET):%H:%M} ET")
            _ticket(r)
            sure = False
            if r.status == "approved":
                st.success("Approved - waiting for the engine to re-check and simulate the fill.")
            else:
                sure = st.checkbox("I confirm this simulated order", key=f"ok{r.id}")
            b = st.columns([1, 1, 6])
            if r.status == "pending_approval" and b[0].button(
                "Approve", key=f"ap{r.id}", type="primary", disabled=blocked or not sure
            ):
                do(
                    lambda s, i=r.id: actions.approve(s, i, services.now()),
                    f"Order #{r.id} approved.",
                )
            if b[1].button("Reject", key=f"rj{r.id}"):
                do(lambda s, i=r.id: actions.reject(s, i), f"Order #{r.id} rejected.")
            with st.expander("Why"):
                order_detail(r.id)
    components.section("Last engine cycle", "paper")
    if not detail:
        st.info("The engine has not run yet. Start it with `ncaabot run --paper`.")
        return
    st.caption(
        f"{when(cyc.started_at)} - {detail.get('games_considered', 0)} games "
        f"considered, {len(detail.get('orders', []))} recommendation(s)"
    )
    skipped = detail.get("skipped") or {}
    if skipped:
        fig = components.bar_figure(
            pd.Series(skipped), title="Why games were not traded", x_title="Games"
        )
        components.chart(fig, "skips", "One game can fail several rules.")


def filtered(matchups: list[dict]) -> list[dict]:
    if not matchups:
        return []
    a, b = st.columns(2)
    status = a.multiselect("Status", sorted({m["status"] for m in matchups}), key="f_opp")
    market = b.selectbox("Market", ["All", "Available", "Unavailable"], key="f_market")
    f = filters.current()
    return [
        m
        for m in matchups
        if (f.sport == "All" or m["sport"] == f.sport)
        and f.team.lower() in m["game"].lower()
        and (not status or m["status"] in status)
        and (not f.start or f.start <= m["tip"].astimezone(ET).date() <= f.end)
        and (market == "All" or any(x["ticker"] for x in m["sides"]) == (market == "Available"))
    ]


def _sides_table(matchups: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "tip": m["tip"],
                "sport": m["sport"],
                "game": m["game"],
                "team": x["team"],
                "status": m["status"],
                "model_prob": x["model"],
                "market_implied_mid": x["mid"],
                "difference": x["difference"],
                "bid": x["bid"],
                "ask_executable": x["ask"],
                "size_at_ask": x["ask_size"],
                "ev_after_fee": x["ev"],
            }
            for m in matchups
            for x in m["sides"]
        ]
    )


def games_section(matchups: list[dict]) -> None:
    components.source_badge("model")
    components.source_badge("market")
    if not matchups:
        st.info("No upcoming games in this window match.")
        return
    components.data_table(to_et(_sides_table(matchups), ["tip"]), "games")
    st.caption(
        "Expected value here is a model-only estimate for one contract at the ask. The engine "
        "also applies its weighting, liquidity and risk rules; only its orders are "
        "opportunities. Trading volume is not shown."
    )
    labels = {f"{m['game']} - {m['tip'].astimezone(ET):%a %H:%M}": m for m in matchups}
    pick = st.selectbox("Open matchup details", list(labels))
    matchup_detail(labels[pick])


def matchup_detail(m: dict, key: str = "list") -> None:
    st.subheader(m["game"])
    kind = "conference game" if m["conference_game"] else "non-conference"
    neutral = ", neutral site" if m["neutral_site"] else ""
    st.caption(f"{m['sport']} - tip {when(m['tip'])} - {kind}{neutral}")
    st.markdown(f"**Status:** {m['status']}")
    for col, side in zip(st.columns(2), m["sides"], strict=True):
        with col.container(border=True):
            st.markdown(f"**{side['team']}**")
            p, ask = side["model"], side["ask"]
            st.metric("Model win probability", "Not available" if p is None else f"{p:.1%}")
            st.markdown(
                "No market quote."
                if ask is None
                else f"Bid {side['bid']}, ask {ask} (size {side['ask_size']}). Payout per "
                f"contract 1.00 if the team wins. Quote recorded {when(side['quote_at'])}."
            )
    home = m["sides"][0]
    if home["model"] is not None and home["mid"] is not None:
        st.info(
            f"The model estimates {home['team']} has a {home['model']:.0%} chance of winning. "
            f"The market price implies about {home['mid']:.0%}. The system only considers a "
            "trade if expected value after fees, liquidity and risk limits all pass."
        )
    if m["fails"]:
        st.markdown(f"**Why it does not qualify** (engine, {when(m['evaluated_at'])}):")
        st.markdown("\n".join(f"- {f}" for f in m["fails"]))
    st.caption(
        f"Model {m['model_version'] or 'none'}, predicted {when(m['predicted_at'])}. "
        "This model does not produce a predicted score or per-game factor contributions."
    )
    if m["order_id"]:
        with st.expander(f"Recorded order #{m['order_id']} ({m['order_status']})"):
            order_detail(m["order_id"])
    c = st.columns(3)
    for col, key, label in (
        (c[0], "model_probability", "Model probability?"),
        (c[1], "implied_probability", "Implied probability?"),
        (c[2], "expected_value", "Expected value?"),
    ):
        with col:
            components.explain(key, label=label)


def compare_section(matchups: list[dict]) -> None:
    table = _sides_table(matchups)
    if table.empty or table.difference.dropna().empty:
        st.info("Nothing to compare: needs both a prediction and a market quote.")
        return
    t = table.dropna(subset=["difference"])
    fig = components.bar_figure(
        pd.Series(t.difference.to_numpy(), index=t.team + " (" + t.game + ")"),
        title="Model probability minus market-implied probability",
        x_title="Probability difference",
    )
    points = components.chart(
        fig,
        "diff",
        "A probability difference is not a financial return: price, fees and risk limits decide "
        "whether it is worth anything. No sportsbook consensus source is connected.",
        clickable=True,
    )
    if points:
        picked = [m for m in matchups if f"({m['game']})" in str(points[0]["y"])]
        if picked:
            matchup_detail(picked[0], key="compare")
    components.explain("probability_difference")
    st.markdown(f"Cost of one contract is its ask, paying {money(1)} if the team wins.")
