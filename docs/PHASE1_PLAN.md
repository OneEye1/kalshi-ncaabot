# Phase 1 — Research, Feasibility & Architecture (Revision 2)

*Kalshi NCAA Basketball Paper-Trading Bot — updated 2026-12-18 for [MASTER_PROMPT.md](MASTER_PROMPT.md) Revision 2*

**Change from Revision 1:** prices now come from **real Kalshi markets** via Kalshi's public read-only API. Fills happen in an **internal paper simulator**. The Kalshi demo account is no longer used, and the bot holds no exchange credentials at all. Nothing has been implemented yet.

---

## 1. Market data source — decision record

| Option | Verdict | Reason |
|---|---|---|
| Kalshi demo exchange | Dropped | Kalshi itself warns demo prices "may not be reflective of those in real markets" |
| Oddpool API | **Not used by the bot** | Terms §1 forbid using the service for "trading automation". New subscriptions are closed (existing free accounts: 1,000 requests/month, 1 req/s). NCAA coverage not documented. Oddpool reads Kalshi anyway. |
| Polymarket | Out of scope | Not part of the original scope; could be proposed later as an extra reference signal |
| **Kalshi public market-data API** | **Chosen** | Same real Kalshi data, first-hand, free, no credentials, cannot place orders |

---

## 2. Kalshi public market data — verified live on 2026-12-18

These were tested with unauthenticated GET requests to `https://external-api.kalshi.com/trade-api/v2`. No account or key was used.

| Check | Result |
|---|---|
| Series | `KXNCAAMBGAME` (men's) and `KXNCAAWBGAME` (women's) both exist, category Sports |
| Open markets | Both series return active markets. One market per team (`…-26DEC22BRADBEL-BRAD`), resolving YES if that team wins. Markets are listed ~4 days before tip. |
| Fees | Men's: `fee_type = quadratic_with_maker_fees`, multiplier 1. Women's: `fee_type = quadratic`, multiplier 1. Read at runtime from `/series/{ticker}`. |
| Settlement source | ESPN (listed in series metadata), the same source we plan to use for results |
| Prices | `yes_bid/ask_dollars`, `no_bid/ask_dollars` with sizes (`*_size_fp`), `last_price_dollars`, `volume_fp`, `open_interest_fp`, `price_ranges` (1¢ tick on the markets seen) |
| Timing fields | `open_time`, `close_time` (≈2 days after the game), `expected_expiration_time` and `occurrence_datetime`. **Correction (Phase 3):** these are *not* the tip. Across 27.7k mapped markets, `expected_expiration_time` = ESPN tip + 3 h exactly (median, p5–p95). `occurrence_datetime` is absent on archived markets and can move to the resolution time of a postponed game. The tip comes from ESPN. |
| Rules | `rules_primary` names both teams and the scheduled date. Postponement >48 h → both sides settle at a "fair price". |
| Settled markets | `status=settled` returns `result` (`yes`/`no`) and `settlement_value_dollars` |
| Price history | `/series/{s}/markets/{t}/candlesticks` returns hourly OHLC of **yes_bid and yes_ask** (not only last trade), plus volume and open interest |
| Archive | `/historical/cutoff` shows markets settled before 2026-10-21 have moved to Kalshi's historical endpoints; last season's NCAA markets must be pulled from there (to be verified in Phase 3) |

### Things seen that the design must handle

- **Non-D1 opponents get markets too** (e.g. University of the Southwest vs North Texas, priced 1¢/99¢). Filter to D1-vs-D1 games we can model.
- **Liquidity varies hugely.** One women's market showed a 28¢ ask for **1 contract** and an 11¢ bid for 2. The book is often thin, so the simulator must never fill more than the displayed size.
- Women's games use the plain quadratic fee; men's series has maker fees. Simulated limit orders that rest and fill later pay the maker rate on the men's side.

### Not yet verified (Phase 2/3)

1. ~~How far back NCAA market history goes~~ ✅ Phase 3: men's from 2025-10-28, women's from 2025-11-20 (one full prior season, 26.8k settled markets).
2. ~~Order-book depth endpoint behaviour~~ ✅ verified in Phase 2 (see DEV_LOG). Rate limits: no headers exposed; client throttles to 8 req/s.
3. ~~How often scheduled-start fields disagree with ESPN~~ ✅ Phase 3: after the 3 h offset, 3.1% of mapped markets differ by >30 min (0.2% by >24 h). The pregame guard must treat that as a disagreement.

---

## 3. Paper execution simulator — design

The simulator is the part that decides how honest any P&L number is, so it is deliberately pessimistic.

