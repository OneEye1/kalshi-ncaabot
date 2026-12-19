"""Pre-game feature frame (home-team perspective), built only from information available
before each game's date: sequential Elo / efficiency ratings, season-to-date box-score
rates, recent form, and the schedule so far."""

from __future__ import annotations

import numpy as np
import pandas as pd

from ncaabot.features.boxstats import BOX_FEATURES, recent_form, season_to_date
from ncaabot.features.efficiency import EffParams, run_efficiency
from ncaabot.features.elo import EloParams, run_elo

REST_CAP_DAYS = 10
SHRINK_GAMES = 5.0  # "games played" scale for the early-season reliability weight

RATING_FEATURES = ["elo_diff", "eff_margin", "elo_diff_w", "eff_margin_w", "reliab", "tempo_sum"]
CONTEXT_FEATURES = ["neutral", "conference_game", "postseason", "rest_h", "rest_a"]
FORM_FEATURES = ["form_diff"]
FEATURES = RATING_FEATURES + BOX_FEATURES + FORM_FEATURES + CONTEXT_FEATURES

# Groups used for permutation importance.
FEATURE_GROUPS = {
    "elo": ["elo_diff", "elo_diff_w"],
    "efficiency": ["eff_margin", "eff_margin_w"],
    "reliability": ["reliab"],
    "pace": ["tempo_sum"],
    "four_factors": ["ff_efg", "ff_tov", "ff_orb", "ff_ftr"],
    "shooting": ["fg3_pct_diff", "ft_pct_diff", "fg3_rate_sum"],
    "form": ["form_diff"],
    "venue": ["neutral"],
    "game_type": ["conference_game", "postseason"],
    "rest": ["rest_h", "rest_a"],
}


def rest_days(g: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Days since each side's previous game (schedule only; capped)."""
    long = pd.concat(
        [
            pd.DataFrame({"row": g.index, "team": g.home_id, "date": g.date, "side": "h"}),
            pd.DataFrame({"row": g.index, "team": g.away_id, "date": g.date, "side": "a"}),
        ]
    )
    long["date"] = pd.to_datetime(long["date"])
    long = long.sort_values(["team", "date", "row"])
    prev = long.groupby("team")["date"].shift(1)
    long["rest"] = ((long["date"] - prev).dt.days).clip(upper=REST_CAP_DAYS)
    long["rest"] = long["rest"].fillna(REST_CAP_DAYS)
    h = long[long.side == "h"].set_index("row")["rest"].reindex(g.index).to_numpy()
    a = long[long.side == "a"].set_index("row")["rest"].reindex(g.index).to_numpy()
    return h, a


def build_features(
    g: pd.DataFrame, elo_p: EloParams, eff_p: EffParams, eff_first_season: int
) -> pd.DataFrame:
    """Return ``g`` joined with ratings and the FEATURES columns (NaN where unavailable)."""
    elo = run_elo(g, elo_p)
    eff = run_efficiency(g, eff_p, eff_first_season)
    f = pd.concat([g, elo, eff], axis=1)
    # Efficiency ratings are unreliable in their first season: mark unavailable.
    f.loc[f.season <= eff_first_season, "eff_margin"] = np.nan
    n_min = np.minimum(f.eff_n_h, f.eff_n_a).astype(float)
    elo_n = np.minimum(f.elo_n_h, f.elo_n_a).astype(float)
    f["reliab"] = np.where(
        f.eff_margin.notna(), n_min / (n_min + SHRINK_GAMES), elo_n / (elo_n + SHRINK_GAMES)
    )
    f["elo_diff_w"] = f.elo_diff * f.reliab
    f["eff_margin_w"] = f.eff_margin * f.reliab
    f["tempo_sum"] = f.tempo_h + f.tempo_a
    f["neutral"] = f.neutral_site.astype(float)
    f["conference_game"] = f.conference_game.astype(float)
    f["postseason"] = (f.season_type == 3).astype(float)
    f["rest_h"], f["rest_a"] = rest_days(g)
    box = season_to_date(g)
    f = pd.concat([f, box[BOX_FEATURES + ["h_n_box", "a_n_box"]]], axis=1)
    f = pd.concat([f, recent_form(g, f["eff_margin"])], axis=1)
    return f
