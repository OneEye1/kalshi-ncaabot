# Live paper trading (Phase 8)

Everything here is **simulated** against **real** Kalshi prices. No order is ever sent to any exchange.

## What runs

`ncaabot run --paper` (also what `scripts/run_engine.ps1` and the optional scheduled task start) does this in one loop:

| Job | Interval | What it does |
|---|---|---|
| Kalshi listing | 5 min | Top of book for every open NCAA game market; maps new markets to ESPN games |
| Order books | 2–15 min near tip | Full real books, from 96 h before tip |
| ESPN games | 2 h | Schedule, tip times, results and box scores |
| Predictions | 2 h | Model P(home win) for the next 2 days, from the registered model |
| Paper cycle | 10 min | Settles, expires, reconciles, and evaluates every mapped game 15 min to 24 h before tip |
| Approvals | every tick | Books orders approved in the dashboard, after re-checking with fresh data |

**Shadow log.** The paper cycle writes a `shadow_evaluations` row for every game it evaluates, traded or not. The row holds the prediction, both teams' real best bid, ask and size, the fee schedule, the configured model weight, and the reasons it did not trade. A new row is written when any of those changes, and at least hourly. The shadow log never touches the ledger. It shows how the model would have done live, at model weight 1, while the engine trades at the configured weight (0 today, so it records no paper orders).

## Daily operation

```powershell
ncaabot status                                   # data coverage and last job runs
ncaabot paper status                             # ledger, controls, pending approvals
ncaabot paper reconcile                          # must print no problems
ncaabot paper live --out docs/LIVE_REPORT.md     # model vs Kalshi on settled games
ncaabot paper realism --out docs/SIM_REALISM.md  # simulator assumptions vs recorded books
ncaabot dashboard                                # local UI (127.0.0.1 only)
```

Check these daily:
- `paper live` → Operations: the last prediction is less than 2 h old, the last shadow evaluation less than 10 min old (while games are within 24 h), and no paper cycles in `error`.
- `paper reconcile` is clean. If the engine finds a problem it halts itself, and the dashboard's System page shows why.
- `awaiting_result` in the live report should only cover games from the last few hours. Settled markets are refreshed by the recorder's settle cycle. `ncaabot backfill-kalshi` also fills in hourly candles.

## How the live report scores the model

- **Decision point:** a game's last shadow evaluation before the 15-minute cutoff. That is the last moment the engine could have traded, with the prediction it actually had then. Later evaluations and post-tip books are ignored.
- **Outcome:** Kalshi's official `result` on both markets of the game. Games without a result, or whose two results don't make one winner, are excluded and counted.
- **Forecast:** the model's P(home win) against Kalshi's price. Kalshi's price is the mean of the home mid and 1 − the away mid. It is a probability estimate, not an executable price. Log loss, Brier score and calibration are reported per sport. The bootstrap CI resamples whole days.
- **Shadow trades:** one contract bought at the real best ask plus the taker fee, wherever the pure model's EV clears the threshold. The same spread and size filters as the engine apply. Results are shown per sport at EV thresholds 0, 2, 3, 5 and 8¢.
- **Closing-line value (CLV):** the last recorded pregame mid of the market bought, minus the price paid. With few games it is less noisy than P&L. Positive CLV means the market moved toward the model.

## When would the model earn a non-zero weight? (pre-registered; approved by the owner on 2026-12-19)

This rule was fixed and approved *before* any live game was scored, so it cannot be fitted to the results. Don't change it mid-season. For a given sport, propose `model_weight > 0` only if **all** of these hold:

1. At least 300 scored games for that sport.
2. Model minus Kalshi log loss is below 0, with the 95% CI entirely below 0.
3. At min EV 3¢, shadow P&L per contract is positive and at least 2 standard errors above 0, over at least 100 trades.
4. Mean CLV of those trades is positive.

Even then the weight is the owner's decision (CLAUDE.md), and the replay (`ncaabot paper backtest`) must be re-run with that weight. If the rule is not met by the end of the regular season, the conclusion is that this model has no tradeable edge against Kalshi. That would match Phases 4–5, and the README will say so.

## Known weaknesses

- **The model forecasts worse than Kalshi out of sample.** Phase 4 (2025-26 and 2026-27 to date): men's log loss 0.528 vs 0.513 for the Kalshi mid, women's 0.463 vs 0.458. Trading the disagreements lost 3.1¢ (men's) and 1.0¢ (women's) per contract after fees. The gap is widest early in the season, when ratings still lean on last season's priors.
- **No injury, lineup or sportsbook information.** The market has it and the model doesn't. Late scratches are exactly where the market moves and the model can't.
- **Calibration drifts.** Women's test calibration error was 0.022 vs 0.008 on validation, and recalibration didn't fix it. The live report's calibration table is the place to watch.
- **Simulated fills are optimistic.** They take 50% of each displayed level, with no queue position and no market impact. Displayed depth is large compared with 6–10 contract orders, but real fills would still be somewhat worse. Price movement during the 2 s latency is not yet measured (needs more recorded books).
- **The CLV and price-movement measures depend on the recorder running.** Gaps in recording leave games without a closing book or a decision point, and the report counts them.
- **Tip times:** Kalshi's time fields are not the tip. The engine uses ESPN's start time and refuses games where ESPN and Kalshi disagree by more than 30 min (2–3 games a day).
- **ESPN endpoints are unofficial** and may change. Ingest validates and fails closed, but an outage stops new predictions; trading then stops once predictions are 24 h old.
- **Small bankroll and fees:** at $83.54 and a 5% per-game cap, orders are about 6 contracts. Fees round up per order, which costs proportionally more on small orders.
- **Thin women's books:** 20–30% of books more than 24 h out are one-sided or wider than 5¢.
- **Short season:** about 6–8 weeks of regular season remain after this phase starts, so a few hundred games per sport at most. That is enough to detect only a large edge.
