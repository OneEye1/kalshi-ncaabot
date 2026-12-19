"""Continuous recording of real Kalshi NCAA prices (read-only).

Each cycle:

* every ``listing_interval_s``: list open markets/events for both NCAA series, upsert
  them, store a top-of-book snapshot for every market whose quote changed (or whose
  last stored snapshot is older than ``heartbeat_s``), map new markets to ESPN games;
* order books for markets whose tip-off is within ``book_lookahead``, fetched more
  often as tip approaches (``book_tiers``) and stored when changed or on heartbeat;
* every ``settle_interval_s``: refresh markets past their tip that are not settled.

Snapshots are deduplicated, so "no new row" means "unchanged", and the hourly heartbeat
row proves the recorder was alive. Each listing cycle writes a ``job_runs`` row.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Engine, select

from ncaabot.data.team_mapping import map_markets
from ncaabot.db import repository as repo
from ncaabot.db.models import Game, JobRun, KalshiMarket, MarketGameLink
from ncaabot.db.session import session_scope
from ncaabot.marketdata.kalshi_public import NCAA_SERIES, KalshiPublicClient
from ncaabot.marketdata.models import Market, OrderBook, estimated_tip

log = logging.getLogger(__name__)

SETTLED_STATUSES = frozenset({"settled", "finalized"})


@dataclass
class RecorderConfig:
    listing_interval_s: float = 300
    heartbeat_s: float = 3600
    settle_interval_s: float = 3600
    book_depth: int = 25
    book_lookahead: timedelta = timedelta(hours=96)
    book_grace_after_tip: timedelta = timedelta(minutes=15)
    # (time-to-tip upper bound, fetch interval seconds), checked in order
    book_tiers: tuple[tuple[timedelta, float], ...] = field(
        default_factory=lambda: (
            (timedelta(minutes=45), 120),
            (timedelta(hours=3), 300),
            (timedelta(hours=24), 900),
            (timedelta.max, 3600),
        )
    )
    loop_tick_s: float = 15


def _market_sig(m: Market) -> tuple:
    return (
        m.status,
        m.yes_bid,
        m.yes_bid_size,
        m.yes_ask,
        m.yes_ask_size,
        m.no_bid,
        m.no_ask,
        m.last_price,
        m.volume,
        m.open_interest,
    )


def _book_sig(b: OrderBook) -> tuple:
    return (
        tuple((lv.price, lv.size) for lv in b.yes_bids),
        tuple((lv.price, lv.size) for lv in b.no_bids),
    )


class PriceRecorder:
    def __init__(
        self,
        client: KalshiPublicClient,
        engine: Engine,
        config: RecorderConfig | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.k, self.engine = client, engine
        self.cfg = config or RecorderConfig()
        self.clock = clock
        self._mkt_stored: dict[str, tuple[tuple, datetime]] = {}
        self._book_stored: dict[str, tuple[tuple, datetime]] = {}
        self._book_fetched: dict[str, datetime] = {}
        self._last_listing: datetime | None = None
        self._last_settle: datetime | None = None
        self._series_done = False
        # Extra periodic jobs: name -> (interval_s, fn). Failures are logged, not fatal.
        self.periodic: dict[str, tuple[float, Callable[[], Any]]] = {}
        self._periodic_last: dict[str, datetime] = {}

    # -- listing -------------------------------------------------------------------
    def _due(self, sig_store: dict, ticker: str, sig: tuple, now: datetime) -> bool:
        prev = sig_store.get(ticker)
        return (
            prev is None
            or prev[0] != sig
            or (now - prev[1]).total_seconds() >= self.cfg.heartbeat_s
        )

    def listing_cycle(self, now: datetime) -> dict[str, Any]:
        stats: dict[str, Any] = {}
        with session_scope(self.engine) as s:
            if not self._series_done:
                for st in NCAA_SERIES:
                    repo.upsert_series(s, self.k.get_series(st))
                s.flush()
                self._series_done = True
            new_tickers: list[str] = []
            for st in NCAA_SERIES:
                markets = list(self.k.iter_markets(series_ticker=st, status="open"))
                events = {
                    e.event_ticker: e for e in self.k.iter_events(series_ticker=st, status="open")
                }
                for et in {m.event_ticker for m in markets} - events.keys():
                    events[et] = self.k.get_event(et)[0]
                for e in events.values():
                    repo.upsert_event(s, e)
                s.flush()
                known = set(
                    s.scalars(
                        select(KalshiMarket.ticker).where(
                            KalshiMarket.ticker.in_([m.ticker for m in markets])
                        )
                    )
                )
                stored = 0
                for m in markets:
                    repo.upsert_market(s, m, st)
                    if m.ticker not in known:
                        new_tickers.append(m.ticker)
                s.flush()
                for m in markets:
                    sig = _market_sig(m)
                    if self._due(self._mkt_stored, m.ticker, sig, now):
                        repo.add_market_snapshot(s, m, now)
                        self._mkt_stored[m.ticker] = (sig, now)
                        stored += 1
                stats[st] = {"open": len(markets), "snapshots": stored}
            # Map new markets and any open market without a 'mapped' link.
            unmapped = list(
                s.scalars(
                    select(KalshiMarket.ticker)
                    .outerjoin(MarketGameLink, MarketGameLink.ticker == KalshiMarket.ticker)
                    .where(KalshiMarket.status == "active")
                    .where((MarketGameLink.ticker.is_(None)) | (MarketGameLink.status != "mapped"))
                )
            )
            stats["new_markets"] = len(new_tickers)
            stats["mapping"] = map_markets(s, unmapped) if unmapped else {}
        return stats

    # -- order books ---------------------------------------------------------------
    def _book_interval(self, to_tip: timedelta) -> float:
        for bound, interval in self.cfg.book_tiers:
            if to_tip <= bound:
                return interval
        return self.cfg.book_tiers[-1][1]

    def book_cycle(self, now: datetime) -> int:
        """Tip time = mapped ESPN start, else Kalshi's expected_expiration - 3h."""
        with session_scope(self.engine) as s:
            rows = s.execute(
                select(
                    KalshiMarket.ticker,
                    KalshiMarket.expected_expiration_time,
                    KalshiMarket.status,
                    Game.start_time,
                )
                .outerjoin(
                    MarketGameLink,
                    (MarketGameLink.ticker == KalshiMarket.ticker)
                    & (MarketGameLink.status == "mapped"),
                )
                .outerjoin(Game, Game.id == MarketGameLink.game_id)
                .where(KalshiMarket.status == "active")
            ).all()
        due = []
        for ticker, exp, status, espn_start in rows:
            tip = espn_start or estimated_tip(exp)
            if tip is None or not (
                now - self.cfg.book_grace_after_tip <= tip <= now + self.cfg.book_lookahead
            ):
                continue
            last = self._book_fetched.get(ticker)
            if last is None or (now - last).total_seconds() >= self._book_interval(tip - now):
                due.append((tip, ticker, status))
        due.sort()  # nearest tip first
        stored = 0
        for _tip, ticker, status in due:
            book = self.k.get_orderbook(ticker, depth=self.cfg.book_depth)
            self._book_fetched[ticker] = now
            sig = _book_sig(book)
            if self._due(self._book_stored, ticker, sig, book.fetched_at):
                with session_scope(self.engine) as s:
                    repo.add_orderbook_snapshot(s, book, status)
                self._book_stored[ticker] = (sig, book.fetched_at)
                stored += 1
        return stored

    # -- settlements ---------------------------------------------------------------
    def settle_cycle(self, now: datetime) -> int:
        with session_scope(self.engine) as s:
            rows = s.execute(
                select(KalshiMarket.ticker, KalshiMarket.series_ticker)
                .where(KalshiMarket.status.not_in(SETTLED_STATUSES))
                .where(KalshiMarket.expected_expiration_time < now)
            ).all()
        n = 0
        for ticker, series in rows:
            m = self.k.get_market(ticker)
            with session_scope(self.engine) as s:
                repo.upsert_market(s, m, series)
            n += 1
        return n

    # -- loop ----------------------------------------------------------------------
    def tick(self) -> dict[str, Any]:
        now = self.clock()
        out: dict[str, Any] = {}
        if (
            self._last_listing is None
            or (now - self._last_listing).total_seconds() >= self.cfg.listing_interval_s
        ):
            run = self._start_job("record_listing", now)
            try:
                out["listing"] = self.listing_cycle(now)
                self._last_listing = now
                self._finish_job(run, "ok", out["listing"])
            except Exception as e:
                self._finish_job(run, "error", {"error": repr(e)[:500]})
                raise
        out["books_stored"] = self.book_cycle(now)
        if (
            self._last_settle is None
            or (now - self._last_settle).total_seconds() >= self.cfg.settle_interval_s
        ):
            out["settled_refreshed"] = self.settle_cycle(now)
            self._last_settle = now
        for name, (interval, fn) in self.periodic.items():
            last = self._periodic_last.get(name)
            if last is None or (now - last).total_seconds() >= interval:
                self._periodic_last[name] = now
                try:
                    out[name] = fn()
                except Exception as e:  # keep recording prices even if ESPN is down
                    log.exception("periodic job %s failed", name)
                    out[name] = {"error": repr(e)[:300]}
        return out

    def run(self, stop: threading.Event) -> None:
        backoff = 0.0
        while not stop.is_set():
            try:
                out = self.tick()
                if out.get("listing") or out.get("books_stored"):
                    log.info("recorder: %s", out)
                backoff = 0.0
            except Exception:
                backoff = min(max(backoff * 2, 30.0), 900.0)
                log.exception("recorder cycle failed; retrying in %.0fs", backoff)
            stop.wait(backoff or self.cfg.loop_tick_s)

    def _start_job(self, job: str, now: datetime) -> int:
        with session_scope(self.engine) as s:
            r = JobRun(job=job, started_at=now)
            s.add(r)
            s.flush()
            return r.id

    def _finish_job(self, run_id: int, status: str, detail: dict) -> None:
        with session_scope(self.engine) as s:
            r = s.get(JobRun, run_id)
            r.status, r.finished_at, r.detail = status, datetime.now(UTC), detail
