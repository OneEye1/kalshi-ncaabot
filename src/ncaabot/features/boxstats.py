"""Season-to-date box-score features (Four Factors, shooting) and recent form.

Everything is computed from games on *earlier dates* of the same season: per-team totals
are aggregated per date, cumulated, and shifted by one date before being joined back.
Rates are shrunk toward the previous season's league average with ``PRIOR_GAMES``
pseudo-games (so the first season of data has no box features). Only D1-vs-D1 games
with a box score contribute. Rates are not opponent-adjusted; opponent strength enters
through the efficiency ratings.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

PRIOR_GAMES = 4.0
FORM_HALFLIFE_GAMES = 4.0
STATS = ["fgm", "fga", "fg3m", "fg3a", "ftm", "fta", "orb", "drb", "tov", "poss", "points"]

BOX_FEATURES = [
    "ff_efg",
    "ff_tov",
    "ff_orb",
    "ff_ftr",
    "fg3_pct_diff",
    "ft_pct_diff",
    "fg3_rate_sum",
]


def _long(g: pd.DataFrame) -> pd.DataFrame:
    """One row per team per game, with the team's and the opponent's box stats."""
    parts = []
    for side, opp, tid in (("h", "a", "home_id"), ("a", "h", "away_id")):
        d = pd.DataFrame(
            {
                "row": g.index,
                "season": g.season.to_numpy(),
                "date": g.date.to_numpy(),
                "team": g[tid].to_numpy(),
                "side": side,
            }
        )
        for s in STATS:
            d[s] = g[f"{side}_{s}"].to_numpy()
            d[f"o_{s}"] = g[f"{opp}_{s}"].to_numpy()
        d["use"] = (
            (g.final & g.home_d1 & g.away_d1).to_numpy()
            & d[STATS].notna().all(axis=1).to_numpy()
            & d[[f"o_{s}" for s in STATS]].notna().all(axis=1).to_numpy()
        )
        parts.append(d)
    return pd.concat(parts, ignore_index=True)


def _rates(t: pd.DataFrame) -> pd.DataFrame:
    """Rates from (possibly cumulative) totals."""
    r = pd.DataFrame(index=t.index)
    r["off_efg"] = (t.fgm + 0.5 * t.fg3m) / t.fga
    r["def_efg"] = (t.o_fgm + 0.5 * t.o_fg3m) / t.o_fga
    r["off_tov"] = t.tov / t.poss
    r["def_tov"] = t.o_tov / t.o_poss
    r["off_orb"] = t.orb / (t.orb + t.o_drb)
    r["def_orb"] = t.o_orb / (t.o_orb + t.drb)
    r["off_ftr"] = t.ftm / t.fga
    r["def_ftr"] = t.o_ftm / t.o_fga
    r["fg3_pct"] = t.fg3m / t.fg3a
    r["ft_pct"] = t.ftm / t.fta
    r["fg3_rate"] = t.fg3a / t.fga
    return r


def season_to_date(g: pd.DataFrame) -> pd.DataFrame:
    """Per game: home (``h_*``) and away (``a_*``) pre-game rates and BOX_FEATURES."""
    lg = _long(g)
    cols = STATS + [f"o_{s}" for s in STATS]
    used = lg[lg.use]
    # league per-team-game averages by season -> prior for the *next* season
    season_avg = used.groupby("season")[cols].mean()
    # Prior = previous season's league average. The first season has no previous one,
    # so its features stay NaN (it is the burn-in season and never used for fitting).
    prior = season_avg.shift(1).reindex(sorted(lg.season.unique())).ffill()

    # Daily totals for every team-date (unused games contribute zeros), cumulated and
    # shifted one date so a game only sees earlier dates.
    z = lg[["team", "season", "date"]].copy()
    w = lg.use.to_numpy()
    for c in cols:
        z[c] = np.where(w, lg[c].to_numpy(), 0.0)
    z["n"] = w.astype(float)
    daily = z.groupby(["team", "season", "date"])[cols + ["n"]].sum().sort_index()
    pre = daily.groupby(level=["team", "season"]).cumsum() - daily
    allk = pre.reset_index()

    tot = lg[["row", "side", "team", "season", "date"]].merge(
        allk, on=["team", "season", "date"], how="left"
    )
    pr = prior.loc[tot.season.to_numpy()].reset_index(drop=True)
    for c in cols:
        tot[c] = tot[c].to_numpy() + PRIOR_GAMES * pr[c].to_numpy()
    rates = _rates(tot)
    rates["n_box"] = tot["n"].to_numpy()
    rates["row"] = tot["row"].to_numpy()
    rates["side"] = tot["side"].to_numpy()

    h = rates[rates.side == "h"].set_index("row").drop(columns="side").add_prefix("h_")
    a = rates[rates.side == "a"].set_index("row").drop(columns="side").add_prefix("a_")
    out = h.join(a).reindex(g.index)
    out["ff_efg"] = (out.h_off_efg - out.h_def_efg) - (out.a_off_efg - out.a_def_efg)
    out["ff_tov"] = (out.h_off_tov - out.h_def_tov) - (out.a_off_tov - out.a_def_tov)
    out["ff_orb"] = (out.h_off_orb - out.h_def_orb) - (out.a_off_orb - out.a_def_orb)
    out["ff_ftr"] = (out.h_off_ftr - out.h_def_ftr) - (out.a_off_ftr - out.a_def_ftr)
    out["fg3_pct_diff"] = out.h_fg3_pct - out.a_fg3_pct
    out["ft_pct_diff"] = out.h_ft_pct - out.a_ft_pct
    out["fg3_rate_sum"] = out.h_fg3_rate + out.a_fg3_rate
    return out


def recent_form(g: pd.DataFrame, pred_margin: pd.Series) -> pd.DataFrame:
    """EWMA (by games) of each team's margin residual vs. the pre-game predicted margin,
    using only earlier dates of the same season. Returns form_h, form_a, form_diff."""
    ok = (g.final & g.home_d1 & g.away_d1 & pred_margin.notna()).to_numpy()
    resid = (g.margin - pred_margin).to_numpy()
    lg = pd.concat(
        [
            pd.DataFrame(
                {
                    "row": g.index,
                    "team": g.home_id,
                    "season": g.season,
                    "date": g.date,
                    "side": "h",
                    "r": np.where(ok, resid, np.nan),
                }
            ),
            pd.DataFrame(
                {
                    "row": g.index,
                    "team": g.away_id,
                    "season": g.season,
                    "date": g.date,
                    "side": "a",
                    "r": np.where(ok, -resid, np.nan),
                }
            ),
        ],
        ignore_index=True,
    )
    alpha = 1 - 0.5 ** (1 / FORM_HALFLIFE_GAMES)
    daily = lg.groupby(["team", "season", "date"])["r"].mean().sort_index()
    ew = daily.groupby(level=["team", "season"]).transform(
        lambda s: s.ewm(alpha=alpha, ignore_na=True).mean().shift(1)
    )
    lg["form"] = lg.set_index(["team", "season", "date"]).index.map(ew)
    lg["form"] = lg["form"].fillna(0.0)  # no prior games this season -> neutral
    h = lg[lg.side == "h"].set_index("row")["form"].reindex(g.index)
    a = lg[lg.side == "a"].set_index("row")["form"].reindex(g.index)
    return pd.DataFrame({"form_h": h, "form_a": a, "form_diff": h - a}, index=g.index)
