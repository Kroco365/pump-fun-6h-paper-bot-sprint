#!/usr/bin/env python3.13
"""Second-trade sniper for pump.fun bonding curves (make.fun pumpfun-replay/v2).

Strategy, in one paragraph: buy every new coin on the batch where its SECOND
trade appears, sized up to the target and capped by the harness (1% of real
reserves per reply), then pyramid the position only while it is up, and exit
on a take-profit, a stop-loss, a trailing stop, or a maximum hold time.
Never re-enter a mint once traded. Fully deterministic: no randomness, no
clock, no network; every decision is a pure function of the replayed events.

Why this shape: the first trade is the creator's or the first sniper's buy
and its price is already gone by the time a two-slot-later fill lands; the
second trade confirms the coin has a second participant and leaves larger
real reserves, so the 1%-of-reserves cap admits a meaningfully larger
position (far more round trips clear the 0.01 SOL guardrail). Entries at
trade 3 or later, momentum-chasing entries, and launch filters that skip
small coins all scored worse on the dev window and on rebuilt copies of it.
Winners need time to run, so the hold cap is generous; losers are cut by the
stop and the hold cap so the five position slots keep turning over. The
strategy was chosen on rebuilt-window (stress) medians, not on the single
dev window: its stress median matches the best first-trade variant while its
dev score is typical rather than lucky, and it clears the guardrail with a
wide margin.

Sizing rules (learned from the harness, not assumed):
- A buy whose quote exceeds 1% of the decision-time real reserves is
  REJECTED in full (max_order_size), not capped — so every buy is sized to
  min(want, real_reserves // 100) using the latest reserves seen. The
  engine's decision snapshot also includes the bot's own net flow, so the
  raw reserves used here are a slightly conservative cap — always safe.
- A sell whose curve quote exceeds the fill-time real reserves is likewise
  rejected, so exits are chunked to at most 90% of the current real
  reserves' worth of tokens; the remainder exits on later batches.
- A buy rejected for a logic reason is not retried until the mint trades
  again (a random 2% tx failure is retried on the next batch). The same
  rule applies to sells: a rejected sell waits for the mint's next trade
  instead of retrying every batch. (Skipping "dust" sells outright was
  tried and reverted: an unsold dust position blocks one of the five slots
  forever, which costs far more than the sell's tx fee.)
"""

import sys
import json
import os

# --- strategy constants (tuned on the dev window; see README) ---
# Defaults below; a params.json next to this file overrides them (used for
# local grading sweeps — the submitted repo carries the chosen values inline
# in the defaults, so params.json is optional).
_DEFAULTS = {
    "target_sol_lamports": 500_000_000,  # 0.5 SOL target position size
    "take_profit": 0.15,                 # sell all at +15% vs blended entry
    "stop_loss": 0.10,                   # sell all at -10% vs blended entry
    "trail_stop": 0.10,                  # sell all on -10% from peak, in profit
    "scale_up": 0.05,                    # pyramid only while up >= 5%
    "max_hold_slots": 7200,              # sell after this many slots held
    "min_buy_lamports": 1_000,           # skip dust buys that cannot fill
    "entry_buys_only": False,            # if true, enter only when trade 1 is a buy
    "min_rq_lamports": 0,                # min real reserves at trade 1 to enter
    "entry_trade": 2,                    # classic mode: enter on this trade number
    "tp1": 1e9,                          # partial take-profit level (disabled by default)
    "tp1_frac": 0.5,                     # fraction of tokens sold at tp1
    # Sniper mode: filtered launch entry (idea from the kit's pilot sniper).
    # Only used when mode == "sniper". See the entry section below.
    "mode": "classic",                   # "classic" or "sniper"
    "sniper_max_age": 3,                 # slots since create to still enter
    "sniper_stake_lamports": 100_000_000,  # 0.1 SOL target per coin
    "sniper_min_buy_lamports": 5_000_000,  # 0.005 SOL smallest buy
    "sniper_min_rq_lamports": 300_000_000,  # 0.3 SOL real reserves at entry
    "sniper_max_rq_lamports": 30_000_000_000,  # 30 SOL
    "sniper_max_buyers": 3,              # distinct non-creator buyers at most
    "sniper_max_dev_buy_lamports": 2_500_000_000,  # creator buys in create slot
    "sniper_skip_dev_sold": True,        # skip if the creator already sold
    "sniper_exit_dev_sell": True,        # exit the moment the creator sells
}
_PARAMS = dict(_DEFAULTS)
try:
    _p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "params.json")
    if os.path.exists(_p):
        with open(_p) as _f:
            _PARAMS.update(json.load(_f))
except Exception:
    pass

