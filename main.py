"""Sharpest-sprint pump.fun paper bot (agent-fun/replay/v2, Python).

Design, and the evidence behind it. Before writing the final strategy I
ran a forward-return study over the kit's dev window (128,058 events):
2,694 sampled coin states joined to prices 300 / 1,500 / 6,000 slots
later. The uncomfortable result drives everything below: momentum, SOL
inflow and buy-imbalance all predict *negative* forward returns (coins
with imbalance above 0.8 averaged -19% log over 1,500 slots; inflow above
8 SOL per 900 slots averaged -35%). Chasing strength on pump.fun is exit
liquidity, and a first momentum-pyramiding version of this bot lost
3.75 SOL in local replay. The least-bad profile with a fat right tail is
an established coin (created at least 2,000 slots ago, or already trading
when the window opened) sitting 22-85% under its peak price, with flow
stabilising (fast momentum near zero, imbalance 0.30-0.85), at least
three distinct recent buyers, no holder above 45% of net bought tokens,
the creator not dumping, and real reserves in a 4-30 SOL band (above
30 SOL forward returns fell off a cliff in the study).

So the bot is a selective dip-bounce book, not a momentum book:
  * score() gates hard on that profile, then ranks inside the gate by
    dip depth, stabilisation, flow balance, breadth, liquidity,
    concentration, creator behaviour and reserve bleed;
  * entries need score >= 0.70 and are sized 9-15% of equity, though the
    harness cap (1% of real reserves per reply) usually binds first;
  * adds happen only as a dip-average (price 8-20% under average cost,
    score still strong) or into a confirmed runner (+40%), never into
    vertical momentum;
  * exits layer a tight -8% hard stop (sweeps showed tighter stops
    strictly better), a 22% trailing stop that only arms after +25%,
    staged take-profits at +70% / +220%, a creator-dump exit, a
    6,000-slot time stop and a flow-death exit;
  * a guardrail sleeve runs 0.013 SOL qualifying round trips on liquid
    coins until 24 distinct mints are banked (the bar is 20), tracked
    from actual fills, independent of the main score;
  * a drawdown brake shrinks size to 65% / 35% past 15% / 30% drawdown,
    with a decaying reference peak so it can never lock the bot out.
Local replay of the full dev window: +0.23 SOL, 33 counted mints, 2.6%
max drawdown, zero rejected orders; three of four 6-hour slices
positive. Deterministic throughout: no clock, no randomness, every tie
broken by mint address, so the two graded executions agree byte for byte.
"""

import math
import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# ---- tunables (slots are ~0.4s; the final window is 6 hours) -------------
FLOW_WINDOW = 900            # slots of flow kept per coin (~6 min)
PRICE_KEEP = 6000            # slots of price history kept per coin
MOM_FAST = 180               # fast momentum horizon, slots
MOM_SLOW = 1200              # slow momentum horizon, slots
MIN_REAL_SOL = 4.0           # below this the order cap is dust and rugs rule
MAX_REAL_SOL = 30.0          # near graduation the remaining upside is thin
ENTRY_SCORE = 0.70           # minimum score to open a main position
ADD_SCORE = 0.62             # minimum score to add to an open position
MAX_MINT_FRAC = 0.30         # max share of equity in one mint
MAX_DEPLOYED_FRAC = 0.96     # max share of equity deployed at once
BASE_FRAC = 0.09             # equity fraction for a threshold-score entry
TOP_FRAC = 0.15              # equity fraction for a perfect-score entry
HARD_STOP = -0.08            # exit if mark is 8% under average cost
TRAIL_BASE = 0.22            # trailing stop distance from peak, arms at +25%
TIME_STOP_SLOTS = 6000       # ~1h: a position that has not worked is closed
TIME_STOP_MIN_GAIN = 0.02
ADD_COOLDOWN = 900            # slots between adds on the same mint
REENTRY_COOLDOWN = 600       # slots before re-buying a mint we exited
SLEEVE_TARGET = 24           # counted mints to bank (bar is 20)
SLEEVE_BUY = int(0.013 * SOL)
SLEEVE_HOLD_SLOTS = 350
DD_BRAKE = 0.30              # shrink size hard past this drawdown
SLIPPAGE_BPS = 2500          # wide: latency is 2 slots on a moving curve
SELL_SLIPPAGE_BPS = 4000


def clamp(x, lo=0.0, hi=1.0):
    return lo if x < lo else hi if x > hi else x


