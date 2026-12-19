"""Pieces used by more than one view."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from ncaabot.dashboard import actions, queries, services
from ncaabot.dashboard.format import fmt_time, money
from ncaabot.db.models import Game


def when(t) -> str:
    return fmt_time(t, services.now())


def do(fn, ok: str) -> None:
    """Run one ``actions`` call, then redraw so the page shows the engine's real state."""
    try:
        with services.session() as s:
            fn(s)
        st.toast(ok)
    except actions.ActionError as e:
        st.error(str(e))
        return
    st.rerun()


def order_detail(order_id: int) -> None:
    """The decision as it was recorded at the time; never rebuilt from current output."""
    with services.session() as s:
        d = queries.order_detail(s, order_id)
        if d is None:
            st.warning("No such order.")
            return
        o = d["order"]
        game = s.get(Game, o.game_id)
        if game is not None and game.status == "final" and game.home_score is not None:
            st.markdown(f"**Final score:** home {game.home_score}, away {game.away_score}")
        st.markdown(
            f"**Status:** {o.status} - {o.reason or ''}  \n"
            f"**Model:** `{o.model_version}` - p_model {o.p_model} - p_trade {o.p_trade}  \n"
            f"**Created:** {when(o.created_at)}"
        )
        pred = d["prediction"]
        if pred is not None:
            st.caption(
                f"Model estimate (P home win {pred.p_home:.3f}) made {when(pred.created_at)}"
                f" on data up to {when(pred.data_as_of)}"
            )
        st.markdown("**Decision rationale** (as recorded)")
        st.json(o.decision, expanded=False)
        for sid, snap in d["snapshots"].items():
            st.markdown(f"**Real order book used** - snapshot #{sid}, {when(snap.captured_at)}")
            st.dataframe(queries.book_table(snap), hide_index=True, height=200)
        if d["fills"]:
            st.markdown("**Simulated fills**")
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "filled_at": f.filled_at,
                            "contracts": float(f.contracts),
                            "cost": float(f.cost),
                            "fee": float(f.fee),
                            "levels": f.detail.get("levels"),
                        }
                        for f in d["fills"]
                    ]
                ),
                hide_index=True,
            )
        if d["ledger_entries"]:
            st.markdown("**Ledger entries**")
            st.dataframe(
                pd.DataFrame(
                    [
                        {"ts": e.ts, "kind": e.kind, "amount": float(e.amount), "note": e.note}
                        for e in d["ledger_entries"]
                    ]
                ),
                hide_index=True,
            )
        if d["settlement"] is not None:
            x = d["settlement"]
            st.markdown(
                f"**Settled** {when(x.settled_at)}: Kalshi result `{x.result}`, "
                f"payout {money(x.payout)} on cost {money(x.cost_basis)}"
            )