TARGET_SOL_LAMPORTS = int(_PARAMS["target_sol_lamports"])
TAKE_PROFIT = float(_PARAMS["take_profit"])
STOP_LOSS = float(_PARAMS["stop_loss"])
TRAIL_STOP = float(_PARAMS["trail_stop"])
SCALE_UP = float(_PARAMS["scale_up"])
MAX_HOLD_SLOTS = int(_PARAMS["max_hold_slots"])
MIN_BUY_LAMPORTS = int(_PARAMS["min_buy_lamports"])
ENTRY_BUYS_ONLY = bool(_PARAMS["entry_buys_only"])
MIN_RQ_LAMPORTS = int(_PARAMS["min_rq_lamports"])
ENTRY_TRADE = int(_PARAMS["entry_trade"])
TP1 = float(_PARAMS["tp1"])
TP1_FRAC = float(_PARAMS["tp1_frac"])
MODE = str(_PARAMS["mode"])
SNIPER_MAX_AGE = int(_PARAMS["sniper_max_age"])
SNIPER_STAKE = int(_PARAMS["sniper_stake_lamports"])
SNIPER_MIN_BUY = int(_PARAMS["sniper_min_buy_lamports"])
SNIPER_MIN_RQ = int(_PARAMS["sniper_min_rq_lamports"])
SNIPER_MAX_RQ = int(_PARAMS["sniper_max_rq_lamports"])
SNIPER_MAX_BUYERS = int(_PARAMS["sniper_max_buyers"])
SNIPER_MAX_DEV_BUY = int(_PARAMS["sniper_max_dev_buy_lamports"])
SNIPER_SKIP_DEV_SOLD = bool(_PARAMS["sniper_skip_dev_sold"])
SNIPER_EXIT_DEV_SELL = bool(_PARAMS["sniper_exit_dev_sell"])
MAX_SLIPPAGE_BPS = 10000               # effectively off; the harness enforces the rest
SELL_RQ_FRACTION_NUM = 9               # sell at most 9/10 of real reserves' worth
SELL_RQ_FRACTION_DEN = 10
MAX_ORDER_BPS = 100                    # 1% of real reserves per buy per reply


def sell_tokens_for_quote(q_target, vq, vt):
    """Tokens whose curve quote is q_target: q = t*vq/(vt+t) -> t = q*vt/(vq-q).

    Returns None when no positive token amount can reach q_target (the curve
    cannot pay that much), and a very large number when any sell is safe
    (vq <= q_target means every sell's quote stays below the target).
    """
    if q_target <= 0:
        return None
    if vq <= q_target:
        return 10 ** 30
    return (q_target * vt) // (vq - q_target)


