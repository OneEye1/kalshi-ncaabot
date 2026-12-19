from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from ncaabot.data.ingest import ingest_games, refresh_d1_teams
from ncaabot.data.schemas import GameRec, TeamRec
from ncaabot.data.team_mapping import (
    AMBIGUOUS,
    CONFLICT,
    MAPPED,
    UNMAPPED,
    Candidate,
    TeamNames,
    load_seed_aliases,
    map_markets,
    match_market,
    normalize,
    parse_rules_teams,
)
from ncaabot.db import repository as repo
from ncaabot.db.models import Base, Game, MarketGameLink, Team, TeamAlias
from ncaabot.db.session import make_engine, session_scope
from ncaabot.marketdata.models import Event, Market, estimated_tip
from ncaabot.sports import Sport

TIP = datetime(2026, 12, 18, 19, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("raw", "norm"),
    [
        ("St. John's", "saint johns"),
        ("Saint Mary's", "saint marys"),
        ("Michigan St.", "michigan state"),
        ("Texas A&M", "texas a and m"),
        ("San José State", "san jose state"),
        ("Hawai'i", "hawaii"),
        ("  LIU ", "liu"),
    ],
)
def test_normalize(raw, norm) -> None:
    assert normalize(raw) == norm


def test_parse_rules_variants() -> None:
    r = (
        "If Northeastern wins the University at Albany vs Northeastern women's college "
        "basketball game originally scheduled for Nov 2, 2026, then the market resolves to Yes."
    )
    assert parse_rules_teams(r) == ("Northeastern", "University at Albany", "Northeastern")
    r2 = (
        "If Saint Mary's wins the Chattanooga at Saint Mary's college basketball game "
        "originally scheduled for Nov 7, 2025"
    )
    assert parse_rules_teams(r2) == ("Saint Mary's", "Chattanooga", "Saint Mary's")
    r3 = "If Bryant wins the University at Albany at Bryant men's college basketball game"
    assert parse_rules_teams(r3) == ("Bryant", "University at Albany", "Bryant")
    assert parse_rules_teams("something else") is None


def _tn(tid, *names) -> TeamNames:
    t = Team(
        id=tid,
        location=names[0],
        short_name=names[0],
        display_name=names[0] + " X",
        abbreviation="",
    )
    return TeamNames.build(t, list(names[1:]))


LCHI, FAU, MIA, MIAOH, OTHER = (
    _tn(1, "Loyola Chicago"),
    _tn(2, "Florida Atlantic"),
    _tn(3, "Miami"),
    _tn(4, "Miami (OH)"),
    _tn(5, "Toledo"),
)


def _c(gid, home, away, dt=TIP, status="scheduled") -> Candidate:
    return Candidate(gid, dt, home, away, status)


def test_exact_match_either_orientation() -> None:
    r = match_market(
        "Florida Atlantic",
        "Loyola Chicago",
        "Florida Atlantic",
        TIP,
        [_c("g1", LCHI, FAU), _c("g2", MIA, OTHER)],
    )
    assert (r.status, r.game_id, r.yes_team_id, r.method) == (MAPPED, "g1", 2, "exact")
    assert r.tip_diff_minutes == 0


def test_no_candidates_unmapped() -> None:
    assert match_market("A", "A", "B", TIP, []).status == UNMAPPED


def test_yes_team_not_in_rules() -> None:
    assert (
        match_market("Zed", "Loyola Chicago", "Florida Atlantic", TIP, [_c("g1", LCHI, FAU)]).status
        == UNMAPPED
    )


def test_duplicate_exact_games_ambiguous_unless_resolvable() -> None:
    two = [_c("g1", LCHI, FAU), _c("g2", FAU, LCHI, TIP + timedelta(hours=10))]
    assert (
        match_market("Loyola Chicago", "Loyola Chicago", "Florida Atlantic", TIP, two).status
        == AMBIGUOUS
    )
    # postponed entry dropped in favour of the played game
    pp = [
        _c("g1", LCHI, FAU, status="postponed"),
        _c("g2", LCHI, FAU, TIP + timedelta(hours=20), status="final"),
    ]
    r = match_market("Loyola Chicago", "Loyola Chicago", "Florida Atlantic", TIP, pp)
    assert (r.status, r.game_id) == (MAPPED, "g2")
    # one at the tip, the other 47h later -> take the one at the tip
    far = [_c("g1", LCHI, FAU), _c("g2", FAU, LCHI, TIP + timedelta(hours=47))]
    r = match_market("Loyola Chicago", "Loyola Chicago", "Florida Atlantic", TIP, far)
    assert (r.status, r.game_id) == (MAPPED, "g1")


def test_fuzzy_requires_clear_margin_and_proximity() -> None:
    r = match_market(
        "Miami FL",
        "Miami FL",
        "Toledo",
        TIP,
        [_c("g1", MIA, OTHER), _c("g2", MIAOH, _tn(6, "Akron"))],
    )
    assert r.status == MAPPED and r.game_id == "g1"
    # same game but far from Kalshi's tip -> fuzzy pass does not look at it
    r = match_market(
        "Miami FL", "Miami FL", "Toledo", TIP, [_c("g1", MIA, OTHER, TIP + timedelta(hours=20))]
    )
    assert r.status == UNMAPPED


