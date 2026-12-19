"""sportsdataverse season files (ESPN data republished as Parquet, CC-BY-4.0).

Source: https://github.com/sportsdataverse/sportsdataverse-data releases
(``espn_{mens,womens}_college_basketball_schedules`` and ``..._team_boxscores``).
Used for the historical backfill; the live ESPN API covers the current season day to day.
Attribution: data by the SportsDataverse project, derived from ESPN.
"""

from __future__ import annotations

import logging
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pandas as pd

from ncaabot.data.cache import RawCache
from ncaabot.data.http import ProviderHttp
from ncaabot.data.providers.espn import parse_espn_time
from ncaabot.data.schemas import BoxRec, GameRec, TeamRec, normalize_espn_status
from ncaabot.sports import SPORTS, Sport

log = logging.getLogger(__name__)

RELEASE_BASE = "https://github.com/sportsdataverse/sportsdataverse-data/releases/download"
SDV_HOSTS = frozenset({"github.com"})
SDV_REDIRECT_HOSTS = frozenset(
    {"objects.githubusercontent.com", "release-assets.githubusercontent.com"}
)


def _s(v: Any) -> str:
    return "" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v)


def _i(v: Any) -> int | None:
    if v is None or (isinstance(v, float) and pd.isna(v)) or v is pd.NA:
        return None
    return int(v)


def _team(sport: Sport, r: dict[str, Any], side: str) -> TeamRec:
    return TeamRec(
        sport=sport,
        espn_team_id=str(int(r[f"{side}_id"])),
        location=_s(r.get(f"{side}_location")),
        nickname=_s(r.get(f"{side}_name")),
        display_name=_s(r.get(f"{side}_display_name")),
        short_name=_s(r.get(f"{side}_short_display_name")),
        abbreviation=_s(r.get(f"{side}_abbreviation")),
    )


def schedule_to_games(sport: Sport, df: pd.DataFrame) -> tuple[list[GameRec], list[str]]:
    games, errors = [], []
    for r in df.to_dict("records"):
        try:
            status = normalize_espn_status(
                _s(r.get("status_type_name")),
                _s(r.get("status_type_state")),
                bool(r.get("status_type_completed")),
            )
            scored = status == "final"
            games.append(
                GameRec(
                    sport=sport,
                    espn_game_id=str(int(r["game_id"])),
                    season=int(r["season"]),
                    season_type=int(r["season_type"]),
                    start_time=parse_espn_time(_s(r.get("start_date")) or _s(r["date"])),
                    start_time_valid=bool(r.get("time_valid", True)),
                    status=status,
                    status_detail=_s(r.get("status_type_detail"))[:64],
                    neutral_site=bool(r.get("neutral_site")),
                    conference_game=bool(r.get("conference_competition")),
                    home=_team(sport, r, "home"),
                    away=_team(sport, r, "away"),
                    home_score=_i(r.get("home_score")) if scored else None,
                    away_score=_i(r.get("away_score")) if scored else None,
                    notes=_s(r.get("notes_headline"))[:256],
                    source="sdv_schedule",
                )
            )
        except (KeyError, ValueError, TypeError) as ex:
            errors.append(f"{r.get('game_id')}: {ex}")
    return games, errors


def team_box_records(df: pd.DataFrame) -> dict[str, list[BoxRec]]:
    """game_id -> team box rows."""
    out: dict[str, list[BoxRec]] = {}
    for r in df.to_dict("records"):
        if _i(r.get("field_goals_attempted")) is None or _i(r.get("team_score")) is None:
            continue
        tov = r.get("total_turnovers")
        out.setdefault(str(int(r["game_id"])), []).append(
            BoxRec(
                espn_team_id=str(int(r["team_id"])),
                points=int(r["team_score"]),
                fgm=int(r["field_goals_made"]),
                fga=int(r["field_goals_attempted"]),
                fg3m=int(r["three_point_field_goals_made"]),
                fg3a=int(r["three_point_field_goals_attempted"]),
                ftm=int(r["free_throws_made"]),
                fta=int(r["free_throws_attempted"]),
                orb=_i(r.get("offensive_rebounds")),
                drb=_i(r.get("defensive_rebounds")),
                trb=_i(r.get("total_rebounds")),
                ast=_i(r.get("assists")),
                stl=_i(r.get("steals")),
                blk=_i(r.get("blocks")),
                tov=_i(tov) if _i(tov) is not None else _i(r.get("turnovers")),
                pf=_i(r.get("fouls")),
            )
        )
    return out


class SdvProvider:
    def __init__(self, http: ProviderHttp, cache: RawCache) -> None:
        self._http = http
        self._cache = cache

    @classmethod
    def create(cls, cache: RawCache) -> SdvProvider:
        http = ProviderHttp(
            SDV_HOSTS, max_rps=1.0, timeout_s=120, follow_redirect_hosts=SDV_REDIRECT_HOSTS
        )
        return cls(http, cache)

    def close(self) -> None:
        self._http.close()

    def _file(self, tag: str, name: str, max_age_h: float | None) -> Path:
        p = self._cache.path(f"sdv/{tag}", name)
        if p.exists() and (max_age_h is None or time.time() - p.stat().st_mtime < max_age_h * 3600):
            return p
        log.info("downloading %s/%s", tag, name)
        resp = self._http.get(f"{RELEASE_BASE}/{tag}/{name}")
        if not resp.content.startswith(b"PAR1"):
            raise ValueError(f"{tag}/{name} is not a Parquet file")
        return self._cache.put_bytes(f"sdv/{tag}", name, resp.content)

    def season_games(
        self, sport: Sport, season: int, max_age_h: float | None = None
    ) -> tuple[list[GameRec], list[str]]:
        info = SPORTS[sport]
        sched = pd.read_parquet(
            self._file(
                info.sdv_schedule_tag, info.sdv_schedule_file.format(season=season), max_age_h
            )
        )
        try:
            box_df = pd.read_parquet(
                self._file(info.sdv_box_tag, f"team_box_{season}.parquet", max_age_h)
            )
            boxes = team_box_records(box_df)
        except Exception as ex:  # box files missing for some early seasons
            log.warning("no team box file for %s %s: %s", sport, season, ex)
            boxes = {}
        games, errors = schedule_to_games(sport, sched)
        games = [replace(g, box=tuple(boxes.get(g.espn_game_id, ()))) for g in games]
        return games, errors
