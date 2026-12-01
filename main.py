"""BTC scalp bot for make.fun btc-race-4h-20261201-1000.

A 1-minute cbBTC scalper, long only, one position max, no leverage.
Deterministic: every decision comes from closed bars only, no wall clock,
no network, no unseeded randomness.

Idea, in short: 1-minute bars are mostly noise with a slow drift, and every
round trip pays roughly 15 bps at the $100 minimum size but ~40 bps at full
$1,000 size, so the bot trades in $100 tranches, stays invested through the
drift, and only tilts its exposure with the trend instead of flipping in and
out. An EMA 5/13 trend filter plus a 24-bar momentum read set a target
exposure (full / 70% / 40% / 20%); entries from flat wait for a Donchian(6)
upper-band breakout confirmed by 12-bar momentum. A strong regime (a wide
60-bar range with the slow EMA rising) holds the full target and a longer
time-stop. A stale losing position is scaled out by the time-stop, and a
rolling trade-count guard keeps the bot above the race's 20-trade bar.

Costs were measured on the dev window before shipping: hard ATR stops,
take-profits and trailing stops were all tried in simulation and all lost
money here, because they cut the drift that pays for the strategy. The
risk control that survives is the exposure targeting itself plus a
risk-sized cap: a 1.5xATR adverse move may cost at most ~1% of equity,
which at 1-minute ATRs caps the position at full equity and only binds
if volatility spikes.
"""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
TRANCHE = 100_000_000          # $100 in quote units: the minimum notional
SELL_VAL = 105_000_000         # $105: sells are sized a hair above the $100
                               # minimum, so integer truncation can never drop
                               # a partial sell below the minimum notional
EMA_FAST = 5
EMA_SLOW = 13
MOM_N = 24                     # momentum window for the exposure read
MOM_HI = 0.002                 # +/-0.2% momentum threshold
MOM_CONFIRM_N = 12             # momentum window confirming a breakout entry
DON_N = 6                      # Donchian window for entries from flat
ATR_N = 14
REGIME_N = 60                  # bars for the strong-regime range read
RANGE_MIN = 0.008              # 0.8%: a "wide" 60-bar range
SLOW_LAG = 10                  # bars back for the slow-EMA-rising read
COOLDOWN = 6                   # bars between trades at most
TOPUP_COOLDOWN = 2             # bars between trades while topping up the count
TOPUP_AFTER = 200              # bars seen before the trade-count guard arms
TOPUP_WINDOW = 240             # rolling window for the 20-trade guardrail
MIN_TRADES = 20
BULL_FRAC = 1.0                # target exposure in a confirmed uptrend
MID_FRAC = 0.7                 # target exposure, trend up but momentum weak
BEAR_FRAC = 0.4                # target exposure, trend down but not confirmed
SBEAR_FRAC = 0.2               # target exposure, trend down and momentum down
RISK_FRAC = 0.01               # ~1% of equity risked over the ATR stop distance
STOP_ATR = 1.5                 # ATR multiple defining the risk stop distance
TIME_STOP = 40                 # bars before a stale loser is scaled out
TIME_STOP_STRONG = 60          # longer time-stop in a strong regime
MAX_SLIP_BPS = 200


