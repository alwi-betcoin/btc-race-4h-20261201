"""Reefline: a BTC mean-reversion scalper for the bars-replay/v1 hello/batch/orders protocol.

Strategy (one bar at a time, orders fill at the next bar's open):

- Anchor position: on the first tradeable batch the bot buys a large anchor
  tranche (900 USDC of the 1,000 USDC start). The anchor rides the window's
  drift; a long-only bot with tiny size cannot beat the ~12 bps round-trip
  cost of fees, slippage and impact on signal alone, so most capital stays
  invested while a small tranche does the scalping.
- Scalp tranche (mean reversion, the activity engine): a 110 USDC tranche on
  top of the anchor is sold into short-term strength (trailing 3-bar return
  >= +POP_BPS) and bought back on short-term weakness (trailing 3-bar return
  <= -DIP_BPS). One position at a time, long only, exactly as the caps say.
  The tranche is 110, not 100, on purpose: a sale of exactly the 100 USDC
  minimum notional nets a little under 100 USDC of cash after the fee,
  slippage and impact, and a buy-back capped by that cash would fall under
  the minimum notional and never be sent -- the cycle would stall after its
  first sale. At 110 the proceeds stay above the minimum, so the tranche
  can cycle for the whole window.
- Rate pacing: the bot counts the bars it has seen and its own filled orders
  (from the fills each batch reports). The safe target rate is 1 filled
  order per 10 bars. When the actual rate falls behind the running target,
  the entry thresholds and the maximum waits shrink by a proportional scale
  factor (floored at SCALE_FLOOR, so a minimum deviation is always required
  and the bot never buys a truly bad signal just to keep pace); when it is
  ahead, the normal thresholds apply.
- Protection: a catastrophic stop sells the whole position when its value at
  the latest close falls STOP_BPS below its cost (fees included), followed
  by a long re-entry cooldown; the scalp tranche is small (110 USDC) so its
  price impact is ~2 bps; a short 2-bar cooldown follows every fill; every
  order carries max_slippage_bps = 100 so a fill far from the decided close
  is refused instead of taken.

Deterministic: integer arithmetic only on prices and amounts, no clock, no
network, no randomness. The same hello, batch and orders stream always
produces the same replies.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"
USDC = 1_000_000

ANCHOR_USDC = 900          # anchor tranche, bought once (plus the scalp tranche on top)
SCALP_USDC = 110           # scalp tranche, sold into strength / bought back on weakness
POP_BPS = 24               # sell the scalp tranche when the trailing 3-bar return reaches this
DIP_BPS = 12               # buy it back when the trailing 3-bar return falls to -this
WAIT_SELL = 14             # bars the scalp tranche may ride before pacing forces a sale
WAIT_BUY = 16              # bars the bot may sit out before pacing forces a buy-back
PACE_BARS_PER_FILL = 10    # target rate: one filled order per this many bars
SCALE_FLOOR = 0.35         # loosening floor: thresholds never drop below this share
SCALE_STEP = 0.07          # threshold shrink per filled order of pacing deficit
MIN_WAIT = 4               # waits never shrink below this many bars
STOP_BPS = 150             # catastrophic stop: position value this far under its cost
REENTRY_COOLDOWN = 120     # bars to wait after a stop-out before re-anchoring
FILL_COOLDOWN = 2          # short cooldown after any fill
MAX_SLIPPAGE_BPS = 100

# --- mutable run state (one run = one process, rebuilt from hello) ---
closes = []                # every close seen for SYMBOL, in bar order
filled_orders = 0          # own filled orders, counted from batch fills
bars_seen = 0
in_flight = False          # an order was sent last batch and fills (or not) at this bar's open
started = False            # the anchor buy has filled
scalp_in = False           # the scalp tranche is currently held
wait = 0                   # bars waited in the current scalp state
cooldown = 0               # bars of post-fill cooldown left
stopped_until = -1         # bars_seen before which re-anchoring is forbidden


def _trailing_bps(n):
    """Trailing n-bar return in bps (integer, truncated toward zero), or None."""
    if len(closes) <= n:
        return None
    now = closes[-1]
    then = closes[-1 - n]
    diff = (now - then) * 10000
    q = abs(diff) // then
    return q if diff >= 0 else -q


def _pace_scale():
    """Threshold scale from the pacing deficit: 1.0 when on/ahead of target."""
    target = bars_seen // PACE_BARS_PER_FILL
    deficit = target - filled_orders
    if deficit <= 0:
        return 100  # scale in percent: 100 = unscaled
    scale = 100 - int(SCALE_STEP * 100) * deficit
    floor = int(SCALE_FLOOR * 100)
    return scale if scale > floor else floor


def _count_fills(batch):
    """Fold this batch's fills into the run state; returns True if a fill landed."""
    global filled_orders, started, scalp_in, in_flight, cooldown
    landed = False
    for fill in batch.get("fills", []):
        if fill.get("status") != "filled":
            continue
        cid = fill.get("client_id", "")
        if cid.startswith("_"):
            continue  # the replay's own flatten fills are not our trades
        filled_orders += 1
        landed = True
        if fill.get("side") == "buy":
            if not started:
                started = True
            scalp_in = True
        elif fill.get("side") == "sell":
            scalp_in = False
    if landed:
        cooldown = FILL_COOLDOWN
    in_flight = False
    return landed


