# BTC Ledger bot — strategy

## What the bot does

The bot trades ETH, SOL and RAY against BTC on 15-minute candles, one
decision per line, with the single goal of maximising
`final BTC × (1 − worst drawdown)`.

## The rules it follows

* **Enter slowly.** An asset is bought only when its close is more than
  **+1.50% above its close 32 candles (8 hours) ago**. A 32-candle
  lookback only fires on a confirmed trend, not on one noisy candle.
* **Exit fast.** Once holding, the whole position is sold when the close
  falls more than **−1.50% below its close 8 candles (2 hours) ago**.
  The exit lookback is four times shorter than the entry lookback, so a
  real downtrend is cut within a couple of hours while entries wait for
  confirmation.
* **Equal thirds.** Each asset's target is **one third of total
  holdings** (BTC balance + positions at latest closes). A buy tops the
  position up to that target, sized in whole percent, never below the
  protocol minimum of 20% and never more than the BTC actually free
  after reserving other pending buys. This keeps the three assets
  diversified instead of letting one crowded trade dominate.
* **Few trades.** On the practice window (2026-12-01 → 2026-12-04) the
  bot makes 13 trades and pays ~0.016 BTC in fees. The kit's
  1-candle momentum baseline makes 440 trades there and pays ~0.23 BTC
  in fees — fee churn is the main reason it scores 0.62 while this bot
  scores 1.04.
* **Cash is a position.** While no asset's 32-candle trend is up, the
  bot holds BTC. Cash has no drawdown, so the worst drawdown is bounded
  at roughly the exit threshold plus the one-candle fill lag.

## What it does not do

* No single-candle signals, no leverage, no shorting, no martingale.
* No trailing stop beyond the 8-candle exit: adding a fast single-candle
  exit was tested on the practice window and only added whipsaw trades.
* No randomness and no fitted per-asset parameters: the same thresholds
  apply to all three assets, so the bot is not tuned to one asset's
  quirks in the practice window.

## Robustness

The design was checked on the practice window and on a mirrored
downtrend version of it (every return sign-flipped). The trend filter
gives up a little upside in a smooth uptrend versus buy-and-hold, but
protects most of the capital in a downtrend (about 0.97–0.98 score on
the mirrored window, versus about 0.82 for buy-and-hold). The final
window is unseen data, so that asymmetry is the point: the bot is built
to survive the window going either way.

## Practice-window result (kit `grade-local`, `--driver process`)

* Score: **1.0375 BTC** (momentum-python baseline: 0.6209 BTC)
* Final BTC: **1.0579** (baseline: 0.7880)
* Worst drawdown: **1.93%** (baseline: 21.20%)
* Trades: **13**, rejected orders: **0**, lines answered: 864
* Determinism: both runs reproduced (`l1.reproduced: true`)

## Implementation notes

`main.py` (Python 3.13, standard library only) replays the ledger rules
itself from the lines alone, in exact integer pBTC arithmetic: a pending
order fills at the open of the asset's next candle (the next line
exactly 15 minutes later); a later next line means it was rejected.
Total holdings, position values and fees are computed exactly as the
rules define them. Nothing is read from disk or the network at runtime.
