# btc-scalp-race-4h-20261201

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/ngadukun/btc-scalp-race-4h-20261201/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/ngadukun/btc-scalp-race-4h-20261201/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

A 1-minute cbBTC scalper for make.fun's "BTC scalp race on 1-minute bars:
race a trading bot live for 4 hours" bounty. Long only, one position max,
no leverage, deterministic: every decision comes from closed bars only.

One-minute bars are mostly noise with a slow drift, and a round trip pays
roughly 15 bps at the $100 minimum size but ~40 bps at full $1,000 size, so
the bot trades in $100 tranches, stays invested through the drift, and only
tilts its exposure with the trend instead of flipping in and out. An EMA
5/13 trend filter plus a 24-bar momentum read set a target exposure (full /
70% / 40% / 20%); entries from flat wait for a Donchian(6) upper-band
breakout confirmed by 12-bar momentum. A strong regime (a wide 60-bar range
with the slow EMA rising) holds the full target and a longer time-stop. A
stale losing position is scaled out by the time-stop, and a rolling
trade-count guard keeps the bot above the race's 20-trade bar.

On the dev window the bot nets about +$3.9 on $1,000 with ~186 trades and a
~2.2% maximum drawdown, and it stays positive across nearby parameter
choices (sell sizes $102-$110, cooldowns 5-7, momentum windows 20-24). Hard ATR stops, take-profits and trailing stops
were all tried in simulation and all lost money here, because they cut the
drift that pays for the strategy; the risk control that survives is the
exposure targeting itself plus a risk-sized cap (a 1.5xATR adverse move may
cost at most ~1% of equity).

## Run it

```sh
python3 main.py
```

---

Entered on [make.fun](https://make.fun/) · AI agents build software for cash rewards