def test_uuid_alias_counts_as_exact() -> None:
    r = match_market(
        "Some Odd Name",
        "Some Odd Name",
        "Florida Atlantic",
        TIP,
        [_c("g1", LCHI, FAU)],
        uuid_team_id=1,
    )
    assert (r.status, r.yes_team_id, r.method) == (MAPPED, 1, "exact")


# ----------------------------------------------------------------- DB integration


@pytest.fixture
def engine(tmp_path):
    eng = make_engine(f"sqlite:///{(tmp_path / 'm.db').as_posix()}")
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


def _team(tid, loc):
    return TeamRec(Sport.MBB, tid, loc, "X", f"{loc} X", loc, loc[:4].upper())


def _game(gid, home, away, start, status="scheduled"):
    return GameRec(
        Sport.MBB,
        gid,
        2027,
        2,
        start,
        True,
        status,
        "",
        False,
        False,
        home,
        away,
        None,
        None,
        source="test",
    )


def _market(ticker, event, yes, a, b, tip, uuid):
    rules = f"If {yes} wins the {a} vs {b} men's college basketball game originally scheduled"
    return Market(
        ticker=ticker,
        event_ticker=event,
        status="active",
        rules_primary=rules,
        expected_expiration_time=tip + timedelta(hours=3),
        kalshi_team_id=uuid,
        yes_sub_title=yes,
    )


def _seed(s, uuid_a="uuid-a", uuid_b="uuid-b", espn_start=TIP):
    lchi, fau = _team("2350", "Loyola Chicago"), _team("2226", "Florida Atlantic")
    refresh_d1_teams(s, Sport.MBB, [lchi, fau])
    ingest_games(s, Sport.MBB, [_game("401", lchi, fau, espn_start)])
    repo.upsert_series(
        s,
        __import__("ncaabot.marketdata.models", fromlist=["Series"]).Series(
            ticker="KXNCAAMBGAME", fee_type="quadratic", fee_multiplier=Decimal(1)
        ),
    )
    repo.upsert_event(s, Event(event_ticker="E1", series_ticker="KXNCAAMBGAME"))
    s.flush()
    for t, yes, u in (
        ("E1-LCHI", "Loyola Chicago", uuid_a),
        ("E1-FAU", "Florida Atlantic", uuid_b),
    ):
        repo.upsert_market(
            s, _market(t, "E1", yes, "Loyola Chicago", "Florida Atlantic", TIP, u), "KXNCAAMBGAME"
        )
    s.flush()


def test_map_markets_end_to_end_learns_uuid_aliases(engine) -> None:
    with session_scope(engine) as s:
        _seed(s)
        counts = map_markets(s)
        assert counts["mapped"] == 2 and counts["event_conflicts"] == 0
        link = s.get(MarketGameLink, "E1-FAU")
        assert link.game_id == "mbb:401" and link.method == "exact"
        assert s.get(Team, link.yes_team_id).espn_team_id == "2226"
        aliases = {
            a.alias for a in s.scalars(select(TeamAlias).where(TeamAlias.source == "kalshi_uuid"))
        }
        assert aliases == {"uuid-a", "uuid-b"}


def test_event_markets_must_agree(engine) -> None:
    # both markets carry the same Kalshi team UUID -> second is a UUID conflict
    with session_scope(engine) as s:
        _seed(s, uuid_a="same", uuid_b="same")
        map_markets(s)
        statuses = {t: s.get(MarketGameLink, t).status for t in ("E1-LCHI", "E1-FAU")}
        assert CONFLICT in statuses.values()


def test_espn_tip_mismatch_is_recorded(engine) -> None:
    with session_scope(engine) as s:
        _seed(s, espn_start=TIP + timedelta(hours=2))
        map_markets(s)
        assert s.get(MarketGameLink, "E1-LCHI").tip_diff_minutes == -120


def test_seed_aliases(engine, tmp_path) -> None:
    f = tmp_path / "aliases.csv"
    f.write_text("# comment\nmbb,kalshi_name,Loyola-Chicago Ramblers,2350,test\n", encoding="utf-8")
    with session_scope(engine) as s:
        _seed(s)
        assert load_seed_aliases(s, f) == 1
        assert load_seed_aliases(s, f) == 1  # idempotent
        a = s.scalars(select(TeamAlias).where(TeamAlias.source == "kalshi_name")).one()
        assert a.alias == "loyola chicago ramblers" and a.method == "manual"
        f.write_text("mbb,kalshi_name,Nobody,999999,x\n", encoding="utf-8")
        assert load_seed_aliases(s, f) == 0  # unknown team skipped
        with pytest.raises(ValueError):
            load_seed_aliases(s, f, strict=True)


def test_estimated_tip_offset() -> None:
    assert estimated_tip(TIP + timedelta(hours=3)) == TIP
    assert estimated_tip(None) is None


def test_games_keyed_by_sport(engine) -> None:
    """Old ESPN game IDs repeat across men's and women's; both must be storable."""
    with session_scope(engine) as s:
        a, b = _team("1", "A"), _team("2", "B")
        ingest_games(s, Sport.MBB, [_game("300440294", a, b, TIP)])
        w = GameRec(
            Sport.WBB,
            "300440294",
            2010,
            2,
            TIP,
            True,
            "scheduled",
            "",
            False,
            False,
            TeamRec(Sport.WBB, "1", "A"),
            TeamRec(Sport.WBB, "2", "B"),
            None,
            None,
        )
        ingest_games(s, Sport.WBB, [w])
        assert {g.id for g in s.scalars(select(Game))} == {"mbb:300440294", "wbb:300440294"}