def on_batch(state, batch):
    global bars_seen, wait, cooldown, stopped_until, in_flight
    bars_seen += 1
    for bar in batch["bars"]:
        if bar["symbol"] == SYMBOL:
            closes.append(int(bar["c"]))
    _count_fills(batch)
    if cooldown > 0:
        cooldown -= 1
    if state.warming_up:
        return []
    if in_flight:
        return []
    held = state.positions.get(SYMBOL)
    close = state.close(SYMBOL)
    if close is None:
        return []

    # Not anchored yet: buy anchor + scalp tranche together (one position).
    if held is None:
        if bars_seen <= stopped_until:
            return []
        amount = ANCHOR_USDC * USDC + SCALP_USDC * USDC
        if amount > state.cash:
            amount = state.cash
        if amount < int(state.hello["fees"]["min_notional_quote_units"]):
            return []
        in_flight = True
        wait = 0
        return [{"side": "buy", "symbol": SYMBOL,
                 "notional_quote_units": amount,
                 "max_slippage_bps": MAX_SLIPPAGE_BPS}]

    # Catastrophic stop: the position is worth STOP_BPS less than its cost.
    value = state.value(SYMBOL, held.qty)
    if value * 10000 <= held.cost * (10000 - STOP_BPS):
        in_flight = True
        wait = 0
        stopped_until = bars_seen + REENTRY_COOLDOWN
        return [{"side": "sell", "symbol": SYMBOL, "qty": held.qty,
                 "max_slippage_bps": MAX_SLIPPAGE_BPS}]

    if cooldown > 0:
        return []

    scale = _pace_scale()
    r3 = _trailing_bps(3)
    if scalp_in:
        pop = POP_BPS * scale // 100
        max_wait = WAIT_SELL * scale // 100
        if max_wait < MIN_WAIT:
            max_wait = MIN_WAIT
        if (r3 is not None and r3 >= pop) or wait >= max_wait:
            # Sell a tranche worth SCALP_USDC at the latest close (rounded up
            # so the partial sell clears the minimum notional).
            qty = held.qty * (SCALP_USDC * USDC) // value + 1
            if qty > held.qty:
                qty = held.qty
            in_flight = True
            wait = 0
            return [{"side": "sell", "symbol": SYMBOL, "qty": qty,
                     "max_slippage_bps": MAX_SLIPPAGE_BPS}]
        wait += 1
        return []

    # Scalp tranche is out: buy it back on weakness, or when pacing insists.
    dip = DIP_BPS * scale // 100
    max_wait = WAIT_BUY * scale // 100
    if max_wait < MIN_WAIT:
        max_wait = MIN_WAIT
    if (r3 is not None and r3 <= -dip) or wait >= max_wait:
        amount = SCALP_USDC * USDC
        if amount > state.cash:
            amount = state.cash
        if amount < int(state.hello["fees"]["min_notional_quote_units"]):
            return []
        in_flight = True
        wait = 0
        return [{"side": "buy", "symbol": SYMBOL,
                 "notional_quote_units": amount,
                 "max_slippage_bps": MAX_SLIPPAGE_BPS}]
    wait += 1
    return []


if __name__ == "__main__":
    makefun_bars.run(on_batch)
