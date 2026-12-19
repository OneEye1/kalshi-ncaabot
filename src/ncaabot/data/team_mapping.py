"""Kalshi market <-> ESPN game/team mapping.

A Kalshi NCAA market is "Team X wins" for one game. To trade it we must know, without
doubt, which ESPN game it is and which ESPN team X is. The matcher:

1. parses both team names from the market's rules text (``"If X wins the A vs B
   men's college basketball game ..."``),
2. takes ESPN games of the same sport whose start is within ``window`` of Kalshi's
   ``occurrence_datetime``,
3. scores both orientations of each candidate game by name similarity (exact
   normalised names and learned aliases count as 1.0),
4. accepts only a clear winner (see ``match_market``). Everything else is stored as
   ``ambiguous`` / ``unmapped`` and is never traded.

Learned aliases (Kalshi team UUID and Kalshi name -> team) speed up later matches,
and a UUID that points at two different ESPN teams marks the link as ``conflict``.
"""

from __future__ import annotations

import bisect
import csv
import logging
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ncaabot.db.models import Game, KalshiMarket, MarketGameLink, Team, TeamAlias
from ncaabot.marketdata.models import estimated_tip
from ncaabot.sports import Sport, sport_for_series

log = logging.getLogger(__name__)

MAPPED, AMBIGUOUS, UNMAPPED, CONFLICT = "mapped", "ambiguous", "unmapped", "conflict"
SRC_NAME, SRC_UUID = "kalshi_name", "kalshi_uuid"

_RULES_RE = re.compile(
    r"If (?P<yes>.+?) wins the (?P<matchup>.+?) (?:(?:men's|women's) )?college basketball game",
    re.IGNORECASE,
)
_SEP_RE = re.compile(r" (?:vs\.?|at|@) ", re.IGNORECASE)


