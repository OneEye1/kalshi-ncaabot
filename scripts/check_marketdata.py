"""Smoke-test the read-only Kalshi client against the real public API.

Usage:
    python scripts/check_marketdata.py            # print a summary, store nothing
    python scripts/check_marketdata.py --save     # also store series/events/markets
                                                  # and order-book snapshots in the DB

Market data only. This script cannot place orders.
"""

from __future__ import annotations

import argparse
import logging
from datetime import UTC, datetime

from ncaabot.db import repository as repo
from ncaabot.db.session import get_engine, session_scope
from ncaabot.marketdata import NCAA_SERIES, KalshiPublicClient


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--save", action="store_true", help="store results in the database")
    ap.add_argument("--books", type=int, default=3, help="order books to fetch per series")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)

    with KalshiPublicClient.from_settings() as k:
        status = k.get_exchange_status()
        print(
            f"exchange_active={status.get('exchange_active')} "
            f"trading_active={status.get('trading_active')}"
        )
        print(f"historical cutoff: {k.get_historical_cutoff().get('market_settled_ts')}")

        for series_ticker in NCAA_SERIES:
            series = k.get_series(series_ticker)
            markets = list(k.iter_markets(series_ticker=series_ticker, status="open"))
            events = {
                e.event_ticker: e for e in k.iter_events(series_ticker=series_ticker, status="open")
            }
            missing = {m.event_ticker for m in markets} - events.keys()
            for et in sorted(missing):  # e.g. events listed after the /events page was read
                events[et] = k.get_event(et)[0]
            print(f"\n== {series_ticker}: {series.title}")
            print(f"   fee_type={series.fee_type} fee_multiplier={series.fee_multiplier}")
            n_ev = len({m.event_ticker for m in markets})
            print(f"   open markets={len(markets)} across {n_ev} events")

            # Most-traded markets first, so the sample books are informative.
            sample = sorted(markets, key=lambda m: m.volume or 0, reverse=True)[: args.books]
            books = []
            for m in sample:
                book = k.get_orderbook(m.ticker)
                books.append((m, book))
                bid, ask = book.best_yes_bid, book.best_yes_ask
                print(
                    f"   {m.ticker:<42} tip={m.occurrence_datetime:%Y-%m-%d %H:%MZ} "
                    f"yes bid {bid.price if bid else '-'} x{bid.size if bid else 0} / "
                    f"ask {ask.price if ask else '-'} x{ask.size if ask else 0} "
                    f"(levels {len(book.yes_bids)}/{len(book.no_bids)})"
                )

            if args.save:
                get_engine()
                captured = datetime.now(UTC)
                with session_scope() as s:
                    repo.upsert_series(s, series)
                    for ev in events.values():
                        repo.upsert_event(s, ev)
                    s.flush()
                    for m in markets:
                        repo.upsert_market(s, m, series_ticker)
                    s.flush()
                    for m in markets:
                        repo.add_market_snapshot(s, m, captured)
                    for m, book in books:
                        repo.add_orderbook_snapshot(s, book, m.status)
                print(
                    f"   saved {len(markets)} markets, {len(markets)} market snapshots, "
                    f"{len(books)} order-book snapshots"
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
