"""Phase 4: ratings, features, metrics, fees, model selection and the Kalshi edge table.

The most important property is *no look-ahead*: changing results on or after a date must
not change any pre-game rating or feature for games on or before that date.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from ncaabot.backtest.kalshi import edge_table
from ncaabot.features.boxstats import BOX_FEATURES, recent_form, season_to_date
from ncaabot.features.build import FEATURES, build_features
from ncaabot.features.efficiency import EffParams, run_efficiency
from ncaabot.features.elo import EloParams, expected, run_elo
from ncaabot.models.dataset import possessions, split_of
from ncaabot.models.metrics import bootstrap_diff, brier, ece, log_loss
from ncaabot.models.train import FittedModel, MeanEnsemble, _logit, model_rows
from ncaabot.models.tuning import fit_logistic_scale
from ncaabot.sports import Sport
from ncaabot.trading.fees import UnknownFeeType, taker_fee, taker_fee_per_contract


def synthetic_league(seasons=(2019, 2020, 2021), n_teams=24, days=70, per_day=8, seed=1):
    """Games with known team strengths. Box scores are internally consistent."""
    rng = np.random.default_rng(seed)
    off = rng.normal(0, 6, n_teams)
    dfn = rng.normal(0, 6, n_teams)  # points allowed above average (higher = worse)
    rows = []
    gid = 0
    for season in seasons:
        start = date(season - 1, 11, 5)
        for d in range(days):
            day = start + timedelta(days=d)
            teams = rng.permutation(n_teams)[: 2 * per_day]
            for k in range(per_day):
                h, a = int(teams[2 * k]), int(teams[2 * k + 1])
                poss = 68 + rng.normal(0, 3)
                pph = 100 + off[h] + dfn[a] + 1.5 + rng.normal(0, 9)
                ppa = 100 + off[a] + dfn[h] - 1.5 + rng.normal(0, 9)
                hp, ap = int(round(pph * poss / 100)), int(round(ppa * poss / 100))
                if hp == ap:
                    hp += 1
                rows.append(
                    {
                        "game_id": f"mbb:{gid}",
                        "season": season,
                        "season_type": 2,
                        "start_time": pd.Timestamp(
                            datetime(day.year, day.month, day.day, 23, tzinfo=UTC)
                        ),
                        "date": day,
                        "neutral_site": bool(rng.random() < 0.1),
                        "conference_game": bool(rng.random() < 0.5),
                        "home_id": h,
                        "away_id": a,
                        "home_score": hp,
                        "away_score": ap,
                        "status": "final",
                        "hp": hp,
                        "ap": ap,
                        "poss": poss,
                    }
                )
                gid += 1
    g = pd.DataFrame(rows)
    for side, pts in (("h", g.hp), ("a", g.ap)):
        fta = np.full(len(g), 20.0)
        ftm = np.full(len(g), 14.0)
        fg3m = np.full(len(g), 7.0)
        fgm = np.floor((pts - ftm - fg3m) / 2)
        ftm = pts - 2 * fgm - fg3m  # exact points identity
        orb, tov = np.full(len(g), 10.0), np.full(len(g), 12.0)
        fga = g.poss + orb - tov - 0.475 * fta
        g[f"{side}_points"] = pts.astype(float)
        g[f"{side}_fgm"], g[f"{side}_fga"] = fgm, fga
        g[f"{side}_fg3m"], g[f"{side}_fg3a"] = fg3m, np.full(len(g), 21.0)
        g[f"{side}_ftm"], g[f"{side}_fta"] = ftm, fta
        g[f"{side}_orb"], g[f"{side}_drb"], g[f"{side}_tov"] = orb, np.full(len(g), 25.0), tov
        g[f"{side}_poss"] = possessions(fga, orb, tov, fta)
    g["final"] = True
    g["home_d1"] = True
    g["away_d1"] = True
    g["home_win"] = (g.home_score > g.away_score).astype(float)
    g["margin"] = g.home_score - g.away_score
    g["split"] = ["train" if s < 2021 else "valid" for s in g.season]
    g = g.drop(columns=["hp", "ap", "poss"]).sort_values(["start_time", "game_id"])
    return g.reset_index(drop=True), off, dfn


def perturb_from(g: pd.DataFrame, d) -> pd.DataFrame:
    """Flip results and inflate box stats for every game on or after date ``d``."""
    g2 = g.copy()
    sel = g2.date >= d
    g2.loc[sel, ["home_score", "away_score"]] = g2.loc[sel, ["away_score", "home_score"]].values
    g2.loc[sel, "margin"] = -g2.loc[sel, "margin"]
    g2.loc[sel, "home_win"] = 1 - g2.loc[sel, "home_win"]
    for c in ("h_points", "a_points", "h_fgm", "a_fgm", "h_tov", "a_orb", "h_poss"):
        g2.loc[sel, c] = g2.loc[sel, c] * 1.25 + 3
    return g2


@pytest.fixture(scope="module")
def league():
    return synthetic_league()


def _cut(g):
    return sorted(g.date.unique())[100]  # a date in the middle of season 2


def assert_no_lookahead(fn, g, cols):
    d = _cut(g)
    a, b = fn(g), fn(perturb_from(g, d))
    on_or_before = (g.date <= d).to_numpy()
    after = ~on_or_before
    x, y = a.loc[on_or_before, cols].to_numpy(float), b.loc[on_or_before, cols].to_numpy(float)
    assert np.allclose(x, y, equal_nan=True), "features changed on/before the perturbed date"
    # sanity: the perturbation does change later features, so the test has teeth
    xa, ya = a.loc[after, cols].to_numpy(float), b.loc[after, cols].to_numpy(float)
    assert not np.allclose(xa, ya, equal_nan=True)


def test_elo_no_lookahead(league):
    g, *_ = league
    assert_no_lookahead(lambda x: run_elo(x, EloParams()), g, ["elo_h", "elo_a", "elo_p"])


def test_efficiency_no_lookahead(league):
    g, *_ = league
    assert_no_lookahead(
        lambda x: run_efficiency(x, EffParams(), 2019),
        g,
        ["eff_off_h", "eff_def_a", "eff_margin", "tempo_h"],
    )


def test_boxstats_no_lookahead(league):
    g, *_ = league
    assert_no_lookahead(season_to_date, g, BOX_FEATURES)


def test_form_no_lookahead(league):
    g, *_ = league
    pm = pd.Series(np.random.default_rng(0).normal(0, 4, len(g)), index=g.index)
    assert_no_lookahead(lambda x: recent_form(x, pm), g, ["form_h", "form_a"])


def test_full_feature_frame_no_lookahead(league):
    g, *_ = league
    assert_no_lookahead(lambda x: build_features(x, EloParams(), EffParams(), 2019), g, FEATURES)


def test_box_features_first_season_unavailable_and_first_date_empty(league):
    g, *_ = league
    b = season_to_date(g)
    assert b.loc[g.season == 2019, "ff_efg"].isna().all()
    assert b.loc[g.season == 2020, "ff_efg"].notna().all()
    first = g.groupby("season").date.transform("min") == g.date
    assert (b.loc[first, "h_n_box"] == 0).all() and (b.loc[first, "a_n_box"] == 0).all()


def test_efficiency_recovers_team_strength(league):
    g, off, dfn = league
    e = run_efficiency(g, EffParams(), 2019)
    last = g[g.season == 2021].index[-1]
    # ratings just before the last game day of the last season
    day = g.loc[last, "date"]
    rows = g.index[(g.date == day)]
    est_off, true_off = [], []
    for r in rows:
        est_off += [e.loc[r, "eff_off_h"], e.loc[r, "eff_off_a"]]
        true_off += [off[g.loc[r, "home_id"]], off[g.loc[r, "away_id"]]]
    assert np.corrcoef(est_off, true_off)[0, 1] > 0.8
    assert 0.0 < e.eff_hca.dropna().iloc[-1] < 3.5  # true per-side HCA is 1.5 pts/100


def test_elo_orders_teams_by_strength(league):
    g, off, dfn = league
    e = run_elo(g, EloParams(k=30))
    strength = off - dfn
    last = g.groupby("home_id").tail(1)
    r = e.loc[last.index, "elo_h"].to_numpy()
    assert np.corrcoef(r, strength[last.home_id.to_numpy()])[0, 1] > 0.7
    assert expected(0.0) == pytest.approx(0.5)
    assert expected(1e6) == pytest.approx(1.0)  # no overflow


def test_metrics():
    y = np.array([1, 0, 1, 0])
    p = np.array([0.8, 0.2, 0.6, 0.4])
    assert log_loss(y, p) == pytest.approx(-np.mean(np.log([0.8, 0.8, 0.6, 0.6])))
    assert brier(y, p) == pytest.approx(np.mean([0.04, 0.04, 0.16, 0.16]))
    assert ece(np.array([1, 0] * 50), np.full(100, 0.5)) == pytest.approx(0.0)
    rng = np.random.default_rng(0)
    yy = rng.integers(0, 2, 2000)
    good = np.where(yy == 1, 0.7, 0.3)
    d = bootstrap_diff(yy, good, np.full(2000, 0.5))
    assert d["hi"] < 0  # good forecasts have lower log loss, CI excludes 0


def test_logistic_scale_recovers_slope():
    rng = np.random.default_rng(0)
    x = rng.normal(0, 10, 20000)
    y = (rng.random(20000) < 1 / (1 + np.exp(-(0.3 + 0.15 * x)))).astype(float)
    a, b = fit_logistic_scale(x, y)
    assert a == pytest.approx(0.3, abs=0.05) and b == pytest.approx(0.15, abs=0.01)


def test_split_assignment():
    assert split_of(Sport.MBB, 2008) == "burnin"
    assert split_of(Sport.MBB, 2015) == "train"
    assert split_of(Sport.MBB, 2023) == "valid"
    assert split_of(Sport.MBB, 2026) == "test"
    assert split_of(Sport.WBB, 2027) == "live"


def test_fitted_model_fails_closed_on_missing_features(league):
    g, *_ = league
    f = build_features(g, EloParams(), EffParams(), 2019)
    rows = model_rows(f, 2020)
    assert rows.any() and not rows[f.season == 2019].any()
    est, cols = _logit(["elo_diff", "eff_margin", "neutral"])
    est.fit(f.loc[rows, cols].to_numpy(), f.loc[rows, "home_win"].to_numpy().astype(int))
    m = FittedModel("t", est, cols)
    p = m.predict(f)
    assert np.isnan(p[(f.season == 2019).to_numpy()]).all()  # eff unavailable -> no prob
    assert np.isfinite(p[rows.to_numpy()]).all()
    ens = MeanEnsemble([_logit(cols)[0], _logit(cols)[0]])
    ens.fit(f.loc[rows, cols].to_numpy(), f.loc[rows, "home_win"].to_numpy().astype(int))
    assert ens.predict_proba(f.loc[rows, cols].to_numpy()).shape[1] == 2


def test_taker_fee():
    q = "quadratic"
    assert taker_fee(Decimal("0.50"), Decimal(10), q, Decimal(1)) == Decimal("0.18")
    assert taker_fee(Decimal("0.50"), Decimal(1), q, Decimal(1)) == Decimal("0.02")
    assert taker_fee(Decimal("0.01"), Decimal(1), q, Decimal(1)) == Decimal("0.01")  # ceil
    assert taker_fee(Decimal("0.90"), Decimal(100), q, Decimal("0.5")) == Decimal("0.32")
    assert taker_fee_per_contract(Decimal("0.5"), Decimal(10), q, Decimal(1)) == Decimal("0.018")
    assert isinstance(taker_fee(Decimal("0.3"), Decimal(3), q, Decimal(1)), Decimal)
    with pytest.raises(UnknownFeeType):
        taker_fee(Decimal("0.5"), Decimal(1), "flat_rebate", Decimal(1))
    with pytest.raises(ValueError):
        taker_fee(Decimal("1.5"), Decimal(1), q, Decimal(1))


def test_edge_table_after_fees():
    q = pd.DataFrame(
        {
            "p_model": [0.70, 0.30, 0.52],
            "yes_ask_close": [0.60, 0.80, 0.53],
            "yes_bid_close": [0.58, 0.78, 0.51],
            "y": [1.0, 0.0, 1.0],
        }
    )
    q.attrs.update({"fee_type": "quadratic", "fee_multiplier": Decimal(1)})
    rows = {r["min_ev"]: r for r in edge_table(q, thresholds=(0.0, 0.05), contracts=10)}
    # game 1: YES at 0.60, fee ceil(0.07*10*.6*.4)=0.17 -> 0.017/contract, EV 0.083
    # game 2: NO at 1-0.78=0.22, fee ceil(0.07*10*.22*.78)=0.13 -> EV 0.70-0.22-0.013=0.467
    # game 3: YES EV = 0.52-0.53-fee < 0; NO EV = 0.48-0.49-fee < 0 -> no trade
    r0 = rows[0.0]
    assert r0["trades"] == 2
    expected_pnl = np.mean([1 - 0.60 - 0.017, 1 - 0.22 - 0.013])
    assert r0["mean_pnl_per_contract"] == pytest.approx(expected_pnl, abs=1e-4)
    assert rows[0.05]["trades"] == 2
