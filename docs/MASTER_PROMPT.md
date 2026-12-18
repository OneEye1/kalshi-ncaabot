# MASTER PROJECT PROMPT: KALSHI SPORTS PAPER-TRADING BOT (Revision 2)

*Revision 2 — 2026-12-18. Replaces the original prompt. Changes from Revision 1 are summarized at the end.*

## 1. Project Overview

I want you to design and develop a Python-based algorithmic sports paper-trading bot that analyzes **real Kalshi market prices** for NCAA basketball games, estimates the probability of each outcome with its own statistical models, and records simulated trades when it finds sufficiently attractive opportunities.

The objective is to develop a statistically driven system that identifies potentially mispriced sports contracts on Kalshi and measures, honestly and with realistic costs, whether those opportunities would have been profitable.

The initial project will focus exclusively on NCAA Division I men's and women's basketball.

The bot must prioritize independent statistical modeling over external sportsbook odds. External sportsbook odds are secondary signals for validating or challenging the model's predictions.

**Market data:** real Kalshi prices, order books and settlements, read from Kalshi's **public, unauthenticated, read-only market-data endpoints**.

**Execution:** an **internal paper-trading simulator**. Orders are filled against the real Kalshi order book inside the bot's own ledger. **No order is ever sent to any exchange** — not Kalshi production, not Kalshi demo, not any other venue.

**Important: This is a paper-trading research project. Do not implement real-money trading, do not store any exchange trading credentials, and do not build any code path capable of submitting orders to an exchange.**

## 2. Initial Project Configuration

| Component | Requirement |
|---|---|
| Market data source | Kalshi public market-data API (read-only, no credentials) |
| Execution | Internal paper-trading simulator (no exchange orders) |
| Initial paper capital | $83.54 (configurable starting balance of the paper ledger) |
| Initial sport | NCAA Division I basketball |
| Competitions | Men's and women's |
| Primary strategy | Statistical modeling |
| Secondary strategy | External sportsbook comparison |
| Trading timeframe | Pregame only |
| Programming language | Python |
| Dashboard | Streamlit |
| Database | SQLite initially, with an architecture that supports PostgreSQL |
| Version control | Git |
| Repository hosting | GitHub |
| Repository visibility | PRIVATE |

The $83.54 is the paper ledger's starting balance. All balances shown afterwards must come from the ledger's recorded fills, fees and settlements — never hard-coded or estimated.

Third-party aggregators of prediction-market data (e.g. Oddpool) are **not** used by the bot. Oddpool's terms prohibit "trading automation", and Kalshi's own public API provides the same Kalshi data directly.

## 3. Trading Strategy and Predictive Modeling

*(Unchanged from Revision 1.)*

### A. Independent Statistical Modeling
Estimate NCAA game-outcome probabilities using team performance (offensive/defensive and adjusted efficiency, points per possession, scoring margin, strength of schedule, recent form, home/away splits, turnover, rebounding, shooting, three-point and free-throw performance, pace), matchup characteristics (offense vs. defense, style compatibility, schedule strength, home court, rest, travel, trends), and additional information (availability/injuries when reliable, roster and coaching changes, historical performance). Evaluate feature importance with appropriate statistical testing; do not assume all variables are equally predictive.

### B. Separate Men's and Women's Models
Independent training data, parameters, feature evaluation and performance tracking for each.

### C. Model Architecture
Evaluate logistic regression, Elo, adjusted-efficiency models, gradient boosting/XGBoost, random forests and ensembles. Choose by demonstrated out-of-sample performance, not complexity. Produce a probability for every eligible matchup and compare it with Kalshi's **executable** price.

### D. External Market Comparison
Collect pregame sportsbook odds, convert to implied probabilities, remove bookmaker margin, compare with the model, flag large disagreements and possible missing information. Sportsbook consensus never overrides the model automatically. Research priority ≈ 75% independent modeling / 25% external information; actual weights come from historical validation.

## 4. Kalshi Market Data Integration

Integrate with Kalshi's **public market-data endpoints only**. The system should:

- Discover NCAA men's (`KXNCAAMBGAME`) and women's (`KXNCAAWBGAME`) game-winner markets.
- Retrieve market status, open/close times, rules and settlement results.
- Retrieve order books (bids and sizes on both sides) and derive executable ask prices.
- Retrieve volume, open interest and best bid/ask with sizes.
- Record timestamped snapshots of prices and order books before each game, for simulation, evaluation and future backtesting.
- Retrieve historical prices (candlesticks, trades, settled markets) for backtesting.
- Read the series fee type and multiplier at runtime rather than hard-coding fees.

