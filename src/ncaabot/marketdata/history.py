"""Backfill of settled Kalshi NCAA markets and their hourly bid/ask candles (read-only).

Markets settled before Kalshi's historical cutoff are served by ``/historical/...``;
later ones by the live endpoints. The candle backfill is resumable via
``kalshi_backfill_state``.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import Engine, select

from ncaabot.data.team_mapping import parse_rules_teams
from ncaabot.db import repository as repo
from ncaabot.db.models import KalshiBackfillState, KalshiCandle, KalshiEvent, KalshiMarket
from ncaabot.db.session import session_scope
from ncaabot.marketdata.kalshi_public import NCAA_SERIES, KalshiPublicClient
from ncaabot.marketdata.models import Candlestick, Event, Market

log = logging.getLogger(__name__)


def _event_from_market(m: Market, series: str) -> Event:
    parsed = parse_rules_teams(m.rules_primary)
    title = f"{parsed[1]} vs {parsed[2]}" if parsed else ""
    return Event(event_ticker=m.event_ticker, series_ticker=series, title=title)


def backfill_markets(k: KalshiPublicClient, engine: Engine) -> dict[str, int]:
    """Store all settled NCAA markets (historical archive + recently settled)."""
    out = {}
    for series in NCAA_SERIES:
        markets = list(k.iter_historical_markets(series_ticker=series))
        markets += list(k.iter_markets(series_ticker=series, status="settled"))
        with session_scope(engine) as s:
            repo.upsert_series(s, k.get_series(series))
            s.flush()
            known_events = set(
                s.scalars(
                    select(KalshiEvent.event_ticker).where(KalshiEvent.series_ticker == series)
                )
            )
            for m in markets:
                if m.event_ticker not in known_events:
                    repo.upsert_event(s, _event_from_market(m, series))
                    known_events.add(m.event_ticker)
            s.flush()
            for m in markets:
                repo.upsert_market(s, m, series)
        out[series] = len(markets)
        log.info("backfilled %d settled markets for %s", len(markets), series)
    return out


def _candle_row(ticker: str, period: int, c: Candlestick) -> KalshiCandle:
    return KalshiCandle(
        ticker=ticker,
        period_minutes=period,
        end_period_ts=c.end_period_ts,
        yes_bid_open=c.yes_bid_open,
        yes_bid_high=c.yes_bid_high,
        yes_bid_low=c.yes_bid_low,
        yes_bid_close=c.yes_bid_close,
        yes_ask_open=c.yes_ask_open,
        yes_ask_high=c.yes_ask_high,
        yes_ask_low=c.yes_ask_low,
        yes_ask_close=c.yes_ask_close,
        price_close=c.price_close,
        price_mean=c.price_mean,
        volume=c.volume,
        open_interest=c.open_interest,
    )


def backfill_candles(
    k: KalshiPublicClient,
    engine: Engine,
    period_minutes: int = 60,
    limit: int | None = None,
    batch: int = 50,
) -> dict[str, int]:
    """Fetch candles for settled markets that have not been backfilled yet."""
    cutoff_s = k.get_historical_cutoff().get("market_settled_ts")
    cutoff = datetime.fromisoformat(cutoff_s.replace("Z", "+00:00")) if cutoff_s else None
    with session_scope(engine) as s:
        q = (
            select(
                KalshiMarket.ticker,
                KalshiMarket.series_ticker,
                KalshiMarket.open_time,
                KalshiMarket.close_time,
            )
            .outerjoin(KalshiBackfillState, KalshiBackfillState.ticker == KalshiMarket.ticker)
            .where(KalshiMarket.status.in_(("settled", "finalized")))
            .where(KalshiBackfillState.candles_done_at.is_(None))
            .order_by(KalshiMarket.close_time)
        )
        todo = s.execute(q.limit(limit) if limit else q).all()
    log.info("candle backfill: %d markets to do", len(todo))
    done = errors = n_candles = 0
    pending: list[tuple[str, list[Candlestick] | None, str]] = []

    def flush() -> None:
        with session_scope(engine) as s:
            for ticker, candles, err in pending:
                if candles is not None:
                    for c in candles:
                        s.merge(_candle_row(ticker, period_minutes, c))
                st = s.get(KalshiBackfillState, ticker) or KalshiBackfillState(ticker=ticker)
                st.candles_done_at = datetime.now(UTC) if candles is not None else None
                st.n_candles = len(candles or [])
                st.error = err
                s.add(st)
        pending.clear()

    for ticker, series, open_t, close_t in todo:
        if open_t is None or close_t is None:
            pending.append((ticker, None, "missing open/close time"))
            errors += 1
            continue
        start = int((open_t - timedelta(hours=1)).timestamp())
        end = int((close_t + timedelta(hours=1)).timestamp())
        try:
            if cutoff is not None and close_t < cutoff:
                candles = k.get_historical_candlesticks(ticker, start, end, period_minutes)
            else:
                candles = k.get_candlesticks(series, ticker, start, end, period_minutes)
            pending.append((ticker, candles, ""))
            n_candles += len(candles)
            done += 1
        except Exception as e:  # keep going; record the error for a later retry
            log.warning("candles failed for %s: %s", ticker, e)
            pending.append((ticker, None, repr(e)[:500]))
            errors += 1
        if len(pending) >= batch:
            flush()
            log.info("candle backfill progress: %d done, %d errors", done, errors)
    if pending:
        flush()
    return {"markets": done, "errors": errors, "candles": n_candles}
