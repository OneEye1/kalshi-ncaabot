# Simulator realism check (real recorded Kalshi order books)

Generated 2026-12-19T05:27 UTC from 1,267 pregame order books of 957 markets, recorded 2026-12-18T19:48 to 2026-12-19T04:57 UTC. Simulator: fill fraction 50% of displayed size per level, max spread 5c.

## Spread and depth at the best YES ask

`fills_N_at_best_pct`: share of two-sided books where an order of N contracts fills entirely at the best ask under the simulator's fill fraction.

| time_to_tip | books | markets | one_sided_pct | median_spread_c | spread_le_max_pct | median_size_at_ask | median_size_within_2c | fills_5_at_best_pct | fills_10_at_best_pct | fills_20_at_best_pct |
|---|---|---|---|---|---|---|---|---|---|---|
| <1 h | 18 | 18 | 11.1 | 1.0 | 100.0 | 1,743.4 | 4,705.4 | 100.0 | 100.0 | 87.5 |
| 1-3 h | 13 | 13 | 15.4 | 1.0 | 100.0 | 30,628.8 | 129,407.8 | 100.0 | 100.0 | 100.0 |
| 3-24 h | 598 | 310 | 4.2 | 2.0 | 99.8 | 304.0 | 2,187.0 | 78.9 | 76.1 | 74.0 |
| >24 h | 638 | 636 | 20.4 | 6.0 | 49.8 | 100.0 | 735.8 | 67.7 | 65.0 | 61.6 |

## Price movement (latency risk)

Best-ask changes per observed hour between consecutive stored books (a lower bound: books are fetched every 2-15 minutes near tip).

_no data_

## Hourly candles vs the real book

Only 0 snapshot/candle pairs so far (need 30). Candles are backfilled after markets settle (`ncaabot backfill-kalshi`).

## Simulated paper fills

No paper fills yet.
