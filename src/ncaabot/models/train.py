"""Fit, select and evaluate win-probability models; save the chosen one to the registry.

Protocol (per sport, never pooled):
1. Rating parameters (Elo, efficiency) are tuned on TRAIN seasons only.
2. Candidate models are fitted on TRAIN and compared on VALID (log loss).
3. The selected candidate is refitted on TRAIN+VALID and scored once on TEST.
   TEST includes the 2025-26 season, the only season with Kalshi prices, so the Kalshi
   comparison uses a model that never saw any of it.
"""

from __future__ import annotations

import json
import logging
import pickle
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from ncaabot.features.build import FEATURE_GROUPS, FEATURES
from ncaabot.models.metrics import EPS, bootstrap_diff, calibration_table, summary

log = logging.getLogger(__name__)

LOGIT_FEATURES = FEATURES
ELO_ONLY = ["elo_diff", "elo_diff_w", "neutral"]
EFF_ONLY = ["eff_margin", "eff_margin_w", "neutral"]


def _logit(cols: list[str]) -> Any:
    return make_pipeline(StandardScaler(), LogisticRegression(max_iter=2000)), cols


def _gbm(cols: list[str]) -> Any:
    return (
        HistGradientBoostingClassifier(
            learning_rate=0.05,
            max_iter=400,
            max_leaf_nodes=15,
            min_samples_leaf=200,
            l2_regularization=1.0,
            early_stopping=True,
            validation_fraction=0.15,
            random_state=0,
        ),
        cols,
    )


def _rf(cols: list[str]) -> Any:
    return (
        RandomForestClassifier(
            n_estimators=300, min_samples_leaf=100, max_features=0.5, n_jobs=-1, random_state=0
        ),
        cols,
    )


class MeanEnsemble:
    """Average of member probabilities (members fitted on the same rows)."""

    def __init__(self, members: list[Any]):
        self.members = members

    def fit(self, x: np.ndarray, y: np.ndarray) -> MeanEnsemble:
        for m in self.members:
            m.fit(x, y)
        return self

    def predict_proba(self, x: np.ndarray) -> np.ndarray:
        return np.mean([m.predict_proba(x) for m in self.members], axis=0)


def _ensemble(cols: list[str]) -> Any:
    return MeanEnsemble([_logit(cols)[0], _gbm(cols)[0]]), cols


# Insertion order = increasing complexity (used by the selection rule).
CANDIDATES = {
    "elo_logit": lambda: _logit(ELO_ONLY),
    "eff_logit": lambda: _logit(EFF_ONLY),
    "full_logit": lambda: _logit(LOGIT_FEATURES),
    "full_gbm": lambda: _gbm(LOGIT_FEATURES),
    "full_rf": lambda: _rf(LOGIT_FEATURES),
    "logit_gbm_mean": lambda: _ensemble(LOGIT_FEATURES),
}


@dataclass
class FittedModel:
    """A fitted classifier plus the feature columns it expects."""

    name: str
    estimator: Any
    features: list[str]
    meta: dict = field(default_factory=dict)

    def predict(self, f: pd.DataFrame) -> np.ndarray:
        """P(home win). NaN for rows lacking a required feature (fail closed)."""
        x = f[self.features]
        ok = x.notna().all(axis=1).to_numpy()
        out = np.full(len(f), np.nan)
        if ok.any():
            out[ok] = self.estimator.predict_proba(x[ok].to_numpy())[:, 1]
        return out


def model_rows(f: pd.DataFrame, first_model_season: int) -> pd.Series:
    """Rows usable for fitting/scoring: completed D1-vs-D1 games with all features."""
    return (
        f.final
        & f.home_d1
        & f.away_d1
        & (f.season >= first_model_season)
        & f[FEATURES].notna().all(axis=1)
    )


def fit(name: str, f: pd.DataFrame, rows: pd.Series) -> FittedModel:
    est, cols = CANDIDATES[name]()
    est.fit(f.loc[rows, cols].to_numpy(), f.loc[rows, "home_win"].to_numpy().astype(int))
    return FittedModel(name, est, cols)


def select_simplest(valid: dict, preds: dict, y: np.ndarray, days: np.ndarray, report: dict) -> str:
    """Pick the simplest candidate that is not demonstrably worse than the lowest-log-loss
    one on VALID: its date-block bootstrap CI of (candidate - best) must include 0."""
    lowest = min(valid, key=lambda k: valid[k]["log_loss"])
    report["valid_vs_lowest"] = {}
    for name in CANDIDATES:  # simplest first
        if name == lowest:
            break
        d = bootstrap_diff(y, preds[name], preds[lowest], groups=days)
        report["valid_vs_lowest"][name] = {k: round(v, 5) for k, v in d.items()}
        if d["lo"] <= 0.0:
            report["selected"] = name
            report["selection_rule"] = f"simplest not demonstrably worse than {lowest}"
            return name
    report["selected"] = lowest
    report["selection_rule"] = "lowest valid log loss; simpler candidates demonstrably worse"
    return lowest


