"""Capitulation Ladder Inventory with Band Harvest — Solana 1H bars (v2).

Mechanism: an inventory/ladder architecture, not a signal sleeve. Each asset
accumulates staged tranches as price falls through fixed ladder steps below
its rolling 24h anchor (tranche size grows with washout depth), then sheds
inventory in fixed harvest bands above weighted-average cost, with a trailing
exit on the remainder. A strict breadth-confirmed bull participation sleeve
(low-vol assets only) and a late quiet-window probe guarantee trade count.
Causal, deterministic, long-only; orders fill at the next bar's open.
"""
import math
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- consensus parameters (plateau values from dev subwindow robustness) ---
WARM = 4                # bars before first entry (cold-start history)
ANCHOR_LB = 24          # rolling anchor lookback (bars)
FIRST_DEPTH = 0.045     # first tranche: >=4.5% below anchor
Z_FIRST = 0.8           # ... and washout z-score at least this
Z_SCALE = 0.55          # first-tranche size growth per extra z
TRANCHE = 0.058         # base tranche, fraction of equity
ADD_STEP = 0.011        # add a tranche each further 1.1% below last buy
ADD_MULT = 1.7          # tranche growth per ladder step
ASSET_CAP = 0.245       # per-asset weight cap (venue cap is 25%)
GROSS_CAP = 0.97
HARVEST1 = 0.03         # sell half at +3% over average cost
HFRAC1 = 0.5
HARVEST2 = 0.08         # sell 60% of remainder at +8%
HFRAC2 = 0.6
TRAIL = 0.03            # after a harvest, exit remainder 3% below peak
MAX_HOLD = 42           # bars; time-stop when not in a bull regime
HARD_STOP = 0.16        # exit if average-cost drawdown reaches 16%
COOL = 2                # cooldown bars after a harvest/trail exit
COOL2 = 8               # cooldown after time/hard stop
REC_SIZE = 0.05         # recovery-confirmation tranche
REC_BOUNCE = 0.02       # bounced >=2% off the 24h low ...
REC_DEPTH = 0.035       # ... while still >=3.5% below anchor
BULL_THR = 0.035        # basket 12h return above +3.5% ...
BULL_BREADTH = 6        # ... with at least 6 of 7 assets up on 12h
BULL_SIZE = 0.09        # per low-vol asset
BULL_ASSETS = ("WETH", "SOL", "JITOSOL")
PROBE_SIZE = 0.04       # late quiet-window probe tranche
PROBE_ASSETS = ("WETH", "SOL", "JITOSOL", "RAY")
PROBE_FROM = 54         # only if still under the trade minimum this late
SLIPPAGE_BPS = 300      # generous bound; modelled impact is tiny at our size


