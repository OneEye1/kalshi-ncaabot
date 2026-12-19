"""Validation of provider records before storage.

Policy: never invent or repair data. A game that fails a hard check is not stored;
a box score that fails a consistency check is dropped (the game is kept) and the
issue is reported.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ncaabot.data.schemas import FINAL, BoxRec, GameRec


@dataclass
class ValidationResult:
    game_ok: bool = True
    box_ok: bool = True
    issues: list[str] = field(default_factory=list)


def check_box(b: BoxRec) -> list[str]:
    issues = []
    for made, att, name in ((b.fgm, b.fga, "FG"), (b.fg3m, b.fg3a, "3P"), (b.ftm, b.fta, "FT")):
        if made < 0 or att < 0 or made > att:
            issues.append(f"team {b.espn_team_id}: {name} {made}/{att} invalid")
    if b.fg3m > b.fgm:
        issues.append(f"team {b.espn_team_id}: 3PM {b.fg3m} > FGM {b.fgm}")
    if 2 * b.fgm + b.fg3m + b.ftm != b.points:
        issues.append(
            f"team {b.espn_team_id}: points {b.points} != 2*FGM+3PM+FTM "
            f"({2 * b.fgm + b.fg3m + b.ftm})"
        )
    for name in ("orb", "drb", "trb", "ast", "stl", "blk", "tov", "pf"):
        v = getattr(b, name)
        if v is not None and v < 0:
            issues.append(f"team {b.espn_team_id}: negative {name}")
    if b.orb is not None and b.drb is not None and b.trb is not None and b.orb + b.drb > b.trb:
        # ESPN team totals sometimes include team rebounds in TRB, so only ORB+DRB > TRB is an error
        issues.append(f"team {b.espn_team_id}: ORB+DRB > TRB")
    return issues


def validate_game(g: GameRec) -> ValidationResult:
    r = ValidationResult()
    if g.home.espn_team_id == g.away.espn_team_id:
        r.game_ok = False
        r.issues.append("home and away are the same team")
    if g.season < 2000 or g.season > 2100:
        r.game_ok = False
        r.issues.append(f"implausible season {g.season}")
    if g.status == FINAL:
        if g.home_score is None or g.away_score is None:
            r.game_ok = False
            r.issues.append("final game without scores")
        elif g.home_score < 0 or g.away_score < 0:
            r.game_ok = False
            r.issues.append("negative score")
        elif g.home_score == g.away_score:
            r.game_ok = False
            r.issues.append("final game is tied")

    if g.box:
        ids = {b.espn_team_id for b in g.box}
        if len(g.box) != 2 or ids != {g.home.espn_team_id, g.away.espn_team_id}:
            r.box_ok = False
            r.issues.append(f"box teams {sorted(ids)} do not match game teams")
        else:
            for b in g.box:
                r.issues.extend(check_box(b))
            score = {g.home.espn_team_id: g.home_score, g.away.espn_team_id: g.away_score}
            for b in g.box:
                if score[b.espn_team_id] is not None and score[b.espn_team_id] != b.points:
                    r.issues.append(
                        f"team {b.espn_team_id}: box points {b.points} != score "
                        f"{score[b.espn_team_id]}"
                    )
            if any(i.startswith("team ") for i in r.issues):
                r.box_ok = False
    return r