The market-data client must be **structurally incapable of trading**: no credentials, no signing code, no order/portfolio endpoints, GET requests only, and an allow-list restricted to public market-data paths.

Prioritize straightforward game-winner markets. Only trade markets the system can reliably identify, map to a specific game and teams, price, and settle. Do not assume every game has a Kalshi market.

### Market Selection
Compare the model probability with Kalshi's executable price, expected fees, spread, displayed depth and expected value. Never treat the bid-ask midpoint as an executable price. Account for the real cost of entering and exiting.

## 5. Pregame Trading Requirements

*(Unchanged in substance.)* Retrieve upcoming schedules, analyze upcoming games, generate preliminary estimates, monitor prices, update when meaningful information arrives, and record qualifying paper trades before tip-off. Implement reliable event-start verification and reject new orders once a game has started or when timing/status is uncertain. Never act on stale or incomplete information.

## 6. Paper Execution, Capital Management and Fill Realism

### Paper-Trading Simulator
- Simulated orders are limit orders filled **only against liquidity actually displayed** in the real Kalshi order book at the decision time (walk the book level by level; never fill more than the displayed size).
- Fees computed with Kalshi's published fee formula for that series (taker fee for immediately filled orders).
- A configurable latency/slippage allowance, and a configurable fraction of displayed size assumed available, to avoid over-optimistic fills.
- Unfilled orders either expire or rest; resting orders fill only if later recorded prices cross them (with a conservative queue assumption).
- Positions settle from Kalshi's official market result.
- The simulator's assumptions must be documented and shown on the dashboard. Simulated P&L must always be labelled as simulated.

### Capital Management
Maximum position size, maximum exposure per game, maximum aggregate exposure, daily loss limit, maximum drawdown limit, available-cash checks, fee calculations, duplicate-order prevention, and unfilled-order management — all enforced on the paper ledger exactly as if it were real money. Consider conservative fractional Kelly sizing with uncertainty adjustment. Never allocate the whole account to one position. Account for the effect of a small balance, contract granularity and fees on profitability.

### Trading Modes
1. **Manual approval (default):** the bot recommends; the trade is recorded in the paper ledger only after approval in the dashboard.
2. **Automatic paper execution:** qualifying trades are recorded automatically in the paper ledger.

Neither mode sends orders anywhere.

## 7. Backtesting and Model Validation

*(As in Revision 1, plus:)* Use historical Kalshi prices (candlesticks/trades/recorded snapshots) to evaluate trades at prices that were actually executable at the time, including fees and spreads. Evaluate accuracy, win rate, Brier score, log loss, calibration, EV, ROI, P&L, drawdown, and performance by market type and by men's vs. women's. Use chronological train/validation/test periods; avoid leakage. Compare against a simple baseline, Kalshi-implied probabilities and sportsbook consensus. Prioritize out-of-sample accuracy and calibration over historical profit. Make no profitability claims without sufficient evidence.

## 8. Web-Based Dashboard (Streamlit)

*(As in Revision 1, with these changes.)*

- **Portfolio overview:** paper ledger value, cash, starting balance, realized/unrealized P&L (marked to the real Kalshi bid), total return, open positions, amount invested — clearly labelled **"Paper ledger — simulated"**.
- **Trade history, open positions, model predictions, trading opportunities, performance analytics:** as before; prices shown are real Kalshi prices with their snapshot timestamp.
- **Controls:** start, pause, stop, emergency stop (blocks new paper orders immediately and cancels resting paper orders), manual vs. automatic, maximum position size, maximum daily loss, minimum EV, minimum liquidity, model configuration, simulator assumptions.
- **Trade explanations:** every paper trade records model version, data timestamp, prediction, order-book snapshot, simulated fill details, fees and decision rationale.
- The dashboard must clearly separate: real market data, simulated (paper) results, backtest results, model predictions and estimates.

## 9. Data Acquisition

*(Unchanged.)* Identify reliable sources for results, team and player statistics, ratings, schedules, rankings, availability/injuries, and historical and current odds. Evaluate APIs, pricing, licensing, rate limits and quality. Prefer structured APIs; respect providers' terms of use. Modular, replaceable providers; validation; missing-data handling; timestamps; historical storage; scheduled updates; API failure handling. Never invent or silently substitute data.