| Rule | Default |
|---|---|
| Order type | Limit buy of YES on the team the model favours relative to price (a "NO" view is expressed by buying the opponent's YES, which is the same game outcome; avoids needing a short-sell model) |
| Immediate fills | Walk the **real order book snapshot** level by level at the decision time. Fill at most `fill_fraction × displayed size` (default 50%). |
| Price check | If the snapshot is older than `max_snapshot_age` (default 60 s), re-fetch before filling. Otherwise no fill. |
| Latency haircut | Optionally re-check the book after `latency_s` (default 2 s). Fill only at the worse of the two prices. |
| Fees | Kalshi taker formula `ceil_to_cent(0.07 × C × P × (1 − P)) × multiplier`; maker formula for resting fills on series with maker fees |
| Resting orders | Fill only if a later recorded **ask trades through** the limit price (strictly crosses it, not just touches), to account for queue position. Auto-cancelled at tip − 10 min. |
| Settlement | From Kalshi's official `result`. Fair-price settlements use Kalshi's `settlement_value_dollars`. |
| Marking | Open positions are marked to the real **bid** (liquidation value), not mid or last trade |

Every fill stores the snapshot it used, so any paper trade can be audited later. The dashboard labels all ledger numbers as simulated.

---

## 4. Data sources

*(Unchanged from Revision 1.)*

| Need | Source | Men's | Women's | Cost / terms | Verdict |
|---|---|---|---|---|---|
| Schedules, scores, box scores | ESPN public JSON (via `sportsdataverse` / hoopR-wehoop season files) | ✅ ~2002+ | ✅ ~2010+ | Free, unofficial | **Primary** for both, behind a provider interface |
| Structured CBB API | CollegeBasketballData.com | ✅ | ❓ | Free ≈1,000 calls/month | Men's cross-check |
| Ratings | Barttorvik / KenPom | ✅ | ❌ | Free site / paid, restricted | Benchmark only / not used |
| Current sportsbook odds | The Odds API (`basketball_ncaab`, `basketball_wncaab`) | ✅ | ✅ | Free 500 credits/month | Use free tier |
| Historical sportsbook odds | The Odds API historical | ✅ | ❓ | Paid (~$30/month) | Optional, later |
| Real Kalshi prices & history | Kalshi public API | ✅ | ✅ | Free | **Primary market data** |
| Injuries | — | ❌ | ❌ | No reliable free source | Treated as unavailable; flagged via sportsbook disagreement |

**Principle:** we compute our own point-in-time team ratings from raw game data, using only games before each date. This avoids leakage and works the same way for men's and women's.

**Team mapping:** Kalshi tickers and titles, ESPN IDs and odds-provider names are joined through a curated `team_aliases` table. Kalshi's `custom_strike.basketball_team` UUID gives a stable Kalshi-side team ID. Anything that doesn't map unambiguously is not traded.

---

## 5. Modeling plan

*(Unchanged from Revision 1.)* Separate `mbb`/`wbb` pipelines. Baselines (home/rating, Elo with margin of victory) → adjusted-efficiency model → logistic and gradient-boosted feature models → calibration. Chosen by out-of-sample log loss, Brier score and calibration. Feature value is checked by ablation with bootstrap confidence intervals. Walk-forward validation by season. Early-season priors come from regressed prior-season ratings, and larger edges are required early in the season.

**New benefit:** because Kalshi bid/ask history is available, the backtest can measure EV against prices that were **actually executable** at the time, rather than sportsbook lines alone (for whatever span of seasons Kalshi has NCAA markets).

---

## 6. Trading & risk rules (paper ledger)

```
EV per contract (buy YES at ask a) = p_model − a − fee(a)
Trade only if EV ≥ min_ev (3¢) AND edge ≥ k × model_uncertainty
             AND displayed size ≥ min_liquidity AND spread ≤ max_spread
```

| Limit | Proposed default (paper balance $83.54) |
|---|---|
| Sizing | 0.25 × Kelly, then capped |
| Max cost per position / per game | 5% of equity (~$4.18), one side per game |
| Max aggregate open exposure | 30% |
| Daily realized loss stop | 8% |
| Max drawdown halt | 25% from peak (manual restart) |
| Cash reserve | ≥ 50% |

**Pregame guard (fail closed):** tip-off is taken from ESPN and cross-checked against Kalshi's `occurrence_datetime`/`expected_expiration_time` and rules text. No new paper orders if: now ≥ tip − 15 min; sources disagree; ESPN status isn't "scheduled"; market isn't `active`; or data is stale.

**Modes:** manual approval (default) or automatic paper execution. Neither sends orders anywhere.

---

## 7. Architecture

```
           ┌──────────────── Engine process (APScheduler) ──────────────────┐
 ESPN ────▶│ data/ providers → validation → store                           │
 Odds API ─▶│ features → models (mbb, wbb) → predictions                    │
 Kalshi ───▶│ marketdata/ (GET-only, public paths) → snapshots               │
 (public)  │ trading/ EV → sizing → risk → paper simulator → ledger → settle │
           └───────────────┬────────────────────────────────▲───────────────┘
                    ┌──────▼──────── SQLite (WAL) / Postgres ─┴──────┐
                    └──────▲─────────────────────────────────────────┘
                    ┌──────┴──────── Streamlit dashboard ────────────┐
                    │ reads state; writes approvals/controls as rows │
```

**Safety design:** the Kalshi client (`marketdata/kalshi_public.py`) has no credentials, no signing code and no POST/DELETE methods. A path allow-list permits only `/series`, `/events`, `/markets`, `/markets/*/orderbook`, candlesticks, trades and historical market-data paths, and anything else raises. A test asserts that no `portfolio`, `orders` or signing code exists in the package. The dashboard never touches external APIs; approvals and emergency stop are DB commands that the engine checks right before every paper fill.

Tech: Python 3.12, httpx, pandas/numpy, scikit-learn, XGBoost/LightGBM, SQLAlchemy 2 + Alembic, APScheduler, Streamlit + Plotly, pydantic-settings, pytest (+ respx), ruff. Money is handled as `Decimal`.

### Repository structure

```
kalshi-ncaabot/
├── README.md
├── CLAUDE.md
├── docs/  (MASTER_PROMPT.md, PHASE1_PLAN.md, ARCHITECTURE.md, DEV_LOG.md, MODEL_REPORTS/)
├── .env.example  .gitignore  pyproject.toml  alembic/  config/settings.toml
├── src/ncaabot/
│   ├── config.py
│   ├── db/                     # models, session, repositories
│   ├── marketdata/
│   │   ├── kalshi_public.py    # GET-only, allow-listed, no credentials
│   │   ├── snapshots.py        # order-book/price recording
│   │   └── discovery.py        # NCAA market discovery + game↔market matching
│   ├── data/
│   │   ├── providers/          # espn.py, cbbd.py, odds_api.py
│   │   ├── validation.py  team_mapping.py  ingest.py
│   ├── features/               # Elo, adjusted efficiency, matchup features
│   ├── models/                 # baselines, logistic, gbm, calibration, registry
│   ├── trading/
│   │   ├── fees.py  ev.py  sizing.py  risk.py   # risk.py includes pregame guard
│   ├── paper/
│   │   ├── simulator.py        # book-walking fills, latency, resting orders
│   │   ├── ledger.py           # cash, positions, P&L, reconciliation
│   │   └── settlement.py
│   ├── backtest/               # walk-forward engine, metrics, reports
│   ├── engine/                 # scheduler, jobs, command processing
│   └── logging.py
├── dashboard/  (app.py, pages/)
├── scripts/    (backfill, train, record_prices, check_marketdata)
└── tests/      (simulator, ledger, risk, guard, safety allow-list first)
```

---

## 8. Limitations & risks

1. **Simulated fills are optimistic, even when conservative.** Real orders would move thin books and face queue competition. Paper P&L will overstate real results to some degree, and reports must say so.
2. **Thin women's markets** may make most women's opportunities untradeable at meaningful size.
3. **ESPN endpoints are unofficial** and can break. They are behind a provider interface, raw responses are cached, and validation raises alarms.
4. **No reliable injury data.**
5. **Small paper balance + fees:** few games will clear the EV threshold after costs.
6. **Kalshi NCAA market history may be short** (possibly one prior season), so the market-based backtest sample may be small.
7. **Timing:** with the infrastructure and models ready by mid/late January, there are ~6–8 weeks of live paper trading this season.
8. **OneDrive location:** live SQLite and `.git` inside a synced folder risk corruption. Recommend moving to e.g. `C:\dev\kalshi-ncaabot`.

---

## 9. Decisions & authorizations needed

| # | Item | Status |
|---|---|---|
| 1 | Price source: Kalshi public API | ✅ Decided |
| 2 | Execution: internal paper simulator | ✅ Decided |
| 3 | CLAUDE.md rules matching Revision 2 | ✅ Written in Phase 2 |
| 4 | GitHub: `winget install GitHub.cli` then `gh auth login` (you run these) | ✅ Done; private repo created in Phase 2 |
| 5 | Project location (move out of OneDrive?) | ✅ Moved to `C:\dev\kalshi-ncaabot` |
| 6 | The Odds API free key in `.env` | Optional, needed by Phase 3 |
| 7 | CollegeBasketballData free key | Optional |
| 8 | Risk and simulator defaults (§3, §6) | ✅ Approved as proposed (2026-12-19) |
| — | Kalshi demo key | **No longer needed** |
| — | Oddpool key | **Not used by the bot** |

---

## Sources

- Kalshi: live public API responses (2026-12-18); docs: [API environments](https://docs.kalshi.com/getting_started/api_environments), [Demo environment](https://docs.kalshi.com/getting_started/demo_env), [Orderbook](https://docs.kalshi.com/api-reference/market/get-market-orderbook.md), [Fixed-point migration](https://docs.kalshi.com/getting_started/fixed_point_migration.md), [Rate limits](https://docs.kalshi.com/getting_started/rate_limits), [Fee schedule](https://kalshi.com/docs/kalshi-fee-schedule.pdf)
- Oddpool: [Terms](https://www.oddpool.com/terms), [Pricing](https://www.oddpool.com/pricing), [API docs](https://docs.oddpool.com/websocket/overview)
- Data: [The Odds API – NCAAB](https://the-odds-api.com/sports/ncaab-odds.html), [WNCAAB](https://the-odds-api.com/sports/wncaab-odds.html), [historical](https://the-odds-api.com/historical-odds-data/), [wehoop](https://www.rdocumentation.org/packages/wehoop/versions/3.0.0), [CFBD/CBBD tiers](https://collegefootballdata.com/api-tiers)
