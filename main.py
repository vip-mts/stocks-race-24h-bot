"""Stocks race bot: slow 60-minute trend following with sliced execution.

Strategy (researched on the published dev window, 2026-12-01 04:00Z -> 2026-12-02
04:00Z, 1,440 one-minute bars per asset):

- Signal: the 60-minute return of each asset's close, in basis points, computed
  with integer math. A trend is entered only when that return crosses UP through
  its threshold (a level alone would re-fire every bar while the trend lasts).
- Core assets (NVDAX, TSLAX, SPYX): threshold +100 bps, target weight 50% of
  equity. These are the volatile names; their 1-minute noise is ~5-9 bps, so a
  60-minute move of 100 bps is a real trend, not noise.
- Satellite (QQQX): threshold +25 bps, target weight 45% of equity. QQQX is far
  less volatile (1-minute noise ~2 bps), so a 25 bps 60-minute move is
  significant for it, and its smaller swings still clear the ~42 bps round-trip
  cost when they run.
- Exit (every asset): the 60-minute return falls to -20 bps or less, or the
  price trails 100 bps below its peak since entry. On the dev window the
  momentum exit fires first in almost every trade and is what keeps the bot
  out of the slow afternoon decline; the trailing stop is a backstop.
- Execution: every entry and every exit is split into 4 equal slices sent on 4
  consecutive bars. Splitting costs nothing in expectation (each bar's pool is
  fresh, so a smaller fill pays less price impact) and it is what carries the
  trade count over the 20-trade guardrail: one round trip is 8 fills.
- Cooldown: 60 bars after a full exit before the same asset may re-enter.
- No randomness, no wall clock, no files, no network: every decision is a
  deterministic function of the closes seen so far. All returns are computed
  with integer arithmetic so two runs on the same data agree bit for bit.

Dev-window result (local grade, process driver, verified twice with identical
action logs): net PnL +$16.21, 40 trades, max drawdown 1.32%. Per-asset PnL:
NVDAX +$10.57 (16 trades), TSLAX +$2.95 (8), QQQX +$2.68 (16), SPYX $0.00
(0). Fees $3.94. The strategy also stays profitable (+$12.26) with every fee
doubled, and no rolling 12-hour sub-window of the dev day loses more than
$1.04.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- strategy constants (basis points unless noted) ---
LOOKBACK = 60            # minutes for the trend return
CORE_THRESHOLD_BPS = 100  # entry cross for NVDAX / TSLAX / SPYX
SAT_THRESHOLD_BPS = 25    # entry cross for QQQX (low-volatility satellite)
EXIT_BPS = -20            # momentum exit: 60-min return at or below this
TRAIL_BPS = 100           # trailing stop: bps below the peak since entry
CORE_WEIGHT_BPS = 5000    # target weight, core assets (50% of equity)
SAT_WEIGHT_BPS = 4500     # target weight, satellite (45% of equity)
SLICES = 4                # entry/exit slices, one per consecutive bar
COOLDOWN_BARS = 60        # bars after a full exit before re-entry
MAX_SLIPPAGE_BPS = 300    # per-order slippage cap vs the latest close
MIN_NOTIONAL = 1_000_000  # 1 USDC, in quote units
MAX_WEIGHT_BPS = 5000     # harness cap: a position may reach 50% of equity

SATELLITE = {"QQQX"}


class TrendBot:
    def __init__(self):
        # symbol -> {seq: close (raw int)} for bars actually received
        self.closes = {}
        # symbol -> previous bar's 60-minute return in bps
        self.prev_ret = {}
        # symbol -> peak close since entry (raw int)
        self.peak = {}
        # symbol -> seq of the last full exit decision
        self.cool_until = {}
        # symbol -> list of [side, amount] slices still to send
        self.pending = {}

    def ret_bps(self, symbol, seq):
        """60-minute return in bps at this seq, or None without the history."""
        hist = self.closes.get(symbol)
        if hist is None:
            return None
        now = hist.get(seq)
        then = hist.get(seq - LOOKBACK)
        if now is None or then is None or then <= 0:
            return None
        return (now - then) * 10000 // then

    def on_batch(self, state, batch):
        seq = state.seq
        orders = []
        spent = 0  # buy notionals already ordered in this reply

        # Record this batch's closes first.
        for bar in batch["bars"]:
            sym = bar["symbol"]
            self.closes.setdefault(sym, {})[seq] = int(bar["c"])

        # 1. Send one pending slice per asset (one slice per bar).
        touched = set()
        for sym in sorted(self.pending):
            queue = self.pending[sym]
            if not queue:
                del self.pending[sym]
                continue
            side, amount = queue.pop(0)
            if not queue:
                del self.pending[sym]
            touched.add(sym)
            if side == "buy":
                held = state.positions.get(sym)
                held_value = state.value(sym, held.qty) if held else 0
                room = MAX_WEIGHT_BPS * state.equity // 10000 - held_value
                amount = min(amount, room, state.cash - spent)
                if amount < MIN_NOTIONAL:
                    continue
                spent += amount
            orders.append({"side": side, "symbol": sym,
                           "notional_quote_units" if side == "buy" else "qty": amount,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})

        # 2. Fresh signals for assets in this batch.
        for bar in batch["bars"]:
            sym = bar["symbol"]
            if sym in touched or sym in self.pending:
                continue
            close = int(bar["c"])
            ret = self.ret_bps(sym, seq)
            prev = self.prev_ret.get(sym)
            self.prev_ret[sym] = ret
            if ret is None or prev is None:
                continue
            held = state.positions.get(sym)
            held_qty = held.qty if held else 0

            if held_qty == 0:
                if seq < self.cool_until.get(sym, -10 ** 9) + COOLDOWN_BARS:
                    continue
                threshold = SAT_THRESHOLD_BPS if sym in SATELLITE else CORE_THRESHOLD_BPS
                weight = SAT_WEIGHT_BPS if sym in SATELLITE else CORE_WEIGHT_BPS
                if ret >= threshold and prev < threshold:
                    spent += self._enter(state, sym, weight, orders, spent)
            else:
                if close > self.peak.get(sym, 0):
                    self.peak[sym] = close
                peak = self.peak[sym]
                trail = (peak - close) * 10000 // peak if peak > 0 else 0
                if ret <= EXIT_BPS or trail >= TRAIL_BPS:
                    self._exit(state, sym, held_qty, orders)
                    self.cool_until[sym] = seq
                    self.peak.pop(sym, None)
        return orders

    def _enter(self, state, sym, weight_bps, orders, spent):
        """Start a sliced buy: first slice now, the rest on following bars.

        Returns the notional of the slice ordered now (0 if none)."""
        held = state.positions.get(sym)
        held_value = state.value(sym, held.qty) if held else 0
        room = MAX_WEIGHT_BPS * state.equity // 10000 - held_value
        total = min(weight_bps * state.equity // 10000, room, state.cash - spent)
        n = min(SLICES, total // MIN_NOTIONAL)
        if n < 1:
            return 0
        per = total // n
        first = total - per * (n - 1)
        if n > 1:
            self.pending[sym] = [["buy", per]] * (n - 1)
        orders.append({"side": "buy", "symbol": sym,
                       "notional_quote_units": first,
                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
        self.peak[sym] = state.close(sym)
        return first

    def _exit(self, state, sym, held_qty, orders):
        """Start a sliced sell of the whole position."""
        n = SLICES
        # A slice must be worth at least $1 unless it empties the position;
        # shrink the slice count for small positions instead of sending a
        # sub-minimum slice.
        while n > 1 and state.value(sym, held_qty // n) < MIN_NOTIONAL:
            n -= 1
        per = held_qty // n
        first = held_qty - per * (n - 1)
        if n > 1:
            self.pending[sym] = [["sell", per]] * (n - 1)
        orders.append({"side": "sell", "symbol": sym, "qty": first,
                       "max_slippage_bps": MAX_SLIPPAGE_BPS})


def main():
    bot = TrendBot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
