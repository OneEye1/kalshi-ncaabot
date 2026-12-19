"""Elo ratings with margin-of-victory, home court and between-season regression.

Strictly sequential and point-in-time: games are processed day by day; every game on a
day is rated with the ratings as of the *start* of that day, then the day's results
update the ratings. Only D1-vs-D1 games update ratings.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class EloParams:
    k: float = 20.0
    hca: float = 60.0  # Elo points for home court (not applied on neutral sites)
    mov_exp: float = 0.8  # margin-of-victory multiplier: (|margin|+3)^mov_exp scaled
    regress: float = 0.35  # fraction regressed to the mean between seasons
    init: float = 1500.0
    new_team: float = 1350.0  # rating for a team first seen (typically new to D1)

    def to_dict(self) -> dict:
        return asdict(self)


def expected(diff: np.ndarray | float) -> np.ndarray | float:
    d = np.clip(np.asarray(diff, dtype=float), -4000.0, 4000.0)
    return 1.0 / (1.0 + 10.0 ** (-d / 400.0))


def run_elo(games: pd.DataFrame, p: EloParams) -> pd.DataFrame:
    """Return pre-game ratings for every game: elo_h, elo_a, elo_diff (incl. HCA), elo_p,
    and elo_n_h / elo_n_a (rated games so far this season)."""
    rating: dict[int, float] = {}
    n_season: dict[int, int] = {}
    season_prev = None
    out_h = np.empty(len(games))
    out_a = np.empty(len(games))
    out_nh = np.empty(len(games), dtype=int)
    out_na = np.empty(len(games), dtype=int)

    seasons = games["season"].to_numpy()
    dates = games["date"].to_numpy()
    hid = games["home_id"].to_numpy()
    aid = games["away_id"].to_numpy()
    neutral = games["neutral_site"].to_numpy()
    final = games["final"].to_numpy()
    margin = games["margin"].to_numpy()
    d1 = (games["home_d1"] & games["away_d1"]).to_numpy()

    i = 0
    n = len(games)
    while i < n:
        if seasons[i] != season_prev:
            # regress all ratings toward the mean of rated teams
            if rating:
                mean = float(np.mean(list(rating.values())))
                for t in rating:
                    rating[t] = mean + (1 - p.regress) * (rating[t] - mean)
            n_season = {}
            # Everyone starts at init in the first season of data; later, a team seen for
            # the first time is usually new to D1 and starts at new_team.
            start = p.init if season_prev is None else p.new_team
            season_prev = seasons[i]
        j = i
        while j < n and dates[j] == dates[i] and seasons[j] == seasons[i]:
            j += 1
        updates: list[tuple[int, float]] = []
        for k in range(i, j):
            h, a = hid[k], aid[k]
            rh = rating.get(h, start)
            ra = rating.get(a, start)
            out_h[k], out_a[k] = rh, ra
            out_nh[k], out_na[k] = n_season.get(h, 0), n_season.get(a, 0)
            if not (final[k] and d1[k]):
                continue
            diff = rh - ra + (0.0 if neutral[k] else p.hca)
            e = expected(diff)
            won = 1.0 if margin[k] > 0 else 0.0
            # MOV multiplier with autocorrelation damping (favourites winning big move less)
            mult = ((abs(margin[k]) + 3.0) ** p.mov_exp) / (7.5 + 0.006 * (diff if won else -diff))
            delta = p.k * mult * (won - e)
            updates.append((h, delta))
            updates.append((a, -delta))
        for t, d in updates:
            rating[t] = rating.get(t, start) + d
            n_season[t] = n_season.get(t, 0) + 1
        i = j

    res = pd.DataFrame(
        {"elo_h": out_h, "elo_a": out_a, "elo_n_h": out_nh, "elo_n_a": out_na}, index=games.index
    )
    res["elo_diff"] = res.elo_h - res.elo_a + np.where(games["neutral_site"], 0.0, p.hca)
    res["elo_p"] = expected(res["elo_diff"])
    return res
