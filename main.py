#!/usr/bin/env python3
"""Clean Trend Guard 72h — defensive momentum rotation for bars-replay/v1.

Beat buy-and-hold over one forward 72-hour window without heroics:

1. Exposure control. Invested weight follows market breadth (share of
   the 7 assets trending up): ~92% in a strong tape, mostly cash in a
   broken one — how a long-only bot beats buy-and-hold when it falls.
2. Concentration in persistence. Every 4 hours capital rotates into the
   top risk-adjusted momentum names (return per unit of hourly range),
   inverse-volatility weighted, each under the 25% weight cap.
   Buy-and-hold owns the losers all window; this does not.
3. Clean exits. Trend break, volatility-scaled trailing stop, profit
   lock; a 5pp deadband means the 10bps fee + 5bps slippage + pool
   impact are paid only for real rank changes, not noise.

Protocol (agent-fun/bars-replay/v1): NDJSON hello/batch/reply/done,
orders fill at the next bar's open. Deterministic, stdlib only.
"""
import json
import sys

DEFENSIVES = ("SOL", "WETH", "JITOSOL")
REBALANCE_EVERY = 4


def median(xs):
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2])


class TrendGuard:
    def __init__(self, hello):
        self.order = [s["symbol"] for s in hello["symbols"]]
        self.scale = {s["symbol"]: 10 ** int(s["price_scale"])
                      for s in hello["symbols"]}
        caps = hello.get("caps", {})
        self.weight_cap = min(0.22, caps.get("max_weight_bps", 2500) / 10000.0 - 0.03)
        self.order_cap = max(1, min(10, int(caps.get("max_orders_per_bar", 16))))
        self.min_notional = int(
            hello.get("fees", {}).get("min_notional_quote_units", "1000000"))
        self.warmup = int(hello.get("warmup_bars", 0) or 0)
        self.seen = 0
        self.close = {s: [] for s in self.order}
        self.range_pct = {s: [] for s in self.order}
        self.held_since = {}
        self.best_close = {}
        self.ref_close = {}
        self.no_reentry = {}
        self.fills = 0
        self.peak_equity = 0
        self.bootstrapped = False

    @staticmethod
    def ema(series, span):
        if not series:
            return 0.0
        k = 2.0 / (span + 1.0)
        acc = series[0]
        for v in series[1:]:
            acc += k * (v - acc)
        return acc

    def momentum(self, sym, bars):
        c = self.close[sym]
        if len(c) <= bars or c[-1 - bars] <= 0:
            return 0.0
        return c[-1] / c[-1 - bars] - 1.0

    def vol(self, sym):
        r = self.range_pct[sym][-12:]
        return max(sum(r) / len(r), 0.0015) if r else 0.01

    def trend_state(self, sym):
        """(risk-adjusted momentum score, trending_up)."""
        c = self.close[sym]
        if len(c) < 3:
            return 0.0, False
        v = self.vol(sym)
        m3 = self.momentum(sym, min(3, len(c) - 1))
        m6 = self.momentum(sym, min(6, len(c) - 1))
        m12 = self.momentum(sym, min(12, len(c) - 1))
        fast = self.ema(c[-24:], 5)
        slow = self.ema(c[-48:], 14)
        ema_gap = fast / slow - 1.0 if slow > 0 else 0.0
        hi = max(c[-25:])
        near_high = hi > 0 and (hi - c[-1]) / hi < 0.015
        score = (0.45 * m6 + 0.30 * m12 + 0.25 * m3) / v \
            + 2.0 * ema_gap / v + (0.35 if near_high else 0.0)
        return score, (fast > slow and m6 > -0.004)

    def target_exposure(self):
        ups, moms, counted = 0, [], 0
        for sym in self.order:
            if len(self.close[sym]) < 3:
                continue
            counted += 1
            ups += 1 if self.trend_state(sym)[1] else 0
            moms.append(self.momentum(sym, min(6, len(self.close[sym]) - 1)))
        if counted == 0:
            return 0.55
        frac_up, med_mom = ups / counted, median(moms)
        if frac_up >= 0.7 and med_mom > 0.002:
            return 0.92
        if frac_up >= 0.55:
            return 0.78
        if frac_up >= 0.4:
            return 0.55
        if frac_up >= 0.25:
            return 0.32
        return 0.12

    @staticmethod
    def buy(seq, sym, units):
        return {"side": "buy", "client_id": f"t{seq}-{sym}-b", "symbol": sym,
                "notional_quote_units": str(int(units)),
                "max_slippage_bps": 180}

    @staticmethod
    def sell(seq, sym, qty):
        return {"side": "sell", "client_id": f"t{seq}-{sym}-s", "symbol": sym,
                "qty": str(qty), "max_slippage_bps": 300}

    def decide(self, msg):
        seq = int(msg["seq"])
        self.seen += 1
        for bar in msg.get("bars", []):
            sym = bar["symbol"]
            if sym not in self.close:
                continue
            sc = self.scale[sym]
            c = int(bar["c"]) / sc
            self.close[sym].append(c)
            if c > 0:
                self.range_pct[sym].append((int(bar["h"]) - int(bar["l"])) / sc / c)
        self.fills += sum(1 for f in msg.get("fills", [])
                          if f.get("status") == "filled")
        acct = msg.get("account", {})
        equity = int(acct.get("equity_quote_units", "0"))
        cash = int(acct.get("cash_quote_units", "0"))
        pos = {p["symbol"]: p for p in acct.get("positions", [])
               if int(p["qty"]) > 0}
        self.peak_equity = max(self.peak_equity, equity)
        for sym in pos:
            if sym not in self.held_since:
                self.held_since[sym] = seq
                self.ref_close[sym] = self.close[sym][-1] if self.close[sym] else 0.0
                self.best_close[sym] = self.ref_close[sym]
            elif self.close[sym]:
                self.best_close[sym] = max(self.best_close[sym],
                                           self.close[sym][-1])
        for sym in list(self.held_since):
            if sym not in pos:
                del self.held_since[sym]
                self.best_close.pop(sym, None)
                self.ref_close.pop(sym, None)

        orders = []
        if equity <= 0 or self.seen <= self.warmup:
            return {"type": "reply", "seq": seq, "orders": orders}
        drawdown = 1.0 - equity / self.peak_equity if self.peak_equity else 0.0

        # ---- exits every hour: the risk control ----
        exiting = set()
        for sym, p in pos.items():
            c = self.close[sym]
            if not c:
                continue
            ref = self.ref_close.get(sym) or c[-1]
            pnl = c[-1] / ref - 1.0 if ref > 0 else 0.0
            v = self.vol(sym)
            up = self.trend_state(sym)[1]
            m6 = self.momentum(sym, min(6, len(c) - 1))
            from_best = c[-1] / self.best_close[sym] - 1.0 \
                if self.best_close.get(sym) else 0.0
            trail = -max(0.022, min(0.065, 2.6 * v))
            hard = -max(0.035, min(0.09, 3.4 * v))
            if ((not up and m6 < -0.006) or pnl <= hard
                    or (pnl > 0.015 and from_best <= trail)
                    or (pnl >= 0.10 and m6 < 0.004)
                    or drawdown >= 0.15) and len(orders) < self.order_cap:
                orders.append(self.sell(seq, sym, p["qty"]))
                exiting.add(sym)
                self.no_reentry[sym] = seq + 4
        held = set(pos) - exiting

        # ---- bootstrap: small defensive base while indicators warm up ----
        if not self.bootstrapped and seq >= 1 and not pos:
            self.bootstrapped = True
            spendable = cash
            for sym in DEFENSIVES:
                if sym not in self.close or len(orders) >= self.order_cap:
                    continue
                units = min(int(equity * 0.13), int(spendable * 0.98))
                if units >= max(self.min_notional, equity * 0.04):
                    orders.append(self.buy(seq, sym, units))
                    spendable -= units
                    held.add(sym)
            return {"type": "reply", "seq": seq, "orders": orders}

        # ---- rotation review every 4h, or whenever nearly flat ----
        review = (seq % REBALANCE_EVERY == 0) or len(held) <= 1
        if review and len(self.close[self.order[0]]) >= 4:
            exposure = self.target_exposure()
            if drawdown >= 0.08:
                exposure *= 0.6
            scored = []
            for sym in self.order:
                if sym not in held and seq < self.no_reentry.get(sym, -1):
                    continue
                score, up = self.trend_state(sym)
                scored.append((score, sym, up))
            scored.sort(reverse=True)
            picks = []
            for score, sym, up in scored:
                if len(picks) >= 4:
                    break
                if up and score > 0:
                    picks.append(sym)
                elif exposure <= 0.32 and sym in DEFENSIVES and score > -0.5:
                    picks.append(sym)
            if picks:
                inv = {s: 1.0 / self.vol(s) for s in picks}
                total_inv = sum(inv.values())
                spendable = cash
                cur_w = {s: int(p["cost_quote_units"]) / equity
                         for s, p in pos.items() if s not in exiting}
                for sym in picks:
                    target_w = min(self.weight_cap,
                                   exposure * inv[sym] / total_inv)
                    gap = target_w - cur_w.get(sym, 0.0)
                    if gap < 0.05 or len(orders) >= self.order_cap:
                        continue  # 5pp deadband: fee control
                    units = min(int(equity * gap), int(spendable * 0.98))
                    if units >= max(self.min_notional, equity * 0.04):
                        orders.append(self.buy(seq, sym, units))
                        spendable -= units
                        held.add(sym)
                for sym in list(held):
                    if sym in picks or sym not in pos:
                        continue
                    if not self.trend_state(sym)[1] \
                            and len(orders) < self.order_cap:
                        orders.append(self.sell(seq, sym, pos[sym]["qty"]))
                        self.no_reentry[sym] = seq + 4
                        held.discard(sym)

        # ---- minimum-activity guard (>= 8 trades guardrail) ----
        # Only when remaining hours <= 6 per missing trade; rotates the
        # weakest held name into the strongest non-held name.
        missing = 8 - (self.fills + len(orders))
        if seq >= 24 and seq % 3 == 0 and missing > 0 and not orders \
                and (72 - seq) <= 6 * missing:
            ranked = sorted(((self.trend_state(s)[0], s) for s in self.order
                             if s not in held), reverse=True)
            if held and ranked:
                weakest = min(held, key=lambda s: self.trend_state(s)[0])
                if weakest in pos:
                    orders.append(self.sell(seq, weakest, pos[weakest]["qty"]))
                    self.no_reentry[weakest] = seq + 4
            if ranked:
                units = min(int(equity * 0.12), int(cash * 0.98))
                if units >= max(self.min_notional, equity * 0.04):
                    orders.append(self.buy(seq, ranked[0][1], units))

        return {"type": "reply", "seq": seq,
                "orders": orders[: self.order_cap]}


def main():
    bot = None
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        if msg.get("type") == "hello":
            bot = TrendGuard(msg)
        elif msg.get("type") == "batch" and bot is not None:
            sys.stdout.write(json.dumps(bot.decide(msg),
                                        separators=(",", ":")) + "\n")
            sys.stdout.flush()
        elif msg.get("type") == "done":
            break


if __name__ == "__main__":
    main()
