"""
XAUUSD · HTF Order Block + M1 Execution · 6-Month Backtest
==========================================================
Skill: gold_htf_ob_m1_execution

Rules mirrored from skill:
  - OB on H1/H4 only · H4 bias for H1 OBs
  - M1 (or M5 fallback) execution: sweep + displacement · NO MSS/BOS
  - Split entries modeled as single pack entry at wick mid (market fill)
  - SL: 30 pips beyond OB wick
  - TP1 1:2 close 50% · TP2 1:3 close remainder (runner optional to final)
  - London + NY only · max 2 trades / session · risk 0.75%
  - Starting capital default $1000

Usage:
  python gold_htf_ob_m1_6m_backtest.py
  python gold_htf_ob_m1_6m_backtest.py --balance 1000 --days 180
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_PATH = os.path.join(HERE, "gold_htf_ob_m1_execution.py")

POINT_VALUE_PER_LOT = 100.0
COMMISSION_PER_001 = 0.04
MIN_LOT = 0.01
TARGET_RISK_FRAC = 0.0075          # 0.75% mid of 0.5–1%
MICRO_MAX_RISK = 0.12              # skip if min lot risks >12% of $1000 book
MAX_OPEN = 1
MAX_TRADES_SESSION = 2
COOLDOWN_BARS = 6                  # M5 bars after exit
EVAL_STEP = 6                      # every 6th M5 bar ≈ 30 min
MIN_CONF = 72.0
USE_PARTIAL_TP = True
PARTIAL_FRAC = 0.50                # 50% at TP1
TP_PRIMARY = "TP2"                 # close runner at TP2 (1:3)
# If True, after TP1 lock SL to BE and target final TP; else hard TP2
RUNNER_TO_FINAL = False

KZ_LONDON = (7, 12)
KZ_NY = (12, 20)


def load_skill():
    spec = importlib.util.spec_from_file_location("gold_htf_ob_m1", SKILL_PATH)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["gold_htf_ob_m1"] = mod
    spec.loader.exec_module(mod)
    return mod


def commission(lots: float) -> float:
    return round((lots / 0.01) * COMMISSION_PER_001, 4)


def pnl_gross(direction: str, entry: float, exit_px: float, lots: float) -> float:
    pts = (exit_px - entry) if direction == "BUY" else (entry - exit_px)
    return pts * lots * POINT_VALUE_PER_LOT


def calc_lots(balance: float, entry: float, sl: float) -> Optional[float]:
    dist = abs(entry - sl)
    if dist <= 0 or balance <= 0:
        return None
    risk = balance * TARGET_RISK_FRAC
    lots = risk / (dist * POINT_VALUE_PER_LOT)
    lots = max(MIN_LOT, min(2.0, round(lots, 2)))
    actual = dist * lots * POINT_VALUE_PER_LOT
    if actual > balance * MICRO_MAX_RISK:
        # try min lot
        if dist * MIN_LOT * POINT_VALUE_PER_LOT > balance * MICRO_MAX_RISK:
            return None
        lots = MIN_LOT
    return lots


def session_name(ts) -> str:
    hr = int(ts.hour)
    if KZ_LONDON[0] <= hr < KZ_LONDON[1]:
        return "LONDON"
    if KZ_NY[0] <= hr < KZ_NY[1]:
        return "NEW_YORK"
    return "OFF"


def session_key(ts) -> str:
    return f"{ts.date()}_{session_name(ts)}"


@dataclass
class Trade:
    ticket: int
    time: Any
    direction: str
    entry: float
    sl: float
    tp1: float
    tp2: float
    tp_final: float
    lots: float
    lots_remaining: float
    confidence: float
    ob_type: str = ""
    ob_timeframe: str = ""
    m1_confirm_model: str = ""
    h4_bias: str = ""
    session: str = ""
    fvg_overlap: bool = False
    # realized
    exit_price: float = 0.0
    exit_time: Any = None
    exit_reason: str = ""
    gross: float = 0.0
    commission: float = 0.0
    net: float = 0.0
    # partial state
    partial_done: bool = False
    partial_net: float = 0.0
    partial_exit: float = 0.0
    risk_points: float = 0.0
    initial_sl: float = 0.0
    realized_legs: List[Dict[str, Any]] = field(default_factory=list)


def fetch_mt5(days: int = 180):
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

    now = datetime.now()
    start = now - timedelta(days=days + 40)
    end = now

    def pull_range(tf, st, en, fallback_bars: int):
        rates = mt5.copy_rates_range(sym, tf, st, en)
        if rates is None or len(rates) == 0:
            rates = mt5.copy_rates_from_pos(sym, tf, 0, fallback_bars)
        if rates is None or len(rates) == 0:
            return pd.DataFrame()
        d = pd.DataFrame(rates)
        d["time"] = pd.to_datetime(d["time"], unit="s", utc=True)
        return d.set_index("time")

    def pull_m1_chunked(st, en) -> pd.DataFrame:
        """Pull M1 in weekly chunks to avoid broker bar caps."""
        parts = []
        cur = st
        while cur < en:
            nxt = min(cur + timedelta(days=10), en)
            rates = mt5.copy_rates_range(sym, mt5.TIMEFRAME_M1, cur, nxt)
            if rates is not None and len(rates):
                d = pd.DataFrame(rates)
                d["time"] = pd.to_datetime(d["time"], unit="s", utc=True)
                parts.append(d.set_index("time"))
            cur = nxt
        if not parts:
            # last resort single pull
            rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M1, 0, min(99000, days * 24 * 60))
            if rates is None or len(rates) == 0:
                return pd.DataFrame()
            d = pd.DataFrame(rates)
            d["time"] = pd.to_datetime(d["time"], unit="s", utc=True)
            return d.set_index("time")
        out = pd.concat(parts)
        out = out[~out.index.duplicated(keep="last")].sort_index()
        return out

    print("  Pulling H4 / H1 / M5 / M1 (chunked)...")
    df_h4 = pull_range(mt5.TIMEFRAME_H4, start, end, 3000)
    df_h1 = pull_range(mt5.TIMEFRAME_H1, start, end, 8000)
    df_m5 = pull_range(mt5.TIMEFRAME_M5, start, end, min(100000, days * 400))
    df_m1 = pull_m1_chunked(start, end)
    mt5.shutdown()
    return sym, df_h4, df_h1, df_m5, df_m1, POINT_VALUE_PER_LOT


def slice_to(df: pd.DataFrame, ts, n: int) -> pd.DataFrame:
    if df is None or len(df) == 0:
        return pd.DataFrame()
    return df[df.index <= ts].tail(n)


def signal_from_setup(setup, price: float) -> Optional[Dict[str, Any]]:
    if setup is None:
        return None
    d = setup.decision if hasattr(setup, "decision") else None
    if d not in ("BUY", "SELL"):
        return None
    if getattr(setup, "valid", True) is False:
        return None
    conf = float(getattr(setup, "confidence", 0))
    if conf < MIN_CONF:
        return None

    # Prefer wick mid as planned pack entry; fill near market if in zone
    e_mid = float(getattr(setup, "entry_wick_mid", 0) or setup.entry)
    e_start = float(getattr(setup, "entry_wick_start", 0) or e_mid)
    e_m1 = float(getattr(setup, "entry_m1_confirm", 0) or e_mid)
    sl = float(setup.stop_loss)
    tp1 = float(setup.take_profit_1)
    tp2 = float(setup.take_profit_2)
    tp_final = float(getattr(setup, "take_profit_final", 0) or tp2)

    if e_mid <= 0 or sl <= 0:
        return None

    # Market fill at bar close, shift geometry by delta from skill mid entry
    entry = price
    delta = entry - e_mid
    sl = sl + delta
    tp1 = tp1 + delta
    tp2 = tp2 + delta
    tp_final = tp_final + delta

    if d == "BUY" and not (sl < entry):
        return None
    if d == "SELL" and not (sl > entry):
        return None

    risk = abs(entry - sl)
    if risk <= 0:
        return None

    # Enforce min 1:2 on TP1 and 1:3 on TP2 relative to fill
    if d == "BUY":
        if (tp1 - entry) / risk < 1.99:
            tp1 = entry + 2.0 * risk
        if (tp2 - entry) / risk < 2.99:
            tp2 = entry + 3.0 * risk
        if tp_final < tp2:
            tp_final = tp2
    else:
        if (entry - tp1) / risk < 1.99:
            tp1 = entry - 2.0 * risk
        if (entry - tp2) / risk < 2.99:
            tp2 = entry - 3.0 * risk
        if tp_final > tp2 or tp_final <= 0:
            tp_final = tp2

    return {
        "direction": d,
        "entry": entry,
        "sl": sl,
        "tp1": tp1,
        "tp2": tp2,
        "tp_final": tp_final,
        "confidence": conf,
        "ob_type": getattr(setup, "ob_type", "") or "",
        "ob_timeframe": getattr(setup, "ob_timeframe", "") or "",
        "m1_confirm_model": getattr(setup, "m1_confirm_model", "") or "",
        "h4_bias": getattr(setup, "h4_bias", "") or "",
        "fvg_overlap": bool(getattr(setup, "fvg_overlap", False)),
        "wick_start": e_start + delta,
        "wick_mid": e_mid + delta,
        "m1_confirm": e_m1 + delta,
        "reasoning": getattr(setup, "reasoning", "") or "",
    }


def run_backtest(balance0: float = 1000.0, days: int = 180) -> Dict[str, Any]:
    print("=" * 68)
    print("XAUUSD · HTF OB (H1/H4) + M1 EXECUTION · BACKTEST")
    print(f"Capital ${balance0:.0f} · Days {days} · Risk {TARGET_RISK_FRAC*100:.2f}%")
    print("Partial TP: 50% @ 1:2 · Runner @ 1:3 · NO M1 MSS/BOS · London/NY")
    print("=" * 68)

    mod = load_skill()
    print("Skill loaded: gold_htf_ob_m1_execution")

    sym, df_h4, df_h1, df_m5, df_m1, pv = fetch_mt5(days)
    ltf_name = "M1"
    if df_m1 is None or len(df_m1) < 500:
        print("  WARNING: thin M1 history — using M5 as LTF execution proxy")
        df_m1 = df_m5
        ltf_name = "M5_PROXY"

    print(
        f"  {sym} H4={len(df_h4)} H1={len(df_h1)} M5={len(df_m5)} "
        f"{ltf_name}={len(df_m1)} PV=${pv:.2f}/lot/$1"
    )

    if len(df_h1) < 100 or len(df_m5) < 500:
        raise RuntimeError("Not enough H1/M5 history for 6m backtest")

    end = df_m5.index[-1]
    start = end - timedelta(days=days)
    sim = df_m5[df_m5.index >= start].copy()
    print(f"Simulating {days}d | M5 bars={len(sim)} | {sim.index[0]} → {sim.index[-1]}")
    print(f"Start balance ${balance0:.2f}")

    balance = float(balance0)
    peak_eq = balance
    max_dd_pct = 0.0
    max_dd_usd = 0.0
    open_trades: List[Trade] = []
    closed: List[Trade] = []
    equity_curve: List[Dict[str, Any]] = []
    monthly_pnl: Dict[str, float] = {}
    session_trades: Dict[str, int] = {}
    last_exit_i = -999
    ticket = 7000
    signals = 0
    errors = 0
    evals = 0

    def close_full(t: Trade, exit_px: float, reason: str, ts, bar_i: int):
        nonlocal balance, last_exit_i
        lots = t.lots_remaining
        g = pnl_gross(t.direction, t.entry, exit_px, lots)
        c = commission(lots)
        t.realized_legs.append({
            "px": round(exit_px, 2),
            "lots": lots,
            "reason": reason,
            "gross": round(g, 4),
            "net": round(g - c, 4),
        })
        t.gross = round(t.gross + g, 4)
        t.commission = round(t.commission + c, 4)
        t.net = round(t.gross - t.commission, 4)
        t.exit_price = round(exit_px, 2)
        t.exit_reason = reason if not t.partial_done else f"PARTIAL+{reason}"
        t.exit_time = ts
        t.lots_remaining = 0.0
        balance += (g - c)
        closed.append(t)
        last_exit_i = bar_i

    def take_partial(t: Trade, exit_px: float, ts) -> float:
        """Close 50% at TP1; return net booked. Moves SL to BE."""
        nonlocal balance
        if t.partial_done or t.lots_remaining <= 0:
            return 0.0
        lots_part = round(t.lots * PARTIAL_FRAC, 2)
        if lots_part < MIN_LOT:
            lots_part = t.lots_remaining  # close all if too small
        lots_part = min(lots_part, t.lots_remaining)
        g = pnl_gross(t.direction, t.entry, exit_px, lots_part)
        c = commission(lots_part)
        net = g - c
        t.partial_done = True
        t.partial_net = round(net, 4)
        t.partial_exit = round(exit_px, 2)
        t.gross = round(t.gross + g, 4)
        t.commission = round(t.commission + c, 4)
        t.lots_remaining = round(t.lots_remaining - lots_part, 2)
        # lock BE after partial
        t.sl = t.entry
        t.realized_legs.append({
            "px": round(exit_px, 2),
            "lots": lots_part,
            "reason": "TP1_PARTIAL",
            "gross": round(g, 4),
            "net": round(net, 4),
        })
        balance += net
        return net

    for i, (ts, bar) in enumerate(sim.iterrows()):
        price = float(bar["close"])
        high = float(bar["high"])
        low = float(bar["low"])
        sk = session_key(ts)

        floating = sum(
            pnl_gross(t.direction, t.entry, price, t.lots_remaining) for t in open_trades
        )
        equity = balance + floating
        if equity > peak_eq:
            peak_eq = equity
        dd = max(0.0, peak_eq - equity)
        ddp = (dd / peak_eq * 100) if peak_eq else 0
        if ddp > max_dd_pct:
            max_dd_pct, max_dd_usd = ddp, dd
        if i % 24 == 0:
            equity_curve.append({
                "time": str(ts),
                "equity": round(equity, 4),
                "balance": round(balance, 4),
            })

        # ── manage open trades ──
        still: List[Trade] = []
        for t in open_trades:
            hit = False
            if t.direction == "BUY":
                # SL first (conservative same-bar)
                if low <= t.sl:
                    reason = "BE" if t.partial_done and abs(t.sl - t.entry) < 1e-6 else "SL"
                    if t.partial_done and t.sl >= t.entry - 1e-9:
                        reason = "BE" if abs(t.sl - t.entry) < 0.05 else "SL"
                    close_full(t, t.sl, reason, ts, i)
                    hit = True
                elif USE_PARTIAL_TP and not t.partial_done and high >= t.tp1:
                    take_partial(t, t.tp1, ts)
                    if t.lots_remaining <= 0:
                        t.exit_price = t.tp1
                        t.exit_reason = "TP1_FULL"
                        t.exit_time = ts
                        t.net = round(t.gross - t.commission, 4)
                        closed.append(t)
                        last_exit_i = i
                        hit = True
                    else:
                        still.append(t)
                        hit = True  # already handled this bar
                elif t.partial_done or not USE_PARTIAL_TP:
                    target = t.tp_final if RUNNER_TO_FINAL else t.tp2
                    if not USE_PARTIAL_TP:
                        target = t.tp2
                    if high >= target:
                        close_full(t, target, "TP2" if not RUNNER_TO_FINAL else "TP_FINAL", ts, i)
                        hit = True
                    elif high >= t.tp2 and RUNNER_TO_FINAL:
                        # optional scale more — keep for final only
                        pass
            else:  # SELL
                if high >= t.sl:
                    reason = "BE" if t.partial_done and abs(t.sl - t.entry) < 0.05 else "SL"
                    close_full(t, t.sl, reason, ts, i)
                    hit = True
                elif USE_PARTIAL_TP and not t.partial_done and low <= t.tp1:
                    take_partial(t, t.tp1, ts)
                    if t.lots_remaining <= 0:
                        t.exit_price = t.tp1
                        t.exit_reason = "TP1_FULL"
                        t.exit_time = ts
                        t.net = round(t.gross - t.commission, 4)
                        closed.append(t)
                        last_exit_i = i
                        hit = True
                    else:
                        still.append(t)
                        hit = True
                elif t.partial_done or not USE_PARTIAL_TP:
                    target = t.tp_final if RUNNER_TO_FINAL else t.tp2
                    if not USE_PARTIAL_TP:
                        target = t.tp2
                    if low <= target:
                        close_full(t, target, "TP2" if not RUNNER_TO_FINAL else "TP_FINAL", ts, i)
                        hit = True
            if not hit:
                still.append(t)
        open_trades = still

        # monthly marker
        mk = f"{ts.year}-{ts.month:02d}"
        monthly_pnl.setdefault(mk, 0.0)

        # ── entries ──
        if len(open_trades) >= MAX_OPEN:
            continue
        if i - last_exit_i < COOLDOWN_BARS:
            continue
        if i % EVAL_STEP != 0:
            continue
        if balance <= balance0 * 0.20:
            continue
        if session_name(ts) == "OFF":
            continue
        if session_trades.get(sk, 0) >= MAX_TRADES_SESSION:
            continue

        evals += 1
        h1w = slice_to(df_h1, ts, 220)
        h4w = slice_to(df_h4, ts, 120)
        m1w = slice_to(df_m1, ts, 600)
        if len(h1w) < 50 or len(m1w) < 40:
            continue

        try:
            setup = mod.run_setup(
                h1w,
                h4w if len(h4w) >= 20 else None,
                m1w,
                trades_taken_session=session_trades.get(sk, 0),
                ignore_session=False,
            )
            sig = signal_from_setup(setup, price)
        except Exception:
            errors += 1
            continue

        if not sig:
            continue
        signals += 1

        lots = calc_lots(balance, sig["entry"], sig["sl"])
        if lots is None:
            continue

        risk = abs(sig["entry"] - sig["sl"])
        ticket += 1
        t = Trade(
            ticket=ticket,
            time=ts,
            direction=sig["direction"],
            entry=round(sig["entry"], 2),
            sl=round(sig["sl"], 2),
            tp1=round(sig["tp1"], 2),
            tp2=round(sig["tp2"], 2),
            tp_final=round(sig["tp_final"], 2),
            lots=lots,
            lots_remaining=lots,
            confidence=sig["confidence"],
            ob_type=sig["ob_type"],
            ob_timeframe=sig["ob_timeframe"],
            m1_confirm_model=sig["m1_confirm_model"],
            h4_bias=sig["h4_bias"],
            session=session_name(ts),
            fvg_overlap=sig["fvg_overlap"],
            risk_points=risk,
            initial_sl=round(sig["sl"], 2),
        )
        open_trades.append(t)
        session_trades[sk] = session_trades.get(sk, 0) + 1
        rr = abs(sig["tp2"] - sig["entry"]) / max(risk, 1e-9)
        print(
            f"  [{ts}] OPEN {t.direction} {t.ob_type}@{t.ob_timeframe} "
            f"H4={t.h4_bias} @ {t.entry:.2f} SL={t.sl:.2f} "
            f"TP1={t.tp1:.2f} TP2={t.tp2:.2f} RR=1:{rr:.1f} "
            f"conf={t.confidence:.0f} lots={lots} bal=${balance:.2f} sess={t.session}"
        )

    # EOD flat
    if open_trades:
        fp = float(sim["close"].iloc[-1])
        ft = sim.index[-1]
        for t in list(open_trades):
            close_full(t, fp, "EOD", ft, len(sim) - 1)
        open_trades = []

    # monthly PnL from closed
    for t in closed:
        if t.exit_time is not None:
            mk = f"{pd.Timestamp(t.exit_time).year}-{pd.Timestamp(t.exit_time).month:02d}"
            monthly_pnl[mk] = monthly_pnl.get(mk, 0.0) + t.net

    wins = [t for t in closed if t.net > 0]
    losses = [t for t in closed if t.net < 0]
    be_flat = [t for t in closed if abs(t.net) < 0.01]

    total_profit = sum(t.net for t in wins)
    total_loss = abs(sum(t.net for t in losses))
    wr = 100 * len(wins) / max(1, len(wins) + len(losses))
    pf = (total_profit / total_loss) if total_loss > 0 else (999.0 if total_profit > 0 else 0.0)
    avg_w = float(np.mean([t.net for t in wins])) if wins else 0.0
    avg_l = float(np.mean([t.net for t in losses])) if losses else 0.0

    by_ob: Dict[str, Dict] = {}
    by_sess: Dict[str, Dict] = {}
    by_dir: Dict[str, Dict] = {}
    by_exit: Dict[str, int] = {}
    for t in closed:
        for key, bucket in (
            (t.ob_timeframe or "NONE", by_ob),
            (t.session or "NONE", by_sess),
            (t.direction, by_dir),
        ):
            bucket.setdefault(key, {"n": 0, "pnl": 0.0, "wins": 0})
            bucket[key]["n"] += 1
            bucket[key]["pnl"] += t.net
            if t.net > 0:
                bucket[key]["wins"] += 1
        by_exit[t.exit_reason] = by_exit.get(t.exit_reason, 0) + 1

    # expectancy, avg RR realized
    nets = [t.net for t in closed]
    expectancy = float(np.mean(nets)) if nets else 0.0
    realized_r = []
    for t in closed:
        r = t.risk_points or abs(t.entry - t.initial_sl)
        if r > 0 and t.lots > 0:
            # approximate R from $ risk
            risk_usd = r * t.lots * POINT_VALUE_PER_LOT
            if risk_usd > 0:
                realized_r.append(t.net / risk_usd)
    avg_r = float(np.mean(realized_r)) if realized_r else 0.0

    # max win/loss streak
    streak_w = streak_l = cur_w = cur_l = 0
    for t in closed:
        if t.net > 0:
            cur_w += 1
            cur_l = 0
            streak_w = max(streak_w, cur_w)
        elif t.net < 0:
            cur_l += 1
            cur_w = 0
            streak_l = max(streak_l, cur_l)

    result = {
        "skill": "gold_htf_ob_m1_execution",
        "title": "XAUUSD HTF Order Block + M1 Execution",
        "mode": "PARTIAL_TP_1:2_THEN_1:3",
        "ltf_used": ltf_name,
        "rules": {
            "ob_tf": "H1 + H4 only",
            "m1_mss_bos": False,
            "entry": "wick mid pack fill (33/33/34 model simplified to mid)",
            "sl": "30 pips beyond OB wick extreme",
            "tp1": "1:2 close 50%",
            "tp2": "1:3 remainder",
            "sessions": "London + New York",
            "max_trades_session": MAX_TRADES_SESSION,
            "risk_pct": TARGET_RISK_FRAC * 100,
            "min_confidence": MIN_CONF,
            "h4_bias_required": True,
        },
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "symbol": sym,
        "days": days,
        "period_start": str(sim.index[0]),
        "period_end": str(sim.index[-1]),
        "bars_m5": len(sim),
        "bars_h1": len(df_h1),
        "bars_h4": len(df_h4),
        "bars_ltf": len(df_m1),
        "evals": evals,
        "point_value_per_lot": POINT_VALUE_PER_LOT,
        "min_lot": MIN_LOT,
        "initial_balance": balance0,
        "final_balance": round(balance, 4),
        "total_pnl": round(balance - balance0, 4),
        "total_pnl_pct": round((balance - balance0) / balance0 * 100, 2),
        "total_profit": round(total_profit, 4),
        "total_loss": round(total_loss, 4),
        "commission_total": round(sum(t.commission for t in closed), 4),
        "signals": signals,
        "total_trades": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": len(be_flat),
        "win_rate": round(wr, 1),
        "avg_win": round(avg_w, 4),
        "avg_loss": round(avg_l, 4),
        "profit_factor": round(pf, 2),
        "expectancy": round(expectancy, 4),
        "avg_realized_r": round(avg_r, 3),
        "max_win_streak": streak_w,
        "max_loss_streak": streak_l,
        "max_dd_pct": round(max_dd_pct, 2),
        "max_dd_usd": round(max_dd_usd, 4),
        "errors": errors,
        "by_ob_timeframe": {
            k: {"trades": v["n"], "wins": v["wins"], "pnl": round(v["pnl"], 2)}
            for k, v in by_ob.items()
        },
        "by_session": {
            k: {"trades": v["n"], "wins": v["wins"], "pnl": round(v["pnl"], 2)}
            for k, v in by_sess.items()
        },
        "by_direction": {
            k: {"trades": v["n"], "wins": v["wins"], "pnl": round(v["pnl"], 2)}
            for k, v in by_dir.items()
        },
        "by_exit_reason": by_exit,
        "monthly_pnl": {k: round(v, 2) for k, v in sorted(monthly_pnl.items())},
        "equity_curve": equity_curve,
        "trades": [
            {
                "ticket": t.ticket,
                "time": str(t.time),
                "direction": t.direction,
                "ob_type": t.ob_type,
                "ob_tf": t.ob_timeframe,
                "m1_model": t.m1_confirm_model,
                "h4_bias": t.h4_bias,
                "session": t.session,
                "fvg_overlap": t.fvg_overlap,
                "entry": t.entry,
                "sl": t.initial_sl,
                "tp1": t.tp1,
                "tp2": t.tp2,
                "tp_final": t.tp_final,
                "rr_plan": round(
                    abs(t.tp2 - t.entry) / max(1e-9, abs(t.entry - t.initial_sl)), 2
                ),
                "lots": t.lots,
                "confidence": t.confidence,
                "partial": t.partial_done,
                "partial_net": t.partial_net,
                "exit_price": t.exit_price,
                "exit_time": str(t.exit_time),
                "exit_reason": t.exit_reason,
                "legs": t.realized_legs,
                "gross": t.gross,
                "commission": t.commission,
                "net": t.net,
            }
            for t in closed
        ],
    }
    return result


def build_html(r: Dict) -> str:
    pnl_cls = "pos" if r["total_pnl"] >= 0 else "neg"
    end_cls = "pos" if r["final_balance"] >= r["initial_balance"] else "neg"

    trade_rows = ""
    for t in r["trades"]:
        cls = "win" if t["net"] > 0 else ("loss" if t["net"] < 0 else "")
        trade_rows += (
            f"<tr class='{cls}'>"
            f"<td>{t['ticket']}</td>"
            f"<td>{t['time'][:19]}</td>"
            f"<td>{t['direction']}</td>"
            f"<td>{t['ob_type']}</td>"
            f"<td>{t['ob_tf']}</td>"
            f"<td>{t['h4_bias']}</td>"
            f"<td>{t['session']}</td>"
            f"<td>{t['m1_model']}</td>"
            f"<td>{'Y' if t['fvg_overlap'] else ''}</td>"
            f"<td>{t['entry']}</td>"
            f"<td>{t['sl']}</td>"
            f"<td>{t['tp1']}</td>"
            f"<td>{t['tp2']}</td>"
            f"<td>{t['rr_plan']}</td>"
            f"<td>{t['lots']}</td>"
            f"<td>{t['confidence']:.0f}</td>"
            f"<td>{t['exit_price']}</td>"
            f"<td>{t['exit_reason']}</td>"
            f"<td class='pnl'>{t['net']:+.2f}</td>"
            f"</tr>\n"
        )

    # equity sparkline as simple SVG
    eq = r.get("equity_curve") or []
    svg = ""
    if len(eq) >= 2:
        vals = [e["equity"] for e in eq]
        mn, mx = min(vals), max(vals)
        span = max(mx - mn, 1e-9)
        w, h = 900, 160
        pts = []
        for i, v in enumerate(vals):
            x = i / (len(vals) - 1) * w
            y = h - ((v - mn) / span) * (h - 10) - 5
            pts.append(f"{x:.1f},{y:.1f}")
        poly = " ".join(pts)
        color = "#3dd68c" if vals[-1] >= vals[0] else "#f07178"
        svg = f"""
        <svg viewBox="0 0 {w} {h}" width="100%" height="160" class="chart">
          <polyline fill="none" stroke="{color}" stroke-width="2" points="{poly}"/>
        </svg>"""

    monthly_rows = ""
    for k, v in (r.get("monthly_pnl") or {}).items():
        cls = "pos" if v >= 0 else "neg"
        monthly_rows += f"<tr><td>{k}</td><td class='{cls}'>{v:+.2f}</td></tr>\n"

    def bucket_table(title: str, data: Dict) -> str:
        if not data:
            return f"<p class='sub'>{title}: n/a</p>"
        rows = ""
        for k, v in data.items():
            wr = 100 * v["wins"] / max(1, v["trades"])
            cls = "pos" if v["pnl"] >= 0 else "neg"
            rows += (
                f"<tr><td>{k}</td><td>{v['trades']}</td><td>{v['wins']}</td>"
                f"<td>{wr:.0f}%</td><td class='{cls}'>{v['pnl']:+.2f}</td></tr>"
            )
        return f"""
        <h3>{title}</h3>
        <table><thead><tr><th>Key</th><th>Trades</th><th>Wins</th><th>WR</th><th>PnL</th></tr></thead>
        <tbody>{rows}</tbody></table>"""

    rules = r.get("rules", {})
    exits = r.get("by_exit_reason") or {}
    exit_txt = " · ".join(f"{k}: {v}" for k, v in exits.items()) or "n/a"

    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"/>
<title>{r['title']} · {r['days']}D Backtest</title>
<style>
:root {{
  --bg:#0b0f14; --card:#141b24; --border:#243041; --text:#e8eef5;
  --muted:#8b9bab; --gold:#f0c040; --green:#3dd68c; --red:#f07178; --blue:#6cb6ff;
}}
* {{ box-sizing:border-box; }}
body {{
  font-family: "Segoe UI", system-ui, sans-serif;
  background: linear-gradient(180deg,#0b0f14 0%,#101820 100%);
  color:var(--text); margin:0; padding:28px;
}}
.wrap {{ max-width:1200px; margin:0 auto; }}
h1 {{ color:var(--gold); margin:0 0 6px; font-size:28px; letter-spacing:.3px; }}
h2 {{ color:var(--gold); margin:28px 0 10px; font-size:18px; border-bottom:1px solid var(--border); padding-bottom:6px; }}
h3 {{ color:#c5d0dc; font-size:14px; margin:18px 0 8px; }}
.sub {{ color:var(--muted); margin-bottom:18px; line-height:1.5; font-size:13px; }}
.badge {{
  display:inline-block; background:#1e2a3a; border:1px solid var(--border);
  color:var(--gold); padding:3px 10px; border-radius:999px; font-size:11px; margin-right:6px;
}}
.cards {{
  display:grid; grid-template-columns:repeat(auto-fill,minmax(155px,1fr));
  gap:12px; margin:18px 0;
}}
.card {{
  background:var(--card); border:1px solid var(--border); border-radius:12px;
  padding:14px 12px; box-shadow:0 4px 16px rgba(0,0,0,.25);
}}
.card .k {{ font-size:10px; color:var(--muted); text-transform:uppercase; letter-spacing:.6px; }}
.card .v {{ font-size:20px; font-weight:700; margin-top:6px; }}
.pos {{ color:var(--green); }} .neg {{ color:var(--red); }}
.note {{
  background:var(--card); border-left:3px solid var(--gold);
  padding:14px 16px; margin:16px 0; font-size:13px; line-height:1.55;
  border-radius:0 10px 10px 0;
}}
table {{
  width:100%; border-collapse:collapse; font-size:12px; margin-top:10px;
  background:var(--card); border-radius:10px; overflow:hidden;
}}
th,td {{ border-bottom:1px solid var(--border); padding:7px 8px; text-align:left; white-space:nowrap; }}
th {{ background:#1a2332; color:#a8b8c8; position:sticky; top:0; font-weight:600; }}
tr.win td.pnl {{ color:var(--green); font-weight:600; }}
tr.loss td.pnl {{ color:var(--red); font-weight:600; }}
.chart {{ background:var(--card); border:1px solid var(--border); border-radius:12px; margin:8px 0 16px; }}
.footer {{ color:var(--muted); font-size:11px; margin-top:28px; }}
.grid2 {{ display:grid; grid-template-columns:1fr 1fr; gap:16px; }}
@media (max-width:800px) {{ .grid2 {{ grid-template-columns:1fr; }} }}
.scroll {{ overflow-x:auto; }}
</style></head><body>
<div class="wrap">
  <h1>{r['title']}</h1>
  <div class="sub">
    <span class="badge">XAUUSD</span>
    <span class="badge">{r['days']} DAYS</span>
    <span class="badge">START ${r['initial_balance']:.0f}</span>
    <span class="badge">NO M1 MSS/BOS</span>
    <span class="badge">LTF {r.get('ltf_used','M1')}</span>
    <br/><br/>
    Period: <b>{r['period_start'][:19]}</b> → <b>{r['period_end'][:19]}</b><br/>
    Symbol: {r['symbol']} · PV ${r['point_value_per_lot']:.0f}/lot/$1 · Min lot {r['min_lot']}<br/>
    Generated: {r['generated_at'][:19]} UTC
  </div>

  <div class="cards">
    <div class="card"><div class="k">Start Capital</div><div class="v">${r['initial_balance']:.2f}</div></div>
    <div class="card"><div class="k">Final Equity</div><div class="v {end_cls}">${r['final_balance']:.2f}</div></div>
    <div class="card"><div class="k">Net P&amp;L</div><div class="v {pnl_cls}">{r['total_pnl']:+.2f}<br/><span style="font-size:12px">({r['total_pnl_pct']:+.1f}%)</span></div></div>
    <div class="card"><div class="k">Profit Factor</div><div class="v">{r['profit_factor']}</div></div>
    <div class="card"><div class="k">Win Rate</div><div class="v">{r['win_rate']}%</div></div>
    <div class="card"><div class="k">Trades</div><div class="v">{r['total_trades']}<br/><span style="font-size:12px">W{r['wins']}/L{r['losses']}</span></div></div>
    <div class="card"><div class="k">Signals</div><div class="v">{r['signals']}</div></div>
    <div class="card"><div class="k">Max Drawdown</div><div class="v neg">{r['max_dd_pct']}%<br/><span style="font-size:12px">${r['max_dd_usd']:.2f}</span></div></div>
    <div class="card"><div class="k">Avg Win / Loss</div><div class="v" style="font-size:15px"><span class="pos">${r['avg_win']:.2f}</span> / <span class="neg">${r['avg_loss']:.2f}</span></div></div>
    <div class="card"><div class="k">Expectancy</div><div class="v {'pos' if r['expectancy']>=0 else 'neg'}">${r['expectancy']:.2f}</div></div>
    <div class="card"><div class="k">Avg Realized R</div><div class="v">{r['avg_realized_r']:+.2f}R</div></div>
    <div class="card"><div class="k">Commission</div><div class="v">${r['commission_total']:.2f}</div></div>
    <div class="card"><div class="k">Win / Loss Streak</div><div class="v">{r['max_win_streak']} / {r['max_loss_streak']}</div></div>
    <div class="card"><div class="k">Gross Profit</div><div class="v pos">${r['total_profit']:.2f}</div></div>
    <div class="card"><div class="k">Gross Loss</div><div class="v neg">${r['total_loss']:.2f}</div></div>
    <div class="card"><div class="k">Evals</div><div class="v">{r['evals']}</div></div>
  </div>

  <div class="note">
    <b>Strategy rules:</b> Order Blocks on <b>H1 + H4 only</b> · H4 bias filters H1 OBs ·
    M1 entry = <b>liquidity sweep + displacement</b> (MSS/BOS <b>not</b> required) ·
    SL = <b>{rules.get('sl')}</b> · TP1 = {rules.get('tp1')} · TP2 = {rules.get('tp2')} ·
    Sessions: {rules.get('sessions')} · Max {rules.get('max_trades_session')} trades/session ·
    Risk {rules.get('risk_pct')}% · conf ≥ {rules.get('min_confidence')}<br/>
    <b>Exits:</b> {exit_txt}
  </div>

  <h2>Equity Curve</h2>
  {svg if svg else '<p class="sub">No equity samples</p>'}

  <div class="grid2">
    <div>
      <h2>Monthly P&amp;L</h2>
      <table>
        <thead><tr><th>Month</th><th>Net P&amp;L ($)</th></tr></thead>
        <tbody>{monthly_rows if monthly_rows else '<tr><td colspan="2">n/a</td></tr>'}</tbody>
      </table>
    </div>
    <div>
      <h2>Breakdowns</h2>
      {bucket_table("By OB Timeframe", r.get("by_ob_timeframe") or {})}
      {bucket_table("By Session", r.get("by_session") or {})}
      {bucket_table("By Direction", r.get("by_direction") or {})}
    </div>
  </div>

  <h2>Trade Log ({r['total_trades']} trades)</h2>
  <div class="scroll">
  <table>
    <thead><tr>
      <th>#</th><th>Time (UTC)</th><th>Side</th><th>OB</th><th>TF</th><th>H4</th>
      <th>Sess</th><th>M1 Model</th><th>FVG</th>
      <th>Entry</th><th>SL</th><th>TP1</th><th>TP2</th><th>RR</th>
      <th>Lots</th><th>Conf</th><th>Exit</th><th>Why</th><th>Net $</th>
    </tr></thead>
    <tbody>
      {trade_rows if trade_rows else '<tr><td colspan="19">No trades taken in period</td></tr>'}
    </tbody>
  </table>
  </div>

  <p class="footer">
    Custom report · skill <code>gold-htf-ob-m1-execution</code> ·
    standalone backtest (does not modify live AURUM bot) ·
    Bars M5={r['bars_m5']} H1={r['bars_h1']} H4={r['bars_h4']} LTF={r['bars_ltf']} ·
    Errors={r['errors']}
  </p>
</div>
</body></html>"""


