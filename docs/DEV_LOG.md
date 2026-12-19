# Development log

## 2026-12-18 — Phase 2: project setup

**Done**
- Private GitHub repository, `.gitignore` (excludes `.env`, `data/`, DB files, keys), `.env.example` with no Kalshi credentials.
- Python 3.12 venv. `pyproject.toml` (src layout). Runtime deps: httpx, pydantic(-settings), SQLAlchemy 2, Alembic. Dev deps: pytest, ruff. Modeling and dashboard deps will be added in their phases.
- `config.py`: `NCAABOT_*` settings. The Kalshi base URL is validated against the allow-list at load time. The paper starting balance is 83.54 (Decimal).
- Database: SQLAlchemy models for `kalshi_series` (fee type/multiplier), `kalshi_events`, `kalshi_markets`, `market_snapshots` (top of book plus the full order-book ladder as JSON). Portable `ExactDecimal` (Numeric on Postgres, exact strings on SQLite) and `UTCDateTime` (rejects naive datetimes). SQLite runs in WAL mode with foreign keys on. Alembic migration `0001`, with a test that migrations match the models.
- Read-only Kalshi client (`marketdata/kalshi_public.py`): series, events, markets, order book (derived ask ladders), candlesticks, trades, historical cutoff, markets, candlesticks and trades. Includes a rate limiter, retry with backoff on 429/5xx (honours `Retry-After`), cursor pagination, and ticker validation.
- Safety guard (`marketdata/guard.py`), enforced at the httpx transport layer: GET only, HTTPS only, allow-listed hosts and paths, deny-listed account segments, no auth headers, no bodies.
- Tests: 83 offline (safety, client, DB/migrations) and 5 live (opt-in, `-m live`). All pass. Ruff is clean.
- `scripts/check_marketdata.py --save` stored 900 open markets, 450 events and 910 snapshots in about 5 s.

