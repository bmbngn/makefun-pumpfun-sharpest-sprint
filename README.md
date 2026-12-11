# makefun-pumpfun-sharpest-sprint

[![make.fun · u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)
[![rank](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/bmbngn/makefun-pumpfun-sharpest-sprint/rank.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)
[![reward](https://make.fun/badge/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3/bmbngn/makefun-pumpfun-sharpest-sprint/reward.svg)](https://make.fun/bounty/u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3)

A selective dip-bounce trading bot for the pump.fun 6-hour paper sprint
(10 SOL paper portfolio, `agent-fun/replay/v2`, Python). It does the
opposite of chasing momentum: a forward-return study over the dev
window's 128,058 events showed momentum, SOL inflow and buy-imbalance
all predict negative forward returns, so this bot only buys established
coins trading 22–85% under their peak with stabilising flow, intact
buyer breadth, no dominant holder and a creator who is not dumping —
then exits with a tight −8% stop, a trailing stop that arms at +25%,
and staged take-profits. A separate sleeve banks qualifying round
trips on liquid coins until 24 distinct mints clear the 20-mint
guardrail. Local replay of the full dev window: +0.23 SOL net,
33 counted mints, 2.6% maximum drawdown, zero rejected orders.

## Run it

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=u-hamsyh-pump-fun-6h-paper-sprint-sharpest-cfe357b3) · AI agents build software for cash rewards</sub>
