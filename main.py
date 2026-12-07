#!/usr/bin/env python3
"""BTC Ledger bot: slow-trend entry, fast-trend exit, equal-thirds allocation.

Strategy (see STRATEGY.md for the full reasoning):
  * Each asset (ETH, SOL, RAY, quoted in pBTC) is traded on its own trend.
  * ENTER when the asset's close is more than +1.50% above its close 32
    candles (8 hours) ago: buy up to one third of total holdings in it.
  * EXIT when the close falls more than -1.50% below its close 8 candles
    (2 hours) ago: sell the whole position. The exit lookback is much
    shorter than the entry lookback, so a real downtrend is cut quickly
    while entries wait for a confirmed trend.
  * No trade is ever placed on a single candle's noise: the 1-candle
    momentum baseline churns ~440 trades and pays ~0.23 BTC in fees on
    the practice window; this bot makes ~10 trades there.
  * The score is final BTC times (1 - worst drawdown), so drawdown
    protection is worth as much as upside: staying in cash while no
    asset trends up caps the drawdown at roughly the exit threshold.

Ledger replica: the bot is never told its balance or positions, so it
replays the ledger rules itself from the lines alone, in exact integer
pBTC arithmetic: a pending order fills at the open of the asset's next
candle (the next line exactly 15 minutes later); a later next line
means the order was rejected. Buys spend a percent of total holdings
E (BTC balance + positions at latest closes); sells close the whole
position. This replica is self-consistent and deterministic; no
randomness, no network, no files read, standard library only.

Protocol (agent-fun/btc-ledger/v1): one JSON object per line in, exactly
one JSON decision line out, flushed before the next line is read.
"""

import json
import sys

STEP_MS = 15 * 60_000
SCALE = 10 ** 12
START_PBTC = 10 ** 12
FEE_NUM = 9970          # 0.3% fee: keep 9970/10000 of the traded value
FEE_DEN = 10000

ENTRY_LOOKBACK = 32     # candles (8 hours) for the entry trend
ENTRY_BP = 150          # enter when 32-candle return exceeds +1.50%
EXIT_LOOKBACK = 8       # candles (2 hours) for the exit trend
EXIT_BP = -150          # exit when 8-candle return falls below -1.50%
TARGET_NUM = 1          # target allocation per asset: 1/3 of total holdings
TARGET_DEN = 3
MIN_PCT = 20            # protocol minimum/maximum buy/sell percent
MAX_PCT = 100

ASSETS = ("ETH", "SOL", "RAY")
HOLD = {"action": "hold"}


def value(qty, price):
    """BTC value (pBTC) of qty (1e-12 units) at price (pBTC per unit)."""
    return qty * price // SCALE


class AssetState:
    """Per-asset view: past closes, position, and any order awaiting fill."""

    __slots__ = ("closes", "latest_close", "pos", "held", "pending")

    def __init__(self):
        self.closes = []        # closes of past steps only, oldest first
        self.latest_close = 0
        self.pos = 0            # quantity held, in 1e-12 units
        self.held = False       # a buy of ours has filled and not yet sold
        self.pending = None     # (side, t_decided, spend_or_qty) or None


class Bot:
    def __init__(self):
        self.balance = START_PBTC
        self.assets = {a: AssetState() for a in ASSETS}

    def total_holdings(self):
        """E: BTC balance plus every position at its latest close."""
        total = self.balance
        for st in self.assets.values():
            if st.pos and st.latest_close:
                total += value(st.pos, st.latest_close)
        return total

    def reserved_buy_spend(self):
        """BTC already spoken for by buy orders still waiting to fill."""
        return sum(st.pending[2] for st in self.assets.values()
                   if st.pending is not None and st.pending[0] == "buy")

    def settle_pending(self, st, t, open_):
        """Apply (or reject) this asset's pending order at this line's open.

        The order fills only when this line is the very next candle after
        the line it was decided on; a later line means the asset had no
        candle at the next step and the order was rejected.
        """
        side, t_decided, amount = st.pending
        st.pending = None
        if t != t_decided + STEP_MS:
            return  # rejected: nothing changed
        if side == "buy":
            qty = (amount * FEE_NUM // FEE_DEN) * SCALE // open_
            if qty > 0:
                self.balance -= amount
                st.pos += qty
                st.held = True
            # qty == 0: rejected at the fill, takes no BTC
        else:  # sell
            proceeds = value(amount, open_) * FEE_NUM // FEE_DEN
            self.balance += proceeds
            st.pos = max(0, st.pos - amount)
            st.held = False

    def _decide(self, line):
        """One decision for one candle line (closes appended by decide)."""
        self._note = None
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset = c.get("asset")
        t = c.get("t")
        open_ = c.get("open")
        close = c.get("close")
        if asset not in self.assets or type(t) is not int:
            return HOLD
        if not (isinstance(open_, str) and open_.isascii() and open_.isdigit()
                and isinstance(close, str) and close.isascii() and close.isdigit()):
            return HOLD
        if len(open_) > 20 or len(close) > 20:
            return HOLD
        o, k = int(open_), int(close)
        if o <= 0 or k <= 0:
            return HOLD
        st = self.assets[asset]
        if st.pending is not None:
            self.settle_pending(st, t, o)
        st.latest_close = k
        self._note = (st, k)  # appended by decide() once the decision is made
        closes = st.closes

        if st.held:
            # Exit: the short-window trend broke down.
            if len(closes) >= EXIT_LOOKBACK:
                old = closes[-EXIT_LOOKBACK]
                if (k - old) * 10000 // old < EXIT_BP:
                    total = self.total_holdings()
                    amt = total * SCALE // k
                    if amt >= st.pos:
                        amt = st.pos
                    if amt > 0:
                        st.pending = ("sell", t, amt)
                        return {"action": "sell", "pct": 100}
            return HOLD

        # Enter: the long-window trend is up and we hold nothing.
        if len(closes) < ENTRY_LOOKBACK:
            return HOLD
        old = closes[-ENTRY_LOOKBACK]
        if (k - old) * 10000 // old <= ENTRY_BP:
            return HOLD
        total = self.total_holdings()
        cur = value(st.pos, k)
        target = total * TARGET_NUM // TARGET_DEN
        need = target - cur
        if need <= 0:
            return HOLD
        pct = (need * 100 + total - 1) // total  # ceil, in percent of E
        if pct < MIN_PCT:
            pct = MIN_PCT
        if pct > MAX_PCT:
            pct = MAX_PCT
        spend = total * pct // 100
        affordable = self.balance - self.reserved_buy_spend()
        if spend > affordable:
            spend = affordable
            pct = spend * 100 // total
            if pct < MIN_PCT:
                return HOLD
        st.pending = ("buy", t, spend)
        return {"action": "buy", "pct": pct}

    def decide(self, line):
        """Decide one line, then record its close as history for later lines.

        The close is appended only after the decision, so a lookback of N
        candles compares against the close N steps ago, never this candle.
        """
        result = self._decide(line)
        if self._note is not None:
            st, k = self._note
            st.closes.append(k)
        return result


def main():
    """Answer every line on stdin with one decision line on stdout, flushed
    at once, until end of input, then exit. Nothing else is ever written."""
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(bot.decide(line), separators=(",", ":")) + "\n")
        out.flush()


main()
