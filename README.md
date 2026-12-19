# Kalshi NCAA Basketball Paper-Trading Bot

A research system that estimates NCAA Division I basketball (men's and women's) game probabilities with its own statistical models, compares them with **real Kalshi prices**, and records **simulated** trades in an internal paper ledger.

> **This project never places orders on any exchange.** It reads Kalshi's public, unauthenticated market-data API and simulates fills against the real order book. It holds no exchange credentials, and its HTTP layer rejects anything other than GET requests to allow-listed public market-data paths.

See [docs/MASTER_PROMPT.md](docs/MASTER_PROMPT.md) for the full specification and [docs/PHASE1_PLAN.md](docs/PHASE1_PLAN.md) for research and architecture.

## Status

| Phase | State |
|---|---|
| 1. Research & planning | ✅ Done |
| 2. Project setup: repo, environment, database, read-only Kalshi client | ✅ Done |
| 3. Data infrastructure: games, box scores, Kalshi↔ESPN mapping, price recording, Kalshi history | ✅ Done |
| 4. Predictive modeling: ratings, features, model selection, test, comparison with real Kalshi prices | ✅ Done |
| 5. Paper-trading infrastructure: simulator, ledger, EV, sizing, risk, settlement, replay backtest | ✅ Done (risk defaults awaiting approval) |
| 6. Dashboard: Streamlit UI, analytics, manual approval, controls, emergency stop | ✅ Done |
| 7. Integration and testing: end-to-end, stress, recovery, simulator realism, CI | ✅ Done |
| 8. Live paper trading: shadow log of every evaluation, live model-vs-Kalshi report ([runbook](docs/LIVE_TRADING.md)) | 🟢 Running (season-long) |

Details in [docs/DEV_LOG.md](docs/DEV_LOG.md).

## Setup (Windows / PowerShell)

Requires Python 3.12.

```powershell
git clone https://github.com/<owner>/kalshi-ncaabot.git
cd kalshi-ncaabot
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
Copy-Item .env.example .env     # defaults work; no Kalshi credentials needed
alembic upgrade head            # creates data/ncaabot.db (SQLite, WAL mode)
python -m pytest                # offline tests
python -m pytest -m live        # optional: checks against the real Kalshi public API
python scripts/check_marketdata.py --save   # discover open NCAA markets, store a snapshot
```

### Loading data (first time, ~15 min + ~2.5 h for Kalshi candles)

```powershell
ncaabot teams                              # ESPN D1 team lists
ncaabot backfill-games --sport mbb --seasons 2008-2027
ncaabot backfill-games --sport wbb --seasons 2010-2027
ncaabot update-games                       # ESPN: last 3 days + next 7, missing box scores
ncaabot backfill-kalshi                    # settled Kalshi NCAA markets + hourly bid/ask candles (resumable)
ncaabot map                                # map Kalshi markets to ESPN games/teams
ncaabot status                             # coverage summary and last job runs
```

### Models

```powershell
ncaabot train                              # both sports: fit, select, test, compare with Kalshi, register
ncaabot train --sport wbb --tune           # also re-tune rating parameters (train seasons only; slow)
ncaabot predict --days 2                   # probabilities for upcoming games, stored in model_predictions
ncaabot report --out docs/MODEL_REPORTS/latest.md
```

Men's and women's models are separate. Seasons are split chronologically: train (to 2021), valid (2022–2024), test (2025–2026, scored once). The 2025-26 and 2026-27 seasons are never used for fitting, so they are also used to compare the model with real Kalshi prices. Results: [docs/MODEL_REPORTS/](docs/MODEL_REPORTS/).

### Paper trading (simulated)

Every figure below is **simulated**. Orders and fills exist only in the bot's own ledger, filled against real Kalshi order books; nothing is sent to any exchange.

