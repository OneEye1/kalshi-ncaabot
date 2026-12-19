"""Parameter tuning on the TRAIN split only (validation/test are never used here)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import numpy as np
import pandas as pd

from ncaabot.features.elo import EloParams, run_elo
from ncaabot.models.metrics import log_loss

log = logging.getLogger(__name__)


def train_mask(g: pd.DataFrame) -> pd.Series:
    return g.final & g.home_d1 & g.away_d1 & (g.split == "train")


def coordinate_descent(
    objective: Callable[[Any], float], start: Any, grid: dict[str, list[float]], rounds: int = 3
) -> tuple[Any, float]:
    best, best_v = start, objective(start)
    for _ in range(rounds):
        improved = False
        for name, values in grid.items():
            for v in values:
                cand = replace(best, **{name: v})
                if cand == best:
                    continue
                val = objective(cand)
                if val < best_v - 1e-6:
                    best, best_v, improved = cand, val, True
        log.info("tuning round: %s -> %.5f", best, best_v)
        if not improved:
            break
    return best, best_v


ELO_GRID = {
    "k": [20, 30, 40, 50, 60, 70, 85, 100, 120],
    "hca": [40, 60, 80, 90, 100, 110, 130],
    "mov_exp": [0.5, 0.65, 0.8, 0.9, 1.0, 1.2],
    "regress": [0.0, 0.05, 0.1, 0.15, 0.25, 0.35],
    "new_team": [1000, 1050, 1100, 1150, 1200, 1275, 1350],
}


def tune_elo(g: pd.DataFrame, start: EloParams | None = None) -> tuple[EloParams, float]:
    m = train_mask(g).to_numpy()
    y = g.home_win.to_numpy()[m]

    def obj(p: EloParams) -> float:
        return log_loss(y, run_elo(g, p)["elo_p"].to_numpy()[m])

    return coordinate_descent(obj, start or EloParams(), ELO_GRID)


def fit_logistic_scale(x: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    """1-D logistic regression p = sigmoid(a + b*x), unregularised (Newton steps)."""
    a, b = 0.0, 0.0
    for _ in range(50):
        z = a + b * x
        p = 1 / (1 + np.exp(-z))
        w = p * (1 - p)
        g0, g1 = np.sum(y - p), np.sum((y - p) * x)
        h00, h01, h11 = np.sum(w), np.sum(w * x), np.sum(w * x * x)
        det = h00 * h11 - h01 * h01
        da = (h11 * g0 - h01 * g1) / det
        db = (h00 * g1 - h01 * g0) / det
        a, b = a + da, b + db
        if abs(da) + abs(db) < 1e-10:
            break
    return float(a), float(b)


EFF_GRID = {
    "lam": [2.0, 4.0, 8.0],
    "carry": [0.4, 0.6, 0.8, 0.9, 1.0],
    "new_off": [-3.0, -6.0, -10.0],
    "lam_tempo": [2.0, 8.0],
}


def eff_probability(margin: np.ndarray, a: float, b: float) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-(a + b * np.asarray(margin, float))))


def tune_efficiency(g: pd.DataFrame, first_season: int, start=None):
    """Coordinate descent on train seasons only; the efficiency run is cut at the end of
    the train split so later seasons cannot influence anything."""
    from ncaabot.features.efficiency import EffParams, run_efficiency

    gt = g[g.split.isin(["burnin", "train"])]
    m = (train_mask(gt) & (gt.season > first_season)).to_numpy()
    y = gt.home_win.to_numpy()[m]

    def obj(p: EffParams) -> float:
        p = replace(p, new_def=-p.new_off)
        e = run_efficiency(gt, p, first_season)["eff_margin"].to_numpy()[m]
        ok = ~np.isnan(e)
        a, b = fit_logistic_scale(e[ok], y[ok])
        return log_loss(y[ok], eff_probability(e[ok], a, b))

    best, v = coordinate_descent(obj, start or EffParams(), EFF_GRID, rounds=2)
    return replace(best, new_def=-best.new_off), v
