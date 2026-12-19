"""End-to-end training for one sport: ratings -> features -> model selection -> test ->
comparison with real Kalshi prices -> registry."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict
from pathlib import Path

import pandas as pd
from sqlalchemy import Engine

from ncaabot.backtest.kalshi import compare, pregame_quotes
from ncaabot.config import PROJECT_ROOT
from ncaabot.features.build import build_features
from ncaabot.features.efficiency import EffParams
from ncaabot.features.elo import EloParams
from ncaabot.models.dataset import EFFICIENCY_FIRST_SEASON, SPLITS, load_games
from ncaabot.models.train import fit, save_model, select_and_evaluate
from ncaabot.models.tuning import tune_efficiency, tune_elo
from ncaabot.sports import Sport

log = logging.getLogger(__name__)

PARAMS_FILE = PROJECT_ROOT / "config" / "model_params.json"


def load_params(sport: Sport, path: Path = PARAMS_FILE) -> tuple[EloParams, EffParams]:
    data = json.loads(path.read_text(encoding="utf-8"))[str(sport)]
    return EloParams(**data["elo"]), EffParams(**data["efficiency"])


def write_params(sport: Sport, elo: EloParams, eff: EffParams, path: Path = PARAMS_FILE) -> None:
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    data[str(sport)] = {
        "elo": asdict(elo),
        "efficiency": asdict(eff),
        "tuned_on": "train split only",
        "train_seasons": SPLITS[sport]["train"],
    }
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def first_model_season(sport: Sport) -> int:
    return EFFICIENCY_FIRST_SEASON[sport] + 1


def train_sport(engine: Engine, sport: Sport, models_dir: Path, tune: bool = False) -> dict:
    g = load_games(engine, sport).games
    first = EFFICIENCY_FIRST_SEASON[sport]
    if tune:
        elo_p, v1 = tune_elo(g)
        eff_p, v2 = tune_efficiency(g, first)
        log.info("%s tuned: elo %s (%.5f) eff %s (%.5f)", sport, elo_p, v1, eff_p, v2)
        write_params(sport, elo_p, eff_p)
    else:
        elo_p, eff_p = load_params(sport)
    f = build_features(g, elo_p, eff_p, first)
    res = select_and_evaluate(f, first_model_season(sport))
    model, report = res["model"], res["report"]

    # Kalshi comparison on every season the final model never saw.
    unseen = f.split.isin(["test", "live"])
    p_home = pd.Series(model.predict(f.loc[unseen]), index=f.loc[unseen, "game_id"])
    elo_ref = fit("elo_logit", f, _fit_rows(f, sport))
    p_elo = pd.Series(elo_ref.predict(f.loc[unseen]), index=f.loc[unseen, "game_id"])
    # Compare both models on exactly the same games.
    both = p_home.notna() & p_elo.notna()
    p_home, p_elo = p_home[both], p_elo[both]
    quotes = pregame_quotes(engine, sport)
    season_of = dict(zip(f.game_id, f.season, strict=True))
    quotes["season"] = quotes.game_id.map(season_of).astype("Int64")
    report["kalshi"] = {}
    for label, qs in [("all", quotes)] + [
        (str(s), quotes[quotes.season == s]) for s in sorted(quotes.season.dropna().unique())
    ]:
        qs.attrs.update(quotes.attrs)
        if qs.usable.sum() == 0:
            continue
        report["kalshi"][label] = {"selected": compare(qs, p_home), "elo_logit": compare(qs, p_elo)}
    report["kalshi_quotes"] = {
        "markets": int(len(quotes)),
        "usable": int(quotes.usable.sum()),
        "by_reason": {str(k): int(v) for k, v in quotes.reason.value_counts().items()},
    }

    params = {
        "elo": asdict(elo_p),
        "efficiency": asdict(eff_p),
        "first_model_season": first_model_season(sport),
    }
    path = save_model(model, str(sport), params, report, models_dir)
    log.info("%s: saved %s to %s", sport, model.name, path)
    return {"path": str(path), "report": report}


def _fit_rows(f: pd.DataFrame, sport: Sport) -> pd.Series:
    from ncaabot.models.train import model_rows

    return model_rows(f, first_model_season(sport)) & f.split.isin(["train", "valid"])