```powershell
ncaabot paper status                # cash, positions marked to the real bid, P&L, pending recommendations
ncaabot paper cycle                 # one decision cycle: settle, mark, evaluate upcoming games
ncaabot paper approve 12            # manual mode: re-check order 12 with fresh data, then simulate the fill
ncaabot paper reject 12
ncaabot paper mode auto             # or manual (default)
ncaabot paper pause | resume | stop # stop = emergency stop; "resume clear-halt" clears a drawdown halt
ncaabot paper reconcile             # ledger consistency check
ncaabot paper backtest both --weight 1.0   # replay the rules on unseen seasons' pregame quotes
ncaabot paper realism --out docs/SIM_REALISM.md   # simulator assumptions vs recorded real books
ncaabot paper live --out docs/LIVE_REPORT.md      # live: model vs Kalshi on settled games, shadow trades, CLV
ncaabot run --paper                 # recorder + predictions every 2 h + a paper cycle every 10 min
```

Limits, simulator assumptions and the strategy live in [config/trading.json](config/trading.json). They are the PHASE1_PLAN proposals (decision 8) and are **not yet approved**. `model_weight` is 0 for both sports, so the engine only trades where the market contradicts itself (in practice never). Phase 4 and the Phase 5 replay found no out-of-sample edge for the model: trading on it alone lost 25% and hit the drawdown halt within weeks in both sports.

### Dashboard

```powershell
pip install -e ".[dashboard]"       # once: installs Streamlit
ncaabot dashboard                   # http://localhost:8501 (bound to 127.0.0.1 only)
```

Pages: Portfolio, Opportunities (approve or reject recommendations), Trade history (full explanation of each paper order, including the real order book it used), Predictions (model vs latest real Kalshi quote), Performance (settled paper trades plus backtests), Controls (start, pause, emergency stop, manual/auto, risk limits and simulator assumptions), System (data freshness, jobs, ledger reconciliation). Every section is labelled as paper (simulated), real market data, model estimates or backtest.

Seven sections (overview, games, portfolio, model performance, trade history, risk, research), a glossary and Advisor Presentation Mode. See [docs/DASHBOARD.md](docs/DASHBOARD.md).

The dashboard never calls Kalshi or any other service. It reads the local database and writes only control rows and `config/trading.json`. Approving marks a recommendation `approved`; the engine (`ncaabot run --paper`) re-checks it against fresh real market data and every risk rule before simulating the fill, and may still reject it. Streamlit's Deploy button is disabled: the app must never be published.

### Running continuously

`ncaabot run` records real Kalshi prices (top of book every 5 min; order books from 96 h before tip, every 2 min near tip; deduplicated, with an hourly heartbeat), maps new markets, refreshes ESPN games every 2 h and D1 teams weekly. It only reads data. Stop it with Ctrl+C.

For live paper trading run `ncaabot run --paper`: it adds model predictions every 2 h and a paper cycle every 10 min, which also writes the shadow log (see [docs/LIVE_TRADING.md](docs/LIVE_TRADING.md)).

To start it automatically at logon (optional), register a Windows scheduled task. It runs `scripts\run_engine.ps1`, which starts `ncaabot run --paper`. Logs go to `data\logs\`.

```powershell
$u = "$env:USERDOMAIN\$env:USERNAME"   # your account only: no admin rights needed
$a = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File C:\dev\kalshi-ncaabot\scripts\run_engine.ps1"
$p = New-ScheduledTaskPrincipal -UserId $u -LogonType Interactive -RunLevel Limited
$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5) -ExecutionTimeLimit 0
Register-ScheduledTask -TaskName "ncaabot-engine" -Action $a -Principal $p -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $u) -Settings $s
Start-ScheduledTask -TaskName "ncaabot-engine"   # start now instead of at next logon
```

Without the battery options Windows won't start the task on battery and stops it when the laptop is unplugged. Stop it with `Stop-ScheduledTask -TaskName ncaabot-engine`; remove it with `Unregister-ScheduledTask -TaskName ncaabot-engine`.


To use PostgreSQL instead, set `NCAABOT_DB_URL` (e.g. `postgresql+psycopg://...`), install a driver (`pip install "psycopg[binary]"`), and run `alembic upgrade head`.

