"""Store validated provider records (teams, games, box scores)."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass, field

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from ncaabot.data.schemas import BoxRec, GameRec, TeamRec
from ncaabot.data.validation import validate_game
from ncaabot.db.models import Game, Team, TeamGameStats, game_key
from ncaabot.sports import Sport

log = logging.getLogger(__name__)


@dataclass
class IngestStats:
    games_seen: int = 0
    games_stored: int = 0
    games_rejected: int = 0
    boxes_stored: int = 0
    boxes_rejected: int = 0
    teams_created: int = 0
    issues: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, int]:
        return {k: v for k, v in self.__dict__.items() if k != "issues"} | {
            "n_issues": len(self.issues)
        }


class TeamResolver:
    """Get-or-create teams by (sport, espn_team_id), cached for bulk ingest."""

    def __init__(self, s: Session, sport: Sport) -> None:
        self.s, self.sport = s, sport
        self._by_espn = {
            t.espn_team_id: t for t in s.scalars(select(Team).where(Team.sport == sport))
        }
        self.created = 0

    def get(self, rec: TeamRec) -> Team:
        t = self._by_espn.get(rec.espn_team_id)
        if t is None:
            t = Team(sport=self.sport, espn_team_id=rec.espn_team_id, is_d1=False)
            self.s.add(t)
            self._by_espn[rec.espn_team_id] = t
            self.created += 1
        # Fill names; never blank out existing values.
        for attr, val in (
            ("location", rec.location),
            ("nickname", rec.nickname),
            ("display_name", rec.display_name),
            ("short_name", rec.short_name),
            ("abbreviation", rec.abbreviation),
        ):
            if val and getattr(t, attr) != val:
                setattr(t, attr, val)
        return t

    def flush(self) -> None:
        self.s.flush()


def refresh_d1_teams(s: Session, sport: Sport, teams: list[TeamRec]) -> int:
    """Mark exactly the given teams as current D1 for ``sport``."""
    res = TeamResolver(s, sport)
    rows = [res.get(t) for t in teams]
    s.flush()
    s.execute(update(Team).where(Team.sport == sport).values(is_d1=False))
    ids = [r.id for r in rows]
    s.execute(update(Team).where(Team.id.in_(ids)).values(is_d1=True))
    return len(ids)


def _store_box(
    s: Session,
    game_id: str,
    box: Iterable[BoxRec],
    ids: dict[str, int],
    home_espn: str,
    source: str,
    replace: bool = True,
) -> None:
    if replace:
        s.execute(delete(TeamGameStats).where(TeamGameStats.game_id == game_id))
    for b in box:
        s.add(
            TeamGameStats(
                game_id=game_id,
                team_id=ids[b.espn_team_id],
                is_home=b.espn_team_id == home_espn,
                points=b.points,
                fgm=b.fgm,
                fga=b.fga,
                fg3m=b.fg3m,
                fg3a=b.fg3a,
                ftm=b.ftm,
                fta=b.fta,
                orb=b.orb,
                drb=b.drb,
                trb=b.trb,
                ast=b.ast,
                stl=b.stl,
                blk=b.blk,
                tov=b.tov,
                pf=b.pf,
                source=source,
            )
        )


def ingest_games(s: Session, sport: Sport, games: Iterable[GameRec]) -> IngestStats:
    """Upsert games (and their box scores, when present and valid)."""
    st = IngestStats()
    res = TeamResolver(s, sport)
    games = list(games)
    keys = [game_key(sport, g.espn_game_id) for g in games]
    existing = (
        {g.id: g for g in s.scalars(select(Game).where(Game.id.in_(keys)))}
        if len(games) <= 900
        else {g.id: g for g in s.scalars(select(Game).where(Game.sport == sport))}
    )
    for g in games:
        st.games_seen += 1
        if g.sport != sport:
            raise ValueError(f"game {g.espn_game_id} is {g.sport}, expected {sport}")
        v = validate_game(g)
        if v.issues:
            st.issues.extend(f"{sport} {g.espn_game_id}: {i}" for i in v.issues)
        if not v.game_ok:
            st.games_rejected += 1
            continue
        key = game_key(sport, g.espn_game_id)
        row = existing.get(key)
        home, away = res.get(g.home), res.get(g.away)
        if home.id is None or away.id is None:
            res.flush()
        is_new = row is None
        if row is None:
            row = Game(id=key, espn_game_id=g.espn_game_id, sport=sport)
        row.season, row.season_type = g.season, g.season_type
        row.start_time, row.start_time_valid = g.start_time, g.start_time_valid
        row.status, row.status_detail = g.status, g.status_detail
        row.neutral_site, row.conference_game = g.neutral_site, g.conference_game
        row.home_team_id, row.away_team_id = home.id, away.id
        row.home_score, row.away_score = g.home_score, g.away_score
        row.notes, row.source = g.notes, g.source
        if is_new:
            s.add(row)
            existing[key] = row
        st.games_stored += 1
        if g.box:
            if v.box_ok:
                ids = {home.espn_team_id: home.id, away.espn_team_id: away.id}
                _store_box(s, key, g.box, ids, g.home.espn_team_id, g.source, replace=not is_new)
                st.boxes_stored += 1
            else:
                st.boxes_rejected += 1
    st.teams_created = res.created
    s.flush()
    return st


def store_box(s: Session, sport: Sport, game_id: str, box: tuple[BoxRec, ...]) -> list[str]:
    """Validate and store a box score for an existing game. Returns issues (empty = stored)."""
    from ncaabot.data.schemas import GameRec as _G  # local alias for readability

    game = s.get(Game, game_key(sport, game_id))
    if game is None:
        return [f"{game_id}: game not in database"]
    home, away = s.get(Team, game.home_team_id), s.get(Team, game.away_team_id)
    probe = _G(
        sport=sport,
        espn_game_id=game_id,
        season=game.season,
        season_type=game.season_type,
        start_time=game.start_time,
        start_time_valid=game.start_time_valid,
        status=game.status,
        status_detail=game.status_detail,
        neutral_site=game.neutral_site,
        conference_game=game.conference_game,
        home=TeamRec(sport, home.espn_team_id),
        away=TeamRec(sport, away.espn_team_id),
        home_score=game.home_score,
        away_score=game.away_score,
        box=box,
    )
    v = validate_game(probe)
    if not v.box_ok:
        return v.issues
    _store_box(
        s,
        game.id,
        box,
        {home.espn_team_id: home.id, away.espn_team_id: away.id},
        home.espn_team_id,
        "espn_api",
    )
    return []
