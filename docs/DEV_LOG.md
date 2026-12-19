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