def print_console_summary(r: Dict) -> None:
    print()
    print("=" * 68)
    print("BACKTEST SUMMARY · HTF OB + M1 EXECUTION")
    print("=" * 68)
    print(f"  Period        : {r['period_start'][:19]} → {r['period_end'][:19]}")
    print(f"  Symbol        : {r['symbol']}  |  LTF: {r.get('ltf_used')}")
    print(f"  Start capital : ${r['initial_balance']:.2f}")
    print(f"  Final balance : ${r['final_balance']:.2f}")
    print(f"  Net P&L       : ${r['total_pnl']:+.2f}  ({r['total_pnl_pct']:+.1f}%)")
    print(f"  Profit factor : {r['profit_factor']}")
    print(f"  Win rate      : {r['win_rate']}%  ({r['wins']}W / {r['losses']}L)")
    print(f"  Trades        : {r['total_trades']}  | Signals: {r['signals']}  | Evals: {r['evals']}")
    print(f"  Max DD        : {r['max_dd_pct']}% (${r['max_dd_usd']:.2f})")
    print(f"  Expectancy    : ${r['expectancy']:.2f}/trade  | Avg R: {r['avg_realized_r']:+.2f}")
    print(f"  Avg W/L       : ${r['avg_win']:.2f} / ${r['avg_loss']:.2f}")
    print(f"  Commission    : ${r['commission_total']:.2f}")
    print(f"  Exits         : {r.get('by_exit_reason')}")
    print(f"  Monthly       : {r.get('monthly_pnl')}")
    print("=" * 68)


def main():
    ap = argparse.ArgumentParser(description="HTF OB M1 · 6-month backtest")
    ap.add_argument("--balance", type=float, default=1000.0)
    ap.add_argument("--days", type=int, default=180)
    args = ap.parse_args()

    result = run_backtest(balance0=args.balance, days=args.days)
    print_console_summary(result)

    json_path = os.path.join(HERE, "gold_htf_ob_m1_6m_report.json")
    html_path = os.path.join(HERE, "gold_htf_ob_m1_6m_report.html")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, default=str)
    html = build_html(result)
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)

    print(f"\nJSON report : {json_path}")
    print(f"HTML report : {html_path}")
    print("Open the HTML file in a browser for the full customised report.")


if __name__ == "__main__":
    main()
