# Kalshi NCAA Basketball Paper-Trading Bot

A research system that estimates NCAA Division I basketball (men's and women's) game probabilities with its own statistical models, compares them with **real Kalshi prices**, and records **simulated** trades in an internal paper ledger.

> **This project never places orders on any exchange.** It reads Kalshi's public, unauthenticated market-data API and simulates fills against the real order book. It holds no exchange credentials, and its HTTP layer rejects anything other than GET requests to allow-listed public market-data paths.

See [docs/MASTER_PROMPT.md](docs/MASTER_PROMPT.md) for the full specification and [docs/PHASE1_PLAN.md](docs/PHASE1_PLAN.md) for research and architecture.

## Status

| Phase | State |
|---|---|
| 1. Research & planning | ✅ Done |
| 2. Project setup: repo, environment, database, read-only Kalshi client | ✅ Done |
| 3. Data infrastructure | Next |
| 4–8. Models, paper trading, dashboard, integration, live paper trading | Planned |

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
alembic/                    database migrations
scripts/check_marketdata.py live smoke test / snapshot recorder
tests/                      safety, client, database (+ opt-in live tests)
docs/                       spec, plan, dev log, architecture
```

## Safety design

- `KalshiPublicClient` has only `get_*` / `iter_*` read methods.
- Every request passes through `GuardedTransport`, which rejects: non-GET methods, non-HTTPS, hosts other than Kalshi's production API host, paths outside the public market-data allow-list, account and trading path segments (`portfolio`, `orders`, ...), auth headers, and request bodies. This also applies if the underlying `httpx` client is used directly.
- `tests/test_safety.py` covers all of the above. It also statically scans the source tree for signing, credential and order code, and checks dependencies for crypto/exchange SDKs.

## Simulated results

All ledger balances and P&L produced by this project are **simulated** (paper). Simulated fills are optimistic even with conservative assumptions. See PHASE1_PLAN §3 and §8.
