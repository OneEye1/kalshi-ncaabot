"""Plain-English explanations, one place so every page uses the same definition.

Three levels: ``what``/``why`` (simple), ``how``/``interpret`` (how it works) and
``technical``. Dollar signs are written as ``\\$`` because Streamlit markdown would
otherwise read a pair of them as a formula. The searchable glossary (Phase 4) is built
from this same registry.
"""

# ruff: noqa: E501  (prose definitions)
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Explanation:
    title: str
    what: str
    why: str = ""
    how: str = ""
    interpret: str = ""
    technical: str = ""


EXPLANATIONS: dict[str, Explanation] = {
    "initial_balance": Explanation(
        "Initial balance",
        "The simulated money the paper account started with.",
        why="Every profit, loss and return is measured against it.",
        how="Set in the trading settings and fixed once trading starts.",
    ),
    "portfolio_value": Explanation(
        "Portfolio value",
        "What the simulated account would be worth if every open position were sold now.",
        why="It is the single best summary of how the paper account is doing.",
        how="Cash plus each open position valued at the current real Kalshi bid, which is the "
        "price a seller could actually get.",
        interpret="Above the starting balance means a gain so far; below means a loss. A few "
        "trades can move it a lot, so it says little about skill on its own.",
        technical="equity = cash + sum(contracts x latest YES bid). A position with no quote "
        "from the last 2 hours is valued at \\$0, which is deliberately conservative. No money "
        "is real: this is the paper ledger.",
    ),
    "total_pnl": Explanation(
        "Total profit or loss",
        "How much the simulated account has gained or lost since it started.",
        why="It combines finished trades and trades still open.",
        how="Portfolio value minus starting balance. It equals realized plus unrealized profit "
        "or loss. Trading fees are already subtracted.",
        interpret="Positive is a gain, negative a loss. The unrealized part can still change.",
        technical="P&L = equity - starting_balance = realized (payout - cost incl. fees, over "
        "settled positions) + unrealized (bid value - cost incl. fees, over open positions).",
    ),
    "total_return": Explanation(
        "Total return",
        "Profit or loss as a percentage of the starting balance.",
        why="A percentage can be compared across account sizes.",
        how="Portfolio value divided by starting balance, minus one.",
        interpret="+5% means the account is 5% above where it started. It is not annualised.",
        technical="return = equity / starting_balance - 1",
    ),
    "cash": Explanation(
        "Available cash",
        "Simulated money not currently tied up in a position.",
        why="New paper trades can only be paid for out of cash.",
        how="Starting deposit, minus the price and fees of every simulated fill, plus payouts "
        "from settled positions.",
        interpret="Risk limits also keep a minimum reserve, so not all of it can be used.",
        technical="Sum of ledger_entries (deposit, trade, fee, settlement).",
    ),
    "invested": Explanation(
        "Committed to open positions",
        "What was paid, including fees, for the positions that have not settled yet.",
        how="Price times contracts plus fees, over open positions.",
        interpret="This is the most that open positions can lose.",
        technical="open_cost = sum of position basis (cost + fees).",
    ),
    "realized_pnl": Explanation(
        "Realized profit or loss",
        "Gain or loss on positions that have finished.",
        why="It is final: it can no longer change.",
        how="Payout at settlement minus what the position cost, including fees.",
        technical="Settlement uses only Kalshi's official result.",
    ),
    "unrealized_pnl": Explanation(
        "Unrealized profit or loss",
        "Gain or loss on positions still open, if they were sold at today's price.",
        why="It shows risk that has not been decided yet.",
        how="Current bid value of open positions minus what they cost, including fees.",
        interpret="It can swing widely and may end up very different at settlement.",
    ),
    "fees": Explanation(
        "Fees paid",
        "Simulated Kalshi trading fees charged so far.",
        why="Fees come straight out of profit, so a small edge can be wiped out by them.",
        how="Kalshi's published taker fee, applied to each simulated fill.",
    ),
    "drawdown": Explanation(
        "Current drawdown from peak",
        "How far the account is below the highest value it has recorded.",
        why="It measures how much has been given back, and a large drawdown halts trading.",
        how="(highest recorded value - current value) / highest recorded value.",
        interpret="0% means the account is at its high. Larger is worse. This is the current "
        "figure, not the largest drawdown ever seen.",
    ),
    "open_positions": Explanation(
        "Open positions",
        "Number of markets in which the paper account currently holds contracts.",
        why="Each one is money at risk until the game is settled.",
        how="Simulated fills minus settlements, counted by market.",
    ),
    "prediction_accuracy": Explanation(
        "Prediction accuracy",
        "The share of finished games where the model picked the winner.",
        why="It is the simplest test of predictive skill.",
        how="Not yet calculated for live predictions. Historical test results are on the "
        "Model Performance page.",
        interpret="Accuracy alone does not show that probabilities are well calibrated, or "
        "that trading would make money.",
    ),
    "expected_value": Explanation(
        "Expected value",
        "What a trade would earn on average if the model's probability were right.",
        why="Only trades with enough positive expected value are considered.",
        how="Probability of winning, minus the price paid, minus the fee, for a contract that pays \\$1.",
        interpret="Positive looks favourable. It is not a promised profit, and it is wrong if the probability is wrong.",
        technical="EV = p - ask - fee per contract.",
    ),
    "implied_probability": Explanation(
        "Implied probability",
        "The chance of winning that a market price suggests.",
        how="A contract paying \\$1 that costs \\$0.57 implies about a 57% chance.",
        interpret="The midpoint between bid and ask is only an estimate; it is not a price anyone can trade at.",
    ),
    "model_probability": Explanation(
        "Model probability",
        "The chance the statistical model gives a team of winning.",
        how="Computed before the game from results on earlier dates only.",
        interpret="70% means such teams should win about 7 times in 10, not every time.",
    ),
    "probability_difference": Explanation(
        "Model minus market",
        "How far the model's probability is from the market's.",
        how="Model probability minus the Kalshi midpoint.",
        interpret="A difference is not the same as profit. Price, fees, size and risk limits all matter, and the market is often right.",
    ),
    "brier_score": Explanation(
        "Brier score",
        "How close the predicted probabilities were to what happened.",
        how="The average of (probability - outcome) squared, outcome being 1 or 0.",
        interpret="Lower is better. Always saying 50% scores 0.25.",
    ),
    "log_loss": Explanation(
        "Log loss",
        "Another score for probabilities that punishes confident mistakes hard.",
        interpret="Lower is better. Always saying 50% scores about 0.693.",
        technical="-mean(y ln p + (1-y) ln(1-p))",
    ),
    "calibration": Explanation(
        "Calibration",
        "Whether events given 70% really happen about 70% of the time.",
        how="Predictions are grouped into probability bands and compared with how often they came true.",
        interpret="Points close to the diagonal are well calibrated. Groups with few games are unreliable.",
    ),
    "baseline": Explanation(
        "Baseline",
        "A very simple method the model has to beat to be worth anything.",
        how="Here: always picking the home team (accuracy) and always saying 50% (Brier, log loss). Backtests also compare with a simple rating model and the Kalshi price.",
    ),
    "roi": Explanation(
        "Return on investment",
        "Profit divided by the money put into those trades.",
        how="Profit or loss of settled trades / their cost including fees.",
    ),
    "win_rate": Explanation(
        "Winning trades",
        "The share of settled trades that paid out.",
        interpret="This is not prediction accuracy: a cheap long shot can be a good trade and still usually lose.",
    ),
    "profit_factor": Explanation(
        "Profit factor",
        "Money won on winning trades divided by money lost on losing trades.",
        interpret="Above 1 means a net gain. With few trades it swings wildly.",
    ),
    "liquidity": Explanation(
        "Liquidity",
        "How many contracts can actually be bought or sold at the shown price.",
        interpret="Thin markets fill partly or at worse prices.",
    ),
    "market_depth": Explanation(
        "Market depth",
        "The contracts waiting at each price level in the order book.",
    ),
    "bid": Explanation(
        "Bid price",
        "The highest price someone is currently willing to pay.",
    ),
    "ask": Explanation(
        "Ask price",
        "The lowest price at which you can currently buy.",
        technical="Kalshi books list bids only: YES ask = 1 - best NO bid.",
    ),
    "spread": Explanation(
        "Bid/ask spread",
        "The gap between the ask and the bid.",
        interpret="A wide spread is a cost and a sign of a thin market.",
    ),
    "position_sizing": Explanation(
        "Position sizing",
        "Deciding how many contracts to buy.",
        how="Based on the estimated edge and the account size, then cut down by every risk limit.",
    ),
    "fractional_kelly": Explanation(
        "Fractional Kelly",
        "A cautious sizing rule that bets only a fraction of the mathematically largest sensible amount.",
        why="Probability estimates are uncertain; betting the full amount risks large losses.",
    ),
    "exposure": Explanation(
        "Exposure",
        "Money currently at risk in open positions.",
        how="Cost including fees of unsettled positions.",
    ),
    "max_drawdown": Explanation(
        "Maximum drawdown",
        "The largest fall from a previous high.",
        interpret="Smaller is better.",
    ),
    "position_limit": Explanation(
        "Position limit",
        "The most that may be put into one game.",
    ),
    "daily_loss_limit": Explanation(
        "Daily loss limit",
        "A day's realized loss beyond which no new trades are opened.",
    ),
    "backtesting": Explanation(
        "Backtesting",
        "Replaying the rules on past games to see what would have happened.",
        interpret="It is not real performance and tends to look better than live results.",
    ),
    "out_of_sample": Explanation(
        "Out-of-sample testing",
        "Judging the model on games it never saw while being built.",
    ),
    "feature_importance": Explanation(
        "Feature importance",
        "How much the predictions get worse when an input is scrambled.",
        interpret="It shows what the model relies on, not what causes teams to win.",
    ),
    "model_drift": Explanation(
        "Model drift",
        "A model slowly becoming less accurate as the sport changes.",
    ),
}
