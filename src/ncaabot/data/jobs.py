"""Data jobs: D1 team refresh, historical game backfill, rolling schedule/result updates."""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Engine, select

from ncaabot.data.ingest import IngestStats, ingest_games, refresh_d1_teams, store_box
from ncaabot.data.providers.espn import EspnProvider
from ncaabot.data.providers.sdv import SdvProvider
from ncaabot.data.schemas import FINAL
from ncaabot.db.models import Game, JobRun, TeamGameStats
from ncaabot.db.session import session_scope
from ncaabot.sports import Sport

log = logging.getLogger(__name__)
ET = ZoneInfo("America/New_York")


def current_season(today: date) -> int:
    """ESPN season label (ending year): Nov 2026 - Apr 2027 -> 2027."""
    return today.year + 1 if today.month >= 7 else today.year


def _record(
    engine: Engine, job: str, detail: dict, status: str = "ok", started: datetime | None = None
) -> None:
    with session_scope(engine) as s:
        s.add(
            JobRun(
                job=job,
                started_at=started or datetime.now(UTC),
                finished_at=datetime.now(UTC),
                status=status,
                detail=detail,
            )
        )


def refresh_teams(espn: EspnProvider, engine: Engine, sport: Sport) -> int:
    teams = espn.d1_teams(sport)
    with session_scope(engine) as s:
        n = refresh_d1_teams(s, sport, teams)
    _record(engine, f"refresh_teams_{sport}", {"d1_teams": n})
    return n


def backfill_seasons(
    sdv: SdvProvider,
    engine: Engine,
    sport: Sport,
    seasons: list[int],
    max_age_h: float | None = None,
) -> dict[int, dict]:
    out = {}
    for season in seasons:
        started = datetime.now(UTC)
        games, parse_errors = sdv.season_games(sport, season, max_age_h=max_age_h)
        with session_scope(engine) as s:
            st = ingest_games(s, sport, games)
        detail = st.summary() | {
            "parse_errors": len(parse_errors),
            "sample_issues": st.issues[:20] + parse_errors[:5],
        }
        _record(engine, f"backfill_games_{sport}", {"season": season, **detail}, started=started)
        log.info("%s %s: %s", sport, season, st.summary())
        out[season] = detail
    return out


def update_recent(
    espn: EspnProvider,
    engine: Engine,
    sport: Sport,
    days_back: int = 3,
    days_ahead: int = 7,
    today: date | None = None,
    box_lookback_days: int = 14,
) -> dict:
    """Refresh schedules/results around today and fetch missing box scores."""
    started = datetime.now(UTC)
    today = today or datetime.now(ET).date()
    total = IngestStats()
    parse_errors: list[str] = []
    for i in range(-days_back, days_ahead + 1):
        day = today + timedelta(days=i)
        games, errs = espn.scoreboard(sport, day)
        parse_errors += errs
        with session_scope(engine) as s:
            st = ingest_games(s, sport, games)
        for k in ("games_seen", "games_stored", "games_rejected", "teams_created"):
            setattr(total, k, getattr(total, k) + getattr(st, k))
        total.issues += st.issues

    since = datetime.now(UTC) - timedelta(days=box_lookback_days)
    with session_scope(engine) as s:
        missing = list(
            s.scalars(
                select(Game.espn_game_id)
                .outerjoin(TeamGameStats, TeamGameStats.game_id == Game.id)
                .where(Game.sport == sport, Game.status == FINAL, Game.start_time >= since)
                .where(TeamGameStats.game_id.is_(None))
            )
        )
    box_ok = box_bad = 0
    for gid in missing:
        box = espn.box_score(sport, gid)
        if not box:
            box_bad += 1
            continue
        with session_scope(engine) as s:
            issues = store_box(s, sport, gid, box)
        if issues:
            box_bad += 1
            total.issues += [f"{gid}: {i}" for i in issues]
        else:
            box_ok += 1
    detail = total.summary() | {
        "boxes_fetched": box_ok,
        "boxes_unavailable_or_invalid": box_bad,
        "parse_errors": len(parse_errors),
        "sample_issues": total.issues[:20] + parse_errors[:5],
    }
    _record(engine, f"update_games_{sport}", detail, started=started)
    return detail
