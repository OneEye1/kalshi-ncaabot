"""Data-access layer: the views get their data here instead of opening sessions.

Reads go through ``queries``. The only writes are the ones ``actions`` allows, plus the
one-time starting deposit the ledger needs before it can report anything.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

from sqlalchemy.orm import Session

from ncaabot.config import get_settings
from ncaabot.dashboard import queries
from ncaabot.db.session import make_engine, session_scope
from ncaabot.paper import ledger
from ncaabot.paper.config import TradingConfig

# The recorder lists markets every 5 minutes but stores an unchanged quote only hourly.
MARKET_DATA_MAX_AGE = timedelta(minutes=65)
# The paper engine cycles every 10 minutes.
ENGINE_MAX_AGE = timedelta(minutes=25)


@lru_cache(maxsize=4)
def _engine(url: str):
    return make_engine(url)


@contextmanager
def session() -> Iterator[Session]:
    with session_scope(_engine(get_settings().db_url)) as s:
        yield s


def now() -> datetime:
    return datetime.now(UTC)


def freshness(at: datetime | None, at_now: datetime, max_age: timedelta) -> str:
    """``fresh``, ``stale`` or ``never``."""
    if at is None:
        return "never"
    return "fresh" if at_now - at <= max_age else "stale"


@dataclass(frozen=True)
class Status:
    state: str
    mode: str
    market_data_at: datetime | None
    market_data: str
    engine_cycle_at: datetime | None
    engine: str
    warnings: tuple[tuple[str, str], ...]  # (level: "error" | "warning", message)


def status(cfg: TradingConfig) -> Status:
    """Header status. "Running" is only claimed when the engine has cycled recently."""
    at = now()
    with session() as s:
        ctl = ledger.controls(s)
        mode, paused = ctl.mode, ctl.paused
        stopped, halted, reason = ctl.emergency_stop, ctl.halted, ctl.halt_reason
        cyc = queries.last_cycle(s)
        cycle_at = cyc.started_at if cyc else None
        fresh = queries.market_data_freshness(s)
        jobs = queries.job_status(s)
        problems = ledger.reconcile(s, cfg)

    data_at = max(
        (t for t in (fresh["last_order_book"], fresh["last_listing"]) if t is not None),
        default=None,
    )
    data = freshness(data_at, at, MARKET_DATA_MAX_AGE)
    engine = freshness(cycle_at, at, ENGINE_MAX_AGE)
    if stopped:
        state = "Emergency stop"
    elif halted:
        state = "Halted (drawdown)"
    elif paused:
        state = "Paused"
    elif engine == "fresh":
        state = "Running"
    else:
        state = "Engine not running"

    warnings: list[tuple[str, str]] = []
    if problems:
        warnings.append(("error", "The paper ledger does not reconcile. See Risk & System."))
    if stopped:
        warnings.append(("error", "Emergency stop is on: no new paper orders."))
    if halted:
        warnings.append(("error", f"Trading halted by drawdown limit: {reason}"))
    if data == "never":
        warnings.append(("warning", "No market data has been recorded yet."))
    elif data == "stale":
        warnings.append(("warning", "Market data is stale. Figures below may be out of date."))
    if engine != "fresh":
        warnings.append(("warning", "The paper engine has not run recently."))
    failed = sorted(jobs[jobs.status == "error"].job) if not jobs.empty else []
    if failed:
        warnings.append(("warning", f"Latest run failed for: {', '.join(failed)}"))
    if not cfg.approved:
        warnings.append(("warning", "Risk limits have not been approved (Risk & System page)."))
    return Status(state, mode, data_at, data, cycle_at, engine, tuple(warnings))


def portfolio_view(cfg: TradingConfig) -> dict[str, Any]:
    """Ledger summary with the curve and open positions, all read at one instant."""
    at = now()
    with session() as s:
        ledger.ensure_initialized(s, cfg, at)
        return {
            "as_of": at,
            "summary": queries.portfolio(s, cfg, at),
            "curve": queries.equity_curve(s),
            "positions": queries.open_positions(s, at),
        }