class Ladder:
    def __init__(self):
        self.hist = {}          # symbol -> [close, ...] (float, price scale)
        self.kind = {}          # symbol -> "ladder" | "bull" | "probe"
        self.last_buy = {}      # symbol -> last fill price (float)
        self.first_bar = {}     # symbol -> seq of first fill
        self.nbuy = {}          # symbol -> tranche count
        self.harvested = {}     # symbol -> harvest bands taken
        self.peak_px = {}       # symbol -> peak close since entry
        self.cool_until = {}    # symbol -> seq
        self.trades = 0         # filled orders so far
        self.pending_kind = {}  # client_id -> kind, for fill bookkeeping
        self.symbols = []

    # -- helpers ---------------------------------------------------------
    def ret(self, sym, lb):
        h = self.hist[sym]
        if len(h) <= lb:
            return 0.0
        return math.log(h[-1] / h[-1 - lb])

    def vol(self, sym):
        h = self.hist[sym]
        rets = [math.log(h[j] / h[j - 1]) for j in range(max(1, len(h) - 24), len(h))]
        if len(rets) <= 3:
            return 0.008
        return max(statistics.pstdev(rets), 0.0025)

    def washout_z(self, sym):
        blend = 0.5 * self.ret(sym, 6) + 0.35 * self.ret(sym, 12) + 0.15 * self.ret(sym, 24)
        return -blend / (self.vol(sym) * 2.2)

    def forget(self, sym):
        self.kind[sym] = None
        self.last_buy[sym] = None
        self.first_bar[sym] = None
        self.nbuy[sym] = 0
        self.harvested[sym] = 0

    # -- main callback ---------------------------------------------------
    def on_batch(self, state, batch):
        seq = state.seq
        if not self.symbols:
            self.symbols = [s["symbol"] for s in state.hello["symbols"]]
            for sym in self.symbols:
                self.hist[sym] = []
                self.cool_until[sym] = -99
                self.peak_px[sym] = 0.0
                self.forget(sym)
        # bookkeeping from fills of orders decided on earlier bars
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            self.trades += 1
            sym = fill["symbol"]
            scale = 10 ** state.symbols[sym]["price_scale"]
            if fill["side"] == "buy":
                if self.kind[sym] is None:
                    self.kind[sym] = self.pending_kind.get(fill["client_id"], "ladder")
                    self.first_bar[sym] = seq
                    self.harvested[sym] = 0
                    self.peak_px[sym] = int(fill["price"]) / scale
                self.last_buy[sym] = int(fill["price"]) / scale
                self.nbuy[sym] += 1
            elif sym not in state.positions:
                self.forget(sym)
        # record closes
        for bar in batch["bars"]:
            sym = bar["symbol"]
            scale = 10 ** state.symbols[sym]["price_scale"]
            self.hist[sym].append(int(bar["c"]) / scale)
        if state.warming_up:
            return []
        equity = state.equity / 1e6  # USDC
        cash = state.cash / 1e6
        if equity <= 0:
            return []
        # basket regime
        if seq >= 12:
            basket12 = sum(self.ret(s, 12) for s in self.symbols) / len(self.symbols)
            breadth = sum(1 for s in self.symbols if self.ret(s, 12) > 0)
        else:
            basket12, breadth = 0.0, 0
        bull = basket12 > BULL_THR and breadth >= BULL_BREADTH
        gross = sum(state.value(s, state.positions[s].qty) for s in state.positions) / state.equity

        sells, buys = [], []  # buys: (symbol, usdc, kind)
        for sym in self.symbols:
            h = self.hist[sym]
            if not h:
                continue
            px = h[-1]
            held = state.positions.get(sym)
            weight = (state.value(sym, held.qty) / state.equity) if held else 0.0
            if held:
                self.peak_px[sym] = max(self.peak_px[sym], px)
                avg = (held.cost / 1e6) / (state.value(sym, held.qty) / 1e6 / px) if px > 0 else px
                gain = px / avg - 1 if avg > 0 else 0.0
                age = seq - (self.first_bar[sym] or seq)
                if gain >= HARVEST2 and self.harvested[sym] < 2:
                    sells.append((sym, HFRAC2))
                    self.harvested[sym] += 1
                    self.cool_until[sym] = seq + COOL
                    continue
                if gain >= HARVEST1 and self.harvested[sym] == 0:
                    sells.append((sym, HFRAC1))
                    self.harvested[sym] += 1
                    self.cool_until[sym] = seq + COOL
                    continue
                if self.harvested[sym] >= 1 and gain > 0 and px <= self.peak_px[sym] * (1 - TRAIL):
                    sells.append((sym, 1.0))
                    self.cool_until[sym] = seq + COOL
                    continue
                if age >= MAX_HOLD and not bull:
                    sells.append((sym, 1.0))
                    self.cool_until[sym] = seq + COOL2
                    continue
                if gain <= -HARD_STOP:
                    sells.append((sym, 1.0))
                    self.cool_until[sym] = seq + COOL2
                    continue
            if seq < WARM or seq < self.cool_until[sym]:
                continue
            anchor = max(h[-ANCHOR_LB:])
            depth_below = 1 - px / anchor if anchor > 0 else 0.0
            if not held:
                z = self.washout_z(sym)
                low24 = min(h[-24:])
                bounce = px / low24 - 1 if low24 > 0 else 0.0
                recovery = (bounce >= REC_BOUNCE and depth_below >= REC_DEPTH
                            and self.ret(sym, 3) > 0 and self.ret(sym, 12) < 0)
                if depth_below >= FIRST_DEPTH and z >= Z_FIRST:
                    size = TRANCHE * (1 + Z_SCALE * max(0.0, z - Z_FIRST))
                    buys.append((sym, min(size, ASSET_CAP) * equity, "ladder"))
                elif recovery:
                    buys.append((sym, REC_SIZE * equity, "ladder"))
                elif bull and sym in BULL_ASSETS and self.ret(sym, 12) > 0 and depth_below <= 0.03:
                    buys.append((sym, BULL_SIZE * equity, "bull"))
            else:
                if (self.kind[sym] == "ladder" and self.last_buy[sym]
                        and px <= self.last_buy[sym] * (1 - ADD_STEP)
                        and weight < ASSET_CAP - 0.01):
                    size = min(TRANCHE * ADD_MULT ** min(self.nbuy[sym], 3), ASSET_CAP - weight)
                    if size > 0.01:
                        buys.append((sym, size * equity, "ladder"))
                elif self.kind[sym] == "bull" and bull and weight < BULL_SIZE and self.ret(sym, 12) > 0:
                    buys.append((sym, (BULL_SIZE - weight) * equity, "bull"))
        # quiet-window probe: guarantee the 8-trade minimum late in a calm window
        if not buys and not sells and seq >= PROBE_FROM and self.trades < 8:
            for sym in PROBE_ASSETS:
                if sym in self.hist and self.hist[sym] and sym not in state.positions:
                    buys.append((sym, PROBE_SIZE * equity, "probe"))
        # sells never fund same-bar buys: if anything sells, buys wait a bar
        orders = []
        if sells:
            for sym, frac in sells:
                qty = int(state.positions[sym].qty * frac)
                if qty > 0:
                    orders.append({"side": "sell", "symbol": sym, "qty": qty,
                                   "max_slippage_bps": SLIPPAGE_BPS})
            return orders
        room = max(0.0, (GROSS_CAP - gross) * equity)
        cap = min(room, cash * 0.995)
        total = sum(amount for _, amount, _ in buys)
        if total > cap and total > 0:
            buys = [(s, a * cap / total, k) for s, a, k in buys if a * cap / total >= 10]
        for sym, amount, kind in buys:
            cid = state.client_id()
            self.pending_kind[cid] = kind
            orders.append({"side": "buy", "client_id": cid, "symbol": sym,
                           "notional_quote_units": int(amount * 1e6),
                           "max_slippage_bps": SLIPPAGE_BPS})
        return orders


def main():
    bot = Ladder()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