def normalize(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = s.lower().replace("&", " and ")
    s = re.sub(r"['’`.]", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    toks = s.split()
    if not toks:
        return ""
    if toks[0] in {"st", "saint"}:
        toks[0] = "saint"
    toks = ["state" if (t == "st" and i > 0) else t for i, t in enumerate(toks)]
    return " ".join(toks)


def parse_rules_teams(rules: str) -> tuple[str, str, str] | None:
    """(yes_team, team_a, team_b) from Kalshi rules text, or None."""
    m = _RULES_RE.search(rules or "")
    if not m:
        return None
    yes, matchup = m["yes"].strip(), m["matchup"].strip()
    # Names can contain a separator word ("University at Albany"), so try every split
    # and prefer the one where a side equals the YES team.
    splits = [
        (matchup[: s.start()].strip(), matchup[s.end() :].strip())
        for s in _SEP_RE.finditer(matchup)
    ]
    if not splits:
        return None
    n_yes = normalize(yes)
    for a, b in splits:
        if n_yes in (normalize(a), normalize(b)):
            return yes, a, b
    return yes, splits[0][0], splits[0][1]


@dataclass(frozen=True)
class TeamNames:
    team_id: int
    names: frozenset[str]  # normalised exact names (incl. aliases)
    fuzzy: tuple[str, ...]  # normalised strings for similarity

    @classmethod
    def build(cls, t: Team, aliases: list[str]) -> TeamNames:
        exact = {
            normalize(x) for x in (t.location, t.short_name, t.display_name, t.abbreviation) if x
        }
        exact |= {normalize(a) for a in aliases}
        exact.discard("")
        fuzzy = tuple(
            n
            for n in (normalize(t.location), normalize(t.short_name), normalize(t.display_name))
            if n
        )
        return cls(t.id, frozenset(exact), fuzzy)

    def score(self, name: str) -> tuple[float, bool]:
        return self.score_norm(normalize(name))

    def score_norm(self, n: str) -> tuple[float, bool]:
        if n in self.names:
            return 1.0, True
        best = max((SequenceMatcher(None, n, f).ratio() for f in self.fuzzy), default=0.0)
        return best, False


@dataclass(frozen=True)
class Candidate:
    game_id: str
    start_time: datetime
    home: TeamNames
    away: TeamNames
    status: str = "scheduled"


@dataclass
class MatchResult:
    status: str
    game_id: str | None = None
    yes_team_id: int | None = None
    method: str = ""
    confidence: float | None = None
    tip_diff_minutes: float | None = None  # Kalshi-estimated tip - ESPN start
    detail: dict = field(default_factory=dict)


def match_market(
    yes_name: str,
    name_a: str,
    name_b: str,
    ref_tip: datetime,
    candidates: list[Candidate],
    uuid_team_id: int | None = None,
    fuzzy_window: timedelta = timedelta(hours=6),
) -> MatchResult:
    """Pure matching logic (no DB).

    Pass 1 (exact): a game whose two teams match the names exactly (normalised name,
    learned alias, or known Kalshi team UUID). Unique -> mapped; several -> ambiguous.
    Pass 2 (fuzzy), only within ``fuzzy_window`` of Kalshi's tip time: similarity
    scoring; accepted only with a clear margin over every other game.
    """
    n_yes = normalize(yes_name)
    n_a, n_b = normalize(name_a), normalize(name_b)
    if n_a == n_yes and n_b != n_yes:
        n_opp = n_b
    elif n_b == n_yes and n_a != n_yes:
        n_opp = n_a
    else:
        return MatchResult(
            UNMAPPED,
            detail={
                "reason": "yes team not identifiable in rules",
                "yes": yes_name,
                "a": name_a,
                "b": name_b,
            },
        )
    if not candidates:
        return MatchResult(UNMAPPED, detail={"reason": "no ESPN games near tip time"})

    def ex_yes(t: TeamNames) -> bool:
        return n_yes in t.names or (uuid_team_id is not None and t.team_id == uuid_team_id)

    def ex_opp(t: TeamNames) -> bool:
        return n_opp in t.names

    def diff(c: Candidate) -> float:
        return round((ref_tip - c.start_time).total_seconds() / 60.0, 1)

    # Pass 1: exact
    exact = [
        (c, y)
        for c in candidates
        for y, o in ((c.home, c.away), (c.away, c.home))
        if ex_yes(y) and ex_opp(o)
    ]
    if exact:
        chosen = _resolve_exact_duplicates(exact, ref_tip)
        if chosen is None:
            return MatchResult(
                AMBIGUOUS,
                detail={
                    "reason": "same teams in another nearby game",
                    "games": sorted({c.game_id for c, _ in exact}),
                },
            )
        c, y = chosen
        return MatchResult(
            MAPPED,
            c.game_id,
            y.team_id,
            "exact",
            1.0,
            diff(c),
            {"candidates": len(candidates), "exact_games": len(exact)},
        )

    # Pass 2: fuzzy, near Kalshi's tip time only
    near = [c for c in candidates if abs(c.start_time - ref_tip) <= fuzzy_window]
    if not near:
        return MatchResult(UNMAPPED, detail={"reason": "no exact match and no game near tip"})
    cache: dict[tuple[int, str], tuple[float, bool]] = {}

    def sc(t: TeamNames, n: str) -> tuple[float, bool]:
        k = (t.team_id, n)
        if k not in cache:
            cache[k] = t.score_norm(n)
        return cache[k]

    scored = []  # (combined, game, yes_team, opp_team, yes_exact, opp_exact, s_yes, s_opp)
    for c in near:
        for yes_t, opp_t in ((c.home, c.away), (c.away, c.home)):
            s_yes, e_yes = (1.0, True) if ex_yes(yes_t) else sc(yes_t, n_yes)
            s_opp, e_opp = sc(opp_t, n_opp)
            scored.append((min(s_yes, s_opp), c, yes_t, opp_t, e_yes, e_opp, s_yes, s_opp))
    scored.sort(
        key=lambda x: (x[0], -abs((x[1].start_time - ref_tip).total_seconds())), reverse=True
    )
    combined, c, yes_t, opp_t, e_yes, e_opp, s_yes, s_opp = scored[0]
    others = [x for x in scored if x[1].game_id != c.game_id]
    second = others[0][0] if others else 0.0
    detail = {
        "best": round(combined, 3),
        "second": round(second, 3),
        "s_yes": round(s_yes, 3),
        "s_opp": round(s_opp, 3),
        "candidates": len(near),
    }
    method, conf = None, combined
    if combined >= 0.80 and combined - second >= 0.15:
        method = "fuzzy"
    elif (e_yes or e_opp) and min(s_yes, s_opp) >= 0.5:
        exact_team = yes_t.team_id if e_yes else opp_t.team_id
        # The exactly-matched team must not play any other game in the wide window.
        in_other = any(
            exact_team in (g.home.team_id, g.away.team_id)
            for g in candidates
            if g.game_id != c.game_id
        )
        if not in_other:
            method, conf = "partial", 0.5 + 0.5 * min(s_yes, s_opp)
    if method is None:
        detail["reason"] = "no clear match"
        return MatchResult(AMBIGUOUS if combined >= 0.5 else UNMAPPED, detail=detail)
    return MatchResult(MAPPED, c.game_id, yes_t.team_id, method, round(conf, 3), diff(c), detail)


SEED_ALIASES = Path(__file__).resolve().parents[3] / "config" / "team_aliases.csv"


def load_seed_aliases(s: Session, path: Path = SEED_ALIASES, strict: bool = False) -> int:
    """Upsert hand-reviewed aliases from ``config/team_aliases.csv``. Returns rows loaded.

    Rows whose ESPN team is not in the database are skipped with a warning (teams may not
    be loaded yet), or raise with ``strict=True``.
    """
    if not path.exists():
        return 0
    n = 0
    lines = [
        ln
        for ln in path.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.lstrip().startswith("#")
    ]
    for row in csv.reader(lines):
        sport, source, alias, espn_id = (x.strip() for x in row[:4])
        team = s.scalar(select(Team).where(Team.sport == sport, Team.espn_team_id == espn_id))
        if team is None:
            msg = f"seed alias {row}: ESPN team {sport}/{espn_id} not in database"
            if strict:
                raise ValueError(msg)
            log.warning(msg)
            continue
        key = normalize(alias)
        a = s.scalar(
            select(TeamAlias).where(
                TeamAlias.sport == sport, TeamAlias.source == source, TeamAlias.alias == key
            )
        )
        if a is None:
            s.add(
                TeamAlias(sport=sport, source=source, alias=key, team_id=team.id, method="manual")
            )
        elif a.team_id != team.id or a.method != "manual":
            a.team_id, a.method = team.id, "manual"
        n += 1
    s.flush()
    return n


def _resolve_exact_duplicates(
    exact: list[tuple[Candidate, TeamNames]], ref_tip: datetime
) -> tuple[Candidate, TeamNames] | None:
    """Pick one game when the same two teams appear more than once in the window.

    1. Drop postponed/canceled ESPN entries if a played/scheduled one exists.
    2. If exactly one remaining game is within 3h of Kalshi's tip and every other is at
       least 24h away, take it. Otherwise give up (ambiguous).
    """
    if len({c.game_id for c, _ in exact}) == 1:
        return exact[0]
    live = [x for x in exact if x[0].status not in ("postponed", "canceled")]
    pool = live or exact
    if len({c.game_id for c, _ in pool}) == 1:
        return pool[0]
    near = [x for x in pool if abs(x[0].start_time - ref_tip) <= timedelta(hours=3)]
    far_ok = all(
        abs(x[0].start_time - ref_tip) >= timedelta(hours=24) for x in pool if x not in near
    )
    if len({c.game_id for c, _ in near}) == 1 and far_ok:
        return near[0]
    return None


class Mapper:
    """DB-backed mapper for one sport.

    Candidate window: ``before``/``after`` the Kalshi-estimated tip. ``after`` is wide
    because Kalshi keeps a market open if a delayed game starts within 48h.
    """

    def __init__(
        self,
        s: Session,
        sport: Sport,
        before: timedelta = timedelta(hours=30),
        after: timedelta = timedelta(hours=54),
        learn_threshold: float = 0.8,
    ) -> None:
        self.s, self.sport, self.learn_threshold = s, sport, learn_threshold
        self.before, self.after = before, after
        self.reload()

    def reload(self) -> None:
        aliases: dict[int, list[str]] = defaultdict(list)
        self.uuid_alias: dict[str, int] = {}
        self.name_alias: dict[str, int] = {}
        for a in self.s.scalars(select(TeamAlias).where(TeamAlias.sport == self.sport)):
            if a.source == SRC_UUID:
                self.uuid_alias[a.alias] = a.team_id
            elif a.source == SRC_NAME:
                aliases[a.team_id].append(a.alias)
                self.name_alias[a.alias] = a.team_id
        self.names = {
            t.id: TeamNames.build(t, aliases.get(t.id, []))
            for t in self.s.scalars(select(Team).where(Team.sport == self.sport))
        }
        # All games of the sport in memory, sorted by start (one query, then bisect).
        rows = self.s.execute(
            select(Game.id, Game.start_time, Game.home_team_id, Game.away_team_id, Game.status)
            .where(Game.sport == self.sport)
            .order_by(Game.start_time)
        ).all()
        self._starts = [r.start_time for r in rows]
        self._games = [
            Candidate(
                r.id, r.start_time, self.names[r.home_team_id], self.names[r.away_team_id], r.status
            )
            for r in rows
        ]

    def candidates(self, ref_tip: datetime) -> list[Candidate]:
        lo = bisect.bisect_left(self._starts, ref_tip - self.before)
        hi = bisect.bisect_right(self._starts, ref_tip + self.after)
        return self._games[lo:hi]

    def _learn(self, source: str, alias: str, team_id: int) -> None:
        store = self.uuid_alias if source == SRC_UUID else self.name_alias
        if alias in store:
            return
        self.s.add(
            TeamAlias(
                sport=self.sport, source=source, alias=alias, team_id=team_id, method="learned"
            )
        )
        store[alias] = team_id

    def map_market(self, m: KalshiMarket) -> MatchResult:
        parsed = parse_rules_teams(m.rules_primary)
        if parsed is None:
            return MatchResult(UNMAPPED, detail={"reason": "rules text not parseable"})
        # expected_expiration_time = scheduled tip + 3h and stays put when a game moves;
        # occurrence_datetime is missing on archived markets and can move. See
        # marketdata.models.KALSHI_EXPIRATION_AFTER_TIP.
        tip = estimated_tip(m.expected_expiration_time)
        if tip is None:
            return MatchResult(UNMAPPED, detail={"reason": "no expected_expiration_time"})
        yes_name, a, b = parsed
        uuid_tid = self.uuid_alias.get(m.kalshi_team_id) if m.kalshi_team_id else None
        r = match_market(yes_name, a, b, tip, self.candidates(tip), uuid_tid)
        if r.status == MAPPED:
            if uuid_tid is not None and uuid_tid != r.yes_team_id:
                r.detail["reason"] = f"Kalshi team UUID already mapped to team {uuid_tid}"
                r.status = CONFLICT
            elif (r.confidence or 0) >= self.learn_threshold:
                if m.kalshi_team_id:
                    self._learn(SRC_UUID, m.kalshi_team_id, r.yes_team_id)
                n = normalize(yes_name)
                if n not in self.names[r.yes_team_id].names:
                    self._learn(SRC_NAME, n, r.yes_team_id)
        return r


def save_link(s: Session, ticker: str, r: MatchResult) -> MarketGameLink:
    return _apply(s, s.get(MarketGameLink, ticker) or MarketGameLink(ticker=ticker), r)


def _apply(s: Session, link: MarketGameLink, r: MatchResult) -> MarketGameLink:
    link.status, link.game_id, link.yes_team_id = r.status, r.game_id, r.yes_team_id
    link.method, link.confidence, link.tip_diff_minutes = r.method, r.confidence, r.tip_diff_minutes
    link.detail = r.detail
    s.add(link)
    return link


def check_event_consistency(
    links: dict[str, MarketGameLink], markets: dict[str, KalshiMarket]
) -> int:
    """Both markets of an event must map to the same game with different YES teams."""
    by_event: dict[str, list[str]] = defaultdict(list)
    for t, m in markets.items():
        by_event[m.event_ticker].append(t)
    n_conflicts = 0
    for tickers in by_event.values():
        ls = [links[t] for t in tickers if t in links and links[t].status == MAPPED]
        if len(ls) < 2:
            continue
        games = {x.game_id for x in ls}
        teams = [x.yes_team_id for x in ls]
        if len(games) > 1 or len(set(teams)) != len(teams):
            for x in ls:
                x.status = CONFLICT
                x.detail = {**x.detail, "reason": "event markets disagree"}
                n_conflicts += 1
    return n_conflicts


def map_markets(s: Session, tickers: list[str] | None = None, remap: bool = False) -> dict:
    """Map Kalshi markets (all unmapped ones, or ``tickers``). Returns counts by status."""
    load_seed_aliases(s)
    q = select(KalshiMarket)
    if tickers is not None:
        q = q.where(KalshiMarket.ticker.in_(tickers))
    markets = {m.ticker: m for m in s.scalars(q)}
    existing = {link.ticker: link for link in s.scalars(select(MarketGameLink))}
    mappers: dict[Sport, Mapper] = {}
    links: dict[str, MarketGameLink] = {}
    counts: dict[str, int] = defaultdict(int)
    with s.no_autoflush:
        _map_all(s, markets, existing, mappers, links, counts, remap)
    counts["event_conflicts"] = check_event_consistency(links, markets)
    s.flush()
    return dict(counts)


def _map_all(
    s: Session,
    markets: dict[str, KalshiMarket],
    existing: dict[str, MarketGameLink],
    mappers: dict[Sport, Mapper],
    links: dict[str, MarketGameLink],
    counts: dict[str, int],
    remap: bool,
) -> None:
    for m in sorted(
        markets.values(),
        key=lambda m: (
            m.expected_expiration_time is None,
            m.expected_expiration_time or datetime.min.replace(tzinfo=UTC),
        ),
    ):
        old = existing.get(m.ticker)
        if old is not None and old.status == MAPPED and not remap:
            links[m.ticker] = old
            continue
        try:
            sport = sport_for_series(m.series_ticker)
        except ValueError:
            continue
        mapper = mappers.get(sport) or mappers.setdefault(sport, Mapper(s, sport))
        r = mapper.map_market(m)
        link = existing.get(m.ticker) or MarketGameLink(ticker=m.ticker)
        links[m.ticker] = _apply(s, link, r)
        counts[r.status] += 1