def select_and_evaluate(f: pd.DataFrame, first_model_season: int) -> dict:
    usable = model_rows(f, first_model_season)
    tr, va, te = (usable & (f.split == s) for s in ("train", "valid", "test"))
    y_va = f.loc[va, "home_win"].to_numpy()
    report: dict[str, Any] = {
        "n": {"train": int(tr.sum()), "valid": int(va.sum()), "test": int(te.sum())},
        "valid": {},
    }
    preds, fitted = {}, {}
    for name in CANDIDATES:
        m = fitted[name] = fit(name, f, tr)
        preds[name] = m.predict(f.loc[va])
        report["valid"][name] = summary(y_va, preds[name])
        log.info("valid %s %s", name, report["valid"][name])
    best = select_simplest(report["valid"], preds, y_va, f.loc[va, "date"].to_numpy(), report)
    base = "elo_logit"
    for name in dict.fromkeys(["full_logit", best]):
        report[f"importance_valid_{name}"] = permutation_importance(
            fitted[name], f.loc[va], y_va, f.loc[va, "date"].to_numpy()
        )
    report["valid_vs_elo"] = bootstrap_diff(
        y_va, preds[best], preds[base], groups=f.loc[va, "date"].to_numpy()
    )

    final = fit(best, f, tr | va)
    elo_final = fit(base, f, tr | va)
    y_te = f.loc[te, "home_win"].to_numpy()
    p_te = final.predict(f.loc[te])
    p_te_elo = elo_final.predict(f.loc[te])
    report["test"] = {best: summary(y_te, p_te), f"{base} (reference)": summary(y_te, p_te_elo)}
    report["test_vs_elo"] = bootstrap_diff(
        y_te, p_te, p_te_elo, groups=f.loc[te, "date"].to_numpy()
    )
    report["test_by_season"] = {
        int(s): summary(
            y_te[(f.loc[te, "season"] == s).to_numpy()], p_te[(f.loc[te, "season"] == s).to_numpy()]
        )
        for s in sorted(f.loc[te, "season"].unique())
    }
    report["test_calibration"] = calibration_table(y_te, p_te).round(4).to_dict("records")
    final.meta = {
        "fit_seasons": sorted(int(s) for s in f.loc[tr | va, "season"].unique()),
        "n_fit": int((tr | va).sum()),
    }
    return {"model": final, "report": report}


def permutation_importance(
    model: FittedModel,
    f: pd.DataFrame,
    y: np.ndarray,
    days: np.ndarray,
    repeats: int = 5,
    seed: int = 0,
) -> list[dict]:
    """Grouped permutation importance: increase in log loss when a feature group's
    columns are shuffled together, with a 95% date-block bootstrap CI. A group whose CI
    excludes 0 measurably helps out of sample."""
    rng = np.random.default_rng(seed)
    x = f[model.features].reset_index(drop=True)
    base = np.clip(model.estimator.predict_proba(x.to_numpy())[:, 1], EPS, 1 - EPS)
    ll0 = -(y * np.log(base) + (1 - y) * np.log(1 - base))
    out = []
    for name, cols in FEATURE_GROUPS.items():
        cols = [c for c in cols if c in model.features]
        if not cols:
            continue
        d = np.zeros(len(x))
        for _ in range(repeats):
            xp = x.copy()
            perm = rng.permutation(len(x))
            xp[cols] = x[cols].to_numpy()[perm]
            p = np.clip(model.estimator.predict_proba(xp.to_numpy())[:, 1], EPS, 1 - EPS)
            d += (-(y * np.log(p) + (1 - y) * np.log(1 - p))) - ll0
        d /= repeats
        codes, uniq = pd.factorize(days)
        sums, cnts = np.bincount(codes, weights=d), np.bincount(codes)
        pick = rng.integers(0, len(uniq), size=(1000, len(uniq)))
        stats = sums[pick].sum(axis=1) / cnts[pick].sum(axis=1)
        out.append(
            {
                "group": name,
                "delta_log_loss": round(float(d.mean()), 5),
                "ci_lo": round(float(np.quantile(stats, 0.025)), 5),
                "ci_hi": round(float(np.quantile(stats, 0.975)), 5),
            }
        )
    return sorted(out, key=lambda r: -r["delta_log_loss"])


def git_commit(root: Path | None = None) -> str:
    """Short HEAD commit, read from .git directly (no subprocess)."""
    from ncaabot.config import PROJECT_ROOT

    git = (root or PROJECT_ROOT) / ".git"
    try:
        head = (git / "HEAD").read_text().strip()
        if head.startswith("ref: "):
            ref = head[5:]
            f = git / ref
            if f.exists():
                return f.read_text().strip()[:7]
            for line in (git / "packed-refs").read_text().splitlines():
                if line.endswith(" " + ref):
                    return line.split()[0][:7]
            return "unknown"
        return head[:7]
    except OSError:
        return "unknown"


def save_model(
    model: FittedModel, sport: str, params: dict, report: dict, models_dir: Path
) -> Path:
    """Write the model and a JSON manifest to ``models_dir/<sport>/<timestamp>/`` and
    point ``models_dir/<sport>/current.json`` at it."""
    ts = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    d = models_dir / sport / ts
    d.mkdir(parents=True, exist_ok=False)
    with open(d / "model.pkl", "wb") as fh:
        pickle.dump(model, fh)
    manifest = {
        "sport": sport,
        "created_at": ts,
        "model": model.name,
        "features": model.features,
        "params": params,
        "fit": model.meta,
        "git_commit": git_commit(),
        "report": report,
    }
    (d / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    (models_dir / sport / "current.json").write_text(json.dumps({"version": ts}), encoding="utf-8")
    return d


def load_current(models_dir: Path, sport: str) -> tuple[FittedModel, dict]:
    """Load the current model for a sport. Raises if none is registered."""
    cur = json.loads((models_dir / sport / "current.json").read_text(encoding="utf-8"))
    d = models_dir / sport / cur["version"]
    manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    with open(d / "model.pkl", "rb") as fh:
        model = pickle.load(fh)  # noqa: S301 - local file written by save_model
    return model, manifest