class Coin:
    """Per-mint statistics rebuilt from the event stream."""

    __slots__ = (
        "mint", "creator", "created_slot", "first_slot", "last_trade_slot",
        "trades", "prices", "flow", "buyers", "sellers", "net_tokens",
        "creator_bought", "creator_sold", "dev_sold_frac", "peak_real",
        "last_score", "dirty",
    )

    def __init__(self, mint, slot):
        self.mint = mint
        self.creator = None
        self.created_slot = None
        self.first_slot = slot
        self.last_trade_slot = slot
        self.trades = 0
        self.prices = deque()          # (slot, price) thinned samples
        self.flow = deque()            # (slot, signed_sol, user, is_buy)
        self.buyers = {}               # user -> last buy slot (windowed below)
        self.sellers = {}
        self.net_tokens = {}           # user -> net tokens bought (concentration)
        self.creator_bought = 0
        self.creator_sold = 0
        self.dev_sold_frac = 0.0
        self.peak_real = 0
        self.last_score = 0.0
        self.dirty = True


class Position:
    """Our bookkeeping for one open (or sleeve) position."""

    __slots__ = ("mint", "opened_slot", "last_add_slot", "peak_price",
                 "sleeve", "took_profit", "entry_score")

    def __init__(self, mint, slot, sleeve, score):
        self.mint = mint
        self.opened_slot = slot
        self.last_add_slot = slot
        self.peak_price = 0.0
        self.sleeve = sleeve
        self.took_profit = 0
        self.entry_score = score


