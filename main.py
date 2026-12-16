"""Kestrel trend bot for agent-fun/bars-replay/v1 (72 hourly bars, cold start).

Long-only trend following across the seven-symbol universe. The window
opens with no warm-up, so the bot first takes a partial equal slice in
every priced symbol (scaled by how many symbols closed green on bar 0),
then raises each holding to its full slot only while a confirmed
uptrend is in force. Trend confirmation combines a fast/slow EMA gap,
medium-horizon momentum and a dual-window Kaufman efficiency test (net
move over path length on two lookbacks at once): the efficiency test is
what keeps the bot still in ranging markets, where EMA crossings are
mostly noise, while a clean grind passes both windows and gets topped
up quickly, with the strongest confirmed names allowed a modestly
larger slot so a rising tape is not under-owned. Positions exit whole
when the trend turns down through the same efficiency discipline, on a
hard loss limit versus cost, or on a give-back rule after a strong
run. A portfolio drawdown brake flattens the book and pauses, and a
late rotation backstop guarantees the minimum filled-trade count even
in a flat window. Deterministic: no clock, no randomness, no
environment reads; every decision derives from the batch stream.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

# --- tuned constants (plateau centres from the local sweep suite) ---
FAST_N = 7            # fast EMA span
SLOW_N = 21           # slow EMA span
MOM_N = 18            # momentum lookback (bars)
ER_LONG = 32          # long efficiency window
ER_MID = 18           # mid efficiency window
ER_SHORT = 12         # short efficiency window (early confirmation)
ER_XLONG = 48         # extra-long efficiency window (slow-chop guard)
ER_ENTRY_XLONG = 0.14  # steady entries also need this extra-long efficiency
ER_TOPUP_XLONG = 0.08  # steady top-ups also need this extra-long efficiency
STARTER_BASE = 0.38   # starter fraction of slot at zero breadth
STARTER_BREADTH = 0.32  # extra starter fraction at full green breadth
STARTER_RETRY = 5     # last seq a missing starter is retried
ENTRY_BAND = 0.0018   # EMA gap needed for a fresh entry
TOPUP_BAND = 0.0008   # EMA gap needed to raise a held starter
MOM_ENTRY = 0.004     # momentum needed for a fresh entry
MOM_TOPUP = 0.0       # momentum needed for a top-up
ER_ENTRY_LONG = 0.27  # entry efficiency gates (both must pass)
ER_ENTRY_MID = 0.32
ER_ENTRY_SHORT = 0.76  # fast re-entry path: short efficiency this high ...
ER_ENTRY_SHORT_MID = 0.10  # ... with this mid efficiency floor ...
MOM_ENTRY_SHORT = 0.008  # ... and this momentum, admits a V recovery early
ER_TOPUP_LONG = 0.20  # top-up efficiency gates (both must pass)
ER_TOPUP_MID = 0.24
ER_TOPUP_SHORT = 0.45  # a short-window efficiency this high also tops up
ER_EXIT_LONG = 0.37   # exit efficiency gates (both must pass)
ER_EXIT_MID = 0.24
EXIT_BAND = 0.0012    # EMA gap below which the trend counts as down
MOM_EXIT = -0.0045    # momentum needed to act on a down trend
STOP_FRAC = 0.125     # hard stop: value this far under cost exits
GIVE_ARM = 1.10       # give-back arms once value reaches this x cost
GIVE_DROP = 0.94      # ... and exits below this x peak value
BRAKE_FRAC = 0.12     # drawdown brake: equity this far under peak
BRAKE_PAUSE = 8       # bars of entry pause after a brake flatten
STRONG_SLOT = 1.28    # slot multiplier for the strongest confirmed names
STRONG_COUNT = 4      # how many names may use the larger slot
EARLY_MIN_HIST = 3    # bars before an early-confirmation top-up
EARLY_MOM_N = 6       # short momentum for early confirmation
EARLY_MOM = 0.002     # short momentum needed for early confirmation
EARLY_ER_SHORT = 0.30  # short efficiency needed for early confirmation
EARLY_ER_LONG = 0.10  # long efficiency floor for early confirmation
MIN_HIST = 5          # bars before ordinary trend decisions
LAST_BUY_SEQ = 68     # no fresh buys after this seq (fees cannot pay back)
BACKSTOP_SEQS = (44, 52, 60, 66)  # trade-count rotation checkpoints
MIN_TRADES = 8
SLIP_TREND = 1500     # max_slippage_bps on trend orders
SLIP_WIDE = 10000     # max_slippage_bps on starter / backstop orders
MIN_NOTIONAL = 1000000


def _ema_step(prev, x, span):
    if prev is None:
        return x
    k = 2.0 / (span + 1)
    return prev + k * (x - prev)


def _efficiency(closes, span):
    """Kaufman efficiency over the last `span` moves (fewer if history is short)."""
    n = min(span, len(closes) - 1)
    if n < 4:
        return 0.0
    window = closes[-(n + 1):]
    net = abs(window[-1] - window[0])
    path = 0.0
    for i in range(1, len(window)):
        path += abs(window[i] - window[i - 1])
    if path <= 0.0:
        return 0.0
    return net / path


def _momentum(closes, span):
    span_used = min(span, len(closes) - 1)
    if span_used < 1 or closes[-(span_used + 1)] <= 0:
        return 0.0
    return closes[-1] / closes[-(span_used + 1)] - 1.0


class _Ledger:
    """Per-symbol running state the bot keeps from the batch stream."""

    __slots__ = ("closes", "fast", "slow", "peak_value", "starter_done", "topped")

    def __init__(self):
        self.closes = []
        self.fast = None
        self.slow = None
        self.peak_value = 0
        self.starter_done = False
        self.topped = 0


class KestrelBot:
    def __init__(self, **overrides):
        self.p = {}
        for name in ("FAST_N", "SLOW_N", "MOM_N", "ER_LONG", "ER_MID", "ER_SHORT",
                     "ER_XLONG", "ER_ENTRY_XLONG", "ER_TOPUP_XLONG",
                     "STARTER_BASE", "STARTER_BREADTH", "STARTER_RETRY",
                     "ENTRY_BAND", "TOPUP_BAND", "MOM_ENTRY", "MOM_TOPUP",
                     "ER_ENTRY_LONG", "ER_ENTRY_MID", "ER_ENTRY_SHORT",
                     "ER_ENTRY_SHORT_MID", "MOM_ENTRY_SHORT",
                     "ER_TOPUP_LONG", "ER_TOPUP_MID", "ER_TOPUP_SHORT",
                     "ER_EXIT_LONG", "ER_EXIT_MID", "EXIT_BAND", "MOM_EXIT",
                     "STOP_FRAC", "GIVE_ARM", "GIVE_DROP", "BRAKE_FRAC", "BRAKE_PAUSE",
                     "STRONG_SLOT", "STRONG_COUNT", "EARLY_MIN_HIST", "EARLY_MOM_N",
                     "EARLY_MOM", "EARLY_ER_SHORT", "EARLY_ER_LONG", "MIN_HIST",
                     "LAST_BUY_SEQ", "SLIP_TREND"):
            self.p[name] = overrides.get(name, globals()[name])
        self.ledgers = {}
        self.order_names = []
        self.filled = 0
        self.peak_equity = 0
        self.pause_until = -1
        self.rotate_buy = None

    # -- helpers ------------------------------------------------------
    def _ledger(self, symbol):
        led = self.ledgers.get(symbol)
        if led is None:
            led = _Ledger()
            self.ledgers[symbol] = led
        return led

    def _slot(self, state):
        return state.equity // max(1, len(self.order_names))

    def _target(self, state, symbol, strong):
        base = self._slot(state)
        if symbol in strong:
            return int(base * self.p["STRONG_SLOT"])
        return base

    def _signals(self, led):
        closes = led.closes
        mom = _momentum(closes, self.p["MOM_N"])
        er_long = _efficiency(closes, self.p["ER_LONG"])
        er_mid = _efficiency(closes, self.p["ER_MID"])
        gap = 0.0
        if led.fast is not None and led.slow:
            gap = led.fast / led.slow - 1.0
        return gap, mom, er_long, er_mid

    # -- main callback -------------------------------------------------
    def on_batch(self, state, batch):
        p = self.p
        seq = state.seq
        if not self.order_names:
            self.order_names = [s["symbol"] for s in state.hello["symbols"]]
        for fill in batch["fills"]:
            if fill["status"] == "filled":
                self.filled += 1
        # ingest bars
        for bar in batch["bars"]:
            led = self._ledger(bar["symbol"])
            close = int(bar["c"]) / (10 ** state.symbols[bar["symbol"]]["price_scale"])
            led.closes.append(close)
            led.fast = _ema_step(led.fast, close, p["FAST_N"])
            led.slow = _ema_step(led.slow, close, p["SLOW_N"])
        if state.equity > self.peak_equity:
            self.peak_equity = state.equity
        held = {sym: h for sym, h in state.positions.items() if h.qty > 0}
        for sym, h in held.items():
            led = self._ledger(sym)
            val = state.value(sym, h.qty)
            if val > led.peak_value:
                led.peak_value = val

        orders = []

        # drawdown brake: flatten everything and pause entries
        if (held and self.peak_equity > 0
                and state.equity <= self.peak_equity * (1.0 - p["BRAKE_FRAC"])
                and seq > self.pause_until):
            for sym in self.order_names:
                if sym in held:
                    orders.append({"side": "sell", "symbol": sym,
                                   "qty": held[sym].qty,
                                   "max_slippage_bps": SLIP_WIDE})
            self.pause_until = seq + p["BRAKE_PAUSE"]
            # rebase the peak at the flattened equity: without this the
            # brake re-fires on every re-entry while equity is still
            # below the old peak, churning fees without new information
            self.peak_equity = state.equity
            return orders

        # exits first: whole-position sells
        exiting = set()
        for sym in self.order_names:
            if sym not in held:
                continue
            led = self._ledger(sym)
            h = held[sym]
            val = state.value(sym, h.qty)
            gap, mom, er_long, er_mid = self._signals(led)
            stop_hit = val <= h.cost * (1.0 - p["STOP_FRAC"])
            give_hit = (led.peak_value >= h.cost * p["GIVE_ARM"]
                        and val <= led.peak_value * p["GIVE_DROP"])
            trend_down = (len(led.closes) >= p["MIN_HIST"]
                          and gap < -p["EXIT_BAND"] and mom < p["MOM_EXIT"]
                          and er_long > p["ER_EXIT_LONG"] and er_mid > p["ER_EXIT_MID"])
            if stop_hit or give_hit or trend_down:
                orders.append({"side": "sell", "symbol": sym, "qty": h.qty,
                               "max_slippage_bps": SLIP_TREND})
                exiting.add(sym)
                led.peak_value = 0
                led.topped = 0

        cash_left = state.cash
        buys = []

        # pending backstop rotation buy (the sell was decided last bar)
        if self.rotate_buy is not None and seq <= p["LAST_BUY_SEQ"]:
            sym = self.rotate_buy
            self.rotate_buy = None
            if state.close(sym) is not None:
                want = self._slot(state)
                if sym in held and sym not in exiting:
                    want -= state.value(sym, held[sym].qty)
                room = state.weight_room(sym)
                spend = min(want, room, cash_left)
                if spend >= MIN_NOTIONAL:
                    buys.append({"side": "buy", "symbol": sym,
                                 "notional_quote_units": spend,
                                 "max_slippage_bps": SLIP_WIDE})
                    cash_left -= spend

        # starter slices (seq 0 breadth-scaled, retries while unfilled)
        if seq <= p["STARTER_RETRY"]:
            priced = [s for s in self.order_names if state.close(s) is not None]
            green = 0
            for bar in batch["bars"]:
                if int(bar["c"]) >= int(bar["o"]):
                    green += 1
            breadth = green / len(batch["bars"]) if batch["bars"] else 0.0
            frac = p["STARTER_BASE"] + p["STARTER_BREADTH"] * breadth
            slot = self._slot(state)
            for sym in priced:
                led = self._ledger(sym)
                if led.starter_done or sym in held:
                    led.starter_done = True
                    continue
                spend = min(int(slot * frac), state.weight_room(sym), cash_left)
                if spend >= MIN_NOTIONAL:
                    buys.append({"side": "buy", "symbol": sym,
                                 "notional_quote_units": spend,
                                 "max_slippage_bps": SLIP_WIDE})
                    cash_left -= spend
                    led.starter_done = True

        # trend top-ups and fresh entries, strongest momentum first
        if seq <= p["LAST_BUY_SEQ"] and seq > self.pause_until:
            ranked = []
            for sym in self.order_names:
                led = self._ledger(sym)
                if len(led.closes) < p["EARLY_MIN_HIST"] or state.close(sym) is None:
                    continue
                gap, mom, er_long, er_mid = self._signals(led)
                ranked.append((mom, sym, gap, er_long, er_mid))
            ranked.sort(key=lambda r: (-r[0], r[1]))
            strong = {r[1] for r in ranked[:p["STRONG_COUNT"]]
                      if r[0] > p["MOM_ENTRY"] and r[2] > p["ENTRY_BAND"]
                      and r[3] > p["ER_ENTRY_LONG"] and r[4] > p["ER_ENTRY_MID"]}
            for mom, sym, gap, er_long, er_mid in ranked:
                led = self._ledger(sym)
                is_held = sym in held and sym not in exiting
                early = (len(led.closes) >= p["EARLY_MIN_HIST"]
                         and gap > p["TOPUP_BAND"]
                         and _momentum(led.closes, p["EARLY_MOM_N"]) > p["EARLY_MOM"]
                         and _efficiency(led.closes, p["ER_SHORT"]) > p["EARLY_ER_SHORT"]
                         and er_long > p["EARLY_ER_LONG"])
                er_short = _efficiency(led.closes, p["ER_SHORT"])
                er_xlong = _efficiency(led.closes, p["ER_XLONG"])
                if is_held:
                    confirmed = (len(led.closes) >= p["MIN_HIST"]
                                 and gap > p["TOPUP_BAND"] and mom > p["MOM_TOPUP"]
                                 and ((er_long > p["ER_TOPUP_LONG"]
                                       and er_mid > p["ER_TOPUP_MID"]
                                       and er_xlong > p["ER_TOPUP_XLONG"])
                                      or er_short > p["ER_TOPUP_SHORT"]))
                    if not (confirmed or early):
                        continue
                    target = self._target(state, sym, strong)
                    want = target - state.value(sym, held[sym].qty)
                    if want < MIN_NOTIONAL:
                        continue
                    spend = min(want, state.weight_room(sym), cash_left)
                    if spend >= MIN_NOTIONAL:
                        buys.append({"side": "buy", "symbol": sym,
                                     "notional_quote_units": spend,
                                     "max_slippage_bps": p["SLIP_TREND"]})
                        cash_left -= spend
                        led.topped += 1
                else:
                    if sym in exiting:
                        continue
                    steady = (er_long > p["ER_ENTRY_LONG"]
                              and er_mid > p["ER_ENTRY_MID"]
                              and er_xlong > p["ER_ENTRY_XLONG"])
                    snapback = (er_short > p["ER_ENTRY_SHORT"]
                                and er_mid > p["ER_ENTRY_SHORT_MID"]
                                and mom > p["MOM_ENTRY_SHORT"])
                    entered = (len(led.closes) >= p["MIN_HIST"]
                               and gap > p["ENTRY_BAND"] and mom > p["MOM_ENTRY"]
                               and (steady or snapback))
                    if not entered:
                        continue
                    target = self._target(state, sym, strong)
                    spend = min(target, state.weight_room(sym), cash_left)
                    if spend >= MIN_NOTIONAL:
                        buys.append({"side": "buy", "symbol": sym,
                                     "notional_quote_units": spend,
                                     "max_slippage_bps": p["SLIP_TREND"]})
                        cash_left -= spend

        orders.extend(buys)

        # trade-count backstop: rotate weakest held into strongest late
        if seq in BACKSTOP_SEQS and self.filled < MIN_TRADES and not orders:
            held_syms = [s for s in self.order_names if s in held]
            if held_syms:
                scored = []
                for sym in self.order_names:
                    led = self._ledger(sym)
                    scored.append((_momentum(led.closes, p["MOM_N"]), sym))
                weakest = min((r for r in scored if r[1] in held_syms),
                              key=lambda r: (r[0], r[1]))[1]
                strongest = max(scored, key=lambda r: (r[0], r[1]))[1]
                if strongest == weakest:
                    strongest = weakest
                orders.append({"side": "sell", "symbol": weakest,
                               "qty": held[weakest].qty,
                               "max_slippage_bps": SLIP_WIDE})
                self.rotate_buy = strongest
            elif state.cash >= MIN_NOTIONAL:
                priced = [s for s in self.order_names if state.close(s) is not None]
                if priced:
                    spend = min(self._slot(state), state.weight_room(priced[0]), state.cash)
                    if spend >= MIN_NOTIONAL:
                        orders.append({"side": "buy", "symbol": priced[0],
                                       "notional_quote_units": spend,
                                       "max_slippage_bps": SLIP_WIDE})

        return orders[:16]


_BOT = KestrelBot()


def on_batch(state, batch):
    return _BOT.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
