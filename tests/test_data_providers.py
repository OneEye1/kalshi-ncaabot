from __future__ import annotations

from datetime import UTC, datetime

import pandas as pd
import pytest

from ncaabot.data.cache import RawCache
from ncaabot.data.providers.espn import (
    EspnParseError,
    parse_espn_time,
    parse_scoreboard_event,
    parse_summary_box,
)
from ncaabot.data.providers.sdv import schedule_to_games, team_box_records
from ncaabot.data.schemas import normalize_espn_status
from ncaabot.data.validation import validate_game
from ncaabot.sports import Sport


def _event(status="STATUS_FINAL", state="post", completed=True, home_score="70", away_score="65"):
    def team(tid, loc, ha, score):
        return {
            "homeAway": ha,
            "score": score,
            "team": {
                "id": tid,
                "location": loc,
                "name": "X",
                "displayName": f"{loc} X",
                "shortDisplayName": loc,
                "abbreviation": loc[:4].upper(),
            },
        }

    return {
        "id": "401911353",
        "date": "2026-12-18T23:00Z",
        "season": {"year": 2027, "type": 2},
        "competitions": [
            {
                "date": "2026-12-18T23:00Z",
                "timeValid": True,
                "neutralSite": True,
                "conferenceCompetition": False,
                "status": {
                    "type": {
                        "name": status,
                        "state": state,
                        "completed": completed,
                        "detail": "Final",
                    }
                },
                "competitors": [
                    team("57", "Florida", "home", home_score),
                    team("2253", "Grand Canyon", "away", away_score),
                ],
                "notes": [{"headline": "Jumpman Invitational"}],
            }
        ],
    }


def test_parse_scoreboard_final() -> None:
    g = parse_scoreboard_event(Sport.MBB, _event())
    assert g.espn_game_id == "401911353" and g.season == 2027
    assert g.start_time == datetime(2026, 12, 18, 23, tzinfo=UTC)
    assert g.status == "final" and (g.home_score, g.away_score) == (70, 65)
    assert g.neutral_site and g.home.espn_team_id == "57" and g.notes == "Jumpman Invitational"


def test_parse_scoreboard_scheduled_has_no_scores() -> None:
    g = parse_scoreboard_event(Sport.MBB, _event("STATUS_SCHEDULED", "pre", False, "0", "0"))
    assert g.status == "scheduled" and g.home_score is None


def test_parse_scoreboard_rejects_bad_competitors() -> None:
    e = _event()
    e["competitions"][0]["competitors"][1]["homeAway"] = "home"
    with pytest.raises(EspnParseError):
        parse_scoreboard_event(Sport.MBB, e)


@pytest.mark.parametrize(
    ("name", "state", "completed", "expected"),
    [
        ("STATUS_FINAL", "post", True, "final"),
        ("STATUS_POSTPONED", "pre", False, "postponed"),
        ("STATUS_CANCELED", "post", False, "canceled"),
        ("STATUS_HALFTIME", "in", False, "in_progress"),
        ("STATUS_SCHEDULED", "pre", False, "scheduled"),
    ],
)
def test_status_normalisation(name, state, completed, expected) -> None:
    assert normalize_espn_status(name, state, completed) == expected


def test_parse_espn_time_requires_tz() -> None:
    assert parse_espn_time("2026-03-18T00:00Z").tzinfo is not None
    with pytest.raises(EspnParseError):
        parse_espn_time("2026-03-18T00:00")


SUMMARY = {
    "header": {
        "competitions": [
            {
                "competitors": [
                    {"team": {"id": "2253"}, "score": "45"},
                    {"team": {"id": "57"}, "score": "50"},
                ]
            }
        ]
    },
    "boxscore": {
        "teams": [
            {
                "team": {"id": "2253"},
                "statistics": [
                    {"name": "fieldGoalsMade-fieldGoalsAttempted", "displayValue": "19-37"},
                    {
                        "name": "threePointFieldGoalsMade-threePointFieldGoalsAttempted",
                        "displayValue": "4-12",
                    },
                    {"name": "freeThrowsMade-freeThrowsAttempted", "displayValue": "3-5"},
                    {"name": "offensiveRebounds", "displayValue": "2"},
                    {"name": "totalTurnovers", "displayValue": "4"},
                ],
            },
            {
                "team": {"id": "57"},
                "statistics": [
                    {"name": "fieldGoalsMade-fieldGoalsAttempted", "displayValue": "18-41"},
                    {
                        "name": "threePointFieldGoalsMade-threePointFieldGoalsAttempted",
                        "displayValue": "5-15",
                    },
                    {"name": "freeThrowsMade-freeThrowsAttempted", "displayValue": "9-13"},
                ],
            },
        ]
    },
}


