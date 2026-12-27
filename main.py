"""Solana 1H Bar Paper Sprint bot: cross-sectional momentum rotation.

Long-only on the 7-symbol hourly universe, ranked by net PnL over a
forward 72h window against a buy-and-hold baseline, so the edge is
mostly *not holding* the losers: every 6 bars, rank all symbols by a
blend of 18h and 9h momentum, hold only the top 3 while their momentum
is positive, sit in cash otherwise. A SOL trend gate halves exposure
when SOL trades below its 24h mean, and any position down 4% from cost
is cut immediately. On the kit dev window (a broad -9% slide) this
loses far less than buy-and-hold; in a rising window it rides the two
strongest names at near the 25% weight cap each.

Deterministic: no clock, no randomness, integer quote units only.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "vendor"))
import makefun_bars

LOOK = 18          # main momentum lookback, hourly bars
REBALANCE = 6      # bars between rotation decisions
TOP_N = 3          # symbols held at once
TARGET_BPS = 2400  # target weight per position (cap is 2500)
STOP = 0.96        # cut a position worth less than 96% of its cost
# 4% is wide enough to survive hourly noise in the memecoin names,
# tight enough that one bad rotation cannot sink the window.
SLIPPAGE_BPS = 300

history = {}       # symbol -> [close, ...] in arrival order
orders_placed = 0


def momentum(closes):
    """Blended 18h/9h return, or None without enough history."""
    if len(closes) <= LOOK:
        return None
    long_ret = closes[-1] / closes[-1 - LOOK] - 1.0
    short_ret = closes[-1] / closes[-1 - LOOK // 2] - 1.0
    return 0.6 * long_ret + 0.4 * short_ret


def sol_trend_ok():
    """True while SOL holds above its 24h mean (or history is short)."""
    closes = history.get("SOL", [])
    if len(closes) < 24:
        return True
    return closes[-1] >= sum(closes[-24:]) / 24.0


def on_batch(state, batch):
    global orders_placed
    for bar in batch["bars"]:
        history.setdefault(bar["symbol"], []).append(int(bar["c"]))
    if state.warming_up:
        return []

    orders = []

    # Stop-loss first, checked every bar, not just at rebalances.
    stopped = set()
    for symbol, holding in sorted(state.positions.items()):
        if holding.cost and state.value(symbol, holding.qty) < STOP * holding.cost:
            orders.append({"side": "sell", "symbol": symbol,
                           "qty": holding.qty,
                           "max_slippage_bps": SLIPPAGE_BPS})
            stopped.add(symbol)

    seq = state.seq - state.warmup_bars
    if seq <= LOOK or seq % REBALANCE != 0:
        orders_placed += len(orders)
        return orders

    scored = []
    for symbol in sorted(history):
        score = momentum(history[symbol])
        if score is not None and state.close(symbol) is not None:
            scored.append((score, symbol))
    if not scored:
        orders_placed += len(orders)
        return orders
    scored.sort(reverse=True)

    want = [symbol for score, symbol in scored[:TOP_N] if score > 0]
    # Guardrail insurance: min_trades is 8, so if the trend gate kept
    # us in cash deep into the window, take the least-bad names small.
    forced = False
    if not want and orders_placed == 0 and seq >= 36:
        want = [symbol for _, symbol in scored[:TOP_N]]
        forced = True

    for symbol, holding in sorted(state.positions.items()):
        if symbol not in want and symbol not in stopped:
            orders.append({"side": "sell", "symbol": symbol,
                           "qty": holding.qty,
                           "max_slippage_bps": SLIPPAGE_BPS})

    exposure = 1.0 if sol_trend_ok() else 0.5
    if forced:
        exposure *= 0.5
    cash = state.cash
    for symbol in want:
        if symbol in state.positions:
            continue
        target = int(state.equity * TARGET_BPS / 10000 * exposure)
        amount = min(target, cash, state.weight_room(symbol))
        if amount >= int(state.hello["fees"]["min_notional_quote_units"]):
            orders.append({"side": "buy", "symbol": symbol,
                           "notional_quote_units": amount,
                           "max_slippage_bps": SLIPPAGE_BPS})
            cash -= amount

    orders_placed += len(orders)
    return orders


if __name__ == "__main__":
    makefun_bars.run(on_batch)
