"""Point-in-time adjusted efficiency ratings (offence, defence, tempo).

For each season and each game date ``d``, ratings are refit from that season's
D1-vs-D1 games *before* ``d`` (games with box scores only) by ridge regression:

    100 * pts / poss  =  mu + off[team] + def[opp] + hca * loc        (two rows per game)
    poss              =  mu_t + tempo[team] + tempo[opp]

``loc`` is +1 for the home side, -1 for the away side, 0 on neutral courts. Team
parameters are shrunk toward a prior: last season's final rating times ``carry``
(regression to the mean), or ``new_off/new_def`` for teams new to the data. ``lam``
is the ridge strength in "games-equivalent" units. Normal equations are accumulated
incrementally and solved once per date (~360 teams -> 720 unknowns).

Output per game (pre-game, never using that day's games):
    eff_off_h, eff_def_h, eff_off_a, eff_def_a, tempo_h, tempo_a, eff_n_h, eff_n_a,
    eff_margin (predicted home margin), eff_hca, eff_mu.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits


@dataclass(frozen=True)
class EffParams:
    lam: float = 4.0  # prior strength (in game-observations) for off/def
    lam_tempo: float = 4.0
    carry: float = 0.6  # fraction of last season's rating kept as this season's prior
    new_off: float = -6.0  # prior for teams without a previous season (pts/100 poss)
    new_def: float = 6.0

    def to_dict(self) -> dict:
        return asdict(self)


def run_efficiency(games: pd.DataFrame, p: EffParams, first_season: int) -> pd.DataFrame:
    # Hundreds of small dense solves: multithreaded BLAS is ~15x slower here.
    with threadpool_limits(limits=1, user_api="blas"):
        return _run_efficiency(games, p, first_season)


def _run_efficiency(games: pd.DataFrame, p: EffParams, first_season: int) -> pd.DataFrame:
    cols = [
        "eff_off_h",
        "eff_def_h",
        "eff_off_a",
        "eff_def_a",
        "tempo_h",
        "tempo_a",
        "eff_hca",
        "eff_mu",
        "eff_margin",
        "eff_n_h",
        "eff_n_a",
    ]
    res = np.full((len(games), len(cols)), np.nan)
    pos = {k: i for i, k in enumerate(games.index)}
    prev_final: dict[int, tuple[float, float, float]] = {}  # team -> (off, def, tempo)

    for _season, gs in games[games.season >= first_season].groupby("season", sort=True):
        teams = sorted(set(gs.home_id[gs.home_d1]) | set(gs.away_id[gs.away_d1]))
        idx = {t: i for i, t in enumerate(teams)}
        nt = len(teams)
        H, MU = 2 * nt, 2 * nt + 1  # column of hca and mu; unknowns [off, def, hca, mu]
        n = 2 * nt + 2
        prior = np.zeros(n)
        tprior = np.zeros(nt)
        for t, i in idx.items():
            if t in prev_final:
                o, dd, tp = prev_final[t]
                prior[i], prior[nt + i], tprior[i] = p.carry * o, p.carry * dd, p.carry * tp
            else:
                prior[i], prior[nt + i] = p.new_off, p.new_def
        reg = np.r_[np.full(2 * nt, p.lam), 1e-3, 1e-3]
        ata = np.diag(reg)
        atb = reg * prior
        atb[MU] = 1e-3 * 100.0  # weak seed so day 1 is solvable
        tta = np.diag(np.r_[np.full(nt, p.lam_tempo), 1e-3])
        ttb = np.r_[p.lam_tempo * tprior, 1e-3 * 68.0]
        ngames = np.zeros(nt)
        sol = np.linalg.solve(ata, atb)
        tsol = np.linalg.solve(tta, ttb)

        arr = gs[
            [
                "home_id",
                "away_id",
                "neutral_site",
                "final",
                "home_d1",
                "away_d1",
                "h_poss",
                "a_poss",
                "h_points",
                "a_points",
            ]
        ]
        for _date, gd in arr.groupby(gs["date"], sort=True):
            hi_l = [idx.get(h) for h in gd.home_id]
            ai_l = [idx.get(a) for a in gd.away_id]
            # 1) pre-game predictions for the day's games
            for k, hi, ai, neutral in zip(gd.index, hi_l, ai_l, gd.neutral_site, strict=True):
                if hi is None or ai is None:
                    continue
                loc = 0.0 if neutral else 1.0
                oh, dh, oa, da = sol[hi], sol[nt + hi], sol[ai], sol[nt + ai]
                hca, mu = sol[H], sol[MU]
                th, ta, mut = tsol[hi], tsol[ai], tsol[nt]
                pph = mu + oh + da + hca * loc
                ppa = mu + oa + dh - hca * loc
                tempo = mut + th + ta
                res[pos[k]] = [
                    oh,
                    dh,
                    oa,
                    da,
                    th,
                    ta,
                    hca,
                    mu,
                    (pph - ppa) * tempo / 100,
                    ngames[hi],
                    ngames[ai],
                ]
            # 2) add the day's completed D1 games (with possessions) to the systems
            changed = False
            for row, hi, ai in zip(gd.itertuples(), hi_l, ai_l, strict=True):
                if (
                    hi is None
                    or ai is None
                    or not row.final
                    or not (row.home_d1 and row.away_d1)
                    or not (row.h_poss == row.h_poss)
                    or not (row.a_poss == row.a_poss)
                ):
                    continue
                poss = (row.h_poss + row.a_poss) / 2.0
                if not poss > 30:  # implausible box score
                    continue
                loc = 0.0 if row.neutral_site else 1.0
                for o, dd, pts, sgn in ((hi, ai, row.h_points, 1.0), (ai, hi, row.a_points, -1.0)):
                    cols_i = (o, nt + dd, H, MU)
                    vals = (1.0, 1.0, sgn * loc, 1.0)
                    y = 100.0 * pts / poss
                    for ci, vi in zip(cols_i, vals, strict=True):
                        atb[ci] += vi * y
                        for cj, vj in zip(cols_i, vals, strict=True):
                            ata[ci, cj] += vi * vj
                for ci in (hi, ai, nt):
                    ttb[ci] += poss
                    for cj in (hi, ai, nt):
                        tta[ci, cj] += 1.0
                ngames[hi] += 1
                ngames[ai] += 1
                changed = True
            if changed:
                sol = np.linalg.solve(ata, atb)
                tsol = np.linalg.solve(tta, ttb)
        o_c = sol[:nt] - sol[:nt].mean()
        d_c = sol[nt : 2 * nt] - sol[nt : 2 * nt].mean()
        t_c = tsol[:nt] - tsol[:nt].mean()
        for t, i in idx.items():
            prev_final[t] = (float(o_c[i]), float(d_c[i]), float(t_c[i]))
    out = pd.DataFrame(res, index=games.index, columns=cols)
    out["eff_n_h"] = out["eff_n_h"].fillna(0).astype(int)
    out["eff_n_a"] = out["eff_n_a"].fillna(0).astype(int)
    return out
