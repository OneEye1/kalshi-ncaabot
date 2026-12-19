"""ESPN public JSON provider (unofficial, unauthenticated, read-only).

Used for current schedules/results (scoreboard), the D1 team list, and per-game box
scores (summary). Raw responses are archived under ``<data_dir>/raw/espn``.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime
from typing import Any

from ncaabot.data.cache import RawCache
from ncaabot.data.http import ProviderHttp
from ncaabot.data.schemas import BoxRec, GameRec, TeamRec, normalize_espn_status
from ncaabot.sports import SPORTS, Sport

log = logging.getLogger(__name__)

BASE = "https://site.api.espn.com/apis/site/v2/sports/basketball"
ESPN_HOSTS = frozenset({"site.api.espn.com"})
D1_GROUP = "50"


class EspnParseError(ValueError):
    pass


def parse_espn_time(s: str) -> datetime:
    # ESPN uses e.g. "2026-12-18T23:00Z"
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        raise EspnParseError(f"naive ESPN time: {s}")
    return dt.astimezone(UTC)


def _team(sport: Sport, t: dict[str, Any]) -> TeamRec:
    return TeamRec(
        sport=sport,
        espn_team_id=str(t["id"]),
        location=t.get("location") or "",
        nickname=t.get("name") or "",
        display_name=t.get("displayName") or "",
        short_name=t.get("shortDisplayName") or "",
        abbreviation=t.get("abbreviation") or "",
    )


def _int_or_none(v: Any) -> int | None:
    if v is None or v == "":
        return None
    return int(float(v))


def parse_scoreboard_event(sport: Sport, e: dict[str, Any]) -> GameRec:
    comps = e.get("competitions") or []
    if len(comps) != 1:
        raise EspnParseError(f"event {e.get('id')}: expected 1 competition, got {len(comps)}")
    c = comps[0]
    sides = {t.get("homeAway"): t for t in c.get("competitors") or []}
    if set(sides) != {"home", "away"}:
        raise EspnParseError(f"event {e.get('id')}: competitors not home/away: {list(sides)}")
    st = (c.get("status") or e.get("status") or {}).get("type") or {}
    status = normalize_espn_status(
        st.get("name", ""), st.get("state", ""), bool(st.get("completed"))
    )
    season = e.get("season") or {}
    notes = "; ".join(n.get("headline", "") for n in c.get("notes") or [] if n.get("headline"))
    scored = status in ("final", "in_progress")
    return GameRec(
        sport=sport,
        espn_game_id=str(e["id"]),
        season=int(season["year"]),
        season_type=int(season.get("type", 2)),
        start_time=parse_espn_time(c.get("date") or e["date"]),
        start_time_valid=bool(c.get("timeValid", True)),
        status=status,
        status_detail=(st.get("detail") or st.get("description") or "")[:64],
        neutral_site=bool(c.get("neutralSite")),
        conference_game=bool(c.get("conferenceCompetition")),
        home=_team(sport, sides["home"]["team"]),
        away=_team(sport, sides["away"]["team"]),
        home_score=_int_or_none(sides["home"].get("score")) if scored else None,
        away_score=_int_or_none(sides["away"].get("score")) if scored else None,
        notes=notes[:256],
        source="espn_api",
    )


def _made_att(v: str) -> tuple[int, int]:
    made, att = v.split("-")
    return int(made), int(att)


def parse_summary_box(summary: dict[str, Any]) -> tuple[BoxRec, ...]:
    """Team box totals from an ESPN game summary. Empty tuple if not available."""
    teams = (summary.get("boxscore") or {}).get("teams") or []
    header = (summary.get("header") or {}).get("competitions") or [{}]
    scores = {
        str(c["team"]["id"]): _int_or_none(c.get("score"))
        for c in header[0].get("competitors") or []
        if c.get("team")
    }
    out = []
    for t in teams:
        stats = {s["name"]: s.get("displayValue") for s in t.get("statistics") or []}
        if "fieldGoalsMade-fieldGoalsAttempted" not in stats:
            return ()
        tid = str(t["team"]["id"])
        fgm, fga = _made_att(stats["fieldGoalsMade-fieldGoalsAttempted"])
        fg3m, fg3a = _made_att(stats["threePointFieldGoalsMade-threePointFieldGoalsAttempted"])
        ftm, fta = _made_att(stats["freeThrowsMade-freeThrowsAttempted"])
        pts = scores.get(tid)
        if pts is None:
            raise EspnParseError(f"no score for team {tid} in summary header")
        tov = stats.get("totalTurnovers", stats.get("turnovers"))
        out.append(
            BoxRec(
                espn_team_id=tid,
                points=pts,
                fgm=fgm,
                fga=fga,
                fg3m=fg3m,
                fg3a=fg3a,
                ftm=ftm,
                fta=fta,
                orb=_int_or_none(stats.get("offensiveRebounds")),
                drb=_int_or_none(stats.get("defensiveRebounds")),
                trb=_int_or_none(stats.get("totalRebounds")),
                ast=_int_or_none(stats.get("assists")),
                stl=_int_or_none(stats.get("steals")),
                blk=_int_or_none(stats.get("blocks")),
                tov=_int_or_none(tov),
                pf=_int_or_none(stats.get("fouls")),
            )
        )
    return tuple(out)


class EspnProvider:
    def __init__(self, http: ProviderHttp, cache: RawCache) -> None:
        self._http = http
        self._cache = cache

    @classmethod
    def create(cls, cache: RawCache, max_rps: float = 3.0) -> EspnProvider:
        return cls(ProviderHttp(ESPN_HOSTS, max_rps=max_rps), cache)

    def close(self) -> None:
        self._http.close()

    def _url(self, sport: Sport, path: str) -> str:
        return f"{BASE}/{SPORTS[sport].espn_slug}/{path}"

    def d1_teams(self, sport: Sport) -> list[TeamRec]:
        d = self._http.get_json(self._url(sport, "teams"), {"groups": D1_GROUP, "limit": 1000})
        self._cache.put_json(f"espn/{sport}/teams", "d1", d)
        teams = d["sports"][0]["leagues"][0]["teams"]
        out = [_team(sport, t["team"]) for t in teams]
        if len(out) < 300:  # D1 has ~360 teams; a short list means a broken response
            raise EspnParseError(f"suspiciously few D1 teams for {sport}: {len(out)}")
        return out

    def scoreboard(self, sport: Sport, day: date) -> tuple[list[GameRec], list[str]]:
        """All D1-involved games on ``day`` (ESPN's US date). Returns (games, parse errors)."""
        key = day.strftime("%Y%m%d")
        d = self._http.get_json(
            self._url(sport, "scoreboard"), {"dates": key, "groups": D1_GROUP, "limit": 1000}
        )
        self._cache.put_json(f"espn/{sport}/scoreboard", key, d)
        games, errors = [], []
        for e in d.get("events") or []:
            try:
                games.append(parse_scoreboard_event(sport, e))
            except (EspnParseError, KeyError, ValueError, TypeError) as ex:
                errors.append(f"{e.get('id')}: {ex}")
        return games, errors

    def box_score(self, sport: Sport, espn_game_id: str) -> tuple[BoxRec, ...]:
        cached = self._cache.get_json(f"espn/{sport}/summary", espn_game_id)
        d = (
            cached
            if cached is not None
            else self._http.get_json(self._url(sport, "summary"), {"event": espn_game_id})
        )
        box = parse_summary_box(d)
        if cached is None and box:
            self._cache.put_json(f"espn/{sport}/summary", espn_game_id, d)
        return box
