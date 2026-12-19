# CLAUDE.md — Kalshi NCAA paper-trading bot

Source of truth: [docs/MASTER_PROMPT.md](docs/MASTER_PROMPT.md) (Revision 2) and [docs/PHASE1_PLAN.md](docs/PHASE1_PLAN.md). Progress: [docs/DEV_LOG.md](docs/DEV_LOG.md).

## Non-negotiable rules

1. **Paper trading only.** Prices come from Kalshi's public, unauthenticated, read-only market-data API. Execution is the internal simulator. Never add code that can send an order to any exchange (Kalshi production, Kalshi demo, or anything else).
2. **No exchange credentials** anywhere: no Kalshi API keys, no request signing, no `cryptography`/RSA code, no `portfolio`/order endpoints.
3. All Kalshi traffic goes through `ncaabot.marketdata.kalshi_public.KalshiPublicClient`, whose `GuardedTransport` (`marketdata/guard.py`) allows only HTTPS GET to allow-listed hosts and paths. Never call Kalshi with a raw `httpx`/`requests` client. Never widen the allow-list beyond public market-data paths.
4. `tests/test_safety.py` must keep passing and must never be weakened.
5. Oddpool is not used by the bot.
6. Never invent or silently substitute data. Fail closed when data is stale, missing or inconsistent.
7. Money and contract counts are `Decimal`, never float. Datetimes are timezone-aware UTC.
8. Repository stays **private**. Never commit `.env`, keys or the `data/` directory.

## Commands (PowerShell, from repo root)

```powershell
.venv\Scripts\Activate.ps1
python -m pytest                 # offline tests (live tests skipped)
python -m pytest -m live         # hits the real Kalshi public API
ruff check src tests scripts alembic; ruff format src tests scripts alembic
alembic upgrade head             # apply DB migrations
alembic revision --autogenerate -m "msg"   # after changing db/models.py
python scripts/check_marketdata.py [--save]
ncaabot status                   # data coverage + last job runs
ncaabot run                      # continuous price recording + ESPN refresh (read-only)
ncaabot map [--remap]            # Kalshi market -> ESPN game mapping
ncaabot train [--sport mbb] [--tune]   # fit/select/evaluate models, compare with Kalshi, register
ncaabot predict [--days 2]       # pre-game probabilities for upcoming games (stored)
ncaabot report --out docs/MODEL_REPORTS/<file>.md
ncaabot paper status|cycle|approve N|reject N|mode auto|pause|resume|stop|reconcile
ncaabot paper backtest both --weight 1.0 [--save]   # replay paper rules on unseen seasons
ncaabot paper realism [--out docs/SIM_REALISM.md]   # simulator vs recorded real books
ncaabot paper live [--out docs/LIVE_REPORT.md]       # live model vs Kalshi from the shadow log
ncaabot dashboard                # Streamlit UI on 127.0.0.1:8501 (pip install -e ".[dashboard]")
```

## Conventions

- Python 3.12, `src/` layout, package `ncaabot`. Settings via `NCAABOT_*` env vars (`config.py`, `.env.example`).
- Schema changes go through Alembic migrations (`render_as_batch` for SQLite). Keep models PostgreSQL-compatible (`ExactDecimal`, `UTCDateTime`, JSON).
- Kalshi order books return bids only; YES ask = 1 − best NO bid. Never treat the midpoint as executable.
- Read fee type/multiplier from `/series/{ticker}` at runtime; never hard-code fees.
- **Kalshi time fields are not the tip.** `expected_expiration_time` = scheduled tip + 3 h; `occurrence_datetime` is missing on archived markets and can move. Use the mapped ESPN `Game.start_time`; fall back to `estimated_tip()` only for display. Trade only `market_game_links.status == "mapped"`.
- Games are keyed `"{sport}:{espn_game_id}"`: old ESPN IDs repeat across men's and women's.
- Team aliases: add hand-reviewed rows to `config/team_aliases.csv`; don't loosen fuzzy thresholds.
- **No look-ahead.** Ratings and features for a game may use only games on *earlier dates*. Every new feature needs a perturbation test in `tests/test_models.py` (change results on/after a date; nothing on/before it may change).
- Model work is per sport, never pooled. Rating parameters are tuned on the train split only (`config/model_params.json`); candidates are compared on valid; test is scored once. Seasons the final model was fitted on must never be used to judge it against Kalshi.
- Models live in `data/models/<sport>/<timestamp>/` (manifest + pickle, not committed); `current.json` points to the active one.
- Paper trading: limits come from `config/trading.json` (decision 8 defaults, `approved: false` until the owner approves). Never change limits or `model_weight` without the owner's say-so. Cash comes only from `ledger_entries`; positions are derived from fills minus settlements. `ncaabot paper reconcile` must stay clean. Settle only from Kalshi's official `result`/`settlement_value`.
- Dashboard (`src/ncaabot/dashboard/`): `queries.py` read-only, `actions.py` writes only DB control rows and the trading config, `pages.py` UI. It must never import the Kalshi client, the paper engine or an HTTP library, never bind beyond 127.0.0.1, and never be deployed/published. Approvals go through the engine (`process_approved`), which re-checks with fresh data.
- Risk caps are hard guarantees: size with the worst cost an order can pay (limit price + `max_taker_fee_per_contract` over the price range); Kelly uses the expected cost. `tests/test_stress.py` checks every fill against every cap. A paper game is one transaction: any error records nothing.
- Phase 8 shadow log (`shadow_evaluations`): written by the paper cycle for every evaluated game, never touches the ledger. The live report scores each game at its last evaluation before the cutoff, with Kalshi's official results only. The rule for proposing a non-zero `model_weight` is pre-registered in `docs/LIVE_TRADING.md`; don't change it after seeing results.
- Network imports are allowed only in the modules listed in `tests/test_safety.py::NETWORK_ALLOWED`. Adding one there needs the owner's review.
- Write text files with `encoding="utf-8"` (Windows defaults to cp1252).
- Update `docs/DEV_LOG.md` and the README when a phase step completes.
