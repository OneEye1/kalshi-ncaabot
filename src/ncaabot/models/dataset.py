"""Game-level modeling dataset (one row per completed game), separate per sport.

All rating/feature code downstream must use only information from *before* a game's
date. This module only loads and labels data; it computes nothing that looks ahead,
except the D1 classification below, which uses a team's game count in the season
(membership, not results).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from sqlalchemy import Engine, text

from ncaabot.sports import Sport

# A team counts as D1 in a season if it has at least this many games in ESPN's D1
# scoreboard data that season (non-D1 opponents appear only 1-9 times; see DEV_LOG).
D1_MIN_GAMES = 9

SPLITS: dict[Sport, dict[str, tuple[int, int]]] = {
    # inclusive season ranges (ESPN season = ending year)
    Sport.MBB: {
        "burnin": (2008, 2008),
        "train": (2009, 2021),
        "valid": (2022, 2024),
        "test": (2025, 2026),
        "live": (2027, 2027),
    },
    Sport.WBB: {
        "burnin": (2010, 2010),
        "train": (2011, 2021),
        "valid": (2022, 2024),
        "test": (2025, 2026),
        "live": (2027, 2027),
    },
}
# Box-score coverage for women's is thin before 2017; efficiency features start here.
EFFICIENCY_FIRST_SEASON = {Sport.MBB: 2008, Sport.WBB: 2017}


def split_of(sport: Sport, season: int) -> str:
    for name, (lo, hi) in SPLITS[sport].items():
        if lo <= season <= hi:
            return name
    return "other"


_SQL = """
select g.id as game_id, g.season, g.season_type, g.start_time, g.neutral_site,
       g.conference_game, g.home_team_id as home_id, g.away_team_id as away_id,
       g.home_score, g.away_score, g.status, g.start_time_valid,
       th.is_d1 as home_d1_now, ta.is_d1 as away_d1_now
from games g
join teams th on th.id = g.home_team_id
join teams ta on ta.id = g.away_team_id
where g.sport = :sport and g.status in ('final', 'scheduled', 'in_progress')
"""

_BOX_SQL = """
select s.game_id, s.team_id, s.points, s.fga, s.fgm, s.fg3a, s.fg3m, s.fta, s.ftm,
       s.orb, s.drb, s.tov
from team_game_stats s join games g on g.id = s.game_id
where g.sport = :sport
"""


@dataclass
class GameData:
    sport: Sport
    games: pd.DataFrame  # one row per game, sorted by start_time


def possessions(fga, orb, tov, fta) -> np.ndarray:
    """Standard possession estimate (FGA - ORB + TOV + 0.475*FTA)."""
    return fga - orb + tov + 0.475 * fta


def load_games(engine: Engine, sport: Sport, current_season: int | None = None) -> GameData:
    with engine.connect() as c:
        g = pd.read_sql(text(_SQL), c, params={"sport": str(sport)})
        box = pd.read_sql(text(_BOX_SQL), c, params={"sport": str(sport)})
    g["start_time"] = pd.to_datetime(g["start_time"], utc=True)
    g["date"] = g["start_time"].dt.tz_convert("America/New_York").dt.date
    for col in (
        "neutral_site",
        "conference_game",
        "home_d1_now",
        "away_d1_now",
        "start_time_valid",
    ):
        g[col] = g[col].astype(bool)

    # Per-season D1 membership from game counts (see D1_MIN_GAMES).
    counts = pd.concat(
        [
            g[["season", "home_id"]].rename(columns={"home_id": "t"}),
            g[["season", "away_id"]].rename(columns={"away_id": "t"}),
        ]
    )
    counts = counts.value_counts().rename("n").reset_index()
    d1 = set(
        zip(
            counts.loc[counts.n >= D1_MIN_GAMES, "season"],
            counts.loc[counts.n >= D1_MIN_GAMES, "t"],
            strict=True,
        )
    )
    cur = current_season if current_season is not None else int(g.season.max())
    g["home_d1"] = [
        (s, t) in d1 or (s == cur and now)
        for s, t, now in zip(g.season, g.home_id, g.home_d1_now, strict=True)
    ]
    g["away_d1"] = [
        (s, t) in d1 or (s == cur and now)
        for s, t, now in zip(g.season, g.away_id, g.away_d1_now, strict=True)
    ]

    # Attach box stats per side.
    box["poss"] = possessions(box.fga, box.orb, box.tov, box.fta)
    box.loc[box[["orb", "tov"]].isna().any(axis=1), "poss"] = np.nan
    cols = ["points", "fga", "fgm", "fg3a", "fg3m", "fta", "ftm", "orb", "drb", "tov", "poss"]
    for side, key in (("h", "home_id"), ("a", "away_id")):
        b = box.rename(columns={c: f"{side}_{c}" for c in cols}).rename(columns={"team_id": key})
        g = g.merge(
            b[["game_id", key] + [f"{side}_{c}" for c in cols]], on=["game_id", key], how="left"
        )

    for side in ("h", "a"):  # all-NaN (no box scores yet) would otherwise be object dtype
        for c in cols:
            g[f"{side}_{c}"] = g[f"{side}_{c}"].astype(float)
    g["final"] = g["status"] == "final"
    g["home_win"] = np.where(g.final, (g.home_score > g.away_score).astype(float), np.nan)
    g["margin"] = g.home_score - g.away_score
    g["split"] = [split_of(sport, s) for s in g.season]
    g = g.sort_values(["start_time", "game_id"]).reset_index(drop=True)
    return GameData(sport, g)
