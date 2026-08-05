"""
Guardeer SMC Liquidity A+ · 30-Day Backtest
============================================
Skill: smc_liquidity_m1_entry (A+)

  Levels: H1 + H4 BSL/SSL
  Sweep:  H1 of those levels
  Entry:  only after STRUCTURE_BREAK or ORDER_BLOCK on M5
  Cap:    1 trade per day · conf ≥ 78
  Trail:  SL + TP runner

Gold P&L: 0.01 lot × $1 move = $1  →  POINT_VALUE = $100 / lot / $1

Usage:
  python smc_liquidity_m1_30d_backtest.py
  python smc_liquidity_m1_30d_backtest.py --balance 50 --days 30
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
SKILL_PATH = os.path.join(HERE, "smc_liquidity_m1_entry.py")
VIDEO = "https://www.youtube.com/watch?v=0zmD8iYhvpc"
VIDEO_L5 = "https://www.youtube.com/watch?v=zCj2SWbpmOk"

POINT_VALUE_PER_LOT = 100.0
COMMISSION_PER_001 = 0.04
MIN_LOT = 0.01
TARGET_RISK_FRAC = 0.02
MAX_RISK_FRAC = 0.08
MICRO_MAX_RISK = 0.35
MAX_OPEN = 1
MAX_TRADES_DAY = 1            # A+: one trade / day only
COOLDOWN_BARS = 6             # M5 bars after exit
EVAL_STEP = 3                 # every 3rd M5 bar (~15m)
MIN_CONF = 78.0               # A+ floor

TRAIL_SL_ENABLE = True
TRAIL_SL_ACTIVATE_R = 1.2
TRAIL_SL_BE_LOCK_R = 0.30
TRAIL_SL_DIST_R = 1.1
TRAIL_SL_TIGHT_AT_R = 2.0
TRAIL_SL_TIGHT_DIST_R = 0.75
TRAIL_SL_TIGHT2_AT_R = 2.8
TRAIL_SL_TIGHT2_DIST_R = 0.55

TRAIL_TP_ENABLE = True
TRAIL_TP_ACTIVATE_R = 1.8
TRAIL_TP_EXTEND = True


def load_skill():
    spec = importlib.util.spec_from_file_location("smc_liq_m1", SKILL_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["smc_liq_m1"] = mod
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
    lots = risk / (dist * POINT_VALUE_PER_LOT)
    lots = max(MIN_LOT, min(1.0, round(lots, 2)))
    actual = dist * lots * POINT_VALUE_PER_LOT
    if actual > balance * MICRO_MAX_RISK:
        return None
    if actual > balance * MAX_RISK_FRAC and lots > MIN_LOT:
        lots = max(MIN_LOT, round((balance * TARGET_RISK_FRAC) / (dist * POINT_VALUE_PER_LOT), 2))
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
    entry_model: str = ""
    liquidity_side: str = ""
    h4_bias: str = ""
    exit_price: float = 0.0
    exit_time: Any = None
    exit_reason: str = ""
    gross: float = 0.0
    commission: float = 0.0
    net: float = 0.0
    initial_sl: float = 0.0
    initial_tp: float = 0.0
    risk_points: float = 0.0
    peak: float = 0.0
    trail_sl_active: bool = False
    trail_tp_active: bool = False
    runner: bool = False


def fetch_mt5(days: int = 30):
    import MetaTrader5 as mt5
    if not mt5.initialize():
        raise RuntimeError(f"MT5 init failed: {mt5.last_error()}")
    sym = None
    for s in ("XAUUSD", "GOLD", "XAUUSDm", "XAUUSD.a"):
        if mt5.symbol_info(s):
            sym = s
            break
    if not sym:
        mt5.shutdown()
        raise RuntimeError("No gold symbol")
    mt5.symbol_select(sym, True)
    now = datetime.now()
    start = now - timedelta(days=days + 14)
    end = now

    def pull(tf, st, en, fallback_bars=30000):
        rates = mt5.copy_rates_range(sym, tf, st, en)
        if rates is None or len(rates) == 0:
            rates = mt5.copy_rates_from_pos(sym, tf, 0, fallback_bars)
        if rates is None or len(rates) == 0:
            return pd.DataFrame()
        d = pd.DataFrame(rates)
        d["time"] = pd.to_datetime(d["time"], unit="s", utc=True)
        return d.set_index("time")

    global POINT_VALUE_PER_LOT, MIN_LOT
    si = mt5.symbol_info(sym)
    if si and si.trade_tick_size and si.trade_tick_value:
        raw = float(si.trade_tick_value / si.trade_tick_size)
        if 80 <= raw <= 120:
            POINT_VALUE_PER_LOT = raw
        elif 8 <= raw <= 12:
            POINT_VALUE_PER_LOT = raw * 10.0
        else:
            POINT_VALUE_PER_LOT = 100.0
    if si:
        MIN_LOT = float(si.volume_min or 0.01)

    df_h4 = pull(mt5.TIMEFRAME_H4, start, end, 2000)
    df_h1 = pull(mt5.TIMEFRAME_H1, start, end, 5000)
    df_m5 = pull(mt5.TIMEFRAME_M5, start, end, 30000)
    mt5.shutdown()
    return sym, df_h4, df_h1, df_m5, POINT_VALUE_PER_LOT


def slice_to(df: pd.DataFrame, ts, n: int) -> pd.DataFrame:
    if df is None or len(df) == 0:
        return pd.DataFrame()
    return df[df.index <= ts].tail(n)


def trail_sl_dist_r(mfe_r: float) -> float:
    if mfe_r >= TRAIL_SL_TIGHT2_AT_R:
        return TRAIL_SL_TIGHT2_DIST_R
    if mfe_r >= TRAIL_SL_TIGHT_AT_R:
        return TRAIL_SL_TIGHT_DIST_R
    return TRAIL_SL_DIST_R


def update_trailing(t: Trade, high: float, low: float) -> None:
    R = float(t.risk_points or 0.0)
    if R <= 1e-12:
        return

    if t.direction == "BUY":
        t.peak = max(float(t.peak or t.entry), high)
        mfe_r = (t.peak - t.entry) / R
    else:
        if not t.peak or t.peak <= 0:
            t.peak = t.entry
        t.peak = min(float(t.peak), low)
        mfe_r = (t.entry - t.peak) / R

    if TRAIL_TP_ENABLE and not t.runner:
        hit_tp_zone = False
        if t.direction == "BUY" and high >= t.initial_tp:
            hit_tp_zone = True
        if t.direction == "SELL" and low <= t.initial_tp:
            hit_tp_zone = True
        if mfe_r >= TRAIL_TP_ACTIVATE_R or hit_tp_zone:
            t.runner = True
            t.trail_tp_active = True
            if TRAIL_SL_ENABLE:
                t.trail_sl_active = True

    if TRAIL_TP_ENABLE and TRAIL_TP_EXTEND and not t.runner and mfe_r >= 1.0:
        if t.direction == "BUY":
            ext = t.peak + 0.3 * R
            if ext > t.tp:
                t.tp = ext
        else:
            ext = t.peak - 0.3 * R
            if ext < t.tp:
                t.tp = ext

    if not TRAIL_SL_ENABLE:
        return
    if mfe_r < TRAIL_SL_ACTIVATE_R and not t.runner:
        return

    t.trail_sl_active = True
    dist = trail_sl_dist_r(mfe_r) * R
    if t.runner:
        dist = min(dist, TRAIL_SL_TIGHT_DIST_R * R)

    if t.direction == "BUY":
        floor = t.entry + TRAIL_SL_BE_LOCK_R * R
        if t.runner:
            floor = max(floor, t.entry + 0.8 * R)
        new_sl = max(t.peak - dist, floor)
        if new_sl > t.sl:
            t.sl = round(new_sl, 5)
    else:
        ceiling = t.entry - TRAIL_SL_BE_LOCK_R * R
        if t.runner:
            ceiling = min(ceiling, t.entry - 0.8 * R)
        new_sl = min(t.peak + dist, ceiling)
        if new_sl < t.sl:
            t.sl = round(new_sl, 5)


def signal_from_setup(setup) -> Optional[Dict[str, Any]]:
    if setup is None:
        return None
    d = setup.decision if hasattr(setup, "decision") else None
    if d not in ("BUY", "SELL"):
        return None
    if getattr(setup, "valid", True) is False:
        return None
    entry = float(setup.entry)
    sl = float(setup.stop_loss)
    tp = float(setup.take_profit_1)
    conf = float(getattr(setup, "confidence", 50))
    if entry <= 0 or sl <= 0 or tp <= 0:
        return None
    if d == "BUY" and not (sl < entry < tp):
        return None
    if d == "SELL" and not (tp < entry < sl):
        return None
    risk = abs(entry - sl)
    if risk <= 0:
        return None
    if d == "BUY" and (tp - entry) / risk < 2.0:
        tp = entry + 2.0 * risk
    if d == "SELL" and (entry - tp) / risk < 2.0:
        tp = entry - 2.0 * risk
    return {
        "direction": d,
        "entry": entry,
        "sl": sl,
        "tp": tp,
        "confidence": conf,
        "entry_model": getattr(setup, "entry_model", "") or "",
        "liquidity_side": getattr(setup, "liquidity_side", "") or "",
        "h4_bias": getattr(setup, "h4_bias", "") or "",
        "reasoning": getattr(setup, "reasoning", "") or "",
    }


def run_backtest(balance0: float = 50.0, days: int = 30) -> Dict[str, Any]:
    print("=" * 64)
    print("GUARDEER HTF A+ · L5+L11 TRUE ICT · 30D BACKTEST")
    print(f"L11: {VIDEO}")
    print(f"L5:  {VIDEO_L5}")
    print("FRACTAL+BIAS+STRUCTURE+LIQUIDITY | SB/OB | 1/day | conf≥78")
    print("Trail SL + Trail TP (runner) · Gold $1/0.01lot per $1 move")
    print("=" * 64)

    mod = load_skill()
    print("Skill loaded: smc_liquidity_m1_entry (L5+L11 A+)")

    print("Fetching MT5 XAUUSD H4 + H1 + M5...")
    sym, df_h4, df_h1, df_m5, pv = fetch_mt5(days)
    print(f"  Symbol={sym} H4={len(df_h4)} H1={len(df_h1)} M5={len(df_m5)} PV=${pv:.2f}/lot/$1")

    if len(df_h1) < 80 or len(df_m5) < 200:
        raise RuntimeError("Not enough H1/M5 history")
    if len(df_h4) < 30:
        print("  WARNING: thin H4 history")

    end = df_m5.index[-1]
    start = end - timedelta(days=days)
    sim = df_m5[df_m5.index >= start].copy()
    print(f"Simulating {days}d | M5 bars={len(sim)} | start bal ${balance0:.2f}")

    balance = float(balance0)
    peak_eq = balance
    max_dd_pct = 0.0
    max_dd_usd = 0.0
    open_trades: List[Trade] = []
    closed: List[Trade] = []
    equity_curve = []
    day_trades = 0
    current_day = None
    last_exit_i = -999
    ticket = 3000
    signals = 0
    errors = 0
    holds_logged = 0

    def close_trade(t: Trade, exit_px: float, reason: str, ts, bar_i: int):
        nonlocal balance, last_exit_i
        g = pnl_gross(t.direction, t.entry, exit_px, t.lots)
        c = commission(t.lots)
        t.exit_price = round(exit_px, 2)
        t.exit_reason = reason
        t.exit_time = ts
        t.gross = round(g, 4)
        t.commission = c
        t.net = round(g - c, 4)
        balance += t.net
        closed.append(t)
        last_exit_i = bar_i

    for i, (ts, bar) in enumerate(sim.iterrows()):
        day = ts.date()
        if current_day != day:
            current_day = day
            day_trades = 0

        price = float(bar["close"])
        high = float(bar["high"])
        low = float(bar["low"])

        floating = sum(pnl_gross(t.direction, t.entry, price, t.lots) for t in open_trades)
        equity = balance + floating
        if equity > peak_eq:
            peak_eq = equity
        dd = max(0.0, peak_eq - equity)
        ddp = (dd / peak_eq * 100) if peak_eq else 0
        if ddp > max_dd_pct:
            max_dd_pct, max_dd_usd = ddp, dd
        if i % 12 == 0:
            equity_curve.append({
                "time": str(ts),
                "equity": round(equity, 4),
                "balance": round(balance, 4),
            })

        still: List[Trade] = []
        for t in open_trades:
            update_trailing(t, high, low)
            hit = False
            if t.direction == "BUY":
                if not t.runner and high >= t.tp:
                    if TRAIL_TP_ENABLE:
                        t.runner = True
                        t.trail_tp_active = True
                        t.trail_sl_active = True
                        R = t.risk_points
                        t.sl = max(t.sl, t.entry + 0.9 * R)
                        t.peak = max(t.peak, high)
                    else:
                        close_trade(t, t.tp, "TP", ts, i)
                        hit = True
                if not hit and low <= t.sl:
                    reason = "TRAIL" if t.trail_sl_active and t.sl >= t.entry else "SL"
                    if t.runner and t.sl >= t.entry:
                        reason = "TRAIL_TP"
                    close_trade(t, t.sl, reason, ts, i)
                    hit = True
            else:
                if not t.runner and low <= t.tp:
                    if TRAIL_TP_ENABLE:
                        t.runner = True
                        t.trail_tp_active = True
                        t.trail_sl_active = True
                        R = t.risk_points
                        t.sl = min(t.sl, t.entry - 0.9 * R)
                        t.peak = min(t.peak, low)
                    else:
                        close_trade(t, t.tp, "TP", ts, i)
                        hit = True
                if not hit and high >= t.sl:
                    reason = "TRAIL" if t.trail_sl_active and t.sl <= t.entry else "SL"
                    if t.runner and t.sl <= t.entry:
                        reason = "TRAIL_TP"
                    close_trade(t, t.sl, reason, ts, i)
                    hit = True
            if not hit:
                still.append(t)
        open_trades = still

        # A+: max 1 trade per day
        if day_trades >= MAX_TRADES_DAY:
            continue
        if len(open_trades) >= MAX_OPEN:
            continue
        if i - last_exit_i < COOLDOWN_BARS:
            continue
        if i % EVAL_STEP != 0:
            continue
        if balance <= balance0 * 0.15:
            continue

        h1w = slice_to(df_h1, ts, 200)
        h4w = slice_to(df_h4, ts, 120)
        m5w = slice_to(df_m5, ts, 400)
        if len(h1w) < 50 or len(m5w) < 40:
            continue

        try:
            setup = mod.run_setup(
                h1w,
                h4w if len(h4w) >= 20 else None,
                m5w,
                trades_taken_today=day_trades,
            )
            sig = signal_from_setup(setup)
        except Exception:
            errors += 1
            continue

        if not sig:
            continue
        if sig["confidence"] < MIN_CONF:
            holds_logged += 1
            continue
        signals += 1

        entry = price
        delta = entry - sig["entry"]
        sl = sig["sl"] + delta
        tp = sig["tp"] + delta
        if sig["direction"] == "BUY" and sl >= entry:
            continue
        if sig["direction"] == "SELL" and sl <= entry:
            continue

        lots = calc_lots(balance, entry, sl)
        if lots is None:
            continue

        risk = abs(entry - sl)
        ticket += 1
        t = Trade(
            ticket=ticket,
            time=ts,
            direction=sig["direction"],
            entry=round(entry, 2),
            sl=round(sl, 2),
            tp=round(tp, 2),
            lots=lots,
            confidence=sig["confidence"],
            entry_model=sig.get("entry_model", ""),
            liquidity_side=sig.get("liquidity_side", ""),
            h4_bias=sig.get("h4_bias", ""),
            initial_sl=round(sl, 2),
            initial_tp=round(tp, 2),
            risk_points=risk,
            peak=round(entry, 2),
        )
        open_trades.append(t)
        day_trades += 1
        rr = abs(tp - entry) / max(risk, 1e-9)
        print(
            f"  [{ts}] OPEN {t.direction} {t.liquidity_side} {t.entry_model} "
            f"H4={t.h4_bias} @ {entry:.2f} SL={sl:.2f} TP={tp:.2f} RR=1:{rr:.1f} "
            f"conf={t.confidence:.0f} lots={lots} bal=${balance:.2f}"
        )

    if open_trades:
        fp = float(sim["close"].iloc[-1])
        ft = sim.index[-1]
        for t in list(open_trades):
            close_trade(t, fp, "EOD", ft, len(sim) - 1)
        open_trades = []

    wins = [t for t in closed if t.net > 0]
    losses = [t for t in closed if t.net < 0]
    tp_hits = [t for t in closed if t.exit_reason == "TP"]
    trail_hits = [t for t in closed if t.exit_reason == "TRAIL"]
    trail_tp_hits = [t for t in closed if t.exit_reason == "TRAIL_TP"]
    sl_hits = [t for t in closed if t.exit_reason == "SL"]
    eod_hits = [t for t in closed if t.exit_reason == "EOD"]

    total_profit = sum(t.net for t in wins)
    total_loss = abs(sum(t.net for t in losses))
    wr = 100 * len(wins) / max(1, len(wins) + len(losses))
    pf = (total_profit / total_loss) if total_loss > 0 else (999.0 if total_profit > 0 else 0.0)
    avg_w = float(np.mean([t.net for t in wins])) if wins else 0.0
    avg_l = float(np.mean([t.net for t in losses])) if losses else 0.0

    # entry model breakdown
    by_model: Dict[str, Dict] = {}
    for t in closed:
        m = t.entry_model or "NONE"
        by_model.setdefault(m, {"n": 0, "pnl": 0.0, "wins": 0})
        by_model[m]["n"] += 1
        by_model[m]["pnl"] += t.net
        if t.net > 0:
            by_model[m]["wins"] += 1

    result = {
        "skill": "smc_liquidity_m1_entry",
        "mode": "A+_L5_L11",
        "video": VIDEO,
        "video_l5": VIDEO_L5,
        "author": "Guardeer L5 Liquidity + L11 TRUE ICT (Fractal+Bias+Structure+Liquidity)",
        "rules": {
            "levels_tf": "H1 + H4",
            "sweep_tf": "H1",
            "entry": "STRUCTURE_BREAK or ORDER_BLOCK on M5",
            "pillars": ["FRACTAL", "BIAS", "STRUCTURE", "LIQUIDITY"],
            "max_trades_day": MAX_TRADES_DAY,
            "min_confidence": MIN_CONF,
            "h4_align": True,
            "pd_zone": True,
            "fractal": True,
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "symbol": sym,
        "days": days,
        "period_start": str(sim.index[0]),
        "period_end": str(sim.index[-1]),
        "bars_m5": len(sim),
        "bars_h1": len(df_h1),
        "bars_h4": len(df_h4),
        "point_value_per_lot": POINT_VALUE_PER_LOT,
        "min_lot": MIN_LOT,
        "initial_balance": balance0,
        "final_balance": round(balance, 4),
        "total_pnl": round(balance - balance0, 4),
        "total_pnl_pct": round((balance - balance0) / balance0 * 100, 2),
        "total_profit": round(total_profit, 4),
        "total_loss": round(total_loss, 4),
        "gross_profit": round(sum(t.gross for t in closed if t.gross > 0), 4),
        "gross_loss": round(abs(sum(t.gross for t in closed if t.gross < 0)), 4),
        "commission_total": round(sum(t.commission for t in closed), 4),
        "signals": signals,
        "total_trades": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(wr, 1),
        "avg_win": round(avg_w, 4),
        "avg_loss": round(avg_l, 4),
        "profit_factor": round(pf, 2),
        "max_dd_pct": round(max_dd_pct, 2),
        "max_dd_usd": round(max_dd_usd, 4),
        "tp_count": len(tp_hits),
        "trail_count": len(trail_hits),
        "trail_tp_count": len(trail_tp_hits),
        "sl_count": len(sl_hits),
        "eod_count": len(eod_hits),
        "tp_profit": round(sum(t.net for t in tp_hits if t.net > 0), 4),
        "trail_profit": round(sum(t.net for t in trail_hits + trail_tp_hits if t.net > 0), 4),
        "sl_loss": round(abs(sum(t.net for t in sl_hits if t.net < 0)), 4),
        "errors": errors,
        "by_entry_model": {
            k: {"trades": v["n"], "wins": v["wins"], "pnl": round(v["pnl"], 2)}
            for k, v in by_model.items()
        },
        "trailing": {
            "sl_enable": TRAIL_SL_ENABLE,
            "sl_activate_r": TRAIL_SL_ACTIVATE_R,
            "sl_be_lock_r": TRAIL_SL_BE_LOCK_R,
            "sl_dist_r": TRAIL_SL_DIST_R,
            "tp_enable": TRAIL_TP_ENABLE,
            "tp_activate_r": TRAIL_TP_ACTIVATE_R,
            "tp_extend": TRAIL_TP_EXTEND,
            "notes": (
                "Trail SL locks profit after +1.2R. "
                "Trail TP: at +1.8R or initial TP touch → runner mode."
            ),
        },
        "equity_curve": equity_curve,
        "trades": [
            {
                "ticket": t.ticket,
                "time": str(t.time),
                "direction": t.direction,
                "liquidity_side": t.liquidity_side,
                "entry_model": t.entry_model,
                "h4_bias": t.h4_bias,
                "entry": t.entry,
                "sl_initial": t.initial_sl,
                "tp_initial": t.initial_tp,
                "sl_final": t.sl,
                "tp_final": t.tp,
                "rr_initial": round(
                    abs(t.initial_tp - t.entry) / max(1e-9, abs(t.entry - t.initial_sl)), 2
                ),
                "lots": t.lots,
                "confidence": t.confidence,
                "exit_price": t.exit_price,
                "exit_time": str(t.exit_time),
                "exit_reason": t.exit_reason,
                "runner": t.runner,
                "trail_sl": t.trail_sl_active,
                "trail_tp": t.trail_tp_active,
                "gross": t.gross,
                "commission": t.commission,
                "net": t.net,
            }
            for t in closed
        ],
    }
    return result


def build_html(r: Dict) -> str:
    rows = ""
    for t in r["trades"]:
        cls = "win" if t["net"] > 0 else ("loss" if t["net"] < 0 else "")
        rows += (
            f"<tr class='{cls}'>"
            f"<td>{t['ticket']}</td><td>{t['time'][:19]}</td><td>{t['direction']}</td>"
            f"<td>{t['liquidity_side']}</td><td>{t['entry_model']}</td><td>{t['h4_bias']}</td>"
            f"<td>{t['entry']}</td><td>{t['sl_initial']}</td><td>{t['tp_initial']}</td>"
            f"<td>{t['rr_initial']}</td><td>{t['lots']}</td>"
            f"<td>{t['exit_price']}</td><td>{t['exit_reason']}</td>"
            f"<td>{'Y' if t['runner'] else ''}</td>"
            f"<td class='pnl'>{t['net']:+.2f}</td></tr>\n"
        )
    tr = r["trailing"]
    rules = r.get("rules", {})
    models = r.get("by_entry_model", {})
    model_txt = " · ".join(
        f"{k}: n={v['trades']} W{v['wins']} ${v['pnl']:+.1f}" for k, v in models.items()
    ) or "n/a"
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"/><title>Guardeer SMC Liquidity A+ · 30D</title>
<style>
body{{font-family:Segoe UI,system-ui,sans-serif;background:#0f1419;color:#e7ecf1;margin:24px}}
h1{{color:#f0c040;margin-bottom:4px}}
.sub{{color:#8b9bab;margin-bottom:20px}}
.cards{{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:12px;margin:16px 0}}
.card{{background:#1a2332;border:1px solid #2a3544;border-radius:10px;padding:14px}}
.card .k{{font-size:11px;color:#8b9bab;text-transform:uppercase}}
.card .v{{font-size:22px;font-weight:700;margin-top:4px}}
.pos{{color:#3dd68c}}.neg{{color:#f07178}}
table{{width:100%;border-collapse:collapse;font-size:12px;margin-top:16px}}
th,td{{border-bottom:1px solid #2a3544;padding:6px 8px;text-align:left}}
th{{background:#1a2332;position:sticky;top:0}}
tr.win td.pnl{{color:#3dd68c}} tr.loss td.pnl{{color:#f07178}}
.note{{background:#1a2332;border-left:3px solid #f0c040;padding:12px 16px;margin:16px 0;font-size:13px}}
a{{color:#6cb6ff}}
</style></head><body>
<h1>Guardeer SMC Liquidity · A+ · 30D Backtest</h1>
<div class="sub">
  Video: <a href="{r['video']}" target="_blank">{r['video']}</a><br/>
  {r['period_start']} → {r['period_end']} · {r['symbol']} ·
  PV ${r['point_value_per_lot']}/lot/$1 · Trailing SL + Trailing TP
</div>
<div class="cards">
  <div class="card"><div class="k">Start</div><div class="v">${r['initial_balance']:.2f}</div></div>
  <div class="card"><div class="k">End</div><div class="v {'pos' if r['total_pnl']>=0 else 'neg'}">${r['final_balance']:.2f}</div></div>
  <div class="card"><div class="k">Net P&amp;L</div><div class="v {'pos' if r['total_pnl']>=0 else 'neg'}">{r['total_pnl']:+.2f} ({r['total_pnl_pct']:+.1f}%)</div></div>
  <div class="card"><div class="k">Total Profit</div><div class="v pos">+${r['total_profit']:.2f}</div></div>
  <div class="card"><div class="k">Total Loss</div><div class="v neg">${r['total_loss']:.2f}</div></div>
  <div class="card"><div class="k">Profit Factor</div><div class="v">{r['profit_factor']}</div></div>
  <div class="card"><div class="k">Win Rate</div><div class="v">{r['win_rate']}%</div></div>
  <div class="card"><div class="k">Trades</div><div class="v">{r['total_trades']} (W{r['wins']}/L{r['losses']})</div></div>
  <div class="card"><div class="k">Signals</div><div class="v">{r['signals']}</div></div>
  <div class="card"><div class="k">Max DD</div><div class="v neg">{r['max_dd_pct']}% (${r['max_dd_usd']:.2f})</div></div>
  <div class="card"><div class="k">TP / TRAIL / TRAIL_TP / SL</div><div class="v">{r['tp_count']}/{r['trail_count']}/{r['trail_tp_count']}/{r['sl_count']}</div></div>
  <div class="card"><div class="k">Commission</div><div class="v">${r['commission_total']:.2f}</div></div>
  <div class="card"><div class="k">Avg Win / Loss</div><div class="v">${r['avg_win']:.2f} / ${r['avg_loss']:.2f}</div></div>
</div>
<div class="note">
  <b>A+ rules:</b> Levels on <b>{rules.get('levels_tf','H1+H4')}</b> · Sweep on {rules.get('sweep_tf','H1')} ·
  Entry only after <b>structure break OR order block</b> · <b>1 trade/day</b> · conf ≥ {rules.get('min_confidence',78)} · H4 align required<br/>
  <b>By model:</b> {model_txt}<br/>
  <b>Trail SL:</b> +{tr['sl_activate_r']}R arm · BE lock +{tr['sl_be_lock_r']}R ·
  <b>Trail TP:</b> +{tr['tp_activate_r']}R → runner
</div>
<table>
<thead><tr>
<th>#</th><th>Time</th><th>Side</th><th>Liq</th><th>Model</th><th>H4</th>
<th>Entry</th><th>SL0</th><th>TP0</th><th>RR</th><th>Lots</th>
<th>Exit</th><th>Why</th><th>Run</th><th>Net</th>
</tr></thead>
<tbody>
{rows}
</tbody></table>
<p class="sub">Generated {r['generated_at']}</p>
</body></html>"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--balance", type=float, default=50.0)
    ap.add_argument("--days", type=int, default=30)
    args = ap.parse_args()

    result = run_backtest(args.balance, args.days)

    print("\n" + "=" * 64)
    print("FULL SUMMARY — GUARDEER SMC LIQUIDITY A+")
    print("=" * 64)
    print(f"Period     : {result['period_start']} → {result['period_end']}")
    print(f"Symbol     : {result['symbol']}  H4={result['bars_h4']} H1={result['bars_h1']} M5={result['bars_m5']}")
    print(f"Rules      : {result['rules']}")
    print(f"Capital    : ${result['initial_balance']:.2f} → ${result['final_balance']:.2f}")
    print(f"Net P&L    : ${result['total_pnl']:+.2f} ({result['total_pnl_pct']:+.1f}%)")
    print(f"TOTAL PROFIT : +${result['total_profit']:.2f}")
    print(f"TOTAL LOSS   : ${result['total_loss']:.2f}")
    print(f"Commission   : ${result['commission_total']:.2f}")
    print(f"Trades     : {result['total_trades']}  W{result['wins']}/L{result['losses']}  WR {result['win_rate']}%")
    print(f"Signals    : {result['signals']}")
    print(f"PF         : {result['profit_factor']}")
    print(f"Max DD     : {result['max_dd_pct']}% (${result['max_dd_usd']:.2f})")
    print(f"TP / TRAIL / TRAIL_TP / SL : {result['tp_count']} / {result['trail_count']} / {result['trail_tp_count']} / {result['sl_count']}")
    print(f"By model   : {result['by_entry_model']}")
    print(f"Avg W/L    : ${result['avg_win']:.2f} / ${result['avg_loss']:.2f}")

    print("\nTrades:")
    print(f"{'#':>5} {'Side':<4} {'Liq':<4} {'Model':<16} {'H4':<8} {'Entry':>9} {'SL0':>9} {'TP0':>9} {'RR':>5} {'Exit':>9} {'Why':<8} {'Net':>9}")
    for t in result["trades"]:
        print(
            f"{t['ticket']:>5} {t['direction']:<4} {t['liquidity_side']:<4} "
            f"{t['entry_model']:<16} {t['h4_bias']:<8} "
            f"{t['entry']:>9.2f} {t['sl_initial']:>9.2f} {t['tp_initial']:>9.2f} "
            f"{t['rr_initial']:>5.1f} {t['exit_price']:>9.2f} {t['exit_reason']:<8} {t['net']:>+9.2f}"
        )

    html_path = os.path.join(HERE, "smc_liq_m1_30d_report.html")
    json_path = os.path.join(HERE, "smc_liq_m1_30d_report.json")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(build_html(result))
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, default=str)

    print("\n" + "=" * 64)
    print(f"HTML : {html_path}")
    print(f"JSON : {json_path}")
    print("=" * 64)


if __name__ == "__main__":
    main()