def test_parse_summary_box() -> None:
    box = {b.espn_team_id: b for b in parse_summary_box(SUMMARY)}
    assert box["2253"].points == 45 and box["2253"].fga == 37 and box["2253"].tov == 4
    assert box["57"].orb is None
    assert (
        parse_summary_box({"boxscore": {"teams": [{"team": {"id": "1"}, "statistics": []}]}}) == ()
    )


def _sched_row(**kw):
    row = {
        "game_id": 401858339,
        "season": 2026,
        "season_type": 3,
        "start_date": "2026-03-18T00:00Z",
        "date": "2026-03-18T00:00Z",
        "time_valid": True,
        "neutral_site": False,
        "conference_competition": False,
        "status_type_name": "STATUS_FINAL",
        "status_type_state": "post",
        "status_type_completed": True,
        "status_type_detail": "Final",
        "home_id": 197,
        "home_location": "Oklahoma State",
        "home_name": "Cowboys",
        "home_display_name": "Oklahoma State Cowboys",
        "home_short_display_name": "Oklahoma St",
        "home_abbreviation": "OKST",
        "home_score": 84,
        "away_id": 2166,
        "away_location": "Davidson",
        "away_name": "Wildcats",
        "away_display_name": "Davidson Wildcats",
        "away_short_display_name": "Davidson",
        "away_abbreviation": "DAV",
        "away_score": 70,
        "notes_headline": "NIT - 1st Round",
    }
    row.update(kw)
    return row


def test_sdv_schedule_and_box() -> None:
    df = pd.DataFrame(
        [
            _sched_row(),
            _sched_row(
                game_id=2,
                status_type_name="STATUS_POSTPONED",
                status_type_state="pre",
                status_type_completed=False,
            ),
        ]
    )
    games, errors = schedule_to_games(Sport.MBB, df)
    assert errors == [] and len(games) == 2
    assert games[0].home.espn_team_id == "197" and games[0].home_score == 84
    assert games[1].status == "postponed" and games[1].home_score is None
    box_df = pd.DataFrame(
        [
            {
                "game_id": 401858339,
                "team_id": 197,
                "team_score": 84,
                "field_goals_made": 30,
                "field_goals_attempted": 60,
                "three_point_field_goals_made": 8,
                "three_point_field_goals_attempted": 20,
                "free_throws_made": 16,
                "free_throws_attempted": 20,
                "offensive_rebounds": 10,
                "total_turnovers": 11,
                "turnovers": 10,
            }
        ]
    )
    [b] = team_box_records(box_df)["401858339"]
    assert b.points == 84 and b.tov == 11


def test_validation_rules() -> None:
    from dataclasses import replace

    from ncaabot.data.schemas import BoxRec

    g = schedule_to_games(Sport.MBB, pd.DataFrame([_sched_row()]))[0][0]
    assert validate_game(g).game_ok
    assert not validate_game(replace(g, home_score=70)).game_ok  # tie
    assert not validate_game(replace(g, away=g.home)).game_ok
    good = (BoxRec("197", 84, 30, 60, 8, 20, 16, 20), BoxRec("2166", 70, 25, 60, 6, 20, 14, 20))
    assert validate_game(replace(g, box=good)).box_ok
    bad = (BoxRec("197", 84, 30, 60, 8, 20, 15, 20), good[1])  # 2*30+8+15 = 83
    v = validate_game(replace(g, box=bad))
    assert v.game_ok and not v.box_ok
    assert not validate_game(replace(g, box=good[:1])).box_ok


def test_raw_cache_roundtrip_and_path_safety(tmp_path) -> None:
    c = RawCache(tmp_path)
    c.put_json("espn/mbb/summary", "401", {"a": 1})
    assert c.get_json("espn/mbb/summary", "401") == {"a": 1}
    assert c.get_json("espn/mbb/summary", "402") is None
    for bad in ("../x", "a/../../b"):
        with pytest.raises(ValueError):
            c.put_json(bad, "k", {})
    with pytest.raises(ValueError):
        c.put_json("ok", "../evil", {})
