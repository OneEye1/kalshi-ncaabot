"""Issue pre-game win probabilities for upcoming games with the registered model.

Fails closed: if the latest completed game the ratings have seen is too old (ESPN data
not refreshed) no prediction is issued; games with any missing feature get none either.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from sqlalchemy import Engine, select

from ncaabot.db.models import ModelPrediction, Team
from ncaabot.db.session import session_scope
from ncaabot.features.build import FEATURES, build_features
from ncaabot.features.efficiency import EffParams
from ncaabot.features.elo import EloParams
from ncaabot.models.dataset import EFFICIENCY_FIRST_SEASON, load_games
from ncaabot.models.train import load_current
from ncaabot.sports import Sport

log = logging.getLogger(__name__)

# During the season D1 games are played almost daily; older data means the ESPN refresh
# is not running and ratings would be stale.
MAX_DATA_AGE = timedelta(hours=72)


class StaleDataError(RuntimeError):
    pass


def predict_upcoming(
    engine: Engine,
    sport: Sport,
    models_dir: Path,
    days_ahead: float = 2.0,
    now: datetime | None = None,
    store: bool = True,
) -> pd.DataFrame:
    now = now or datetime.now(UTC)
    model, manifest = load_current(models_dir, str(sport))
    version = f"{sport}/{manifest['created_at']}"
    elo_p = EloParams(**manifest["params"]["elo"])
    eff_p = EffParams(**manifest["params"]["efficiency"])

    g = load_games(engine, sport).games
    done = g[g.final & (g.start_time <= now)]
    if done.empty:
        raise StaleDataError(f"{sport}: no completed games")
    data_as_of = done.start_time.max().to_pydatetime()
    horizon = now + timedelta(days=days_ahead)
    up_mask = (g.status == "scheduled") & (g.start_time > now) & (g.start_time <= horizon)
    if up_mask.any() and now - data_as_of > MAX_DATA_AGE:
        raise StaleDataError(
            f"{sport}: latest completed game is from {data_as_of:%Y-%m-%d %H:%M} UTC; "
            "refresh ESPN data (ncaabot update-games) before predicting"
        )
    f = build_features(g, elo_p, eff_p, EFFICIENCY_FIRST_SEASON[sport])
    up = f[up_mask.to_numpy()].copy()
    up["p_home"] = model.predict(up)
    up.loc[~(up.home_d1 & up.away_d1), "p_home"] = np.nan  # model is D1-vs-D1 only

    with session_scope(engine) as s:
        names = dict(s.execute(select(Team.id, Team.display_name)).all())
        if store:
            existing = set(
                s.scalars(
                    select(ModelPrediction.game_id).where(
                        ModelPrediction.model_version == version,
                        ModelPrediction.data_as_of == data_as_of,
                    )
                )
            )
            n = 0
            for r in up[up.p_home.notna()].itertuples():
                if r.game_id in existing:
                    continue
                feats = {
                    c: (None if pd.isna(getattr(r, c)) else float(getattr(r, c))) for c in FEATURES
                }
                s.add(
                    ModelPrediction(
                        game_id=r.game_id,
                        sport=str(sport),
                        model_version=version,
                        model_name=model.name,
                        p_home=float(r.p_home),
                        data_as_of=data_as_of,
                        created_at=now,
                        features=feats,
                    )
                )
                n += 1
            log.info("%s: stored %d predictions (%s, data as of %s)", sport, n, version, data_as_of)
    out = pd.DataFrame(
        {
            "game_id": up.game_id,
            "tip_utc": up.start_time,
            "home": up.home_id.map(names),
            "away": up.away_id.map(names),
            "neutral": up.neutral_site,
            "p_home": up.p_home.round(4),
        }
    )
    out.attrs.update({"model_version": version, "data_as_of": data_as_of})
    return out.sort_values("tip_utc").reset_index(drop=True)