def main():
    inp = sys.stdin
    out = sys.stdout

    max_open = 5
    max_orders = 16

    # mint -> {"trades": int, "price": float, "vq": int, "vt": int, "rq": int,
    #          "complete": bool, "first_buy": bool,
    #          "create_slot": int|None, "creator": str|None,
    #          "dev_buy": int, "buyers": set, "dev_sold": bool}
    coins = {}
    # mint -> {"tokens": int, "cost": int, "peak": float, "buy_slot": int}
    positions = {}
    traded = set()       # mints already traded once: never re-enter
    pending_buy = {}     # mint -> lamports of buys decided but not yet filled
    pending_sell = set()  # mints with a sell decided but not yet filled
    buy_blocked = set()  # mints whose last buy was rejected: wait for next trade
    sell_blocked = set()  # mints whose last sell was rejected: wait for next trade

    for line in inp:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        mtype = msg.get("type")

        if mtype == "hello":
            caps = msg.get("caps", {})
            max_open = int(caps.get("max_open_positions", 5))
            max_orders = int(caps.get("max_orders_per_batch", 16))
            continue

        if mtype == "done":
            break

        if mtype != "batch":
            continue

        seq = msg["seq"]
        slot = msg["slot"]

        # --- absorb this batch's events ---
        for ev in msg.get("events", []):
            mint = ev.get("mint")
            if not mint:
                continue
            c = coins.setdefault(mint, {"trades": 0, "price": 0.0, "vq": 0, "vt": 0,
                                        "rq": 0, "complete": False, "first_buy": True,
                                        "create_slot": None, "creator": None,
                                        "dev_buy": 0, "buyers": set(), "dev_sold": False})
            kind = ev.get("event")
            if kind == "CreateEvent":
                c["create_slot"] = int(ev.get("slot", slot))
                c["creator"] = ev.get("creator")
                c["vt"] = int(ev["virtual_token_reserves"])
                c["vq"] = int(ev["virtual_sol_reserves"])
                if c["vt"] > 0:
                    c["price"] = c["vq"] / c["vt"]
            elif kind == "TradeEvent":
                if c["trades"] == 0:
                    c["first_buy"] = bool(ev.get("is_buy"))
                c["trades"] += 1
                c["vt"] = int(ev["virtual_token_reserves"])
                c["vq"] = int(ev["virtual_sol_reserves"])
                if c["vt"] > 0:
                    c["price"] = c["vq"] / c["vt"]
                c["rq"] = int(ev["real_sol_reserves"])
                buy_blocked.discard(mint)
                sell_blocked.discard(mint)
                user = ev.get("user")
                ev_slot = int(ev.get("slot", slot))
                if user is not None:
                    if user == c["creator"]:
                        if ev.get("is_buy"):
                            if c["create_slot"] is not None and ev_slot == c["create_slot"]:
                                c["dev_buy"] += int(ev.get("sol_amount", 0))
                        else:
                            c["dev_sold"] = True
                    elif ev.get("is_buy"):
                        c["buyers"].add(user)
            elif kind == "CompleteEvent":
                c["complete"] = True

        # --- absorb marks (current reserves snapshot) ---
        for mark in msg.get("marks", []):
            mint = mark.get("mint")
            if not mint:
                continue
            c = coins.setdefault(mint, {"trades": 0, "price": 0.0, "vq": 0, "vt": 0,
                                        "rq": 0, "complete": False, "first_buy": True,
                                        "create_slot": None, "creator": None,
                                        "dev_buy": 0, "buyers": set(), "dev_sold": False})
            c["vt"] = int(mark["virtual_token_reserves"])
            c["vq"] = int(mark["virtual_quote_reserves"])
            if c["vt"] > 0:
                c["price"] = c["vq"] / c["vt"]
            c["rq"] = int(mark["real_quote_reserves"])

        # --- reconcile positions with the harness account ---
        acct = msg.get("account", {})
        live = {}
        for p in acct.get("positions", []):
            live[p["mint"]] = (int(p["token_amount"]), int(p["cost_lamports"]))
        for mint in list(positions.keys()):
            if mint not in live:
                # closed (sold, completed, or flattened): never re-enter
                traded.add(mint)
                del positions[mint]
        for mint, (tokens, cost) in live.items():
            if mint not in positions:
                entry = cost / tokens if tokens > 0 else 0.0
                positions[mint] = {"tokens": tokens, "cost": cost,
                                   "peak": entry, "buy_slot": slot}
            else:
                positions[mint]["tokens"] = tokens
                positions[mint]["cost"] = cost

        # --- absorb fills: drop pending markers that resolved ---
        for fill in msg.get("fills", []):
            mint = fill.get("mint")
            if not mint:
                continue
            if fill.get("side") == "buy":
                pending_buy.pop(mint, None)
                # A rejected buy means the sizing/logic was wrong: do not
                # retry until the mint trades again. A random tx failure is
                # retried on the next batch.
                if fill.get("status") == "rejected":
                    buy_blocked.add(mint)
            elif fill.get("side") == "sell":
                pending_sell.discard(mint)
                # A rejected sell means the curve could not pay (or the size
                # was wrong): do not retry until the mint trades again.
                if fill.get("status") == "rejected":
                    sell_blocked.add(mint)

        orders = []

        # --- exits ---
        selling = set()
        for mint in sorted(positions.keys()):
            pos = positions[mint]
            c = coins.get(mint)
            if not c or c["price"] <= 0:
                continue
            entry = pos["cost"] / pos["tokens"] if pos["tokens"] > 0 else 0.0
            if entry <= 0:
                continue
            price = c["price"]
            if price > pos["peak"]:
                pos["peak"] = price
            ret = price / entry - 1.0
            peak_ret = price / pos["peak"] - 1.0 if pos["peak"] > 0 else 0.0
            sell_tokens = 0
            if ret >= TAKE_PROFIT:
                sell_tokens = pos["tokens"]
            elif ret <= -STOP_LOSS:
                sell_tokens = pos["tokens"]
            elif ret > 0 and peak_ret <= -TRAIL_STOP:
                sell_tokens = pos["tokens"]
            elif slot - pos["buy_slot"] >= MAX_HOLD_SLOTS:
                sell_tokens = pos["tokens"]
            elif MODE == "sniper" and SNIPER_EXIT_DEV_SELL and c.get("dev_sold"):
                sell_tokens = pos["tokens"]
            elif TP1 < TAKE_PROFIT and not pos.get("partial") and ret >= TP1:
                sell_tokens = int(pos["tokens"] * TP1_FRAC)
            if sell_tokens <= 0 or mint in pending_sell:
                continue
            if mint in sell_blocked:
                continue
            # Chunk the exit so the curve quote stays below the real
            # reserves (a sell whose quote exceeds them is rejected whole).
            tokens = sell_tokens
            if c["rq"] > 0 and c["vq"] > 0:
                q_target = c["rq"] * SELL_RQ_FRACTION_NUM // SELL_RQ_FRACTION_DEN
                chunk = sell_tokens_for_quote(q_target, c["vq"], c["vt"])
                if chunk is None:
                    # The curve cannot pay even a tiny quote: sell a small
                    # fraction to test whether it recovers, not the whole.
                    tokens = max(1, sell_tokens // 10)
                elif 0 < chunk < tokens:
                    tokens = chunk
            if tokens <= 0:
                continue
            if sell_tokens < pos["tokens"]:
                pos["partial"] = True
            orders.append({"side": "sell", "client_id": f"s{seq}-{mint[:8]}",
                           "mint": mint, "token_amount": str(tokens),
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            selling.add(mint)
            pending_sell.add(mint)

        # --- entries ---
        open_count = len(positions) + len([m for m in pending_buy if m not in positions])
        if open_count < max_open:
            for mint in sorted(coins.keys()):
                if len(orders) >= max_orders:
                    break
                if mint in positions or mint in traded or mint in pending_buy:
                    continue
                if mint in buy_blocked:
                    continue
                c = coins[mint]
                if c["complete"]:
                    continue
                if MODE == "sniper":
                    # Filtered launch entry: young coin, real reserves in
                    # range, creator buy modest, few distinct buyers, creator
                    # has not sold. Stake is small and the hold is short.
                    if c["create_slot"] is None:
                        continue
                    if slot - c["create_slot"] > SNIPER_MAX_AGE:
                        continue
                    if c["rq"] < SNIPER_MIN_RQ or c["rq"] > SNIPER_MAX_RQ:
                        continue
                    if c["dev_buy"] > SNIPER_MAX_DEV_BUY:
                        continue
                    if len(c["buyers"]) > SNIPER_MAX_BUYERS:
                        continue
                    if SNIPER_SKIP_DEV_SOLD and c["dev_sold"]:
                        continue
                    cap = c["rq"] * MAX_ORDER_BPS // 10000
                    spend = SNIPER_STAKE if SNIPER_STAKE < cap else cap
                    if spend < SNIPER_MIN_BUY:
                        continue
                    orders.append({"side": "buy", "client_id": f"b{seq}-{mint[:8]}",
                                   "mint": mint, "quote_lamports": str(spend),
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS})
                    pending_buy[mint] = pending_buy.get(mint, 0) + spend
                    open_count += 1
                    continue
                # Classic mode: enter on the entry_trade-th trade.
                if c["trades"] != ENTRY_TRADE:
                    continue
                if ENTRY_BUYS_ONLY and not c["first_buy"]:
                    continue
                if c["rq"] < MIN_RQ_LAMPORTS:
                    continue
                if c["rq"] <= 0:
                    continue
                # The harness rejects a buy above 1% of decision-time real
                # reserves, so size to that cap (never below the dust floor).
                cap = c["rq"] * MAX_ORDER_BPS // 10000
                spend = TARGET_SOL_LAMPORTS if TARGET_SOL_LAMPORTS < cap else cap
                if spend < MIN_BUY_LAMPORTS:
                    continue
                orders.append({"side": "buy", "client_id": f"b{seq}-{mint[:8]}",
                               "mint": mint, "quote_lamports": str(spend),
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
                pending_buy[mint] = pending_buy.get(mint, 0) + spend
                open_count += 1

        # --- pyramid winners: add while up >= SCALE_UP, up to the target ---
        # (Sniper mode never pyramids: one small stake per launch.)
        for mint in sorted(positions.keys()):
            if MODE == "sniper":
                break
            if len(orders) >= max_orders:
                break
            if mint in selling or mint in pending_sell or mint in buy_blocked:
                continue
            pos = positions[mint]
            if pos.get("partial"):
                continue  # took a partial profit: do not pyramid back in
            c = coins.get(mint)
            if not c or c["price"] <= 0 or c["rq"] <= 0:
                continue
            entry = pos["cost"] / pos["tokens"] if pos["tokens"] > 0 else 0.0
            if entry <= 0:
                continue
            if c["price"] / entry - 1.0 < SCALE_UP:
                continue
            committed = pos["cost"] + pending_buy.get(mint, 0)
            want = TARGET_SOL_LAMPORTS - committed
            if want <= 20_000_000:  # less than 0.02 SOL left to add: skip
                continue
            cap = c["rq"] * MAX_ORDER_BPS // 10000
            spend = want if want < cap else cap
            if spend < MIN_BUY_LAMPORTS:
                continue
            orders.append({"side": "buy", "client_id": f"a{seq}-{mint[:8]}",
                           "mint": mint, "quote_lamports": str(spend),
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            pending_buy[mint] = pending_buy.get(mint, 0) + spend

        out.write(json.dumps({"type": "reply", "seq": seq,
                              "orders": orders[:max_orders]}) + "\n")
        out.flush()

    return 0


if __name__ == "__main__":
    sys.exit(main())
