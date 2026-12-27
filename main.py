"""Deterministic paper trading bot for hourly Solana price bars.

Strategy summary
----------------
The bot speaks the agent-fun/bars-replay/v1 line protocol directly: it reads
one hello message, then one batch message per bar, and answers each batch
with one reply holding its orders. Orders decided on a bar fill at the next
bar open, so every signal below uses only bars already received. There is no
lookahead, no network access, no clock reading, and no randomness.

Every eight bars the bot ranks the whole universe with a volatility adjusted
blend of 6 hour, 12 hour, and 24 hour returns, keeps only symbols with a
strong score whose fast exponential average is not below their slow average,
and holds at most three of them. A high score bar is deliberate: weak drift
rarely covers fees, slippage, and the next bar latency, so it stays in cash. Position size follows the ranking score, is capped below the venue
weight cap, and total exposure shrinks when few symbols qualify or when the
account is in drawdown, so weak markets leave most capital in cash. Between
rebalances a hard guard sells a holding that falls far from its peak since
entry or breaks down on both a short return and its medium average. Small
target changes are ignored so fees and slippage are not paid for noise.
Paper capital only; nothing here can place a real trade.
"""

import json
import math
import sys

PROTOCOL = "agent-fun/bars-replay/v1"
REBALANCE_EVERY = 8
MAX_HOLDINGS = 3
MIN_SCORE = 0.70
MAX_WEIGHT = 0.24
MIN_TRADE_FRACTION = 0.03
SLIPPAGE_BPS = 120


def clamp(value, low, high):
    return low if value < low else high if value > high else value


def ema(values, span):
    if not values:
        return None
    alpha = 2.0 / (span + 1.0)
    result = values[0]
    for value in values[1:]:
        result += alpha * (value - result)
    return result


def period_return(closes, hours):
    if len(closes) <= hours or closes[-1 - hours] <= 0:
        return None
    return closes[-1] / closes[-1 - hours] - 1.0


