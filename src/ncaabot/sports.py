"""Sport definitions shared across providers. Men's and women's are always kept separate."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Sport(StrEnum):
    MBB = "mbb"
    WBB = "wbb"


@dataclass(frozen=True)
class SportInfo:
    sport: Sport
    espn_slug: str
    kalshi_series: str
    sdv_schedule_tag: str
    sdv_schedule_file: str  # format with season
    sdv_box_tag: str
    rules_gender: str  # word used in Kalshi rules text


SPORTS: dict[Sport, SportInfo] = {
    Sport.MBB: SportInfo(
        Sport.MBB,
        "mens-college-basketball",
        "KXNCAAMBGAME",
        "espn_mens_college_basketball_schedules",
        "mbb_schedule_{season}.parquet",
        "espn_mens_college_basketball_team_boxscores",
        "men's",
    ),
    Sport.WBB: SportInfo(
        Sport.WBB,
        "womens-college-basketball",
        "KXNCAAWBGAME",
        "espn_womens_college_basketball_schedules",
        "wbb_schedule_{season}.parquet",
        "espn_womens_college_basketball_team_boxscores",
        "women's",
    ),
}


def sport_for_series(series_ticker: str) -> Sport:
    for info in SPORTS.values():
        if info.kalshi_series == series_ticker:
            return info.sport
    raise ValueError(f"unknown NCAA series: {series_ticker}")
