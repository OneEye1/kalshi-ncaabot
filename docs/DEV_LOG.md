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