## 10. Technical Architecture

*(Unchanged list of technologies and modular components, with "Order execution" replaced by "Paper execution simulator" and "API integration" meaning the read-only Kalshi market-data client and data providers.)*

## 11. GitHub Integration

*(Unchanged.)* Private repository only — never public, even temporarily. Clean history, meaningful commits, README, setup instructions, architecture docs, `.gitignore`, `.env` for local configuration, `.env.example` with placeholders only. Never commit keys, credentials, passwords or other secrets. Request GitHub authorization through a secure workflow; never ask for passwords or private keys in chat or code.

## 12. Security and Operational Requirements

The application must:

- Contain **no exchange trading capability**: no exchange credentials, no request-signing code, no order or portfolio endpoints.
- Restrict outbound Kalshi requests to GET requests on an allow-list of public market-data paths, enforced in code and covered by tests.
- Fail closed: if market data is stale, unavailable or inconsistent, no new paper orders are recorded.
- Protect the credentials it does hold (sportsbook-odds and statistics API keys).
- Log every paper order, fill, cancellation and settlement with the market snapshot used.
- Prevent duplicate paper orders; recover safely after restarts; keep the ledger internally consistent (reconciliation tests: cash + positions + realized P&L must balance).
- Include automated tests for critical simulation, ledger and risk-management functionality.

## 13. Development Process

**Phase 1: Research and planning** — Kalshi public market-data capabilities, NCAA data providers, simulator design, architecture, limitations, repository structure.
**Phase 2: Project setup** — private GitHub repository, Python environment, dependencies, environment variables, database, read-only Kalshi market-data client with its safety allow-list.
**Phase 3: Data infrastructure** — data collection, historical datasets, validation/preprocessing, schedule retrieval, game↔market mapping, start of continuous Kalshi price recording.
**Phase 4: Predictive modeling** — separate models, backtesting, calibration, comparison, documentation.
**Phase 5: Paper-trading infrastructure** — market discovery, price comparison, EV, sizing, risk checks, paper execution simulator, ledger, settlement.
**Phase 6: Dashboard** — Streamlit UI, analytics, manual approval, controls and emergency stop.
**Phase 7: Integration and testing** — end-to-end tests, simulator realism checks, ledger reconciliation, risk limits, restart/recovery, verification that no trading code path exists.
**Phase 8: Live paper trading** — run against real Kalshi prices, monitor predictions, track paper trades, evaluate profitability and calibration, document weaknesses.

## 14. Deliverables

1. A functioning Python paper-trading application.
2. A read-only Kalshi market-data integration.
3. Separate men's and women's NCAA predictive models.
4. A historical backtesting framework using real historical Kalshi prices where available.
5. A trade-selection engine and paper execution simulator.
6. A complete risk-management system.
7. A Streamlit dashboard.
8. A paper ledger and trade-history database.
9. Automated tests.
10. Comprehensive documentation.
11. A private GitHub repository.
12. Clear run and maintenance instructions.

## 15. Final Instructions

Approach this as a serious quantitative research project. Prioritize statistical rigor, reliability, maintainability and security. Do not follow sportsbook odds blindly or bet on the most likely winners; look for contracts where independent estimates show Kalshi's executable prices are mispriced. Do not confuse high win probability with positive EV. Do not assume historical or simulated profitability guarantees future profitability. Do not fabricate data, API capabilities, results or model performance. When something is unavailable, explain the limitation and propose an alternative.

Maintain a development log and keep the README current.

**Most importantly: this project never places orders on any exchange. All trading is simulated against real Kalshi market data.**

---

## Changes from Revision 1

| Area | Revision 1 | Revision 2 |
|---|---|---|
| Market prices | Kalshi demo exchange | Real Kalshi prices via public read-only market-data API |
| Execution | Orders on Kalshi demo account | Internal paper simulator; nothing sent to any exchange |
| Credentials | Kalshi demo API key | No Kalshi credentials at all |
| Starting balance | Verified via demo API | Configured starting balance of the paper ledger |
| Main safety control | Demo-only host allow-list | No trading code path exists; GET-only allow-list of public market-data paths |
| Oddpool | — | Considered and rejected for the bot (terms prohibit trading automation; new subscriptions closed) |
