"""Probability-forecast metrics."""

from __future__ import annotations

import numpy as np
import pandas as pd

EPS = 1e-6


def log_loss(y: np.ndarray, p: np.ndarray) -> float:
    p = np.clip(np.asarray(p, float), EPS, 1 - EPS)
    y = np.asarray(y, float)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def brier(y: np.ndarray, p: np.ndarray) -> float:
    return float(np.mean((np.asarray(p, float) - np.asarray(y, float)) ** 2))


def accuracy(y: np.ndarray, p: np.ndarray) -> float:
    return float(np.mean((np.asarray(p) > 0.5) == (np.asarray(y) > 0.5)))


def calibration_table(y: np.ndarray, p: np.ndarray, bins: int = 10) -> pd.DataFrame:
    df = pd.DataFrame({"y": np.asarray(y, float), "p": np.asarray(p, float)})
    df["bin"] = np.minimum((df.p * bins).astype(int), bins - 1)
    t = df.groupby("bin").agg(n=("y", "size"), p_mean=("p", "mean"), y_mean=("y", "mean"))
    return t.reset_index()


def ece(y: np.ndarray, p: np.ndarray, bins: int = 10) -> float:
    """Expected calibration error (sample-weighted mean |predicted - observed|)."""
    t = calibration_table(y, p, bins)
    return float(np.sum(t.n * (t.p_mean - t.y_mean).abs()) / t.n.sum())


def summary(y: np.ndarray, p: np.ndarray) -> dict[str, float]:
    y = np.asarray(y, float)
    p = np.asarray(p, float)
    return {
        "n": int(len(y)),
        "log_loss": round(log_loss(y, p), 5),
        "brier": round(brier(y, p), 5),
        "accuracy": round(accuracy(y, p), 4),
        "ece": round(ece(y, p), 4),
    }


def bootstrap_diff(
    y: np.ndarray,
    p1: np.ndarray,
    p2: np.ndarray,
    n: int = 1000,
    seed: int = 0,
    groups: np.ndarray | None = None,
) -> dict[str, float]:
    """Bootstrap CI of log-loss(p1) - log-loss(p2). Negative = p1 better.

    If ``groups`` is given (e.g. game dates), resamples whole groups to respect
    within-day correlation.
    """
    rng = np.random.default_rng(seed)
    y, p1, p2 = (np.asarray(a, float) for a in (y, p1, p2))
    ll1 = -(y * np.log(np.clip(p1, EPS, 1 - EPS)) + (1 - y) * np.log(np.clip(1 - p1, EPS, 1)))
    ll2 = -(y * np.log(np.clip(p2, EPS, 1 - EPS)) + (1 - y) * np.log(np.clip(1 - p2, EPS, 1)))
    d = ll1 - ll2
    if groups is None:
        idx = rng.integers(0, len(d), size=(n, len(d)))
        stats = d[idx].mean(axis=1)
    else:
        codes, uniq = pd.factorize(groups)
        sums = np.bincount(codes, weights=d)
        cnts = np.bincount(codes)
        pick = rng.integers(0, len(uniq), size=(n, len(uniq)))
        stats = sums[pick].sum(axis=1) / cnts[pick].sum(axis=1)
    return {
        "mean": float(d.mean()),
        "lo": float(np.quantile(stats, 0.025)),
        "hi": float(np.quantile(stats, 0.975)),
    }
