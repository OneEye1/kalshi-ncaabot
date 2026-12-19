"""Prediction issuing: registry round trip, fail-closed on stale data, audit rows."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from sqlalchemy import func, select

from ncaabot.db.models import Base, Game, ModelPrediction, Team
from ncaabot.db.session import make_engine, session_scope
from ncaabot.features.efficiency import EffParams
from ncaabot.features.elo import EloParams
from ncaabot.models.predict import StaleDataError, predict_upcoming
from ncaabot.models.train import FittedModel, _logit, load_current, save_model
from ncaabot.sports import Sport

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)


@pytest.fixture
def setup(tmp_path):
    eng = make_engine(f"sqlite:///{(tmp_path / 'p.db').as_posix()}")
    Base.metadata.create_all(eng)
    rng = np.random.default_rng(0)
    with session_scope(eng) as s:
        teams = [
            Team(sport="mbb", espn_team_id=str(i), display_name=f"T{i}", is_d1=True)
            for i in range(12)
        ]
        s.add_all(teams)
        s.flush()
        ids = [t.id for t in teams]
        n = 0
        for day in range(30):  # completed games: Dec 1 .. Dec 30
            order = rng.permutation(ids)
            for k in range(6):
                h, a = int(order[2 * k]), int(order[2 * k + 1])
                hs, as_ = 70 + int(rng.integers(0, 15)), 70 + int(rng.integers(0, 14))
                s.add(
                    Game(
                        id=f"mbb:{n}",
                        espn_game_id=str(n),
                        sport="mbb",
                        season=2027,
                        season_type=2,
                        start_time=T0 + timedelta(days=day, hours=23),
                        status="final",
                        home_team_id=h,
                        away_team_id=a,
                        home_score=hs,
                        away_score=as_ if as_ != hs else hs + 1,
                        source="test",
                    )
                )
                n += 1
        for k in range(3):  # scheduled games on Dec 32 (= Jan 1) evening
            s.add(
                Game(
                    id=f"mbb:s{k}",
                    espn_game_id=f"s{k}",
                    sport="mbb",
                    season=2027,
                    season_type=2,
                    start_time=T0 + timedelta(days=31, hours=23),
                    status="scheduled",
                    home_team_id=ids[2 * k],
                    away_team_id=ids[2 * k + 1],
                    source="test",
                )
            )
    models_dir = tmp_path / "models"
    est, cols = _logit(["elo_diff", "neutral"])
    x = np.c_[np.linspace(-400, 400, 200), np.zeros(200)]
    est.fit(x, (np.linspace(-400, 400, 200) + rng.normal(0, 150, 200) > 0).astype(int))
    params = {"elo": EloParams().to_dict(), "efficiency": EffParams().to_dict()}
    save_model(FittedModel("elo_test", est, cols), "mbb", params, {"note": "test"}, models_dir)
    yield eng, models_dir
    eng.dispose()


def test_registry_round_trip(setup):
    _, models_dir = setup
    model, manifest = load_current(models_dir, "mbb")
    assert model.name == "elo_test" and manifest["features"] == ["elo_diff", "neutral"]
    assert manifest["params"]["elo"]["k"] == EloParams().k


def test_predict_stores_once_and_fails_closed_when_stale(setup):
    eng, models_dir = setup
    now = T0 + timedelta(days=31, hours=12)  # ~13 h after the last completed game
    df = predict_upcoming(eng, Sport.MBB, models_dir, days_ahead=1, now=now)
    assert len(df) == 3 and df.p_home.between(0, 1).all()
    predict_upcoming(eng, Sport.MBB, models_dir, days_ahead=1, now=now)  # same data: no dupes
    with session_scope(eng) as s:
        rows = s.scalars(select(ModelPrediction)).all()
        assert len(rows) == 3
        assert all(r.model_version.startswith("mbb/") and r.data_as_of < now for r in rows)
        assert {"elo_diff", "eff_margin"} <= set(rows[0].features)

    stale_now = T0 + timedelta(days=31, hours=12) + timedelta(days=3)
    with session_scope(eng) as s:  # move the scheduled games out to the new horizon
        for g in s.scalars(select(Game).where(Game.status == "scheduled")):
            g.start_time = stale_now + timedelta(hours=6)
    with pytest.raises(StaleDataError):
        predict_upcoming(eng, Sport.MBB, models_dir, days_ahead=1, now=stale_now)
    with session_scope(eng) as s:
        assert s.scalar(select(func.count()).select_from(ModelPrediction)) == 3
