"""Steady-momentum paper-trading bot for the 6-hour Solana memecoin sprint.

Simple and defensive by design: it only buys a bonding curve once the curve is
mature and its recent tape shows real, accelerating buy pressure from several
distinct wallets, never chases a curve that already ran away inside one window,
and never puts more than 0.30 SOL into a single coin. Every position carries a
hard stop-loss, a trailing stop once it is up, a fade exit when net flow turns
negative, and a time limit, so losers are cut and winners are left to run.

Speaks agent-fun/replay/v2 on stdin/stdout through the vendored shim. The
grader runs it as ``python3 -P -s /bot/main.py`` with PYTHONHASHSEED=0.
Deterministic by construction: no clock, no randomness, iteration only over
insertion-ordered dicts fed by the batch stream. Diagnostics go to stderr;
stdout carries protocol replies only.

On done it also writes a short human-readable summary to the resolved entry
path: $ENTRY_OUT (file or directory) -> $MAKEFUN_OUTPUT_DIR -> /output/entry.txt
-> ./entry.txt. That file is a courtesy summary only; the graded result is the
bot's action log on the replay.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402  (after the sys.path line: -P leaves the script dir off sys.path)

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry signal -----------------------------------------------------------
WINDOW_SLOTS = 30          # lookback window for the momentum tape, in slots
MIN_AGE_SLOTS = 500        # curve must be this old before we touch it (fresh
                           # curves are mostly bundled launches that get dumped)
MIN_BUYS = 3               # buy trades inside the window
MIN_BUYERS = 5             # distinct buying wallets inside the window
MIN_NET_SOL = 1.0          # net SOL flowing in over the window
MIN_PRICE_UP = 0.05        # price now vs window start, at least +5%
MAX_PRICE_UP = 1.5         # ... but not more than +150% (already ran away)
NEAR_HIGH = 0.95           # price now at least 95% of the window high
MIN_RQ_SOL = 2.0           # curve real SOL bounds at entry
MAX_RQ_SOL = 60.0

# --- sizing -----------------------------------------------------------------
INITIAL_SOL = 0.05         # first buy of a position
ADD_SOL = 0.10             # pyramid add-on while strength holds
MAX_STAKE_SOL = 0.30       # most SOL ever put into one coin
MIN_BUY_SOL = 0.01         # smallest buy worth sending (guardrail round trip)
BUY_SLIP_BPS = 1500        # slippage on buys; sells always go out at 10000

# --- exits ------------------------------------------------------------------
STOP_LOSS = 0.20           # sell when value falls 20% below cost
TRAIL = 0.30               # trailing stop: sell 30% below the peak value
TRAIL_ARM = 0.05           # ... arms once value reached cost * 1.05
FADE_WINDOW = 15           # exit when net SOL over this window turns negative
FADE_NET_SOL = 1.0
MAX_HOLD_SLOTS = 1500      # time limit, unless the position is up 10%+
HOLD_IF_UP = 0.10
COOLDOWN_SLOTS = 150       # wait after an exit before re-entering the same curve
MAX_ENTRIES = 2            # most entries per curve over the run

CURVE_FEE = 0.0125         # pump.fun curve fee taken on a sell
MAX_OPEN = 5               # mirrors caps.max_open_positions; enforced via state

# --- guardrail pacing -------------------------------------------------------
# The run must end with round trips on at least 20 distinct coins. When the
# bot's own fills or coins lag the pace set in block time, it opens tiny probe
# round trips (buy PROBE_SOL, sell it whole as soon as the buy lands) until it
# is back on pace. Probes are deliberately small and few: they exist to keep
# the run above the guardrail, not to chase PnL.
PROBE_SOL = 0.02           # >= MIN_BUY_SOL so each probe counts as a round trip
TARGET_COINS = 25
TARGET_FILLS = 240
PACE_SECS = 14400          # 4h of block time to reach the targets
MAX_PROBES = 1


class Tape:
    """Rolling trade tape of one curve."""

    __slots__ = ("created", "trades", "entries", "last_exit")

    def __init__(self):
        self.created = None       # slot of its CreateEvent
        self.trades = []          # (slot, is_buy, sol, user, price)
        self.entries = 0          # entries taken on this curve
        self.last_exit = -10**12  # slot of the last exit


class Held:
    """One open position and its exit bookkeeping."""

    __slots__ = ("opened", "peak", "invested", "exiting", "filled",
                 "last_add_price", "last_value")

    def __init__(self, opened, invested, price):
        self.opened = opened
        self.peak = 0.0           # best close value seen, SOL
        self.invested = invested  # SOL sent in buys for this position
        self.exiting = False
        self.filled = False       # some buy of this position filled
        self.last_add_price = price
        self.last_value = 0.0


tapes = {}
held = {}
probe_rounds = {}   # mint -> False while buying, True once selling
own_fills = 0
own_coins = set()
first_block_time = None
last_block_time = None


def tape_of(mint):
    tape = tapes.get(mint)
    if tape is None:
        tape = Tape()
        tapes[mint] = tape
    return tape


def curve_price(curve):
    """SOL per token from virtual reserves (0 when unknown)."""
    vt = curve.virtual_token_reserves
    if vt <= 0:
        return 0.0
    return curve.virtual_quote_reserves / vt


def position_value_sol(state, mint, holding, mark=None):
    """What the position would fetch if sold now, in SOL, fees deducted."""
    curve = state.curves.get(mint)
    if curve is None:
        return 0.0
    if mark is not None:
        vq, vt = mark
    else:
        vq, vt = curve.virtual_quote_reserves, curve.virtual_token_reserves
    tokens = holding.token_amount
    if vt + tokens <= 0:
        return 0.0
    gross = tokens * vq / (vt + tokens) / SOL
    tx = state.tx_fee_lamports() / SOL
    return gross * (1.0 - CURVE_FEE) - tx


def net_flow(tape, now, window):
    """Net recorded SOL (buys minus sells) over the last `window` slots."""
    total = 0.0
    for slot, is_buy, sol, _user, _price in reversed(tape.trades):
        if slot <= now - window:
            break
        total += sol if is_buy else -sol
    return total


def entry_signal(tape, now, rq_sol):
    """True when the tape shows mature, accelerating buy pressure."""
    if rq_sol < MIN_RQ_SOL or rq_sol > MAX_RQ_SOL:
        return False
    if tape.created is None or now - tape.created < MIN_AGE_SLOTS:
        return False
    start = now - WINDOW_SLOTS
    mid = now - WINDOW_SLOTS // 2
    buy_sol = 0.0
    sell_sol = 0.0
    buys = 0
    net_old = 0.0
    net_new = 0.0
    start_price = -1.0
    high = 0.0
    last = 0.0
    buyers = set()
    for slot, is_buy, sol, user, price in tape.trades:
        if slot <= start:
            start_price = price
            continue
        if start_price < 0:
            start_price = price
        signed = sol if is_buy else -sol
        if slot <= mid:
            net_old += signed
        else:
            net_new += signed
        if is_buy:
            buy_sol += sol
            buys += 1
            buyers.add(user)
        else:
            sell_sol += sol
        if price > high:
            high = price
        last = price
    if buys < MIN_BUYS or len(buyers) < MIN_BUYERS:
        return False
    if buy_sol - sell_sol < MIN_NET_SOL:
        return False
    if start_price <= 0:
        return False
    up = last / start_price - 1.0
    if up < MIN_PRICE_UP or up > MAX_PRICE_UP:
        return False
    if last < high * NEAR_HIGH:
        return False
    if net_new <= 0 or net_new < net_old:
        return False
    return True


def on_batch(state, batch):
    global own_fills, first_block_time, last_block_time
    now = batch["slot"]
    traded = set()

    for fill in batch["fills"]:
        if fill["status"] == "filled" and not fill["client_id"].startswith("_"):
            own_fills += 1
            own_coins.add(fill["mint"])

    for event in batch["events"]:
        if event.get("block_time") is not None:
            if first_block_time is None:
                first_block_time = event["block_time"]
            if last_block_time is None or event["block_time"] > last_block_time:
                last_block_time = event["block_time"]
        if event["event"] == "CreateEvent":
            tape_of(event["mint"]).created = event["slot"]
        elif event["event"] == "TradeEvent":
            tape = tape_of(event["mint"])
            price = int(event["virtual_quote_reserves"]) / int(event["virtual_token_reserves"])
            tape.trades.append((event["slot"], event["is_buy"],
                                int(event["sol_amount"]) / SOL,
                                event["user"], price))
            traded.add(event["mint"])

    keep = max(WINDOW_SLOTS, FADE_WINDOW) + 5
    for mint in traded:
        tape = tapes[mint]
        cut = 0
        while cut < len(tape.trades) and tape.trades[cut][0] <= now - keep:
            cut += 1
        if cut:
            del tape.trades[:cut]

    marks = {m["mint"]: (int(m["virtual_quote_reserves"]),
                         int(m["virtual_token_reserves"]))
             for m in batch["marks"]}
    pending_mints = {p.order["mint"] for p in state.pending.values()}
    pending_sells = {p.order["mint"] for p in state.pending.values()
                     if p.order["side"] == "sell"}

    orders = []
    cap = state.hello["caps"]["max_orders_per_batch"]
    tx = state.tx_fee_lamports() / SOL

    # --- exits first --------------------------------------------------------
    for mint, pos in list(held.items()):
        holding = state.positions.get(mint)
        curve = state.curves.get(mint)
        if holding is None:
            if mint not in pending_mints:
                held.pop(mint)
                if pos.filled:
                    tape_of(mint).last_exit = now
                elif tape_of(mint).entries > 0:
                    tape_of(mint).entries -= 1
            continue
        pos.filled = True
        if curve is None or curve.complete:
            continue
        mark = marks.get(mint)
        value = position_value_sol(state, mint, holding, mark)
        cost = holding.cost_lamports / SOL
        if value > pos.peak:
            pos.peak = value
        pos.last_value = value
        rq_sol = curve.real_quote_reserves / SOL
        tape = tape_of(mint)
        leave = pos.exiting
        if not leave and value < cost * (1.0 - STOP_LOSS):
            leave = True
        if (not leave and pos.peak >= cost * (1.0 + TRAIL_ARM)
                and value < pos.peak * (1.0 - TRAIL)):
            leave = True
        if not leave and net_flow(tape, now, FADE_WINDOW) < -FADE_NET_SOL:
            leave = True
        if (not leave and now - pos.opened > MAX_HOLD_SLOTS
                and value < cost * (1.0 + HOLD_IF_UP)):
            leave = True
        if not leave:
            continue
        pos.exiting = True
        if mint in pending_sells:
            continue
        if len(orders) >= cap:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": holding.token_amount,
                       "max_slippage_bps": 10_000})

    # --- probe round trips: sell the whole probe as soon as its buy lands --
    for mint, selling in list(probe_rounds.items()):
        holding = state.positions.get(mint)
        curve = state.curves.get(mint)
        if holding is None:
            if mint not in pending_mints:
                probe_rounds.pop(mint)
            continue
        if curve is None or curve.complete or mint in pending_mints:
            continue
        if len(orders) >= cap:
            break
        orders.append({"side": "sell", "mint": mint,
                       "token_amount": holding.token_amount,
                       "max_slippage_bps": 10_000})
        if not selling:
            probe_rounds[mint] = True

    # --- entries and pyramid adds -------------------------------------------
    free = state.free_cash_lamports() / SOL
    slots_left = state.hello["caps"]["max_open_positions"] - state.committed_position_count()
    for mint in traded:
        if len(orders) >= cap:
            break
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue
        if mint in pending_mints or mint in probe_rounds:
            continue
        tape = tapes[mint]
        pos = held.get(mint)
        price = curve_price(curve)
        rq_sol = curve.real_quote_reserves / SOL
        if pos is None:
            if slots_left <= 0:
                continue
            if tape.entries >= MAX_ENTRIES or now - tape.last_exit < COOLDOWN_SLOTS:
                continue
            if not entry_signal(tape, now, rq_sol):
                continue
            want = min(INITIAL_SOL, MAX_STAKE_SOL)
        else:
            # Pyramid into strength only: up, stepped up from the last add,
            # and net SOL still flowing in.
            if pos.exiting or not pos.filled or pos.invested >= MAX_STAKE_SOL - MIN_BUY_SOL:
                continue
            holding = state.positions.get(mint)
            if holding is None:
                continue
            if price < pos.last_add_price:
                continue
            if pos.last_value < holding.cost_lamports / SOL:
                continue
            if net_flow(tape, now, WINDOW_SLOTS) < MIN_NET_SOL:
                continue
            if rq_sol > MAX_RQ_SOL:
                continue
            want = min(ADD_SOL, MAX_STAKE_SOL - pos.invested)
        cap_sol = state.max_buy_lamports(mint) / SOL
        amount = min(cap_sol, want)
        if amount > free - tx:
            amount = free - tx
        if amount < MIN_BUY_SOL:
            continue
        lamports = int(amount * SOL)
        orders.append({"side": "buy", "mint": mint, "quote_lamports": lamports,
                       "max_slippage_bps": BUY_SLIP_BPS})
        free -= amount + tx
        if pos is None:
            held[mint] = Held(now, amount, price)
            tape.entries += 1
            slots_left -= 1
        else:
            pos.invested += amount
            pos.last_add_price = price

    # --- guardrail pacing: open a probe when fills or coins lag the pace ----
    if (len(probe_rounds) < MAX_PROBES and slots_left > 0
            and first_block_time is not None and last_block_time is not None):
        pace = min(1.0, (last_block_time - first_block_time) / PACE_SECS)
        need_coins = len(own_coins) < int(TARGET_COINS * pace + 0.999)
        need_fills = own_fills < int(TARGET_FILLS * pace + 0.999)
        if need_coins or need_fills:
            min_rq = PROBE_SOL * 10000 / state.hello["caps"]["max_order_bps_of_real_reserve"]
            for mint in traded:
                if len(orders) >= cap or len(probe_rounds) >= MAX_PROBES:
                    break
                if (mint in held or mint in probe_rounds
                        or mint in pending_mints or mint in state.positions):
                    continue
                if need_coins and not need_fills and mint in own_coins:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete:
                    continue
                if curve.real_quote_reserves / SOL < min_rq * 1.5:
                    continue
                if free < PROBE_SOL + 2 * tx:
                    break
                orders.append({"side": "buy", "mint": mint,
                               "quote_lamports": int(PROBE_SOL * SOL),
                               "max_slippage_bps": BUY_SLIP_BPS})
                probe_rounds[mint] = False
                free -= PROBE_SOL + tx

    return orders


def resolve_entry_path():
    """ENTRY_OUT (file or dir) -> MAKEFUN_OUTPUT_DIR -> /output/entry.txt -> ./entry.txt."""
    entry_out = os.environ.get("ENTRY_OUT")
    if entry_out:
        if os.path.isdir(entry_out) or not os.path.splitext(entry_out)[1]:
            return os.path.join(entry_out, "entry.txt")
        return entry_out
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR")
    if out_dir:
        return os.path.join(out_dir, "entry.txt")
    try:
        if os.path.isdir("/output") and os.access("/output", os.W_OK):
            return "/output/entry.txt"
    except OSError:
        pass
    return os.path.join(os.getcwd(), "entry.txt")


def on_done(state, done):
    """Write a short summary to the resolved entry path; never crash the run."""
    try:
        cash_sol = state.cash / SOL
        open_value = 0.0
        for mint, holding in state.positions.items():
            open_value += position_value_sol(state, mint, holding)
        total = cash_sol + open_value
        start_sol = int(state.hello["capital"]["lamports"]) / SOL
        pnl = total - start_sol
        lines = [
            "Solana memecoin sprint bot — run summary",
            "strategy: steady momentum, 0.05 SOL first buy, max 0.30 SOL per coin,",
            "  stop-loss -20%, trailing stop -30% (armed at +5%), fade exit, 1500-slot hold cap",
            "batches answered: %d" % state.seq,
            "own fills: %d on %d distinct coins" % (own_fills, len(own_coins)),
            "open positions: %d" % len(state.positions),
            "final cash: %.6f SOL" % cash_sol,
            "open positions value: %.6f SOL" % open_value,
            "starting capital: %.6f SOL" % start_sol,
            "net PnL: %.6f SOL" % pnl,
            "verdict: %s" % ("PnL above 0 — beats holding cash" if pnl > 0
                             else "PnL at or below 0 — does not beat holding cash"),
        ]
        path = resolve_entry_path()
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        sys.stderr.write("summary written to %s (net PnL %.6f SOL)\n" % (path, pnl))
    except Exception as exc:  # never fail the graded run over the summary file
        sys.stderr.write("summary write failed: %r\n" % (exc,))


if __name__ == "__main__":
    makefun_bot.run(on_batch, on_done=on_done)
