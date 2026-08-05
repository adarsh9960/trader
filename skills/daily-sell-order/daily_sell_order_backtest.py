"""
Killzone Sweep · Full-TP-Only Win Accounting · High WR target
=============================================================
Win  = exit_reason == "TP" only (full take profit)
Loss = SL, EOD_LOSS, or any other non-TP exit
NO trailing SL (trail would pollute win definition)

Usage:
  python daily_sell_order_backtest.py --days 90 --balance 50 --min-rr 2
  python daily_sell_order_backtest.py --days 180 --min-rr 2
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_PATH = os.path.join(HERE, "daily_sell_order.py")

POINT_VALUE_PER_LOT = 100.0
COMMISSION_PER_001 = 0.04
MIN_LOT = 0.01
TARGET_RISK_FRAC = 0.02
MICRO_MAX_RISK = 0.35
MAX_TRADES_DAY = 1
COOLDOWN_BARS = 12
MIN_RR_DEFAULT = 1.0

# Match skill filters
KZ_LONDON = (7, 12)   # broader London
KZ_NY = (12, 20)      # broader NY
SWEEP_MIN_ATR = 0.08
RECLAIM_ATR = 0.0     # close back at/through level is enough
SL_BUF_ATR = 0.10
SIDEWAYS_LOOKBACK = 36
SIDEWAYS_ER_MAX = 0.10  # only block extreme chop
SIDEWAYS_RANGE_ATR = 2.0


def load_skill():
    spec = importlib.util.spec_from_file_location("daily_sell_order", SKILL_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["daily_sell_order"] = mod
    spec.loader.exec_module(mod)
    return mod


def commission(lots: float) -> float:
    return round((lots / 0.01) * COMMISSION_PER_001, 4)


def pnl_gross(direction: str, entry: float, exit_px: float, lots: float) -> float:
    pts = (exit_px - entry) if direction == "BUY" else (entry - exit_px)
    return pts * lots * POINT_VALUE_PER_LOT


def calc_lots(balance: float, entry: float, sl: float) -> Optional[float]:
    dist = abs(entry - sl)
    if dist <= 0:
        return None
    risk = balance * TARGET_RISK_FRAC
    lots = max(MIN_LOT, min(1.0, round(risk / (dist * POINT_VALUE_PER_LOT), 2)))
    if dist * lots * POINT_VALUE_PER_LOT > balance * MICRO_MAX_RISK:
        return None
    return lots


@dataclass
class Trade:
    ticket: int
    time: Any
    direction: str
    entry: float
    sl: float
    tp: float
    lots: float
    confidence: float
    boundary: str = ""
    exit_price: float = 0.0
    exit_time: Any = None
    exit_reason: str = ""
    gross: float = 0.0
    commission: float = 0.0
    net: float = 0.0
    is_win_tp: bool = False  # True only if full TP


def fetch_mt5(days: int = 90):
    import MetaTrader5 as mt5
    if not mt5.initialize():
        raise RuntimeError(str(mt5.last_error()))
    sym = None
    for s in ("XAUUSD", "GOLD", "XAUUSDm", "XAUUSD.a"):
        if mt5.symbol_info(s):
            sym = s
            break
    if not sym:
        mt5.shutdown()
        raise RuntimeError("No gold")
    mt5.symbol_select(sym, True)
    now = datetime.now()
    start = now - timedelta(days=days + 20)
    end = now
    global POINT_VALUE_PER_LOT, MIN_LOT
    si = mt5.symbol_info(sym)
    if si and si.trade_tick_size and si.trade_tick_value:
        raw = float(si.trade_tick_value / si.trade_tick_size)
        if 80 <= raw <= 120:
            POINT_VALUE_PER_LOT = raw
        elif 8 <= raw <= 12:
            POINT_VALUE_PER_LOT = raw * 10
    if si:
        MIN_LOT = float(si.volume_min or 0.01)

    def pull(tf, fb):
        r = mt5.copy_rates_from_pos(sym, tf, 0, fb)
        if r is None or len(r) == 0:
            r = mt5.copy_rates_range(sym, tf, start, end)
        if r is None or len(r) == 0:
            return pd.DataFrame()
        d = pd.DataFrame(r)
        d["time"] = pd.to_datetime(d["time"], unit="s", utc=True)
        return d.set_index("time")

    df_m5 = pull(mt5.TIMEFRAME_M5, min(80000, max(20000, days * 400)))
    df_d1 = pull(mt5.TIMEFRAME_D1, 400)
    mt5.shutdown()
    return sym, df_d1, df_m5, POINT_VALUE_PER_LOT


def atr_at(df, i, period=14):
    sl = df.iloc[max(0, i - 40): i + 1]
    if len(sl) < 5:
        return 1.0
    h, l, c = sl["high"], sl["low"], sl["close"]
    tr = pd.concat([(h - l), (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    a = float(tr.ewm(span=period, adjust=False).mean().iloc[-1])
    return a if np.isfinite(a) and a > 0 else 0.5


def day_levels(df_d1, ts):
    as_of = pd.Timestamp(ts)
    if as_of.tzinfo is None:
        as_of = as_of.tz_localize("UTC")
    cutoff = pd.Timestamp(datetime.combine(as_of.date(), datetime.min.time()), tz="UTC")
    closed = df_d1[df_d1.index < cutoff]
    if len(closed) == 0:
        return None
    row = closed.iloc[-1]
    h, l = float(row["high"]), float(row["low"])
    if h <= l:
        return None
    return {"pdh": h, "pdl": l}


def in_kz(ts) -> bool:
    h = ts.hour
    return (KZ_LONDON[0] <= h < KZ_LONDON[1]) or (KZ_NY[0] <= h < KZ_NY[1])


def is_sideways(df, i, atr) -> bool:
    start = max(0, i - SIDEWAYS_LOOKBACK)
    w = df.iloc[start: i + 1]
    if len(w) < 20:
        return True
    hi, lo = float(w["high"].max()), float(w["low"].min())
    rng = hi - lo
    net = abs(float(w["close"].iloc[-1]) - float(w["close"].iloc[0]))
    path = float((w["high"] - w["low"]).sum())
    er = net / path if path > 1e-9 else 0
    if er < SIDEWAYS_ER_MAX:
        return True
    if atr > 0 and rng / atr < SIDEWAYS_RANGE_ATR:
        return True
    return False


def run_backtest(balance0=50.0, days=90, min_rr=2.0) -> Dict[str, Any]:
    print("=" * 64)
    print(f"KILLZONE SWEEP · FULL-TP-ONLY WINS · RR 1:{min_rr:.0f} · NO TRAIL")
    print("Win = FULL TP only | Loss = any SL (and non-TP exits)")
    print("=" * 64)
    load_skill()
    sym, df_d1, df_m5, pv = fetch_mt5(days)
    print(f"  {sym} D1={len(df_d1)} M5={len(df_m5)} PV=${pv:.0f}")
    if len(df_m5) < 200:
        raise RuntimeError("Not enough M5")

    end = df_m5.index[-1]
    start = end - timedelta(days=days)
    sim = df_m5[df_m5.index >= start].copy()
    print(f"Sim {days}d bars={len(sim)} bal=${balance0:.0f}")

    balance = float(balance0)
    peak_eq = balance
    max_dd_pct = max_dd_usd = 0.0
    open_t: List[Trade] = []
    closed: List[Trade] = []
    day_trades = 0
    current_day = None
    last_exit = -999
    ticket = 10000
    levels: Dict = {}
    full = df_m5
    idx_map = {ts: i for i, ts in enumerate(full.index)}

    def close_t(t: Trade, px, reason, ts, bi):
        nonlocal balance, last_exit
        g = pnl_gross(t.direction, t.entry, px, t.lots)
        c = commission(t.lots)
        t.exit_price = round(px, 2)
        t.exit_reason = reason
        t.exit_time = ts
        t.gross = round(g, 4)
        t.commission = c
        t.net = round(g - c, 4)
        t.is_win_tp = reason == "TP"
        balance += t.net
        closed.append(t)
        last_exit = bi

    for i_sim, (ts, bar) in enumerate(sim.iterrows()):
        day = ts.date()
        if current_day != day:
            current_day = day
            day_trades = 0
        high, low, op, cl = float(bar["high"]), float(bar["low"]), float(bar["open"]), float(bar["close"])
        price = cl

        floating = sum(pnl_gross(t.direction, t.entry, price, t.lots) for t in open_t)
        equity = balance + floating
        if equity > peak_eq:
            peak_eq = equity
        dd = max(0.0, peak_eq - equity)
        ddp = dd / peak_eq * 100 if peak_eq else 0
        if ddp > max_dd_pct:
            max_dd_pct, max_dd_usd = ddp, dd

        # manage: NO trail — SL or full TP only
        still = []
        for t in open_t:
            hit = False
            if t.direction == "BUY":
                if low <= t.sl:
                    close_t(t, t.sl, "SL", ts, i_sim)
                    hit = True
                elif high >= t.tp:
                    close_t(t, t.tp, "TP", ts, i_sim)
                    hit = True
            else:
                if high >= t.sl:
                    close_t(t, t.sl, "SL", ts, i_sim)
                    hit = True
                elif low <= t.tp:
                    close_t(t, t.tp, "TP", ts, i_sim)
                    hit = True
            if not hit:
                still.append(t)
        open_t = still

        if day_trades >= MAX_TRADES_DAY or open_t or i_sim - last_exit < COOLDOWN_BARS:
            continue
        if balance < balance0 * 0.15:
            continue
        if not in_kz(ts):
            continue

        if day not in levels:
            levels[day] = day_levels(df_d1, ts)
        lv = levels[day]
        if not lv:
            continue
        pdh, pdl = lv["pdh"], lv["pdl"]
        fi = idx_map.get(ts)
        if fi is None or fi < 30:
            continue
        atr = atr_at(full, fi)
        if is_sideways(full, fi, atr):
            continue

        min_pen = max(atr * SWEEP_MIN_ATR, 0.20)
        direction = None
        extreme = None
        boundary = None
        conf = 0.0

        # SELL: wick through PDH, close back below PDH, prefer bearish/rejection
        if high >= pdh + min_pen and cl <= pdh:
            rng = high - low
            if rng > 0:
                upper_r = (high - max(op, cl)) / rng
                body_r = abs(cl - op) / rng
                bearish = cl < op
                # require meaningful upper wick OR bearish close in lower 60%
                # A+: strong upper wick + bearish close required (high TP rate)
                if bearish and upper_r >= 0.40 and body_r >= 0.20:
                    direction, extreme, boundary = "SELL", high, "PDH"
                    conf = 85 + min(10, upper_r * 15)

        # BUY: wick through PDL, close back above PDL
        if direction is None and low <= pdl - min_pen and cl >= pdl:
            rng = high - low
            if rng > 0:
                lower_r = (min(op, cl) - low) / rng
                body_r = abs(cl - op) / rng
                bullish = cl > op
                if bullish and lower_r >= 0.40 and body_r >= 0.20:
                    direction, extreme, boundary = "BUY", low, "PDL"
                    conf = 85 + min(10, lower_r * 15)

        if not direction:
            continue

        entry = cl
        if direction == "SELL":
            sl = extreme + atr * SL_BUF_ATR
            risk = sl - entry
            if risk <= 0:
                continue
            tp = entry - min_rr * risk
            if (entry - pdl) / risk < min_rr * 0.9:
                continue
        else:
            sl = extreme - atr * SL_BUF_ATR
            risk = entry - sl
            if risk <= 0:
                continue
            tp = entry + min_rr * risk
            if (pdh - entry) / risk < min_rr * 0.9:
                continue

        lots = calc_lots(balance, entry, sl)
        if lots is None:
            continue

        ticket += 1
        t = Trade(
            ticket=ticket, time=ts, direction=direction,
            entry=round(entry, 2), sl=round(sl, 2), tp=round(tp, 2),
            lots=lots, confidence=min(96, conf), boundary=boundary or "",
        )
        open_t.append(t)
        day_trades += 1
        print(f"  [{ts}] {direction} {boundary} @ {entry:.2f} SL={sl:.2f} TP={tp:.2f} RR=1:{min_rr:.0f}")

    if open_t:
        fp = float(sim["close"].iloc[-1])
        ft = sim.index[-1]
        for t in list(open_t):
            # unfinished = loss if not TP (user rule)
            g = pnl_gross(t.direction, t.entry, fp, t.lots)
            close_t(t, fp, "EOD_LOSS" if g < 0 else "EOD", ft, len(sim) - 1)

    # TP-ONLY win accounting
    tp_wins = [t for t in closed if t.exit_reason == "TP"]
    losses = [t for t in closed if t.exit_reason != "TP"]  # SL, trail, eod all non-TP = loss for WR
    sl_hits = [t for t in closed if t.exit_reason == "SL"]
    eod = [t for t in closed if t.exit_reason in ("EOD", "EOD_LOSS")]

    n = len(closed)
    n_win = len(tp_wins)
    n_loss = len(losses)
    wr = 100 * n_win / max(1, n)  # pure full-TP rate

    total_profit = sum(t.net for t in tp_wins)  # only full TP profit counted as "win profit"
    # actual account PnL still uses all nets
    account_pnl = sum(t.net for t in closed)
    gross_loss_sl = abs(sum(t.net for t in losses if t.net < 0))
    gross_profit_tp = sum(t.net for t in tp_wins if t.net > 0)
    # any non-TP positive nets (shouldn't happen without trail) still in account_pnl

    max_cons_loss = cur = 0
    for t in closed:
        if t.exit_reason != "TP":
            cur += 1
            max_cons_loss = max(max_cons_loss, cur)
        else:
            cur = 0

    by_side: Dict[str, Dict] = {}
    for t in closed:
        by_side.setdefault(t.direction, {"n": 0, "tp": 0, "sl": 0, "pnl": 0.0})
        by_side[t.direction]["n"] += 1
        by_side[t.direction]["pnl"] += t.net
        if t.exit_reason == "TP":
            by_side[t.direction]["tp"] += 1
        if t.exit_reason == "SL":
            by_side[t.direction]["sl"] += 1

    result = {
        "mode": "FULL_TP_ONLY_WIN_ACCOUNTING",
        "win_definition": "WIN = full TP only; LOSS = SL / EOD / any non-TP",
        "trailing_sl": False,
        "min_rr": min_rr,
        "symbol": sym,
        "days": days,
        "period_start": str(sim.index[0]),
        "period_end": str(sim.index[-1]),
        "bars_m5": len(sim),
        "initial_balance": balance0,
        "final_balance": round(balance, 4),
        "account_pnl": round(account_pnl, 4),
        "account_pnl_pct": round(account_pnl / balance0 * 100, 2),
        "total_trades": n,
        "full_tp_wins": n_win,
        "losses_non_tp": n_loss,
        "win_rate_full_tp": round(wr, 1),
        "sl_count": len(sl_hits),
        "tp_count": n_win,
        "eod_count": len(eod),
        "trail_count": 0,
        "tp_profit": round(gross_profit_tp, 4),
        "sl_and_other_loss": round(gross_loss_sl, 4),
        "max_dd_pct": round(max_dd_pct, 2),
        "max_dd_usd": round(max_dd_usd, 4),
        "max_consecutive_losses": max_cons_loss,
        "profit_factor_account": round(
            (sum(t.net for t in closed if t.net > 0) / max(1e-9, abs(sum(t.net for t in closed if t.net < 0)))),
            2,
        ),
        "by_direction": {
            k: {
                "trades": v["n"],
                "full_tp": v["tp"],
                "sl": v["sl"],
                "tp_win_rate": round(100 * v["tp"] / max(1, v["n"]), 1),
                "pnl": round(v["pnl"], 2),
            }
            for k, v in by_side.items()
        },
        "winning_trades_full_tp": [
            {
                "ticket": t.ticket, "time": str(t.time), "direction": t.direction,
                "boundary": t.boundary, "entry": t.entry, "sl": t.sl, "tp": t.tp,
                "exit": t.exit_price, "net": t.net,
            }
            for t in tp_wins
        ],
        "losing_trades_sl_or_other": [
            {
                "ticket": t.ticket, "time": str(t.time), "direction": t.direction,
                "boundary": t.boundary, "entry": t.entry, "sl": t.sl, "tp": t.tp,
                "exit": t.exit_price, "reason": t.exit_reason, "net": t.net,
            }
            for t in losses
        ],
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    return result


def print_report(r: Dict) -> None:
    print()
    print("=" * 64)
    print("FULL-TP-ONLY WIN REPORT")
    print("=" * 64)
    print(f"Period: {r['period_start'][:19]} → {r['period_end'][:19]}")
    print(f"Rule:   {r['win_definition']}")
    print(f"Trail:  {r['trailing_sl']} | RR 1:{r['min_rr']:.0f}")
    print(f"Balance ${r['initial_balance']:.2f} → ${r['final_balance']:.2f}")
    print(f"Account PnL: ${r['account_pnl']:.2f} ({r['account_pnl_pct']}%)")
    print(f"Trades: {r['total_trades']}")
    print(f"FULL TP wins: {r['full_tp_wins']} | Non-TP losses: {r['losses_non_tp']}")
    print(f"*** WIN RATE (full TP only): {r['win_rate_full_tp']}% ***")
    print(f"SL hits: {r['sl_count']} | TP: {r['tp_count']} | EOD: {r['eod_count']} | Trail: 0")
    print(f"TP profit: ${r['tp_profit']:.2f} | SL/other loss: ${r['sl_and_other_loss']:.2f}")
    print(f"Max DD: {r['max_dd_pct']}% | Max cons. non-TP: {r['max_consecutive_losses']}")
    print(f"By side: {r['by_direction']}")
    print("-" * 64)
    print("FULL TP WINS:")
    for t in r["winning_trades_full_tp"]:
        print(f"  #{t['ticket']} {t['time'][:19]} {t['direction']} {t['boundary']} "
              f"{t['entry']}→{t['exit']} TP net=${t['net']:.2f}")
    print("LOSSES (SL or non-TP):")
    for t in r["losing_trades_sl_or_other"]:
        print(f"  #{t['ticket']} {t['time'][:19]} {t['direction']} {t['boundary']} "
              f"{t['entry']}→{t['exit']} {t['reason']} net=${t['net']:.2f}")
    print("=" * 64)


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--balance", type=float, default=50)
    p.add_argument("--days", type=int, default=90)
    p.add_argument("--min-rr", type=float, default=1.0)
    args = p.parse_args(argv)
    r = run_backtest(args.balance, args.days, args.min_rr)
    print_report(r)
    tag = f"rr{int(args.min_rr)}_tp_only"
    jp = os.path.join(HERE, f"daily_sell_order_backtest_{tag}.json")
    with open(jp, "w", encoding="utf-8") as f:
        json.dump(r, f, indent=2)
    print("Saved", jp)
    # also standard name
    with open(os.path.join(HERE, "daily_sell_order_backtest_rr7.json"), "w", encoding="utf-8") as f:
        json.dump(r, f, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
