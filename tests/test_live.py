"""Phase 8: shadow log of every evaluation and the live model-vs-Kalshi report (offline)."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import select

from ncaabot.db.models import Game as GameRow
from ncaabot.db.models import (
    KalshiEvent,
    KalshiMarket,
    MarketGameLink,
    MarketSnapshot,
    PaperOrder,
    ShadowEvaluation,
)
from ncaabot.db.session import session_scope
from ncaabot.paper import live
from ncaabot.paper.config import TradingConfig
from ncaabot.paper.engine import PaperEngine, record_shadow
from paper_fixtures import AWAY_T, FEE, HOME_T, D, S, _set_mode, cfg_for_tests


def _engine_at(engine, kalshi, make_client, clock, **kw) -> PaperEngine:
    cfg = replace(cfg_for_tests(), **kw)
    return PaperEngine(engine, make_client(kalshi), cfg, clock=clock, sleep=lambda _: None)


def _shadows(engine) -> list[ShadowEvaluation]:
    with session_scope(engine) as s:
        rows = list(s.scalars(select(ShadowEvaluation).order_by(ShadowEvaluation.id)))
        s.expunge_all()
    return rows


def test_shadow_logged_when_model_weight_zero(engine, kalshi, make_client, now) -> None:
    t = [now]
    pe = _engine_at(
        engine, kalshi, make_client, lambda: t[0], model_weight={"mbb": 0.0, "wbb": 0.0}
    )
    pe.cycle()
    (x,) = _shadows(engine)
    assert (x.home_ticker, x.away_ticker) == (HOME_T, AWAY_T)
    assert (x.home_bid, x.home_ask, x.home_ask_size) == (D("0.55"), D("0.57"), D(40))
    assert (x.away_bid, x.away_ask) == (D("0.42"), D("0.56"))
    assert x.p_home == pytest.approx(0.70) and x.model_weight == 0.0
    assert "ev_below_min" in x.fails and x.order_id is None
    with session_scope(engine) as s:
        assert s.scalar(select(PaperOrder.id)) is None

    t[0] += timedelta(seconds=1)  # (the fake exchange stamps books with real time)
    pe.cycle()  # same inputs again
    assert len(_shadows(engine)) == 1  # nothing changed: not logged again
    kalshi.books[HOME_T] = ([["0.55", "100"]], [["0.42", "40"]])
    t[0] += timedelta(seconds=1)
    pe.cycle()
    assert len(_shadows(engine)) == 2 and _shadows(engine)[-1].home_ask == D("0.58")


def test_shadow_heartbeat_and_tip_change(engine, now) -> None:
    side = {"bid": "0.55", "ask": "0.57", "ask_size": "40", "snapshot_id": None}
    d = {
        "sides": {"home": {"ticker": HOME_T, **side}, "away": {"ticker": AWAY_T, **side}},
        "prediction_id": None,
        "model_version": "m",
        "p_home": 0.7,
        "fee": {"type": FEE[0], "multiplier": "1"},
        "model_weight": 0.0,
    }
    with session_scope(engine) as s:
        g = s.get(GameRow, "mbb:1")
        assert record_shadow(s, g, d, ["x"], now) is not None
        assert record_shadow(s, g, d, ["x"], now + timedelta(minutes=59)) is None
        assert record_shadow(s, g, d, ["x"], now + timedelta(minutes=61)) is not None  # hourly
        g.start_time += timedelta(minutes=30)  # ESPN moved the tip
        assert record_shadow(s, g, d, ["x"], now + timedelta(minutes=62)) is not None


def test_shadow_links_the_order_and_keeps_logging_held_games(
    engine, kalshi, make_client, now
) -> None:
    t = [now]
    _set_mode(engine, "auto")
    pe = _engine_at(engine, kalshi, make_client, lambda: t[0])
    pe.cycle()
    first = _shadows(engine)[0]
    with session_scope(engine) as s:
        o = s.scalars(select(PaperOrder)).one()
        assert first.order_id == o.id and first.fails == []
    t[0] = now + timedelta(seconds=1)
    pe.cycle()
    rows = _shadows(engine)
    assert len(rows) == 2 and "one_position_per_game" in rows[-1].fails
    with session_scope(engine) as s:
        assert len(list(s.scalars(select(PaperOrder)))) == 1


# ----------------------------------------------------------------------------- report
def _game(s, gid, tip, home_result, away_result):
    ev = f"{S}-{gid.upper().replace(':', '')}"
    s.add(
        GameRow(
            id=gid,
            espn_game_id=gid[4:],
            sport="mbb",
            season=2027,
            season_type=2,
            start_time=tip,
            status="final",
            home_team_id=1,
            away_team_id=2,
            source="test",
        )
    )
    s.add(KalshiEvent(event_ticker=ev, series_ticker=S))
    s.flush()
    out = []
    for side, team, res in (("H", 1, home_result), ("A", 2, away_result)):
        t = f"{ev}-{side}"
        s.add(
            KalshiMarket(ticker=t, event_ticker=ev, series_ticker=S, status="finalized", result=res)
        )
        s.flush()
        s.add(MarketGameLink(ticker=t, status="mapped", game_id=gid, yes_team_id=team))
        out.append(t)
    s.flush()
    return out


def _row(gid, ht, at, when, tip, p_home, home, away):
    return ShadowEvaluation(
        game_id=gid,
        sport="mbb",
        evaluated_at=when,
        tip=tip,
        p_home=p_home,
        home_ticker=ht,
        home_bid=D(home[0]),
        home_ask=D(home[1]),
        home_ask_size=D(50),
        away_ticker=at,
        away_bid=D(away[0]),
        away_ask=D(away[1]),
        away_ask_size=D(50),
        fee_type=FEE[0],
        fee_multiplier=FEE[1],
        model_weight=0.0,
        fails=["ev_below_min"],
    )


def test_live_report_scores_decision_points(engine, now) -> None:
    tip = now - timedelta(hours=5)
    with session_scope(engine) as s:
        g1 = _game(s, "mbb:11", tip, "yes", "no")  # home wins
        g2 = _game(s, "mbb:12", tip, "no", "yes")  # away wins
        g3 = _game(s, "mbb:13", tip, "yes", "yes")  # inconsistent: excluded
        g4 = _game(s, "mbb:14", tip, None, None)  # not settled yet
        s.add_all(
            [
                # game 1: only the last row before the 15-minute cutoff counts
                _row(
                    "mbb:11",
                    *g1,
                    tip - timedelta(minutes=60),
                    tip,
                    0.70,
                    ("0.48", "0.50"),
                    ("0.48", "0.52"),
                ),
                _row(
                    "mbb:11",
                    *g1,
                    tip - timedelta(minutes=20),
                    tip,
                    0.70,
                    ("0.55", "0.57"),
                    ("0.42", "0.44"),
                ),
                _row(
                    "mbb:11",
                    *g1,
                    tip - timedelta(minutes=10),
                    tip,
                    0.70,
                    ("0.88", "0.90"),
                    ("0.08", "0.10"),
                ),
                _row(
                    "mbb:12",
                    *g2,
                    tip - timedelta(minutes=30),
                    tip,
                    0.38,
                    ("0.45", "0.47"),
                    ("0.51", "0.53"),
                ),
                _row(
                    "mbb:13",
                    *g3,
                    tip - timedelta(minutes=30),
                    tip,
                    0.50,
                    ("0.45", "0.47"),
                    ("0.51", "0.53"),
                ),
                _row(
                    "mbb:14",
                    *g4,
                    tip - timedelta(minutes=30),
                    tip,
                    0.50,
                    ("0.45", "0.47"),
                    ("0.51", "0.53"),
                ),
            ]
        )
        # closing book of game 1's home market, 5 minutes before tip: mid 0.61
        s.add(
            MarketSnapshot(
                ticker=g1[0],
                captured_at=tip - timedelta(minutes=5),
                source="orderbook",
                orderbook={"yes_bids": [["0.60", "9"]], "no_bids": [["0.38", "9"]]},
            )
        )
        s.add(
            MarketSnapshot(
                ticker=g1[0],
                captured_at=tip + timedelta(minutes=5),
                source="orderbook",
                orderbook={"yes_bids": [["0.95", "9"]], "no_bids": [["0.03", "9"]]},
            )
        )

    r = live.report(engine, TradingConfig(), now)
    assert r["counts"] == {
        "games_evaluated": 4,
        "with_decision_point": 4,
        "awaiting_result": 1,
        "inconsistent_result": 1,
        "scored": 2,
    }
    m = r["sports"]["mbb"]
    assert m["games"] == 2 and m["forecast"]["n"] == 2
    assert r["sports"]["wbb"]["games"] == 0
    by = {row["min_ev"]: row for row in m["shadow"]}
    # game 1: home at 0.57 + fee 0.02, p 0.70 -> EV 0.11, wins: +0.41, CLV 0.61-0.57 = +4c
    # game 2: away at 0.53 + fee 0.02, p 0.62 -> EV 0.07, wins: +0.45, no closing book
    assert by[0.05]["trades"] == 2 and by[0.05]["mean_pnl"] == pytest.approx(0.43)
    assert by[0.08]["trades"] == 1 and by[0.08]["mean_pnl"] == pytest.approx(0.41)
    assert by[0.08]["mean_ev_predicted"] == pytest.approx(0.11)
    assert by[0.0]["mean_clv_c"] == pytest.approx(4.0) and by[0.0]["clv_n"] == 1
    md = live.render(r)
    assert "too few to conclude" in md and "Nothing here was sent to any exchange" in md


def test_live_report_empty(engine, now) -> None:
    assert "No shadow evaluations yet" in live.render(live.report(engine, TradingConfig(), now))