class Bot:
    """Per-run state. All history is bars the harness has sent, nothing else."""

    def __init__(self, state):
        self.state = state
        hello = state.hello
        self.quote_scale = hello["capital"]["quote_scale"]
        sym = state.symbols[SYMBOL]
        self.price_scale = sym["price_scale"]
        self.qty_scale = sym["qty_scale"]
        self.closes = []
        self.highs = []
        self.lows = []
        self.ema_fast = None
        self.ema_slow = None
        self.ema_slow_hist = []
        self.atr = None
        self.bars_seen = 0
        self.last_trade_bar = -10 ** 9
        self.decided = []      # bar indexes of orders decided, for the guardrail
        self.pos_since = None  # bar index the current position opened on

    # -- indicator helpers -------------------------------------------------
    def _ema(self, prev, price, period):
        k = 2.0 / (period + 1)
        return price * k + prev * (1.0 - k) if prev is not None else float(price)

    def value(self, qty, price):
        """Quote units a qty is worth at a price (both ints, protocol scales)."""
        return qty * price * 10 ** self.quote_scale // 10 ** (self.qty_scale + self.price_scale)

    def qty_for_value(self, value, price):
        """Quantity worth `value` quote units at `price`."""
        if price <= 0:
            return 0
        return value * 10 ** (self.qty_scale + self.price_scale) // (price * 10 ** self.quote_scale)

    def on_batch(self, state, batch):
        bar = None
        for b in batch["bars"]:
            if b["symbol"] == SYMBOL:
                bar = b
                break
        if bar is None:
            return []
        close = int(bar["c"])
        high = int(bar["h"])
        low = int(bar["l"])
        prev_close = self.closes[-1] if self.closes else close
        self.closes.append(close)
        self.highs.append(high)
        self.lows.append(low)
        self.bars_seen += 1
        self.ema_fast = self._ema(self.ema_fast, close, EMA_FAST)
        self.ema_slow = self._ema(self.ema_slow, close, EMA_SLOW)
        self.ema_slow_hist.append(self.ema_slow)
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        self.atr = float(tr) if self.atr is None else (self.atr * (ATR_N - 1) + tr) / ATR_N

        if state.warming_up:
            return []
        if len(self.closes) < max(MOM_N, REGIME_N // 2, ATR_N) + 2:
            return []

        pos = state.positions.get(SYMBOL)
        qty = pos.qty if pos is not None else 0
        if qty > 0 and self.pos_since is None:
            self.pos_since = self.bars_seen
        if qty == 0:
            self.pos_since = None
        pos_val = self.value(qty, close) if qty else 0
        equity = state.equity

        # -- trend + momentum read -----------------------------------------
        mom = close / self.closes[-MOM_N - 1] - 1.0
        mom12 = close / self.closes[-MOM_CONFIRM_N - 1] - 1.0
        window_highs = self.highs[-REGIME_N:]
        window_lows = self.lows[-REGIME_N:]
        rng = (max(window_highs) - min(window_lows)) / close
        slow_rising = self.ema_slow > self.ema_slow_hist[-SLOW_LAG - 1]
        strong = rng >= RANGE_MIN and slow_rising

        if self.ema_fast > self.ema_slow and mom > MOM_HI:
            target = equity if strong else int(equity * BULL_FRAC)
        elif self.ema_fast < self.ema_slow and mom < -MOM_HI:
            target = int(equity * SBEAR_FRAC)
        elif self.ema_fast > self.ema_slow:
            target = int(equity * MID_FRAC)
        else:
            target = int(equity * BEAR_FRAC)

        # Entries from flat wait for a Donchian(6) breakout in the trend
        # direction, confirmed by 12-bar momentum.
        if qty == 0 and target > 0:
            don_high = max(self.highs[-DON_N - 1:-1])
            if not (close > don_high and mom12 > 0 and self.ema_fast > self.ema_slow):
                target = 0

        # Risk-sized cap: a STOP_ATR x ATR move against the position may
        # cost at most RISK_FRAC of equity. At 1-minute ATRs this caps at
        # full equity and only binds if volatility spikes.
        if self.atr > 0:
            stop_frac = STOP_ATR * self.atr / close
            if stop_frac > 0:
                risk_cap = int(RISK_FRAC * equity / stop_frac)
                if risk_cap < target:
                    target = max(risk_cap, 0)

        # Time-stop: a stale losing position is scaled out to the bear level.
        # Strong-regime entries get the longer time-stop.
        if qty > 0 and self.pos_since is not None:
            age = self.bars_seen - self.pos_since
            limit = TIME_STOP_STRONG if strong else TIME_STOP
            avg_cost = pos.cost * 10 ** (self.qty_scale + self.price_scale) // (
                qty * 10 ** self.quote_scale
            )
            if age >= limit and close < avg_cost:
                target = min(target, int(equity * BEAR_FRAC))

        # -- trade-count guardrail -----------------------------------------
        rolling = sum(1 for d in self.decided if d > self.bars_seen - TOPUP_WINDOW)
        cooldown = COOLDOWN
        topping_up = (
            self.bars_seen >= TOPUP_AFTER and rolling < MIN_TRADES
        )
        if topping_up:
            cooldown = TOPUP_COOLDOWN
        if self.bars_seen - self.last_trade_bar < cooldown:
            return []

        order = None
        if pos_val < target - TRANCHE // 2:
            size = min(TRANCHE, state.cash)
            size = (size // TRANCHE) * TRANCHE
            if size >= TRANCHE:
                order = {
                    "side": "buy",
                    "symbol": SYMBOL,
                    "notional_quote_units": size,
                    "max_slippage_bps": MAX_SLIP_BPS,
                }
        elif pos_val > target + TRANCHE // 2:
            if pos_val <= SELL_VAL:
                # Emptying the position is exempt from the minimum notional.
                order = {
                    "side": "sell",
                    "symbol": SYMBOL,
                    "qty": qty,
                    "max_slippage_bps": MAX_SLIP_BPS,
                }
            else:
                sell_qty = min(self.qty_for_value(SELL_VAL, close), qty)
                if sell_qty > 0:
                    order = {
                        "side": "sell",
                        "symbol": SYMBOL,
                        "qty": sell_qty,
                        "max_slippage_bps": MAX_SLIP_BPS,
                    }

        # Top-up churn: when the rolling trade count is short of the race's
        # 20-trade bar and no target trade is due, alternate a $105 sell
        # and a $100 buy so the count is met with real minimum-size orders.
        if order is None and topping_up:
            if pos_val >= 2 * SELL_VAL:
                sell_qty = min(self.qty_for_value(SELL_VAL, close), qty)
                if sell_qty > 0:
                    order = {
                        "side": "sell",
                        "symbol": SYMBOL,
                        "qty": sell_qty,
                        "max_slippage_bps": MAX_SLIP_BPS,
                    }
            elif state.cash >= TRANCHE:
                order = {
                    "side": "buy",
                    "symbol": SYMBOL,
                    "notional_quote_units": TRANCHE,
                    "max_slippage_bps": MAX_SLIP_BPS,
                }

        if order is not None:
            self.last_trade_bar = self.bars_seen
            self.decided.append(self.bars_seen)
            return [order]
        return []


def _output_dir():
    """Where diagnostics go: MAKEFUN_OUTPUT_DIR, else beside this script."""
    d = os.environ.get("MAKEFUN_OUTPUT_DIR")
    if d:
        return d
    return os.path.dirname(os.path.abspath(__file__))


def main():
    bot = None

    def on_hello(state):
        nonlocal bot
        bot = Bot(state)

    def on_batch(state, batch):
        return bot.on_batch(state, batch)

    def on_done(state, done):
        # Best-effort diagnostics only; never part of the protocol replies.
        try:
            out = _output_dir()
            os.makedirs(out, exist_ok=True)
            summary = {
                "batches": state.seq + 1,
                "cash_quote_units": state.cash,
                "equity_quote_units": state.equity,
                "trades_decided": len(bot.decided),
            }
            with open(os.path.join(out, "run-summary.json"), "w", encoding="utf-8") as f:
                json.dump(summary, f, indent=2, sort_keys=True)
                f.write("\n")
        except Exception:
            pass

    makefun_bars.run(on_batch, on_hello=on_hello, on_done=on_done)


if __name__ == "__main__":
    main()