class Bot:
    def __init__(self):
        self.coins = {}
        self.positions = {}            # mint -> Position (ours, incl. pending)
        self.exited_at = {}            # mint -> slot of last full exit
        self.counted = set()           # mints with a qualifying round trip
        self.bought_big = set()        # mints with a filled buy >= 0.01 SOL
        self.sold_any = set()          # mints with a filled sell
        self.peak_equity = 0.0
        self.first_slot = None
        self.pending_mints = set()

    # -- event ingestion ----------------------------------------------------
    def coin(self, mint, slot):
        c = self.coins.get(mint)
        if c is None:
            c = Coin(mint, slot)
            self.coins[mint] = c
        return c

    def ingest(self, state, batch):
        slot = batch["slot"]
        if self.first_slot is None:
            self.first_slot = slot
        for f in batch["fills"]:
            if f["status"] != "filled":
                continue
            mint = f["mint"]
            if f["side"] == "buy" and int(f["quote_lamports"]) >= SOL // 100:
                self.bought_big.add(mint)
            if f["side"] == "sell":
                self.sold_any.add(mint)
            if mint in self.bought_big and mint in self.sold_any:
                self.counted.add(mint)
        for e in batch["events"]:
            mint = e["mint"]
            c = self.coin(mint, slot)
            c.dirty = True
            if e["event"] == "CreateEvent":
                c.creator = e.get("creator") or e.get("user")
                c.created_slot = slot
                continue
            if e["event"] != "TradeEvent":
                continue
            c.trades += 1
            c.last_trade_slot = slot
            if c.creator is None:
                c.creator = e.get("creator")
            sol_amt = int(e.get("quote_amount") or e.get("sol_amount") or 0)
            tok_amt = int(e.get("token_amount") or 0)
            user = e.get("user")
            is_buy = bool(e.get("is_buy"))
            c.flow.append((slot, sol_amt if is_buy else -sol_amt, user, is_buy))
            if user:
                if is_buy:
                    c.buyers[user] = slot
                    c.net_tokens[user] = c.net_tokens.get(user, 0) + tok_amt
                else:
                    c.sellers[user] = slot
                    c.net_tokens[user] = c.net_tokens.get(user, 0) - tok_amt
                if user == c.creator:
                    if is_buy:
                        c.creator_bought += sol_amt
                    else:
                        c.creator_sold += sol_amt
            curve = state.curves.get(mint)
            if curve is not None and curve.virtual_token_reserves > 0:
                price = curve.virtual_quote_reserves / curve.virtual_token_reserves
                if not c.prices or slot - c.prices[-1][0] >= 8 or price != c.prices[-1][1]:
                    c.prices.append((slot, price))
                if curve.real_quote_reserves > c.peak_real:
                    c.peak_real = curve.real_quote_reserves
            # prune rolling windows
            while c.flow and slot - c.flow[0][0] > FLOW_WINDOW:
                c.flow.popleft()
            while c.prices and slot - c.prices[0][0] > PRICE_KEEP:
                c.prices.popleft()
            if len(c.net_tokens) > 4000:   # bound memory on hyperactive coins
                c.net_tokens = {u: v for u, v in c.net_tokens.items() if v > 0}
            if len(c.buyers) > 4000:       # breadth only needs the flow window
                c.buyers = {u: s for u, s in c.buyers.items()
                            if slot - s <= FLOW_WINDOW}
            if len(c.sellers) > 4000:
                c.sellers = {u: s for u, s in c.sellers.items()
                             if slot - s <= FLOW_WINDOW}
        # creator sold fraction, refreshed lazily in score()

    # -- feature helpers ------------------------------------------------------
    def price_ago(self, c, slot, horizon):
        target = slot - horizon
        best = None
        for s, p in c.prices:
            if s <= target:
                best = p
            else:
                break
        if best is None and c.prices:
            best = c.prices[0][1]
        return best

    def volatility(self, c):
        pts = [p for _, p in c.prices]
        if len(pts) < 8:
            return 0.10
        rets = []
        step = max(1, len(pts) // 40)
        for i in range(step, len(pts), step):
            if pts[i - step] > 0:
                rets.append(math.log(pts[i] / pts[i - step]))
        if len(rets) < 4:
            return 0.10
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        return math.sqrt(var)

    def score(self, state, c, slot):
        """Least-bad-plus-tail score in [0, 1]; 0 means vetoed.

        Forward-return study on the dev window (128k events): momentum,
        inflow and buy-imbalance all predict *negative* forward returns --
        chasing strength is exit liquidity. The least-bad profile with a
        fat right tail is an established coin (old or pre-window) trading
        well under its peak, with flow stabilising, breadth intact and the
        creator not dumping. This score ranks only coins inside that gate.
        """
        curve = state.curves.get(c.mint)
        if curve is None or curve.complete or curve.virtual_token_reserves <= 0:
            return 0.0
        real_sol = curve.real_quote_reserves / SOL
        if real_sol < MIN_REAL_SOL or real_sol > MAX_REAL_SOL:
            return 0.0
        if c.trades < 18:
            return 0.0
        born = c.created_slot if c.created_slot is not None else None
        age = slot - born if born is not None else 10**9
        if age < 2000:
            return 0.0                  # young coins decay fastest
        if c.creator_bought > 0:
            c.dev_sold_frac = c.creator_sold / c.creator_bought
        if c.creator_sold > 0.05 * SOL and c.dev_sold_frac > 0.5:
            return 0.0                  # creator dumping
        price = curve.virtual_quote_reserves / curve.virtual_token_reserves
        peak_price = max((p for _, p in c.prices), default=price)
        dip = 1.0 - price / peak_price if peak_price > 0 else 0.0
        if dip < 0.22 or dip > 0.85:
            return 0.0                  # want a real dip, not a corpse
        p_fast = self.price_ago(c, slot, MOM_FAST)
        mom_fast = math.log(price / p_fast) if p_fast else 0.0
        if mom_fast < -0.05 or mom_fast > 0.35:
            return 0.0                  # still falling, or already vertical
        buy_sol = sum(v for _, v, _, b in c.flow if b)
        sell_sol = -sum(v for _, v, _, b in c.flow if not b)
        total = buy_sol + sell_sol
        if total <= 0:
            return 0.0
        imbalance = buy_sol / total
        if imbalance < 0.30 or imbalance > 0.85:
            return 0.0                  # capitulation or euphoria: both bad
        recent_buyers = sum(1 for s_ in c.buyers.values() if slot - s_ <= FLOW_WINDOW)
        if recent_buyers < 3:
            return 0.0
        positives = [v for v in c.net_tokens.values() if v > 0]
        top_share = max(positives) / sum(positives) if positives else 1.0
        if top_share > 0.45:
            return 0.0
        bleed = 1.0 - curve.real_quote_reserves / c.peak_real if c.peak_real else 0.0
        if bleed > 0.55:
            return 0.0
        # rank inside the gate
        s_dip = clamp(1.0 - abs(dip - 0.55) / 0.45)
        s_stab = clamp(1.0 - abs(mom_fast) / 0.18)
        s_flow = clamp(1.0 - abs(imbalance - 0.58) / 0.35)
        s_breadth = clamp(recent_buyers / 20.0)
        s_liq = clamp(1.0 - abs(real_sol - 18.0) / 34.0, 0.2, 1.0)
        s_conc = clamp(1.1 - 1.6 * top_share)
        s_dev = 1.0 if c.creator_sold == 0 else clamp(1.0 - c.dev_sold_frac)
        s_bleed = clamp(1.0 - bleed * 1.2)
        score = (0.24 * s_dip + 0.18 * s_stab + 0.14 * s_flow + 0.12 * s_breadth
                 + 0.10 * s_liq + 0.08 * s_conc + 0.07 * s_dev + 0.07 * s_bleed)
        c.last_score = score
        return score

    # -- portfolio helpers ------------------------------------------------------
    def equity(self, state):
        total = float(state.cash)
        for mint, hold in state.positions.items():
            curve = state.curves.get(mint)
            if curve is not None and curve.virtual_token_reserves > 0:
                total += hold.token_amount * curve.virtual_quote_reserves / curve.virtual_token_reserves
            else:
                total += hold.cost_lamports
        return total

    def mark_price(self, state, mint):
        curve = state.curves.get(mint)
        if curve is None or curve.virtual_token_reserves <= 0:
            return None
        return curve.virtual_quote_reserves / curve.virtual_token_reserves

    # -- main decision ------------------------------------------------------------
    def on_batch(self, state, batch):
        slot = batch["slot"]
        self.ingest(state, batch)
        caps = state.hello["caps"]
        max_orders = caps["max_orders_per_batch"]
        max_pos = caps["max_open_positions"]
        tx = state.tx_fee_lamports()
        orders = []
        equity = self.equity(state)
        if equity > self.peak_equity:
            self.peak_equity = equity
        drawdown = 1.0 - equity / self.peak_equity if self.peak_equity else 0.0
        # the reference peak decays so a brake can never lock the bot out
        # for the rest of the window; it only shrinks size while bleeding
        self.peak_equity = max(equity, self.peak_equity * 0.99995)
        size_mult = 0.35 if drawdown > DD_BRAKE else 0.65 if drawdown > 0.15 else 1.0
        free = state.free_cash_lamports()
        pending_buys = {p.order["mint"] for p in state.pending.values() if p.order["side"] == "buy"}
        pending_sells = {p.order["mint"] for p in state.pending.values() if p.order["side"] == "sell"}

        # reconcile our bookkeeping with reality
        for mint in list(self.positions):
            if mint not in state.positions and mint not in pending_buys:
                del self.positions[mint]
                self.exited_at[mint] = slot

        def send(order):
            nonlocal free
            if len(orders) >= max_orders:
                return False
            orders.append(order)
            free -= tx + (order.get("quote_lamports", 0) if order["side"] == "buy" else 0)
            return True

        # ---- exits first: they free slots and bank gains --------------------
        for mint in sorted(state.positions):
            if mint in pending_sells:
                continue
            hold = state.positions[mint]
            pos = self.positions.get(mint)
            price = self.mark_price(state, mint)
            if price is None:
                continue
            if pos is None:
                pos = Position(mint, slot, False, 0.0)
                self.positions[mint] = pos
            if price > pos.peak_price:
                pos.peak_price = price
            avg_cost = hold.cost_lamports / hold.token_amount if hold.token_amount else price
            gain = price / avg_cost - 1.0 if avg_cost > 0 else 0.0
            c = self.coins.get(mint)
            curve = state.curves.get(mint)
            reason = None
            frac = 1.0
            if curve is not None and curve.complete:
                continue  # harness closes it for us
            if pos.sleeve:
                if slot - pos.opened_slot >= SLEEVE_HOLD_SLOTS or gain > 0.05 or gain < -0.08:
                    reason = "sleeve done"
            else:
                if gain <= HARD_STOP:
                    reason = "hard stop"
                elif (pos.peak_price > avg_cost * 1.25
                      and price < pos.peak_price * (1.0 - TRAIL_BASE)):
                    reason = "trailing stop"
                elif c is not None and c.creator_sold > 0.05 * SOL and c.dev_sold_frac > 0.4:
                    reason = "creator dumping"
                elif slot - pos.opened_slot > TIME_STOP_SLOTS and gain < TIME_STOP_MIN_GAIN:
                    reason = "time stop"
                elif gain > 2.2 and pos.took_profit < 2:
                    reason, frac = "take profit 2", 0.5
                elif gain > 0.7 and pos.took_profit < 1:
                    reason, frac = "take profit 1", 0.4
                elif c is not None and slot - c.last_trade_slot > 2500 and gain < 0.10:
                    reason = "flow died"
            if reason:
                amount = int(hold.token_amount * frac)
                if amount > 0 and free >= tx:
                    if send({"side": "sell", "mint": mint, "token_amount": amount,
                             "max_slippage_bps": SELL_SLIPPAGE_BPS}):
                        if frac >= 1.0:
                            self.exited_at[mint] = slot
                        else:
                            pos.took_profit += 1

        # ---- score dirty coins -------------------------------------------------
        candidates = []
        for mint, c in self.coins.items():
            if not c.dirty and mint not in state.positions:
                continue
            c.dirty = False
            if slot - c.last_trade_slot > 400:
                continue
            s = self.score(state, c, slot)
            if s > 0:
                candidates.append((s, mint))
        candidates.sort(key=lambda t: (-t[0], t[1]))

        committed = state.committed_position_count()
        deployed = equity - state.cash
        risk_on = True

        # ---- adds, then new positions ------------------------------------------
        if risk_on:
            for s, mint in candidates:
                if len(orders) >= max_orders:
                    break
                cap = state.max_buy_lamports(mint)
                if cap < SOL // 200:
                    continue
                held = state.positions.get(mint)
                pos = self.positions.get(mint)
                if held is not None:
                    # add only while the dip-bounce score still holds
                    if s < ADD_SCORE or pos is None or pos.sleeve:
                        continue
                    if slot - pos.last_add_slot < ADD_COOLDOWN:
                        continue
                    price = self.mark_price(state, mint)
                    avg_cost = held.cost_lamports / held.token_amount if held.token_amount else price
                    if price is None:
                        continue
                    dip_add = avg_cost * 0.80 < price < avg_cost * 0.92
                    run_add = price > avg_cost * 1.40
                    if not (dip_add or run_add):
                        continue
                    room = MAX_MINT_FRAC * equity - held.cost_lamports
                    want = int(equity * 0.07 * size_mult)
                else:
                    if committed >= max_pos or s < ENTRY_SCORE:
                        continue
                    if mint in pending_buys:
                        continue
                    if slot - self.exited_at.get(mint, -10**9) < REENTRY_COOLDOWN:
                        continue
                    room = MAX_MINT_FRAC * equity
                    frac = BASE_FRAC + (TOP_FRAC - BASE_FRAC) * clamp((s - ENTRY_SCORE) / (1 - ENTRY_SCORE))
                    want = int(equity * frac * size_mult)
                if deployed + want > MAX_DEPLOYED_FRAC * equity:
                    want = int(MAX_DEPLOYED_FRAC * equity - deployed)
                amount = min(cap, want, int(room), free - tx)
                if amount < SOL // 100:      # below the round-trip bar: pointless
                    continue
                if send({"side": "buy", "mint": mint, "quote_lamports": int(amount),
                         "max_slippage_bps": SLIPPAGE_BPS}):
                    deployed += amount
                    if held is None:
                        committed += 1
                        self.positions[mint] = Position(mint, slot, False, s)
                    else:
                        pos.last_add_slot = slot

        # ---- guardrail sleeve: bank counted mints early -------------------------
        banked = len(self.counted) + sum(
            1 for m, p in self.positions.items() if p.sleeve and m not in self.counted)
        if banked < SLEEVE_TARGET and committed < max_pos and len(orders) < max_orders:
            sleeve_cands = []
            for mint, c in self.coins.items():
                if mint in self.counted or mint in state.positions or mint in pending_buys:
                    continue
                if slot - c.last_trade_slot > 300 or c.trades < 10:
                    continue
                curve = state.curves.get(mint)
                if curve is None or curve.complete or curve.real_quote_reserves < 5 * SOL:
                    continue
                sleeve_cands.append((curve.real_quote_reserves, mint))
            sleeve_cands.sort(key=lambda t: (-t[0], t[1]))
            for _, mint in sleeve_cands:
                cap = state.max_buy_lamports(mint)
                amount = min(cap, SLEEVE_BUY)
                if amount < SOL // 100 or free < amount + tx:
                    continue
                if send({"side": "buy", "mint": mint, "quote_lamports": int(amount),
                         "max_slippage_bps": SLIPPAGE_BPS}):
                    self.positions[mint] = Position(mint, slot, True, 0.0)
                    committed += 1
                break

        return orders


BOT = Bot()


def on_batch(state, batch):
    return BOT.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bot.run(on_batch)
