"""Render a training report (from ``train_sport``) as markdown for docs/MODEL_REPORTS/."""

from __future__ import annotations

from typing import Any

METRIC_COLS = ["n", "log_loss", "brier", "accuracy", "ece"]
EDGE_COLS = [
    "min_ev",
    "trades",
    "mean_ev_predicted",
    "mean_pnl_per_contract",
    "pnl_se",
    "roi_on_cost",
    "win_rate",
]


def _table(rows: list[dict], cols: list[str]) -> str:
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in rows:
        cells = ("" if r.get(c) is None else str(r.get(c)) for c in cols)
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out)


def _ci(d: dict) -> str:
    return f"{d['mean']:+.4f} (95% CI {d['lo']:+.4f} to {d['hi']:+.4f})"


def render(sport: str, manifest: dict[str, Any]) -> str:
    r = manifest["report"]
    p = manifest["params"]
    fit = manifest["fit"]
    lines = [f"## {sport.upper()}", ""]
    lines += [
        f"Model version `{sport}/{manifest['created_at']}` (commit `{manifest['git_commit']}`). "
        f"Selected: **{r['selected']}**, refitted on seasons {fit['fit_seasons'][0]}-"
        f"{fit['fit_seasons'][-1]} ({fit['n_fit']:,} games).",
        "",
        f"Rating parameters (tuned on train seasons only): Elo `{p['elo']}`; "
        f"efficiency `{p['efficiency']}`.",
        "",
        "### Validation (fit on train seasons, scored on valid seasons)",
        "",
        _table([{"model": k, **v} for k, v in r["valid"].items()], ["model", *METRIC_COLS]),
        "",
    ]
    if "selection_rule" in r:
        lines += [f"Selection rule: {r['selection_rule']}.", ""]
        vs = r.get("valid_vs_lowest", {})
        if vs:
            lines += [
                "Log loss minus the lowest-loss candidate (valid, 95% CI by game day):",
                "",
                _table([{"model": k, **v} for k, v in vs.items()], ["model", "mean", "lo", "hi"]),
                "",
            ]
    lines += [f"Selected minus Elo log loss on valid: {_ci(r['valid_vs_elo'])}.", ""]

    lines += [
        "### Test (refit on train+valid, scored once on test seasons)",
        "",
        _table([{"model": k, **v} for k, v in r["test"].items()], ["model", *METRIC_COLS]),
        "",
        f"Selected minus Elo log loss on test: {_ci(r['test_vs_elo'])}.",
        "",
        _table(
            [{"season": k, **v} for k, v in r["test_by_season"].items()],
            ["season", *METRIC_COLS],
        ),
        "",
        "Calibration on test (10 bins of P(home win)):",
        "",
        _table(r["test_calibration"], ["bin", "n", "p_mean", "y_mean"]),
        "",
    ]

    for key in [k for k in r if k.startswith("importance_valid_")]:
        lines += [
            f"### Feature-group importance ({key.removeprefix('importance_valid_')}, "
            "valid seasons)",
            "",
            "Increase in log loss when the group is shuffled; 95% CI from resampling game "
            "days. A CI above 0 means the group measurably helps out of sample.",
            "",
            _table(r[key], ["group", "delta_log_loss", "ci_lo", "ci_hi"]),
            "",
        ]

    k = r.get("kalshi", {})
    if not k:
        return "\n".join(lines)
    q = r["kalshi_quotes"]
    lines += [
        "### Against real Kalshi prices (seasons the model never saw)",
        "",
        f"{q['usable']:,} of {q['markets']:,} settled, mapped markets had a usable pregame "
        "quote (hourly candle closing at most 6 h before the ESPN tip, two-sided, spread at "
        "most 10 cents, Kalshi/ESPN times within 30 min). One market per game; the market "
        "probability is the bid/ask mid (not executable).",
        "",
    ]
    if "by_reason" in q:
        lines += [
            "Markets by quote status: "
            + ", ".join(f"{k} {v:,}" for k, v in q["by_reason"].items())
            + ".",
            "",
        ]
    rows = []
    for label, both in k.items():
        for name, v in both.items():
            rows.append(
                {
                    "season": label,
                    "model": name,
                    "games": v["n_games"],
                    "model_ll": v["model"]["log_loss"],
                    "market_ll": v["market_mid"]["log_loss"],
                    "model_minus_market": _ci(v["model_minus_market_logloss"]),
                    "model_brier": v["model"]["brier"],
                    "market_brier": v["market_mid"]["brier"],
                }
            )
    cols = ["season", "model", "games", "model_ll", "market_ll", "model_minus_market"]
    lines += [_table(rows, cols + ["model_brier", "market_brier"]), ""]

    rows = []
    for label, both in k.items():
        cb = both["selected"].get("blend_chronological", {})
        if "later_half" in cb:
            lh = cb["later_half"]
            rows.append(
                {
                    "season": label,
                    "w_model": cb["w_model"],
                    "games": lh["n"],
                    "model_ll": lh["model"]["log_loss"],
                    "market_ll": lh["market_mid"]["log_loss"],
                    "blend_ll": lh["blend"]["log_loss"],
                    "blend_minus_market": _ci(lh["blend_minus_market"]),
                }
            )
    if rows:
        lines += [
            "Blend `logit(p) = w * logit(model) + (1 - w) * logit(mid)`: w fitted on the "
            "earlier half of games (by tip), scored on the later half (out of sample):",
            "",
            _table(
                rows,
                [
                    "season",
                    "w_model",
                    "games",
                    "model_ll",
                    "market_ll",
                    "blend_ll",
                    "blend_minus_market",
                ],
            ),
            "",
        ]

    allk = k.get("all", {}).get("selected")
    if allk:
        lines += [
            "Hypothetical taker trades at the candle's executable price, after fees "
            f"(`{allk['fee']['type']}`, multiplier {allk['fee']['multiplier']}, 10-contract "
            "orders), one side per game, whenever EV after fees >= min_ev. Not a simulation: "
            "no depth, latency or queueing.",
            "",
            _table(allk["edge_after_fees"], EDGE_COLS),
            "",
        ]
        cb = allk.get("blend_chronological", {}).get("later_half")
        if cb:
            lines += [
                "Same rule using the blend, later half only (out of sample):",
                "",
                _table(cb["edge_after_fees_blend"], EDGE_COLS),
                "",
            ]
    return "\n".join(lines)