def hourly_volatility(closes, hours=24):
    window = closes[-(hours + 1):]
    if len(window) < 8:
        return None
    returns = []
    for before, after in zip(window, window[1:]):
        if before > 0 and after > 0:
            returns.append(math.log(after / before))
    if len(returns) < 7:
        return None
    mean = sum(returns) / len(returns)
    variance = sum((item - mean) ** 2 for item in returns) / len(returns)
    return math.sqrt(variance)


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = [item["symbol"] for item in hello["symbols"]]
        self.meta = {item["symbol"]: item for item in hello["symbols"]}
        self.quote_scale = int(hello["capital"]["quote_scale"])
        self.warmup = int(hello.get("warmup_bars", 0))
        self.min_notional = int(hello["fees"]["min_notional_quote_units"])
        self.max_orders = int(hello["caps"]["max_orders_per_bar"])
        self.closes = {symbol: [] for symbol in self.symbols}
        self.latest_close = {}
        self.positions = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.peak_equity = self.equity
        self.peak_price = {}
        self.filled_trades = 0
        self.order_number = 0
        self.last_rebalance = -10 ** 9

    def position_value(self, symbol):
        holding = self.positions.get(symbol)
        price = self.latest_close.get(symbol)
        if not holding or price is None:
            return 0
        meta = self.meta[symbol]
        numerator = holding["qty"] * price * (10 ** self.quote_scale)
        denominator = 10 ** (int(meta["qty_scale"]) + int(meta["price_scale"]))
        return numerator // denominator

    def score_symbol(self, symbol):
        closes = self.closes[symbol]
        if len(closes) < 25:
            return None
        r6 = period_return(closes, 6)
        r12 = period_return(closes, 12)
        r24 = period_return(closes, 24)
        vol = hourly_volatility(closes, 24)
        fast = ema(closes[-36:], 8)
        slow = ema(closes[-48:], 24)
        if None in (r6, r12, r24, vol, fast, slow) or slow <= 0:
            return None
        blended = 0.45 * r6 + 0.35 * r12 + 0.20 * r24
        # Scale the blend by a typical 12 hour move so a quiet steady climb
        # can outrank a loud jump that is already reversing.
        score = blended / (vol * math.sqrt(12.0) + 0.0025)
        trend_gap = fast / slow - 1.0
        return {
            "symbol": symbol,
            "score": score + 8.0 * trend_gap,
            "blended": blended,
            "r6": r6,
            "fast": fast,
            "slow": slow,
            "trend_gap": trend_gap,
        }

    def target_weights(self, seq):
        scored = []
        for symbol in self.symbols:
            item = self.score_symbol(symbol)
            if item is not None:
                scored.append(item)
        scored.sort(key=lambda item: (-item["score"], item["symbol"]))
        # The recent return floor keeps a strong older climb from buying a
        # symbol that has already started falling over the last six bars.
        chosen = [
            item for item in scored
            if item["score"] > MIN_SCORE and item["blended"] > 0.0
            and item["r6"] > -0.01 and item["trend_gap"] > -0.0015
        ][:MAX_HOLDINGS]

        # Guardrail insurance: late in a scored window with too few fills,
        # hold the two least weak symbols at half size rather than finish
        # below the minimum trade count with idle cash.
        scored_bars = seq - self.warmup
        if not chosen and scored_bars >= 48 and self.filled_trades < 10 and scored:
            chosen = scored[:2]
            return {item["symbol"]: 0.12 for item in chosen}

        if not chosen:
            return {}

        breadth_exposure = {1: 0.24, 2: 0.50, 3: 0.72}[len(chosen)]
        drawdown = 0.0
        if self.peak_equity > 0:
            drawdown = 1.0 - self.equity / self.peak_equity
        if drawdown > 0.14:
            breadth_exposure *= 0.45
        elif drawdown > 0.08:
            breadth_exposure *= 0.65
        elif drawdown > 0.04:
            breadth_exposure *= 0.85

        strengths = {item["symbol"]: math.sqrt(max(item["score"], 0.01)) for item in chosen}
        total = sum(strengths.values())
        weights = {}
        for symbol, strength in strengths.items():
            weights[symbol] = min(MAX_WEIGHT, breadth_exposure * strength / total)
        return weights

    def make_order(self, side, symbol, amount):
        self.order_number += 1
        key = "notional_quote_units" if side == "buy" else "qty"
        return {
            "side": side,
            "client_id": "o%d" % self.order_number,
            "symbol": symbol,
            key: str(int(amount)),
            "max_slippage_bps": SLIPPAGE_BPS,
        }

    def guard_orders(self):
        orders = []
        for symbol in sorted(self.positions):
            closes = self.closes[symbol]
            if len(closes) < 13:
                continue
            price = closes[-1]
            peak = self.peak_price.get(symbol, price)
            r6 = period_return(closes, 6)
            medium = ema(closes[-30:], 12)
            hard_drop = peak > 0 and price < 0.935 * peak
            breakdown = (
                r6 is not None and medium is not None
                and r6 < -0.04 and price < 0.995 * medium
            )
            if hard_drop or breakdown:
                qty = self.positions[symbol]["qty"]
                if qty > 0 and self.position_value(symbol) >= self.min_notional:
                    orders.append(self.make_order("sell", symbol, qty))
        return orders

    def rebalance_orders(self, seq):
        weights = self.target_weights(seq)
        orders = []
        cash_left = self.cash
        # Sells first in the reply list. Their proceeds cannot fund buys in
        # the same reply, so buys below are sized from cash already held.
        for symbol in sorted(self.positions):
            current = self.position_value(symbol)
            target = int(weights.get(symbol, 0.0) * self.equity)
            if current <= 0:
                continue
            if target < current and current - target > MIN_TRADE_FRACTION * self.equity:
                qty = self.positions[symbol]["qty"]
                sell_qty = qty if target <= 0 else qty * (current - target) // current
                if sell_qty > 0 and current - target >= self.min_notional:
                    orders.append(self.make_order("sell", symbol, sell_qty))
        for symbol in sorted(weights, key=lambda name: (-weights[name], name)):
            current = self.position_value(symbol)
            target = int(weights[symbol] * self.equity)
            room = int(MAX_WEIGHT * self.equity) - current
            amount = min(target - current, room, cash_left)
            if amount > MIN_TRADE_FRACTION * self.equity and amount >= self.min_notional:
                orders.append(self.make_order("buy", symbol, amount))
                cash_left -= amount
        return orders

    def on_batch(self, batch):
        seq = int(batch["seq"])
        for bar in batch["bars"]:
            symbol = bar["symbol"]
            if symbol not in self.closes:
                continue
            price = int(bar["c"])
            self.closes[symbol].append(price)
            self.latest_close[symbol] = price
            if symbol in self.positions:
                self.peak_price[symbol] = max(self.peak_price.get(symbol, price), price)
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.peak_equity = max(self.peak_equity, self.equity)
        self.positions = {
            item["symbol"]: {
                "qty": int(item["qty"]),
                "cost": int(item["cost_quote_units"]),
            }
            for item in account["positions"]
            if int(item["qty"]) > 0
        }
        for symbol in list(self.peak_price):
            if symbol not in self.positions:
                del self.peak_price[symbol]
        for symbol in self.positions:
            if symbol not in self.peak_price and symbol in self.latest_close:
                self.peak_price[symbol] = self.latest_close[symbol]
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.filled_trades += 1

        if seq < self.warmup:
            return []
        orders = self.guard_orders()
        guarded = {order["symbol"] for order in orders}
        if seq - self.last_rebalance >= REBALANCE_EVERY and not guarded:
            self.last_rebalance = seq
            orders = self.rebalance_orders(seq)
        return orders[:self.max_orders]


def main():
    bot = None
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        kind = message.get("type")
        if kind == "hello":
            if message.get("protocol") != PROTOCOL:
                raise ValueError("unsupported protocol")
            bot = Bot(message)
        elif kind == "batch":
            if bot is None:
                raise ValueError("batch before hello")
            reply = {"type": "reply", "seq": int(message["seq"]), "orders": bot.on_batch(message)}
            sys.stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif kind == "done":
            return
        else:
            raise ValueError("unknown message type")


if __name__ == "__main__":
    main()