**Verified live (resolves PHASE1_PLAN §2 "not yet verified" #2)**
- `GET /markets/{t}/orderbook` works unauthenticated. It returns `orderbook_fp.yes_dollars` / `no_dollars` as `[price, size]` **bids only**, ascending. YES ask = 1 − NO bid.
- Contract sizes are fractional (e.g. `4433.94`), so quantities are stored as Decimal with 2 dp.
- Historical endpoints work: `/historical/markets`, `/historical/markets/{t}`, `/historical/markets/{t}/candlesticks` (yes_bid/yes_ask OHLC), `/historical/trades`. The archive includes NCAA markets from at least April 2026 (2025-26 tournament). The archive cutoff is 2026-10-21.
- `/portfolio/*` returns 401 without auth. The client refuses to send such requests anyway.
- Response headers show `Cache-Control: max-age=15`. No rate-limit headers were exposed. The client defaults to 8 req/s.
- As of 2026-12-18: 446 men's and 454 women's open markets. Some women's markets are liquid (≈1–4k contracts at the top of book), which is better than the thin book seen in Phase 1.

**Open for Phase 3**
- How far back NCAA market history goes (first season of `KXNCAAMBGAME` / `KXNCAAWBGAME`).
- Continuous snapshot recording job (scheduler), with game↔market mapping and team aliases.
- ESPN schedule provider and tip-off cross-check.

## 2026-12-18 — Phase 3: data infrastructure

**Built**
- `ncaabot` CLI (`teams`, `backfill-games`, `update-games`, `backfill-kalshi`, `map`, `record`, `run`, `status`).
- Schema migration `0002`: `teams`, `team_aliases`, `games` (key `"{sport}:{espn_game_id}"`), `team_game_stats`, `market_game_links`, `kalshi_candles`, `kalshi_backfill_state`, `job_runs`.
- Providers behind a common record format (`data/schemas.py`):
  - ESPN public JSON (`providers/espn.py`): D1 teams, daily scoreboards, per-game summaries.
  - sportsdataverse season Parquet files (`providers/sdv.py`, CC-BY-4.0) for history.
  - Both are GET-only, with allow-listed hosts and retries. Raw responses and files are archived under `data/raw/`.
- Validation (`data/validation.py`): no repair. A game failing a hard check (tied or missing final score, same team twice) is not stored. A box score is dropped (game kept) if its points ≠ 2·FGM+3PM+FTM, made > attempted, or its teams don't match the game.
- Kalshi↔ESPN mapping (`data/team_mapping.py`):
  - Exact pass (normalised names, ESPN abbreviations, learned or curated aliases, Kalshi team UUID).
  - Fuzzy pass only within ±6 h of the estimated tip and only with a clear margin.
  - Duplicate-game tie-break for postponed or replayed games.
  - UUID-consistency and both-markets-agree checks.
  - Hand-reviewed aliases in `config/team_aliases.csv`.
- Price recorder (`marketdata/recorder.py`):
  - Top of book for all open markets every 5 min.
  - Order books (depth 25) from 96 h before tip, every 60 → 15 → 5 → 2 min as tip approaches.
  - Snapshots are stored only when changed, plus an hourly heartbeat.
  - Settlement refresh hourly. One `job_runs` row per listing cycle.
  - `ncaabot run` adds ESPN updates every 2 h. ESPN failures never stop price recording.
- Kalshi history backfill (`marketdata/history.py`): all settled NCAA markets plus hourly yes_bid/yes_ask candles. Resumable.
- Tests: 121 offline (36 new) plus 5 live. Ruff is clean.

**Data loaded**
- Teams: 365 men's and 363 women's D1 (ESPN `groups=50`), plus non-D1 opponents seen in games.
- Games: men's 2008–2027 (117,393 games), women's 2010–2027 (99,688). 358,918 team box rows.
  - Men's box coverage is 98.4–99.9% of completed games per season.
  - Women's coverage is thin before 2017 (13–33%) and 93–99.9% from 2017. Efficiency features for women start at 2017; Elo/score models can use 2010+.
- Validation:
  - Men's: 0 games rejected, about 5–14 box scores per season dropped (≈0.1–0.2%, source inconsistencies).
  - Women's: 19 games rejected (18 in 2017, where ESPN lists 0–0 finals with real box scores).
- Kalshi: 26,780 settled markets (men's 14,646 from 2025-10-28; women's 12,134 from 2025-11-20) and ≈1,000 open markets. Includes 86 fair-price ("scalar") settlements.
- Mapping: 27,730 of 27,798 markets mapped (99.76%): 27.7k exact, 24 partial (all spot-checked correct). 18 ambiguous and 50 unmapped are untradeable: cancelled games, non-D1 opponents, and games replayed beyond Kalshi's 48 h rule.
- Candle backfill: started; about 3 markets/s. Kalshi returns HTTP 429 above roughly 5–8 req/s per IP. The run is resumable (`ncaabot backfill-kalshi --candles-only`).

**Findings that change the design**
- **Kalshi's time fields are not the tip.**
  - `expected_expiration_time` is exactly the ESPN tip + 3 h (median and p5–p95 across 27.7k mapped markets).
  - `occurrence_datetime` is missing on archived markets and can move (e.g. to the resolution time of a postponed game).
  - The tip comes from ESPN via the mapping (`marketdata.models.KALSHI_EXPIRATION_AFTER_TIP`, `estimated_tip`). Phase 1 §2 has been corrected.
- **Kalshi and ESPN times can disagree.** After the offset, 3.1% of mapped markets differ by >30 min. The Phase 5 pregame guard must refuse these.
- **ESPN reuses old-format game IDs across men's and women's**, so games are keyed by sport.
- **ESPN rejects User-Agents containing "bot".** Data providers use httpx's standard agent (no browser impersonation).
- **The ESPN D1 scoreboard includes non-D1 opponents.** `teams.is_d1` reflects current D1 membership only; historical D1 status is not tracked (limitation).

**Open for Phase 4**
- Point-in-time team ratings and features (Elo, adjusted efficiency) from `games` and `team_game_stats`; separate men's/women's.
- The Kalshi-price backtest set: mapped settled markets × candles (2025-26 season).
- Optional: a Windows scheduled task for `ncaabot run` (command in README).

## 2026-12-18/19 — Phase 4: predictive modeling

**Built**
- `features/`: point-in-time ratings and features. Each game sees only games on earlier dates.
  - Elo with margin of victory, home court and season regression (`elo.py`).
  - Ridge-regularised adjusted offensive/defensive efficiency and tempo, refit every game day, prior = last season's ratings (`efficiency.py`).
  - Season-to-date Four Factors and shooting, shrunk to the previous season's league average; recent form = EWMA of the margin residual against the efficiency prediction (`boxstats.py`).
  - Rest days, neutral site, conference and postseason flags (`build.py`).
- `models/`: chronological splits per sport.
  - Men's: train 2009–2021, valid 2022–2024, test 2025–2026. Women's: train from 2018, because box scores start in 2017.
  - Rating parameters are tuned on train only (`config/model_params.json`).
  - Six candidates: Elo logit, efficiency logit, full logit, gradient boosting, random forest, logit+GBM mean.
  - Selection picks the simplest candidate not demonstrably worse than the best on valid (date-block bootstrap CI). The winner is refit on train+valid and scored once on test.
  - Grouped permutation importance with CIs. Registry under `data/models/`. `ncaabot train|predict|report`.
- `backtest/kalshi.py`: the model against real pregame Kalshi quotes (last hourly candle at or before the ESPN tip) on seasons the model never saw.
  - Log loss and Brier against the mid.
  - An out-of-sample blend: weight fitted on the earlier half of games, scored on the later half.
  - After-fee P&L of taker trades at the executable ask/bid.
- `trading/fees.py`: taker fee, Decimal, fee type and multiplier read from the series; unknown types raise.
- Migration `0003`: `model_predictions`, an audit trail of every issued probability with model version and data timestamp.
- Tests: 141 offline (20 new). They include perturbation tests proving no look-ahead for every rating and feature, quote selection (never a post-tip candle), fees and edge P&L arithmetic, and predict failing closed on stale data.

**Results** (full tables: [MODEL_REPORTS/2026-12-18_phase4.md](MODEL_REPORTS/2026-12-18_phase4.md))
- Men's model selected: gradient boosting. Test log loss 0.5228 vs 0.5404 for Elo (−0.017, CI −0.021 to −0.014).
- Women's model selected: full logit. Test 0.4552 vs 0.4759 for Elo (−0.021, CI −0.024 to −0.017).
- Efficiency ratings carry almost all the signal. Elo, Four Factors and form add small but significant amounts. Rest, pace, venue and game type add nothing measurable.
- **Against Kalshi (2025-26 + 2026-27 so far), the market is better:**
  - Men's: 6,498 games, log loss 0.5277 vs 0.5126 for the mid (+0.015, CI +0.011 to +0.019).
  - Women's: 5,122 games, 0.4629 vs 0.4581 (+0.005, CI +0.000 to +0.009). Women's 2025-26 alone was level (−0.003, CI −0.009 to +0.002).
  - The gap is largest early in the current season (Nov–Dec 2026), when ratings rest on last season's priors.
  - The out-of-sample blend gives the model weight 0 for men's. For women's the blend is worse than the market alone.
- **Trading the disagreements loses after fees.** At any EV threshold, taker trades at the executable price lost money:
  - Men's: −3.1¢/contract (SE 0.6¢) over 4,679 trades.
  - Women's: −1.0¢ (SE 0.7¢) over 2,958 trades.
  - Predicted EV (+4¢) was not realised: the model's apparent edges are mostly model error.

**Bugs found and fixed**
- Candles from `/series/.../candlesticks` use `*_dollars` and `*_fp` field names. The parser read only the historical endpoint's plain names, so 617k candles for 8,058 current-season markets were stored without prices. Fixed in `Candlestick.from_api` with a test; those markets were re-fetched.
- The old `data/` ignore rule also hid `src/ncaabot/data/` from ruff, so Phase 3's lint never covered that package. It is now formatted and clean.
- Elo gave late-appearing teams in the first season of data the "new to D1" rating. Box-score priors in the first season used that season's own average (look-ahead). Both are fixed; the first season is burn-in and never fitted.
- OpenBLAS thread oversubscription made the 720×720 daily solves about 15× slower. They now run single-threaded.

**Limitations**
- Test calibration drifted (women's ECE 0.022 vs 0.008 on valid). Recalibration learned on valid does not fix it, so live calibration must be monitored.
- Kalshi comparison uses hourly candles, one quote per game, and no depth.
- No injury, lineup or sportsbook data. The market has information the model lacks.
- Rates are not opponent-adjusted. Travel is not modelled (no venue coordinates).

**Implications for Phase 5**
- The model alone should not drive paper trades. Its probabilities are worse than Kalshi's and its edges lose after fees.
- Phase 5 should be built (simulator, ledger, risk) but trade only on a rule that proves positive EV out of sample. Otherwise it should log "no trade". Candidates: early-season effects, market-relative features (line movement, spread), and order-book-level backtests on the recorded snapshots.

## 2026-12-19 — Phase 5: paper-trading infrastructure

**Built** (all simulated; nothing can send an order anywhere)
- `paper/config.py` + `config/trading.json`: the PHASE1_PLAN §3/§6 proposals.
  - Balance $83.54, 0.25 Kelly, 5% per game (one side), 30% exposure, 50% cash reserve, 8% daily loss stop, 25% drawdown halt.
  - Min EV 3¢ and min edge 3¢ after fees, min 10 contracts at the ask, max spread 5¢.
  - Simulator: 50% of each displayed level, 60 s book age, 2 s latency re-check, 15 min pre-tip cutoff, 30 min tip-disagreement limit.
  - Marked `approved: false`: decision 8 is still open. Unknown keys are rejected.
- `trading/ev.py`, `sizing.py`, `risk.py`:
  - EV is `p − ask − fee`, with an optional logit blend of model and market mid (`model_weight`).
  - Fractional Kelly for a binary contract, then every cap; the binding limit is recorded.
  - Risk checks fail closed and return every failed rule. They cover:
    - controls (pause, emergency stop, halt);
    - the pregame guard: mapped market, ESPN status `scheduled` with a valid tip, cutoff before tip, ESPN vs Kalshi tip (`expected_expiration_time − 3 h`) within 30 min, market `active`;
    - freshness: book age, prediction age, prediction data before tip;
    - one position per game, and the daily loss stop.
- `paper/simulator.py`: immediate-or-cancel limit buys of YES walking the real book.
  - Asks are derived from NO bids; fees are rounded up per level.
  - With latency, a second real book is fetched and the fill takes the smaller size at the worse price. Nothing rests, so the maker fee is not needed.
- `paper/ledger.py`: append-only cash journal (`ledger_entries`). Positions are derived from fills minus settlements.
  - Settlement uses only Kalshi's official `result`; fair-price `scalar` settlements use `settlement_value`. Anything else waits.
  - Equity marks positions to the real YES bid; a position without a quote ≤ 2 h old is marked at 0 and counted.
  - Reconciliation checks: cash = deposits − fills + payouts; one trade entry per fill; no overfills; settled = filled contracts; no negative cash.
- `paper/engine.py`: one cycle does the following.
  - Expire stale recommendations, settle, mark, apply the drawdown halt.
  - For each scheduled, mapped game 15 min–24 h out with a stored prediction: fetch both teams' markets and books (GET via `KalshiPublicClient`, stored as snapshots), pick the side with the best EV, check, size.
  - Manual mode (default) stores a recommendation. `approve` re-evaluates with fresh data and can only shrink the size or lower the limit. Auto mode simulates the fill at once.
  - Every order stores the prediction, model version, snapshot ids, sizing and rationale. Duplicate orders are prevented per game.
- `backtest/replay.py`: chronological replay of the same EV, sizing, fee and portfolio rules from $83.54, on pregame candles for the seasons the model never saw.
- CLI: `ncaabot paper status|cycle|approve|reject|mode|pause|resume|stop|reconcile|backtest`. `ncaabot run --paper` adds predictions every 2 h and a cycle every 10 min.
- Migration `0004`: `paper_orders`, `paper_fills`, `ledger_entries`, `paper_settlements`, `paper_equity`, `trading_controls`.
- Tests: 176 offline (35 new).
  - Book walking, caps, the latency re-check, every risk rule, settlement (yes/no/scalar/unknown), and reconciliation catching a bogus entry.
  - Engine: auto fill, manual approval with re-check, duplicates, emergency stop, drawdown halt, and the shipped config producing no trades.
  - A new safety test: `paper/`, `trading/` and `backtest/` import no HTTP/socket library.

**Replay results** (unseen seasons 2025-26 + 2026-27 so far; fills optimistic: no depth in candles)

| Model weight | Men's | Women's |
|---|---|---|
| 1.0 (model only) | 30 trades, −$21.31 (−25.5%), halted 2025-11-08 | 12 trades, −$12.57 (−15.0%), halted 2025-11-26 |
| 0.5 | 43 trades, −$20.51 (−24.6%), halted 2025-11-12 | 109 trades, +$6.29 (+7.5%), 25.7% drawdown, halted 2026-11-09 |
| 0 (shipped) | no trades | no trades |

The women's 0.5 row is one post-hoc weight on a noisy sample (+0.9¢/contract), not evidence of an edge. The shipped `model_weight` is 0 for both sports.

**Live check**: one manual cycle on 154 upcoming games produced no recommendations. Skips: 148 edge/EV below minimum, 34 thin asks, 6 one-sided books, 2 where ESPN and Kalshi tips disagreed by more than 30 min.

**Open**
- Decision 8 (limits and simulator defaults) needs the owner's approval or changes.
- A strategy with positive out-of-sample EV is still missing. Candidates: market-relative features, line movement, early-season effects. Recorded order books (since 2026-12-18) will allow depth-aware replays.

## 2026-12-19 — Phase 6: dashboard

**Built**
- `ncaabot dashboard`: a Streamlit app (optional extra `.[dashboard]`, Streamlit 1.68).
  - Bound to 127.0.0.1 with telemetry off.
  - Viewer toolbar, so there is no Deploy/publish button. This is set both in `.streamlit/config.toml` and on the command line.
- `dashboard/queries.py` is read-only. Each page section is labelled by source: *paper ledger (simulated)*, *real Kalshi market data* (always with the snapshot time), *model estimates*, or *backtest*.
- `dashboard/actions.py` writes only database control rows and `config/trading.json`. It does not import the Kalshi client, the paper engine or any HTTP library (tested). It handles:
  - approve and reject;
  - manual/auto mode;
  - pause and resume;
  - emergency stop, which blocks new paper orders and cancels everything awaiting approval;
  - clearing a drawdown halt;
  - saving settings. Settings are validated, written atomically, and refused with the file unchanged if invalid; the pre-tip cutoff can't go below 15 min.
- Pages:
  - **Portfolio**: ledger value, cash, invested, realized and unrealized P&L marked to the real bid, fees, drawdown, equity curve, open positions with their real quotes.
  - **Opportunities**: recommendations with approve/reject and an explanation, plus the last cycle's skip reasons.
  - **Trade history**: the full audit trail of each order: rationale, prediction, the real order books used (as a ladder), simulated fills, ledger entries, settlement.
  - **Predictions**: model vs latest real quote.
  - **Performance**: settled paper trades by sport, the Kalshi comparison from model manifests, and saved replays (`ncaabot paper backtest ... --save`).
  - **Controls**: state buttons, mode, and a settings form for every limit and simulator assumption, including the approval checkbox for decision 8.
  - **System**: data freshness, last job runs, ledger reconciliation.
- Approval hand-off:
  - The dashboard marks an order `approved`.
  - `PaperEngine.process_approved()` runs on every recorder tick (15 s) under `ncaabot run --paper`. It re-checks the order with fresh real data and every risk rule, then simulates the fill, and may still reject it.
  - On a network failure the order stays `approved` and is retried until it expires.
- The engine re-reads `config/trading.json` before every cycle, so dashboard edits apply without a restart. Settings path: `NCAABOT_TRADING_CONFIG`.
- `mark_equity(store=False)` for read-only views, so page refreshes don't add equity rows.
- Tests: 200 offline (24 new). They cover:
  - actions;
  - the approval hand-off, including re-check rejection and a network failure;
  - config validation;
  - queries;
  - every page rendered empty and populated with Streamlit `AppTest`;
  - the Approve button, the emergency stop needing confirmation, and the settings form;
  - a new safety test for dashboard isolation and localhost binding.
- Shared paper test fixtures moved to `tests/paper_fixtures.py` (a pytest plugin).

**Checked live**: all pages ran against the real database and showed the real ledger ($83.54, no trades), the last cycle's skip reasons, 300+ upcoming games with model and Kalshi quotes, and the Phase 4 model-vs-market results. Fixed during the check: the Deploy button, truncated labels, and the emergency-stop layout.

**Open**
- Decision 8 is still pending. It can now be approved on the Controls page.
- Phase 7: end-to-end tests, simulator realism checks against recorded books, restart/recovery.

## 2026-12-19 — Phase 7: integration and testing

**End-to-end** (`tests/test_integration.py`): the real recorder, mapper, paper engine, dashboard actions and queries against one fake Kalshi exchange, through the real guarded client.
- One game's full life:
  - series fees, listing, Kalshi-to-ESPN mapping from the rules text, recorded books;
  - model estimate, auto fill, restart (no duplicate trade);
  - Kalshi settles, the recorder refreshes the market, paper settlement.
  - Ledger reconciled at every step; only GETs to `/series`, `/markets`, `/events`.
- Manual approval from the dashboard, with the engine restarted before it books the order.
- Exchange outage: nothing recorded, recovery on the next cycle.
- Crash after the fill was written: the whole game is rolled back (no order, no fill, cash unchanged), and the next cycle trades normally.
- Tampered ledger: trading halts.
- The raw httpx client inside `KalshiPublicClient` refuses POST, PUT and DELETE requests and any `portfolio` path.

**Stress** (`tests/test_stress.py`): 4 seeds × 6 rounds × 10 random games.
- Random edges and multi-level books; one game in six is already inside the 15 min cutoff.
- Random settlements between rounds, and a restart every round.
- Every simulated fill is checked against the per-game, exposure and cash-reserve caps, the limit price, min EV and the cutoff, using the equity the engine recorded when it decided. Also checked: one position per game, reconciliation, and no trades after a drawdown halt.

**Bugs found and fixed**
- **Caps could be exceeded by fills that walk the book.** Sizing divided the budget by the best ask, but fills can walk up to the limit price and per-level fees are rounded up. The stress test reproduced it: a $4.02 position against a $3.96 cap.
  - Hard caps now size at the worst cost: limit price plus `max_taker_fee_per_contract` over [ask, limit]. A test proves that bound for every level size.
  - Kelly still uses the expected cost. Each decision records the worst unit cost, equity, cash and open cost.
  - Typical size at the default limits drops from 7 to 6 contracts.
- **An error while simulating a fill aborted the whole cycle.** For example, a failed latency re-check fetch. The cycle's job row also stayed "running".
  - Each game is now one isolated transaction; any error records nothing for that game and the cycle continues.
  - Cycle job rows end as `ok` or `error`.
- **The engine now halts itself if the ledger stops reconciling.** Reconciliation also flags orders left in transient statuses, and orders that have fills but no filled status.
- **`ProviderHttp` (ESPN/sportsdataverse) refuses any Kalshi host**, so Kalshi is reachable only through the guarded client.

**Verification that no trading path exists** (`tests/test_safety.py`)
- AST scan of every module: network-capable imports exist only in four allow-listed modules (guard, Kalshi client, provider helper, CLI dashboard launcher). No dynamic imports.
- The guard's actual allow-list objects: GET only, Kalshi production hosts only (no demo), and no allowed path contains an account or trading segment.
- The installed environment, including transitive dependencies, contains no Kalshi/ccxt SDK and no crypto library.

**Simulator realism** (`ncaabot paper realism`, [SIM_REALISM.md](SIM_REALISM.md)): computed from 1,267 real pregame books (957 markets, one evening of recording).
- Within 24 h of tip, spreads are within the 5¢ limit 99.8% of the time (median 1–2¢).
- Median size at the best ask is in the hundreds to thousands of contracts. At 50% fill fraction, a 10-contract order fills entirely at the best ask in 76% of 3–24 h books and in every book under 3 h (small sample).
- So the paper ledger's 6–10 contract orders are far below displayed depth. The replay's "full size at the ask" assumption looks benign for size; the price gap between candles and books is still unmeasured.
- Price movement and candle-vs-book comparison need more recording: 0 consecutive-book pairs and 0 candle pairs so far. The report says so instead of guessing.

**CI**: `.github/workflows/ci.yml` runs on Ubuntu with Python 3.12, read-only permissions and no secrets: lint, `alembic upgrade head` + `alembic check`, and the offline tests. The same steps were verified from a clean copy of the repository with no `data/`.

Tests: 220 offline (20 new).

**Open, for Phase 8**
- Keep `ncaabot run --paper` running to grow the recorded books. Then re-run the realism report (price movement, candle vs book) and `backfill-kalshi` for settled markets.
- Decision 8 is still pending. The shipped `model_weight` 0 means no paper trades until a strategy shows out-of-sample edge.

## 2026-12-19: Phase 8, live paper trading (started)

**Gap found:** with `model_weight` 0 the engine records nothing. Rejected games were only counted, so a live season would have left no record to judge the model by.

**Shadow log** (`shadow_evaluations`, migration `0005`)
- Every paper cycle writes one row per evaluated game: prediction, both markets' real best bid, ask and size (with their snapshot ids), fee schedule, configured weight, reasons not traded, and the paper order if one was recorded.
- A row is written when anything changes, and at least hourly. It is part of the same transaction as the game's order, and it never touches the ledger.
- Games already holding a position are now evaluated too. The risk check's `one_position_per_game` still blocks a second order.

**Live report** (`ncaabot paper live`, `paper/live.py`), per sport:
- Each game is scored at its last evaluation before the 15-minute cutoff, using Kalshi's official results on both markets. Inconsistent or missing results are excluded and counted.
- Forecast: model vs the Kalshi mid on the same games, with log loss, Brier score, calibration and a day-resampled CI.
- Pure-model shadow trades: one contract at the real ask plus the fee, at EV thresholds 0–8¢, with P&L, SE, ROI and win rate.
- CLV against the last recorded pregame book.
- The actual ledger, plus operational freshness: last predictions, last shadow evaluation, paper-cycle errors.

**Fixed:** `scripts/run_engine.ps1`, used by the optional scheduled task, started `ncaabot run` without `--paper`. It would have recorded prices but never predicted, evaluated or traded. It now passes `--paper`.

**First live pass** (one `ncaabot run --paper --once`, read-only):
- 153 upcoming games evaluated against real books, no errors, no paper orders (weight 0).
- 153 shadow rows: 83 men's, 70 women's.
- At those prices the pure model would buy in 24 men's and 16 women's games at EV ≥ 3¢. Phase 4 found such edges lost money after fees on 2025-27 data, so the live log is a check, not a signal.

**Runbook** ([LIVE_TRADING.md](LIVE_TRADING.md)) covers:
- what runs, the daily checks, and how the report scores games;
- **a pre-registered rule** for proposing `model_weight > 0`: ≥ 300 scored games; log loss better than Kalshi with the CI below 0; shadow P&L at 3¢ positive by ≥ 2 SE over ≥ 100 trades; positive CLV. It is a proposal pending the owner's approval;
- the known weaknesses.

Tests: 225 offline (5 new: shadow logging, dedupe/heartbeat/tip change, order link and held games, decision-point scoring with excluded and unsettled games, CLV).

**Open**
- Keep `ncaabot run --paper` running through the season, either in a terminal or via the scheduled task, which needs the owner's go-ahead.
- Decision 8 (limits) and the pre-registered weight rule need the owner's approval.
- Re-run `paper live` and `paper realism` weekly; record findings and weaknesses here.

**2026-12-19: engine running as a scheduled task** (owner approved). Task `ncaabot-engine`:
- runs at logon for the owner's account only, so no admin rights are needed;
- may run on battery and keeps running when unplugged;
- restarts up to 3 times.

Fixed while starting it: `run_engine.ps1` exited immediately with code 1. Windows PowerShell 5.1 turns a native program's stderr into errors under `ErrorActionPreference=Stop` when redirected with `*>>`, so the engine's first log line aborted the script. `cmd` now does the redirection. First scheduled cycle: 153 games, no errors, shadow log 153 → 256 rows.

**2026-12-19: owner approvals** (before any live game was scored):
- Decision 8, the risk and simulator defaults, approved as proposed. `config/trading.json` now has `approved: true`; no value changed.
- The pre-registered rule for proposing `model_weight > 0` (docs/LIVE_TRADING.md) is approved and fixed for the season.
- `model_weight` stays 0 for both sports, so the engine still records no paper trades; the shadow log keeps scoring the model.

## 2026-12-19 — Dashboard rebuild to the advisor specification

- Seven sections plus a glossary, click-to-open explanations, Advisor Presentation Mode.
  `dashboard/pages.py` became `navigation.py` and `views/`; new `services.py` (data access),
  `analytics.py` (read-only queries), `components.py`, `explanations.py`. Plotly added.
- Approving now needs a confirmation tick and shows the maximum loss; mode changes are
  confirmed. The header says "Running" only if the engine cycled in the last 25 minutes.
- No engine, ledger or trading-rule change. 240 offline tests passed; pages checked in a
  browser on the real database. Gaps against the spec are listed in `docs/DASHBOARD.md`.
- Follow-up: whole cards open explanations; shared sidebar filters with reset; chart
  click-through and activity-to-record navigation; date buttons on returns and activity.
  244 offline tests.
