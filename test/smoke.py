#!/usr/bin/env python3
"""Synthetic smoke test: diverging uptrend, then a trend break.

Feeds hello + 72 hourly batches through main.py as a subprocess, fills
orders at the next bar, and asserts protocol-valid replies, the weight
cap, bootstrap + rotation activity, and a clean exit.
"""
import json
import subprocess
import sys
from pathlib import Path

SYMS = ["FARTCOIN", "JITOSOL", "POPCAT", "RAY", "SOL", "WETH", "WIF"]
BASE = {"FARTCOIN": 1.0, "JITOSOL": 180.0, "POPCAT": 0.6, "RAY": 2.0,
        "SOL": 150.0, "WETH": 3000.0, "WIF": 1.5}
# Hourly drift per asset: memecoin leaders run, defensives grind, RAY lags.
DRIFT = {"FARTCOIN": 0.004, "JITOSOL": 0.0012, "POPCAT": 0.003,
         "RAY": -0.001, "SOL": 0.0018, "WETH": 0.0015, "WIF": 0.0025}


def price(sym, t):
    if t < 48:
        return BASE[sym] * (1.0 + DRIFT[sym]) ** t
    # Trend break: leaders give back 6% over the last day.
    peak = BASE[sym] * (1.0 + DRIFT[sym]) ** 48
    return peak * (1.0 - 0.06 * (t - 48) / 24 * (1 + abs(DRIFT[sym]) * 100))


def main():
    root = Path(__file__).resolve().parent.parent
    proc = subprocess.Popen([sys.executable, str(root / "main.py")],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            text=True)
    hello = {
        "type": "hello", "protocol": "agent-fun/bars-replay/v1", "seed": "11",
        "symbols": [{"symbol": s, "mint": "So11111111111111111111111111111111111111112",
                     "price_scale": 6, "qty_scale": 6} for s in SYMS],
        "capital": {"quote": "USDC", "quote_scale": 6,
                    "quote_units": "10000000000"},
        "bar_interval": "1h", "first_close_ms": 0,
        "caps": {"max_open_positions": 10, "max_orders_per_bar": 16,
                 "max_weight_bps": 2500, "shorts": False, "leverage": False},
        "fees": {"fee_bps": 10, "slippage_bps": 5,
                 "min_notional_quote_units": "1000000"},
        "latency_bars": 1,
    }
    proc.stdin.write(json.dumps(hello) + "\n")
    cash = 10_000_000_000
    positions = {}
    pending = []
    total_orders = buys = sells = 0
    for seq in range(72):
        fills = []
        for order in pending:
            sym = order["symbol"]
            px = price(sym, seq)
            if order["side"] == "buy":
                notional = int(order["notional_quote_units"])
                assert notional <= 0.25 * 10_000_000_000, "weight cap breached"
                fee = notional * 10 // 10000
                if notional + fee <= cash:
                    cash -= notional + fee
                    qty = int(notional / px)
                    old = positions.get(sym, [0, 0])
                    positions[sym] = [old[0] + qty, old[1] + notional]
                    fills.append({"client_id": order["client_id"],
                                  "symbol": sym, "side": "buy",
                                  "status": "filled"})
            else:
                qty = int(order["qty"])
                if sym in positions and qty <= positions[sym][0]:
                    proceeds = int(qty * px)
                    cash += proceeds - proceeds * 10 // 10000
                    positions[sym][0] -= qty
                    if positions[sym][0] == 0:
                        del positions[sym]
                    fills.append({"client_id": order["client_id"],
                                  "symbol": sym, "side": "sell",
                                  "status": "filled"})
        pending = []
        bars = []
        for sym in SYMS:
            c = price(sym, seq)
            o = price(sym, seq - 1) if seq else c
            hi, lo = max(o, c) * 1.003, min(o, c) * 0.997
            bars.append({"symbol": sym, "t": seq * 3600000,
                         "o": str(int(o * 1e6)), "h": str(int(hi * 1e6)),
                         "l": str(int(lo * 1e6)), "c": str(int(c * 1e6)),
                         "v": None, "o_depth": ["1000000000000"],
                         "c_depth": ["1000000000000"]})
        equity = cash + sum(int(q * price(s, seq))
                            for s, (q, _) in positions.items())
        batch = {"type": "batch", "seq": seq, "t": seq * 3600000,
                 "bars": bars, "fills": fills,
                 "account": {"cash_quote_units": str(cash),
                             "positions": [
                                 {"symbol": s, "qty": str(q),
                                  "cost_quote_units": str(cost)}
                                 for s, (q, cost) in positions.items()],
                             "equity_quote_units": str(equity)}}
        proc.stdin.write(json.dumps(batch) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        assert line, f"no reply at seq {seq}"
        reply = json.loads(line)
        assert reply["type"] == "reply" and reply["seq"] == seq, reply
        assert len(reply["orders"]) <= 16
        for order in reply["orders"]:
            assert order["symbol"] in SYMS
            assert not order["client_id"].startswith("_")
            assert 0 <= order["max_slippage_bps"] <= 10000
            if order["side"] == "buy":
                assert int(order["notional_quote_units"]) >= 1_000_000
                buys += 1
            else:
                assert int(order["qty"]) > 0
                sells += 1
            total_orders += 1
        pending = reply["orders"]
    proc.stdin.write(json.dumps({"type": "done", "seq": 72,
                                 "reason": "end_of_data",
                                 "account": {"cash_quote_units": str(cash),
                                             "positions": [],
                                             "equity_quote_units": str(cash)}}) + "\n")
    proc.stdin.close()
    assert proc.wait(timeout=10) == 0
    print(f"SMOKE OK orders={total_orders} buys={buys} sells={sells} "
          f"final_cash_usd={cash/1e6:.2f} open={list(positions)}")
    assert buys >= 3, "bootstrap/rotation never bought"
    assert total_orders >= 6


if __name__ == "__main__":
    main()
