"""Command-line entry point: ``ncaabot <command>`` (or ``python -m ncaabot``).

All commands only READ external data. None of them can place orders.
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import threading
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from ncaabot.config import get_settings
from ncaabot.db.session import get_engine, session_scope
from ncaabot.sports import Sport


def _sports(arg: str) -> list[Sport]:
    return list(Sport) if arg == "both" else [Sport(arg)]


def _seasons(arg: str) -> list[int]:
    if "-" in arg:
        a, b = arg.split("-")
        return list(range(int(a), int(b) + 1))
    return [int(x) for x in arg.split(",")]


def _providers():
    from ncaabot.data.cache import RawCache
    from ncaabot.data.providers.espn import EspnProvider
    from ncaabot.data.providers.sdv import SdvProvider

    cache = RawCache(get_settings().data_dir / "raw")
    return cache, EspnProvider, SdvProvider


def cmd_teams(a: argparse.Namespace) -> None:
    from ncaabot.data.jobs import refresh_teams

    cache, Espn, _ = _providers()
    espn = Espn.create(cache)
    try:
        for sp in _sports(a.sport):
            print(sp, "D1 teams:", refresh_teams(espn, get_engine(), sp))
    finally:
        espn.close()


def cmd_backfill_games(a: argparse.Namespace) -> None:
    from ncaabot.data.jobs import backfill_seasons

    cache, _, Sdv = _providers()
    sdv = Sdv.create(cache)
    try:
        for sp in _sports(a.sport):
            res = backfill_seasons(
                sdv, get_engine(), sp, _seasons(a.seasons), max_age_h=a.max_age_h
            )
            for season, d in res.items():
                print(sp, season, {k: v for k, v in d.items() if k != "sample_issues"})
    finally:
        sdv.close()


def cmd_update_games(a: argparse.Namespace) -> None:
    from ncaabot.data.jobs import update_recent

    cache, Espn, _ = _providers()
    espn = Espn.create(cache)
    try:
        for sp in _sports(a.sport):
            d = update_recent(espn, get_engine(), sp, a.days_back, a.days_ahead)
            print(sp, {k: v for k, v in d.items() if k != "sample_issues"})
    finally:
        espn.close()


def cmd_backfill_kalshi(a: argparse.Namespace) -> None:
    from ncaabot.marketdata.history import backfill_candles, backfill_markets
    from ncaabot.marketdata.kalshi_public import KalshiPublicClient

    with KalshiPublicClient.from_settings() as k:
        if not a.candles_only:
            print("markets:", backfill_markets(k, get_engine()))
        if not a.markets_only:
            print("candles:", backfill_candles(k, get_engine(), limit=a.limit))


def cmd_map(a: argparse.Namespace) -> None:
    from ncaabot.data.team_mapping import map_markets

    with session_scope() as s:
        print(map_markets(s, remap=a.remap))


def cmd_record(a: argparse.Namespace) -> None:
    from ncaabot.marketdata.kalshi_public import KalshiPublicClient
    from ncaabot.marketdata.recorder import PriceRecorder

    with KalshiPublicClient.from_settings() as k:
        rec = PriceRecorder(k, get_engine())
        espn = None
        if getattr(a, "with_games", False):
            from ncaabot.data.jobs import refresh_teams, update_recent

            cache, Espn, _ = _providers()
            espn = Espn.create(cache)
            eng = get_engine()
            rec.periodic["update_games"] = (
                a.games_interval_h * 3600,
                lambda: {
                    sp.value: {
                        k2: v
                        for k2, v in update_recent(espn, eng, sp).items()
                        if k2 != "sample_issues"
                    }
                    for sp in Sport
                },
            )
            rec.periodic["refresh_teams"] = (
                7 * 86400,
                lambda: {sp.value: refresh_teams(espn, eng, sp) for sp in Sport},
            )
        if getattr(a, "paper", False):
            from ncaabot.models.predict import predict_upcoming
            from ncaabot.paper.config import load_config
            from ncaabot.paper.engine import PaperEngine

            eng = get_engine()
            paper = PaperEngine(eng, k, load_config(), cfg_loader=load_config)
            rec.periodic["predict"] = (
                a.predict_interval_h * 3600,
                lambda: {
                    sp.value: len(predict_upcoming(eng, sp, _models_dir(), days_ahead=2))
                    for sp in Sport
                },
            )
            rec.periodic["paper_cycle"] = (a.paper_interval_min * 60, paper.cycle)
            # Orders approved in the dashboard are booked on the next loop tick.
            rec.periodic["paper_approvals"] = (0, paper.process_approved)
        if a.once:
            print(rec.tick())
            return
        stop = threading.Event()
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        logging.getLogger(__name__).info("price recorder started (Ctrl+C to stop)")
        try:
            rec.run(stop)
        finally:
            if espn is not None:
                espn.close()


def cmd_status(a: argparse.Namespace) -> None:
    from ncaabot.db.models import (
        Game,
        JobRun,
        KalshiCandle,
        KalshiMarket,
        MarketGameLink,
        MarketSnapshot,
        Team,
        TeamGameStats,
    )

    with session_scope() as s:

        def count(model, *where):
            return s.scalar(select(func.count()).select_from(model).where(*where))

        out = {
            "teams": dict(s.execute(select(Team.sport, func.count()).group_by(Team.sport)).all()),
            "d1_teams": dict(
                s.execute(
                    select(Team.sport, func.count()).where(Team.is_d1).group_by(Team.sport)
                ).all()
            ),
            "games_by_season": {
                f"{sp} {se}": n
                for sp, se, n in s.execute(
                    select(Game.sport, Game.season, func.count())
                    .group_by(Game.sport, Game.season)
                    .order_by(Game.sport, Game.season)
                )
            },
            "team_box_rows": count(TeamGameStats),
            "kalshi_markets": dict(
                s.execute(
                    select(KalshiMarket.status, func.count()).group_by(KalshiMarket.status)
                ).all()
            ),
            "links": dict(
                s.execute(
                    select(MarketGameLink.status, func.count()).group_by(MarketGameLink.status)
                ).all()
            ),
            "snapshots": dict(
                s.execute(
                    select(MarketSnapshot.source, func.count()).group_by(MarketSnapshot.source)
                ).all()
            ),
            "snapshots_last_hour": count(
                MarketSnapshot, MarketSnapshot.captured_at >= datetime.now(UTC) - timedelta(hours=1)
            ),
            "candles": count(KalshiCandle),
            "last_jobs": {
                j: f"{st} {t:%Y-%m-%d %H:%MZ}"
                for j, st, t in s.execute(
                    select(JobRun.job, JobRun.status, func.max(JobRun.started_at)).group_by(
                        JobRun.job
                    )
                )
            },
        }
    print(json.dumps(out, indent=2, default=str))


def _models_dir():
    return get_settings().data_dir / "models"


def cmd_train(a: argparse.Namespace) -> None:
    from ncaabot.models.pipeline import train_sport

    for sport in _sports(a.sport):
        res = train_sport(get_engine(), sport, _models_dir(), tune=a.tune)
        r = res["report"]
        brief = {
            "sport": str(sport),
            "saved": res["path"],
            "selected": r["selected"],
            "valid": r["valid"],
            "test": r["test"],
            "test_vs_elo": r["test_vs_elo"],
            "kalshi_all": {
                k: {kk: v[kk] for kk in ("n_games", "model", "market_mid")}
                for k, v in r.get("kalshi", {}).get("all", {}).items()
            },
        }
        print(json.dumps(brief, indent=2, default=str))


def cmd_predict(a: argparse.Namespace) -> None:
    from ncaabot.models.predict import predict_upcoming

    for sport in _sports(a.sport):
        df = predict_upcoming(
            get_engine(), sport, _models_dir(), days_ahead=a.days, store=not a.no_store
        )
        print(
            f"# {sport}: model {df.attrs['model_version']}, data as of "
            f"{df.attrs['data_as_of']:%Y-%m-%d %H:%M} UTC, {len(df)} games"
        )
        print(df.drop(columns=["game_id"]).to_string(index=False))


def cmd_report(a: argparse.Namespace) -> None:
    from pathlib import Path

    from ncaabot.models.report import render
    from ncaabot.models.train import load_current

    parts = []
    for sport in _sports(a.sport):
        _, manifest = load_current(_models_dir(), str(sport))
        parts.append(render(str(sport), manifest))
    text_out = "\n\n".join(parts) + "\n"
    if a.out:
        Path(a.out).write_text(text_out, encoding="utf-8")
        print(f"wrote {a.out}")
    else:
        print(text_out)


def _paper_engine():
    from ncaabot.marketdata.kalshi_public import KalshiPublicClient
    from ncaabot.paper.config import load_config
    from ncaabot.paper.engine import PaperEngine

    return KalshiPublicClient.from_settings(), PaperEngine, load_config()


def cmd_paper(a: argparse.Namespace) -> None:
    """Paper-trading controls. Everything here is simulated; nothing is sent anywhere."""
    from ncaabot.paper import ledger
    from ncaabot.paper.config import load_config
    from ncaabot.paper.report import paper_status

    cfg = load_config()
    if a.action == "backtest":
        from ncaabot.backtest.replay import replay, unseen_inputs

        for sport in _sports(a.arg or "both"):
            quotes, p_home, version = unseen_inputs(get_engine(), sport, _models_dir())
            w = a.weight if a.weight is not None else cfg.model_weight[sport.value]
            r = replay(quotes, p_home, cfg, w)
            out = {
                "sport": sport.value,
                "model": version,
                "summary": r.summary,
                "skipped": r.skipped,
            }
            print(json.dumps(out, indent=2))
            if a.save:
                from ncaabot.backtest.replay import save_result

                out["trades"] = r.trades
                print(f"saved {save_result(out, get_settings().data_dir / 'backtests')}")
        return
    if a.action in ("realism", "live"):
        if a.action == "live":
            from ncaabot.paper.live import render, report
        else:
            from ncaabot.paper.realism import render, report

        md = render(report(get_engine(), cfg, datetime.now(UTC)))
        if a.out:
            from pathlib import Path

            Path(a.out).write_text(md, encoding="utf-8")
            print(f"wrote {a.out}")
        else:
            print(md)
        return
    if a.action in ("cycle", "approve"):
        client, Engine_, cfg = _paper_engine()
        with client:
            pe = Engine_(get_engine(), client, cfg)
            if not cfg.approved:
                print("WARNING: trading config not yet approved (config/trading.json)")
            if a.action == "cycle":
                print(json.dumps(pe.cycle(), indent=2, default=str))
            else:
                o = pe.approve(int(a.arg))
                print(f"order {o.id}: {o.status} - {o.reason}")
        return
    with session_scope() as s:
        now = datetime.now(UTC)
        ledger.ensure_initialized(s, cfg, now)
        ctl = ledger.controls(s)
        if a.action == "reject":
            from ncaabot.db.models import PaperOrder

            o = s.get(PaperOrder, int(a.arg))
            if o is None or o.status != "pending_approval":
                raise SystemExit(f"order {a.arg} is not awaiting approval")
            o.status, o.reason = "rejected", "rejected by user"
        elif a.action == "pause":
            ctl.paused = True
        elif a.action == "resume":
            ctl.paused = False
            ctl.emergency_stop = False
            if a.arg == "clear-halt":
                ctl.halted, ctl.halt_reason = False, ""
        elif a.action == "stop":
            ctl.emergency_stop = True  # pending recommendations expire on the next cycle
        elif a.action == "mode":
            if a.arg not in ("manual", "auto"):
                raise SystemExit("mode must be 'manual' or 'auto'")
            ctl.mode = a.arg
        elif a.action == "reconcile":
            problems = ledger.reconcile(s, cfg)
            print("ledger consistent" if not problems else "\n".join(problems))
            return
        print(json.dumps(paper_status(s, cfg, now), indent=2, default=str))


def cmd_dashboard(a: argparse.Namespace) -> None:
    """Start the Streamlit dashboard on 127.0.0.1 (local only, no telemetry)."""
    import subprocess
    import sys
    from pathlib import Path

    app = Path(__file__).parent / "dashboard" / "app.py"
    cmd = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(app),
        "--server.address",
        "127.0.0.1",
        "--server.port",
        str(a.port),
        "--server.headless",
        "true",
        "--client.toolbarMode",
        "viewer",
        "--browser.gatherUsageStats",
        "false",
    ]
    print(f"Dashboard: http://localhost:{a.port}  (Ctrl+C to stop)")
    raise SystemExit(subprocess.call(cmd))  # noqa: S603 - fixed args: our interpreter + app


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ncaabot", description=__doc__.splitlines()[0])
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("teams", help="refresh the ESPN D1 team lists")
    p.add_argument("--sport", choices=["mbb", "wbb", "both"], default="both")
    p.set_defaults(fn=cmd_teams)

    p = sub.add_parser(
        "backfill-games", help="load historical games + box scores (sportsdataverse)"
    )
    p.add_argument("--sport", choices=["mbb", "wbb", "both"], default="both")
    p.add_argument("--seasons", default="2012-2027", help="e.g. 2015-2027 or 2026,2027")
    p.add_argument(
        "--max-age-h",
        type=float,
        default=None,
        help="re-download cached season files older than this",
    )
    p.set_defaults(fn=cmd_backfill_games)

    p = sub.add_parser("update-games", help="refresh recent/upcoming games from ESPN")
    p.add_argument("--sport", choices=["mbb", "wbb", "both"], default="both")
    p.add_argument("--days-back", type=int, default=3)
    p.add_argument("--days-ahead", type=int, default=7)
    p.set_defaults(fn=cmd_update_games)

    p = sub.add_parser("backfill-kalshi", help="store settled Kalshi NCAA markets + candles")
    p.add_argument("--limit", type=int, default=None, help="max markets for candles")
    p.add_argument("--markets-only", action="store_true")
    p.add_argument("--candles-only", action="store_true")
    p.set_defaults(fn=cmd_backfill_kalshi)

    p = sub.add_parser("map", help="map Kalshi markets to ESPN games")
    p.add_argument("--remap", action="store_true", help="re-evaluate already mapped markets")
    p.set_defaults(fn=cmd_map)

    p = sub.add_parser("record", help="continuously record real Kalshi prices")
    p.add_argument("--once", action="store_true", help="run a single cycle and exit")
    p.set_defaults(fn=cmd_record)

    p = sub.add_parser("run", help="record prices + refresh ESPN games periodically")
    p.add_argument("--once", action="store_true")
    p.add_argument("--games-interval-h", type=float, default=2.0)
    p.add_argument(
        "--paper",
        action="store_true",
        help="also issue predictions and run paper-trading cycles (simulated)",
    )
    p.add_argument("--predict-interval-h", type=float, default=2.0)
    p.add_argument("--paper-interval-min", type=float, default=10.0)
    p.set_defaults(fn=cmd_record, with_games=True)

    p = sub.add_parser("train", help="fit, select and evaluate win-probability models")
    p.add_argument("--sport", choices=["mbb", "wbb", "both"], default="both")
    p.add_argument(
        "--tune", action="store_true", help="re-tune rating parameters (train split only)"
    )
    p.set_defaults(fn=cmd_train)

    p = sub.add_parser("predict", help="win probabilities for upcoming games")
    p.add_argument("--sport", choices=["mbb", "wbb", "both"], default="both")
    p.add_argument("--days", type=float, default=2.0)
    p.add_argument("--no-store", action="store_true", help="don't record the predictions")
    p.set_defaults(fn=cmd_predict)

    p = sub.add_parser("report", help="render the current models' evaluation as markdown")
    p.add_argument("--sport", choices=["mbb", "wbb", "both"], default="both")
    p.add_argument("--out", default=None, help="write to this file instead of stdout")
    p.set_defaults(fn=cmd_report)

    p = sub.add_parser("paper", help="paper ledger and controls (simulated; nothing is sent)")
    p.add_argument(
        "action",
        choices=[
            "status",
            "cycle",
            "approve",
            "reject",
            "pause",
            "resume",
            "stop",
            "mode",
            "reconcile",
            "backtest",
            "realism",
            "live",
        ],
    )
    p.add_argument(
        "arg",
        nargs="?",
        default=None,
        help="order id (approve/reject), manual|auto (mode), clear-halt (resume), "
        "mbb|wbb|both (backtest)",
    )
    p.add_argument(
        "--weight",
        type=float,
        default=None,
        help="backtest only: model weight in the model/market blend (default: config)",
    )
    p.add_argument(
        "--save", action="store_true", help="backtest only: save results for the dashboard"
    )
    p.add_argument("--out", default=None, help="realism/live only: write the markdown report here")
    p.set_defaults(fn=cmd_paper)

    p = sub.add_parser("dashboard", help="start the local Streamlit dashboard")
    p.add_argument("--port", type=int, default=8501)
    p.set_defaults(fn=cmd_dashboard)

    p = sub.add_parser("status", help="show data coverage and last job runs")
    p.set_defaults(fn=cmd_status)

    a = ap.parse_args(argv)
    level = getattr(logging, get_settings().log_level.upper(), logging.INFO)
    logging.basicConfig(
        level=logging.DEBUG if a.verbose else level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    a.fn(a)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
