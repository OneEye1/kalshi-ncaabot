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
```

## Conventions

- Python 3.12, `src/` layout, package `ncaabot`. Settings via `NCAABOT_*` env vars (`config.py`, `.env.example`).
- Schema changes go through Alembic migrations (`render_as_batch` for SQLite). Keep models PostgreSQL-compatible (`ExactDecimal`, `UTCDateTime`, JSON).
- Kalshi order books return bids only; YES ask = 1 − best NO bid. Never treat the midpoint as executable.
- Read fee type/multiplier from `/series/{ticker}` at runtime; never hard-code fees.
- Update `docs/DEV_LOG.md` and the README when a phase step completes.
