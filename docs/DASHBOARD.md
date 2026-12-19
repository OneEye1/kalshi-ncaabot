# Dashboard

```powershell
pip install -e ".[dashboard]"
```

```powershell
ncaabot dashboard
```

Local only (127.0.0.1). It reads the database the recorder and paper engine write; it never
contacts Kalshi or ESPN. Start the engine with `ncaabot run --paper` to get fresh data.

## Sections

| Section | What it shows |
|---|---|
| Executive Overview | Six headline cards, value and P&L charts, returns, activity |
| Games & Opportunities | Approvals, upcoming games, matchup details, model vs market |
| Portfolio & Positions | Ledger figures, open and completed positions, allocation |
| Model Performance | Men's and women's scores: live, live vs market, and test seasons |
| Trade History | Filtered trades, analytics, CSV download, full order audit |
| Risk & System Health | Exposure against limits, data and engine status, controls |
| Research & Technical | Model inputs and periods, data coverage, replays |
| Glossary | Searchable definitions |

The sidebar toggle turns on Advisor Presentation Mode: seven steps with Back and Next.

## Calculations

The ledger figures are defined in the card explanations
(`src/ncaabot/dashboard/explanations.py`). Predictive scores use the last prediction stored
before each game started. A game is an "opportunity" only if the engine created an order.

## Differences from the build specification

- Paper ledger instead of a Kalshi demo account (CLAUDE.md rules 1 and 2). No exchange
  connection status is shown, only the age of recorded data.
- No sportsbook consensus: no source is connected.
- Not recorded by the bot, so not shown: predicted score, per-game factor contributions,
  feature distributions, missing-value statistics, drift monitoring, trading volume,
  a price-change feed.
- Click-through exists on the value, P&L, cumulative-trade, allocation and comparison charts.
  Returns, activity, importance, skip-reason and calibration charts do not open records.
- Upcoming games are limited by both the sidebar dates and the hours window.

## Filters and navigation

Sport, team and date filters in the sidebar apply to lists and analysis on every page, and
**Reset filters** clears them and the page filters. Account totals, risk limits, approvals
and Presentation Mode are never filtered. Clicking anywhere on a headline card opens its
explanation; **Open record** in the activity feed jumps to the order in Trade History.

## Testing

```powershell
python -m pytest tests/test_dashboard.py tests/test_safety.py
```

After a change, also open every section and Presentation Mode on the real database.
Still to do by a person: the nontechnical usability review (spec section 12C) and a check on
a large presentation display.

## Walkthrough

![Explanation panel](screenshots/explanation.jpg)
![Games and opportunities](screenshots/games.jpg)
![Portfolio](screenshots/portfolio.jpg)
![Risk](screenshots/risk.jpg)
![Research](screenshots/research.jpg)
![Presentation mode](screenshots/presentation.jpg)