## Layout

```
src/ncaabot/
  config.py                 settings (NCAABOT_* env vars)
  db/                       SQLAlchemy models, portable types, session, repository
  marketdata/
    guard.py                GET-only allow-list transport (the safety boundary)
    kalshi_public.py        read-only Kalshi market-data client
    models.py               typed Series / Event / Market / OrderBook / Candlestick / Trade
    recorder.py             continuous price / order-book recording
    history.py              settled-market and candle backfill
  data/
    providers/espn.py       ESPN public JSON (schedules, D1 teams, box scores)
    providers/sdv.py        sportsdataverse season files (historical backfill)
    validation.py ingest.py jobs.py team_mapping.py
  features/                 point-in-time Elo, adjusted efficiency, Four Factors, form, rest
  models/                   dataset/splits, tuning, candidate models, selection, registry, predict
  backtest/kalshi.py        model vs. real pregame Kalshi quotes, after-fee edge table
  backtest/replay.py        chronological replay of the paper rules on historical quotes
  trading/                  fees, EV and model/market blend, fractional-Kelly sizing, risk checks
  paper/                    config, execution simulator, ledger + settlement, engine, status
  dashboard/                Streamlit app: read-only queries, DB-only actions, views
  cli.py                    `ncaabot` command
config/team_aliases.csv     hand-reviewed Kalshi-name -> ESPN team aliases
config/model_params.json    rating parameters (tuned on train seasons only)
config/trading.json         paper-trading limits and simulator assumptions (awaiting approval)
alembic/                    database migrations
scripts/                    check_marketdata.py, run_engine.ps1
tests/                      safety, client, database, providers, mapping, recorder,
                            models (incl. no-look-ahead checks), predictions, Kalshi backtest, paper trading,
                            dashboard (+ opt-in live)
docs/                       spec, plan, dev log, architecture
```

## Safety design

- `KalshiPublicClient` has only `get_*` / `iter_*` read methods.
- Every request passes through `GuardedTransport`, which rejects: non-GET methods, non-HTTPS, hosts other than Kalshi's production API host, paths outside the public market-data allow-list, account and trading path segments (`portfolio`, `orders`, ...), auth headers, and request bodies. This also applies if the underlying `httpx` client is used directly.
- The paper engine reaches Kalshi only through `KalshiPublicClient`; `paper/`, `trading/` and `backtest/` import no HTTP or socket library (tested).
- The dashboard imports neither the Kalshi client nor the paper engine nor any HTTP library, listens on 127.0.0.1 only and has no Deploy button (tested).
- Network access is confined by test to four modules: the guard, the Kalshi client, the GET-only ESPN/sportsdataverse helper (which refuses any Kalshi host), and the CLI's dashboard launcher. The installed environment is checked for exchange SDKs and crypto libraries.
- `tests/test_safety.py` covers all of the above. CI (`.github/workflows/ci.yml`) runs lint, migrations and the offline tests, including the safety suite, on every push and pull request. It also statically scans the source tree for signing, credential and order code, and checks dependencies for crypto/exchange SDKs.

## Data sources and attribution

- **Kalshi** public market-data API: market prices, order books, settlements and history (read-only, no account).
- **ESPN** public JSON endpoints (unofficial): schedules, results, D1 teams, box scores.
- **SportsDataverse** ([sportsdataverse-data](https://github.com/sportsdataverse/sportsdataverse-data), CC-BY-4.0): historical ESPN schedules and team box scores, used for the backfill.

## Simulated results

All ledger balances and P&L produced by this project are **simulated** (paper). Simulated fills are optimistic even with conservative assumptions. See PHASE1_PLAN §3 and §8.
