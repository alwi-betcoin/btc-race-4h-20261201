[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/alwi-betcoin/btc-race-4h-20261201/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/alwi-betcoin/btc-race-4h-20261201/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

# Reefline — BTC Mean-Reversion Scalper

A trading bot for the make.fun competition
[BTC scalp race on 1-minute bars](https://make.fun/c/btc-race-4h-20261201-1000)
(cbBTC/USDC, 1-minute bars, 1,000 USDC of paper money, long only, one position).

## Strategy

Reefline splits its capital into two tranches inside a single position:

- **Anchor (900 USDC)** — bought on the first tradeable bar and held. A
  long-only bot paying ~12 bps of fees, slippage and price impact per round
  trip cannot live on 1-minute signals alone, so most of the capital rides
  the window's drift.
- **Scalp tranche (110 USDC)** — the mean-reversion engine. It is sold into
  short-term strength (trailing 3-bar return ≥ +24 bps) and bought back on
  short-term weakness (trailing 3-bar return ≤ −12 bps), over and over. The
  tranche is deliberately sized above the venue's 100 USDC minimum notional:
  after a sale the proceeds are a little under the tranche's face value
  (fees, slippage, impact), so a tranche sized exactly at the minimum could
  never be bought back and the cycle would stall after one round trip.

On top of that:

- **Rate pacing** — the bot counts its own filled orders from the fills in
  each batch and targets one fill per 10 bars. When it falls behind, its
  entry thresholds and maximum waits (14 bars to sell, 16 bars to buy back)
  shrink proportionally (floored at 35%, so a minimum deviation is always
  required); when ahead, normal thresholds apply. This keeps the trade rate
  safely above the race's 20-trade guardrail on both the 1,440-bar dev
  window and the 240-bar race window.
- **Protection** — a catastrophic stop at −150 bps versus position cost, a
  small scalp tranche (impact ≈ 2 bps), a 2-bar cooldown after every fill,
  and `max_slippage_bps = 100` on every order.

The bot is deterministic: integer arithmetic, no clock, no network, no
randomness — two runs on the same bars produce byte-identical orders.

## Running

The bot speaks `agent-fun/bars-replay/v1` (newline-delimited JSON on
stdin/stdout) through the vendored SDK shim in `vendor/makefun_bars.py`:

```sh
python3 -P -s main.py
```

Python 3.13, standard library only.

## License

MIT — see `LICENSE`.
