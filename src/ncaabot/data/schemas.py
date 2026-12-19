"""Provider-neutral records. Providers produce these; ingest stores them."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from ncaabot.sports import Sport

# Normalised game statuses
SCHEDULED = "scheduled"
IN_PROGRESS = "in_progress"
FINAL = "final"
POSTPONED = "postponed"
CANCELED = "canceled"
OTHER = "other"


@dataclass(frozen=True)
class TeamRec:
    sport: Sport
    espn_team_id: str
    location: str = ""
    nickname: str = ""
    display_name: str = ""
    short_name: str = ""
    abbreviation: str = ""


@dataclass(frozen=True)
class BoxRec:
    espn_team_id: str
    points: int
    fgm: int
    fga: int
    fg3m: int
    fg3a: int
    ftm: int
    fta: int
    orb: int | None = None
    drb: int | None = None
    trb: int | None = None
    ast: int | None = None
    stl: int | None = None
    blk: int | None = None
    tov: int | None = None
    pf: int | None = None


@dataclass(frozen=True)
class GameRec:
    sport: Sport
    espn_game_id: str
    season: int
    season_type: int
    start_time: datetime
    start_time_valid: bool
    status: str
    status_detail: str
    neutral_site: bool
    conference_game: bool
    home: TeamRec
    away: TeamRec
    home_score: int | None
    away_score: int | None
    notes: str = ""
    source: str = ""
    box: tuple[BoxRec, ...] = field(default_factory=tuple)


def normalize_espn_status(name: str, state: str, completed: bool) -> str:
    n = (name or "").upper()
    if "POSTPONED" in n:
        return POSTPONED
    if "CANCELED" in n or "CANCELLED" in n:
        return CANCELED
    if state == "post":
        return FINAL if completed else OTHER
    if state == "in":
        return IN_PROGRESS
    if state == "pre":
        return SCHEDULED
    return OTHER
