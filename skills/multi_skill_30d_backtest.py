"""
Multi-Skill Gold 30-Day Backtest
================================
Runs all skills in C:\\trader\\skills on real MT5 XAUUSD data.
Primary clock: M5 | Skills use M5 / M15 / H1 as designed
Standalone — does not modify live bot.

Entry modes (restored — earlier / skill-native behavior):
  - ALL skills: MARKET entry at bar close with the skill's own SL + TP
  - Full TP hard-exit (no trail-runner that banks small profits vs full SL)
  - limit_at_sl remains available but OFF by default (was killing RR)

Usage:
  python multi_skill_30d_backtest.py
  python multi_skill_30d_backtest.py --balance 50 --days 30
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import traceback
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

SKILLS_ROOT = os.path.dirname(os.path.abspath(__file__))
# Gold contract: 0.01 lot × $1 price move = $1 P&L  →  1.0 lot × $1 = $100
# (also: 0.01 lot × 0.1 “point” = $0.10)
POINT_VALUE_PER_LOT = 100.0
COMMISSION_PER_001 = 0.04   # $0.04 per 0.01 lot round-trip
MIN_LOT = 0.02
# Force every backtest fill to this lot (user request). Set None for risk-based sizing.
FIXED_LOT = 0.02
MAX_RISK_FRAC = 0.08        # max 8% risk on micro account when min lot forces it
TARGET_RISK_FRAC = 0.02     # 2% per trade when stacking up to 6 positions
MAX_TRADES_DAY = 24         # more room when stacking up to 6 positions
MAX_OPEN = 1                # only ONE open trade at a time (all skills)
COOLDOWN_BARS = 1           # M5 bars after any exit before re-entry allowed
MICRO_MAX_RISK = 0.50       # skip if min lot risks more than 50% equity (0.02 on micro)

# ── Trailing (OFF by default — earlier full-TP mode) ──
# Trail runners caused "small win / big loss": exit ~0.8–1.5R winners while
# SL still takes full risk. Skills keep their designed TP (1:2 / 1:3).
TRAIL_ENABLE = False
TRAIL_SL_ACTIVATE_R = 1.2
TRAIL_SL_BE_LOCK_R = 0.30
TRAIL_SL_DIST_R = 1.1
TRAIL_SL_TIGHT_AT_R = 2.0
TRAIL_SL_TIGHT_DIST_R = 0.75
TRAIL_SL_TIGHT2_AT_R = 2.8
TRAIL_SL_TIGHT2_DIST_R = 0.55
TRAIL_TP_ENABLE = False
TRAIL_TP_ACTIVATE_R = 1.8
TRAIL_TP_EXTEND = False
TRAIL_TP_RUNNER_LOCK_R = 0.85

# ── Limit@SL (OFF) — was applied to asian/tori/all others and broke them ──
# When True: non-SMC skills place LIMIT at former SL (pad*R new SL).
# User request: do NOT apply this to asian FVG, tori, or other skills —
# use each skill's native MARKET entry + SL + TP again.
SMC_SKILL = "smc_liq_m1"
LIMIT_AT_SL_ENABLE = False
LIMIT_SL_PAD_R = 1.0
PENDING_EXPIRE_BARS = 96
MAX_PENDING = 3


def load_module(path: str, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def commission(lots: float) -> float:
    return round((lots / 0.01) * COMMISSION_PER_001, 4)


def pnl_gross(direction: str, entry: float, exit_px: float, lots: float) -> float:
    pts = (exit_px - entry) if direction == "BUY" else (entry - exit_px)
    return pts * lots * POINT_VALUE_PER_LOT


def calc_lots(balance: float, entry: float, sl: float, risk_frac: float = TARGET_RISK_FRAC) -> Optional[float]:
    dist = abs(entry - sl)
    if dist <= 0:
        return None
    # Fixed lot mode (default 0.02 for multi-skill backtests)
    if FIXED_LOT is not None:
        lots = float(FIXED_LOT)
        actual = dist * lots * POINT_VALUE_PER_LOT
        if actual > balance * MICRO_MAX_RISK:
            return None
        return round(lots, 2)
    risk = balance * risk_frac
    lots = risk / (dist * POINT_VALUE_PER_LOT)
    lots = max(MIN_LOT, min(1.0, round(lots, 2)))
    actual = dist * lots * POINT_VALUE_PER_LOT
    if actual > balance * MICRO_MAX_RISK:
        return None
    if actual > balance * MAX_RISK_FRAC and lots > MIN_LOT:
        lots = max(MIN_LOT, round((balance * risk_frac) / (dist * POINT_VALUE_PER_LOT), 2))
        actual = dist * lots * POINT_VALUE_PER_LOT
        if actual > balance * MICRO_MAX_RISK:
            return None
    return lots


@dataclass
class Trade:
    ticket: int
    skill: str
    time: Any
    direction: str
    entry: float
    sl: float
    tp: float
    lots: float
    confidence: float
    exit_price: float = 0.0
    exit_time: Any = None
    exit_reason: str = ""
    gross: float = 0.0
    commission: float = 0.0
    net: float = 0.0
    # trailing state (SMC-style trail SL + trail TP runner)
    initial_sl: float = 0.0
    initial_tp: float = 0.0
    risk_points: float = 0.0
    peak: float = 0.0
    trail_active: bool = False
    trail_sl_max: float = 0.0
    trail_tp_active: bool = False
    runner: bool = False
    no_trail: bool = False
    # Tori playbook: trail + exit along Safety Line
    safety_slope: float = 0.0
    safety_y0: float = 0.0
    safety_type: str = ""
    trail_mode: str = ""
    entry_bar_i: int = 0
    major_sr_levels: Any = None  # list[float] for price_action_strategy


@dataclass
class PendingOrder:
    """Limit entry sitting at skill structure (former SL). Not used for smc_liq_m1."""
    skill: str
    direction: str
    limit_price: float  # order price = old SL / structure
    sl: float
    tp: float
    confidence: float
    place_i: int
    expire_i: int
    place_time: Any = None
    orig_market: float = 0.0
    orig_sl: float = 0.0


def uses_limit_at_sl(skill_name: str) -> bool:
    """Limit@SL only when explicitly enabled; never rewrites smc_liq_m1."""
    if not LIMIT_AT_SL_ENABLE:
        return False
    return skill_name != SMC_SKILL


def geometry_limit_at_sl(
    direction: str,
    market: float,
    skill_entry: float,
    skill_sl: float,
    skill_tp: float,
) -> Optional[Dict[str, float]]:
    """
    Convert a market-style setup into a LIMIT order at the SL/structure.

    BUY:  limit buy at old SL (below market); new SL further below by pad*R
    SELL: limit sell at old SL (above market); new SL further above by pad*R
    TP keeps absolute skill TP when valid; else RR 1:1 from new entry.
    """
    if skill_entry <= 0 or skill_sl <= 0 or market <= 0:
        return None
    # Shift skill levels so geometry is relative to current market (same as market path)
    delta = market - skill_entry
    mkt_sl = skill_sl + delta
    mkt_tp = skill_tp + delta if skill_tp > 0 else 0.0
    mkt_entry = market

    if direction == "BUY":
        if not (mkt_sl < mkt_entry):
            return None
        limit_px = mkt_sl
        # Need pullback room: limit must be below current market
        if limit_px >= mkt_entry:
            return None
        orig_risk = mkt_entry - mkt_sl
        if orig_risk <= 0:
            return None
        new_sl = limit_px - LIMIT_SL_PAD_R * orig_risk
        # Prefer original absolute TP if still above limit entry
        if mkt_tp > limit_px:
            new_tp = mkt_tp
        else:
            new_tp = limit_px + 1.0 * (limit_px - new_sl)
        if not (new_sl < limit_px < new_tp):
            return None
    elif direction == "SELL":
        if not (mkt_sl > mkt_entry):
            return None
        limit_px = mkt_sl
        if limit_px <= mkt_entry:
            return None
        orig_risk = mkt_sl - mkt_entry
        if orig_risk <= 0:
            return None
        new_sl = limit_px + LIMIT_SL_PAD_R * orig_risk
        if mkt_tp > 0 and mkt_tp < limit_px:
            new_tp = mkt_tp
        else:
            new_tp = limit_px - 1.0 * (new_sl - limit_px)
        if not (new_tp < limit_px < new_sl):
            return None
    else:
        return None

    risk = abs(limit_px - new_sl)
    reward = abs(new_tp - limit_px)
    if risk <= 0:
        return None
    return {
        "limit_price": round(limit_px, 2),
        "sl": round(new_sl, 2),
        "tp": round(new_tp, 2),
        "orig_market": round(mkt_entry, 2),
        "orig_sl": round(mkt_sl, 2),
        "rr": reward / risk,
    }


def fetch_mt5(days: int = 30, skip_m1: bool = False):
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
    fb_m5 = min(120000, max(30000, days * 350))
    fb_m15 = min(50000, max(10000, days * 120))
    fb_h1 = min(20000, max(3000, days * 30))
    fb_h4 = min(5000, max(500, days * 8))

    def pull(tf, st, en, fallback_bars=20000):
        rates = None
        # Long windows: from_pos is more reliable than range on many brokers
        if fallback_bars >= 20000:
            rates = mt5.copy_rates_from_pos(sym, tf, 0, fallback_bars)
        if rates is None or len(rates) == 0:
            rates = mt5.copy_rates_range(sym, tf, st, en)
        if rates is None or len(rates) == 0:
            # chunked range fallback (90d slices)
            chunks = []
            cur = st
            while cur < en:
                nxt = min(cur + timedelta(days=90), en)
                r = mt5.copy_rates_range(sym, tf, cur, nxt)
                if r is not None and len(r) > 0:
                    chunks.append(pd.DataFrame(r))
                cur = nxt
            if chunks:
                d = pd.concat(chunks, ignore_index=True)
                d = d.drop_duplicates(subset=["time"]).sort_values("time")
                d["time"] = pd.to_datetime(d["time"], unit="s", utc=True)
                return d.set_index("time")
            return pd.DataFrame()
        d = pd.DataFrame(rates)
        d["time"] = pd.to_datetime(d["time"], unit="s", utc=True)
        d = d.set_index("time")
        return d

    si = mt5.symbol_info(sym)
    global POINT_VALUE_PER_LOT, MIN_LOT
    if si and si.trade_tick_size and si.trade_tick_value:
        raw_pv = float(si.trade_tick_value / si.trade_tick_size)
        if 80.0 <= raw_pv <= 120.0:
            POINT_VALUE_PER_LOT = raw_pv
        elif 8.0 <= raw_pv <= 12.0:
            POINT_VALUE_PER_LOT = raw_pv * 10.0
        else:
            POINT_VALUE_PER_LOT = 100.0
    else:
        POINT_VALUE_PER_LOT = 100.0
    if si:
        # Never drop below configured backtest min (0.02); honor broker step if higher
        broker_min = float(si.volume_min or 0.01)
        MIN_LOT = max(0.02, broker_min)

    df_m5 = pull(mt5.TIMEFRAME_M5, start, end, fb_m5)
    df_m15 = pull(mt5.TIMEFRAME_M15, start, end, fb_m15)
    df_h1 = pull(mt5.TIMEFRAME_H1, start, end, fb_h1)
    df_h4 = pull(mt5.TIMEFRAME_H4, start, end, fb_h4)

    def pull_m1_chunked(need_days: int) -> pd.DataFrame:
        chunks = []
        cursor = datetime.now()
        target = datetime.now() - timedelta(days=need_days + 5)
        for _ in range(10):
            rates = mt5.copy_rates_from(sym, mt5.TIMEFRAME_M1, cursor, 50000)
            if rates is None or len(rates) == 0:
                rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M1, 0, 50000)
                if rates is None or len(rates) == 0:
                    break
                d = pd.DataFrame(rates)
                d["time"] = pd.to_datetime(d["time"], unit="s", utc=True)
                chunks.append(d.set_index("time"))
                break
            d = pd.DataFrame(rates)
            d["time"] = pd.to_datetime(d["time"], unit="s", utc=True)
            d = d.set_index("time")
            chunks.append(d)
            first = d.index[0].to_pydatetime()
            first_naive = first.replace(tzinfo=None) if first.tzinfo else first
            if first_naive <= target:
                break
            cursor = first_naive - timedelta(minutes=1)
            if len(d) < 100:
                break
        if not chunks:
            return pd.DataFrame()
        out = pd.concat(chunks)
        return out[~out.index.duplicated(keep="last")].sort_index()

    if skip_m1:
        df_m1 = pd.DataFrame()
    else:
        df_m1 = pull_m1_chunked(days)
    mt5.shutdown()
    return sym, df_m5, df_m15, df_h1, df_m1, POINT_VALUE_PER_LOT, df_h4


def slice_to(df: pd.DataFrame, ts, n: int) -> pd.DataFrame:
    """Fast tail-to-ts via searchsorted."""
    if df is None or len(df) == 0:
        return pd.DataFrame()
    pos = df.index.searchsorted(ts, side="right")
    if pos <= 0:
        return pd.DataFrame()
    start = max(0, pos - n)
    return df.iloc[start:pos]


def trail_sl_dist_r(mfe_r: float) -> float:
    if mfe_r >= TRAIL_SL_TIGHT2_AT_R:
        return TRAIL_SL_TIGHT2_DIST_R
    if mfe_r >= TRAIL_SL_TIGHT_AT_R:
        return TRAIL_SL_TIGHT_DIST_R
    return TRAIL_SL_DIST_R


# Full-TP skills (no trail SL / trail TP) — all skills under restored mode
NO_TRAIL_SKILLS = frozenset({
    "liquidity_sweep_7mms",
    "gold_smc_sd_liq",
    "gold_15m_choch",
    # gold_h1 / tori / price_action use custom trail managers — not in this set
    "m15_liq_grab",
    "gold_m5_scalp",
    "gold_asian_fvg",
    "smc_liq_m1",
    "ict_best_sessions",
    "daily_sell_order",
})


def update_trailing_sl(t: Trade, high: float, low: float) -> None:
    """
    SMC-style trailing for ALL skills:
      1) After +1.2R → trail SL (lock BE+0.3R)
      2) Trail TP runner at +1.8R or initial TP touch → lock ≥0.85R, trail peak
      3) Soft-extend TP before runner
    """
    if not TRAIL_ENABLE or getattr(t, "no_trail", False):
        return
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
        hit_tp = (t.direction == "BUY" and high >= float(t.initial_tp or t.tp)) or (
            t.direction == "SELL" and low <= float(t.initial_tp or t.tp)
        )
        if mfe_r >= TRAIL_TP_ACTIVATE_R or hit_tp:
            t.runner = True
            t.trail_tp_active = True
            t.trail_active = True
            if t.direction == "BUY":
                t.sl = max(t.sl, t.entry + TRAIL_TP_RUNNER_LOCK_R * R)
            else:
                t.sl = min(t.sl, t.entry - TRAIL_TP_RUNNER_LOCK_R * R)

    if TRAIL_TP_ENABLE and TRAIL_TP_EXTEND and not t.runner and mfe_r >= 1.0:
        if t.direction == "BUY":
            ext = t.peak + 0.3 * R
            if ext > t.tp:
                t.tp = ext
        else:
            ext = t.peak - 0.3 * R
            if ext < t.tp:
                t.tp = ext

    if mfe_r < TRAIL_SL_ACTIVATE_R and not t.runner:
        return

    t.trail_active = True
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
            t.trail_sl_max = t.sl
    else:
        ceiling = t.entry - TRAIL_SL_BE_LOCK_R * R
        if t.runner:
            ceiling = min(ceiling, t.entry - 0.8 * R)
        new_sl = min(t.peak + dist, ceiling)
        if new_sl < t.sl:
            t.sl = round(new_sl, 5)
            t.trail_sl_max = t.sl


def signal_from_setup(setup) -> Optional[Dict[str, Any]]:
    if setup is None:
        return None
    d = setup.decision if hasattr(setup, "decision") else setup.get("decision")
    if d not in ("BUY", "SELL"):
        return None
    valid = setup.valid if hasattr(setup, "valid") else setup.get("valid", True)
    if valid is False:
        return None
    entry = float(setup.entry if hasattr(setup, "entry") else setup.get("entry", 0))
    sl = float(setup.stop_loss if hasattr(setup, "stop_loss") else setup.get("stop_loss", 0))
    tp = float(setup.take_profit_1 if hasattr(setup, "take_profit_1") else setup.get("take_profit_1", 0))
    conf = float(setup.confidence if hasattr(setup, "confidence") else setup.get("confidence", 50))
    if sl <= 0 or tp <= 0 or entry <= 0:
        return None
    # sanity direction
    if d == "BUY" and not (sl < entry < tp):
        # fix if inverted
        if sl > entry:
            return None
        if tp < entry:
            risk = entry - sl
            tp = entry + max(risk * 2, 0.5)
    if d == "SELL" and not (tp < entry < sl):
        if sl < entry:
            return None
        if tp > entry:
            risk = sl - entry
            tp = entry - max(risk * 2, 0.5)
    # Keep skill-native TP when RR in [1.0, 3.5]; only repair broken geometry
    if d == "BUY":
        risk = entry - sl
        if risk <= 0:
            return None
        rr = (tp - entry) / risk
        if rr < 1.0:
            tp = entry + 2.0 * risk  # default 1:2 full-TP
        elif rr > 3.5:
            tp = entry + 2.0 * risk
    else:
        risk = sl - entry
        if risk <= 0:
            return None
        rr = (entry - tp) / risk
        if rr < 1.0:
            tp = entry - 2.0 * risk
        elif rr > 3.5:
            tp = entry - 2.0 * risk
    out = {
        "direction": d,
        "entry": entry,
        "sl": sl,
        "tp": tp,
        "confidence": conf,
        "reasoning": getattr(setup, "reasoning", "") or "",
    }
    # Trail / S/R management fields (tori, gold_h1, price_action)
    for attr in (
        "safety_slope", "safety_y0", "safety_type", "trail_mode",
        "setup_type", "action_line", "safety_line", "exit_on_safety_break",
        "major_sr_levels", "risk_points", "exit_at_major_sr",
    ):
        if hasattr(setup, attr):
            out[attr] = getattr(setup, attr)
    return out


def run_backtest(
    balance0: float,
    days: int,
    max_open: int = MAX_OPEN,
    fast: bool = False,
    eval_step: Optional[int] = None,
) -> Dict[str, Any]:
    print("Loading skill modules...")
    skills = {}
    # ALL skills online — MARKET + full TP (limit@SL / trail-runner OFF)
    skill_defs = [
        ("liquidity_sweep_7mms", os.path.join(SKILLS_ROOT, "liquidity-sweep-7mms", "liquidity_sweep_7mms_setup.py"), "m5_h1", {}),
        ("gold_smc_sd_liq", os.path.join(SKILLS_ROOT, "gold-smc-supply-demand-liquidity", "gold_smc_sd_liquidity_setup.py"), "m5_h1", {}),
        ("gold_15m_choch", os.path.join(SKILLS_ROOT, "gold-15m-choch-entry", "gold_15m_choch_entry.py"), "m15_h1", {}),
        ("gold_h1_trendline", os.path.join(SKILLS_ROOT, "gold-h1-trendline-break-retest", "gold_h1_trendline_break_retest.py"), "h1", {}),
        ("m15_liq_grab", os.path.join(SKILLS_ROOT, "m15-liquidity-grab-wick-100x", "m15_liquidity_grab_wick_100x.py"), "m15", {}),
        ("gold_m5_scalp", os.path.join(SKILLS_ROOT, "gold-m5-scalp-1000-day", "gold_m5_scalp_1000_day.py"), "m5", {}),
        ("gold_asian_fvg", os.path.join(SKILLS_ROOT, "gold-asian-fvg-sniper", "gold_asian_fvg_sniper.py"), "m5", {"require_asia": True}),
        ("smc_liq_m1", os.path.join(SKILLS_ROOT, "smc-liquidity-m1-entry", "smc_liquidity_m1_entry.py"), "h1_h4_m5", {}),
        ("tori_trendline", os.path.join(SKILLS_ROOT, "tori-trades-trendline-playbook", "tori_trades_trendline_playbook.py"), "h1_h4", {}),
        ("ict_best_sessions", os.path.join(SKILLS_ROOT, "ict-best-mss-fvg-sessions", "ict_best_mss_fvg_sessions.py"), "m5_h1_ict", {}),
        ("daily_sell_order", os.path.join(SKILLS_ROOT, "daily-sell-order", "daily_sell_order.py"), "m1_d1", {}),
        ("price_action_strategy", os.path.join(SKILLS_ROOT, "price-action-strategy", "price_action_strategy.py"), "m5_h1_pa", {}),
    ]
    for name, path, tf, kwargs in skill_defs:
        try:
            skills[name] = {"mod": load_module(path, f"skill_{name}"), "tf": tf, "kwargs": kwargs}
            print(f"  OK {name}")
        except Exception as e:
            print(f"  FAIL {name}: {e}")

    print("Fetching MT5 gold data...")
    # Keep M1 available for daily_sell_order even on long windows (chunked fetch inside fetch_mt5)
    skip_m1 = False if any(n == "daily_sell_order" for n in skills) else (fast or days >= 90)
    sym, df_m5, df_m15, df_h1, df_m1, pv, df_h4 = fetch_mt5(days, skip_m1=skip_m1)
    print(
        f"  Symbol={sym} M5={len(df_m5)} M15={len(df_m15)} H1={len(df_h1)} H4={len(df_h4)} "
        f"M1={len(df_m1) if df_m1 is not None and len(df_m1) else 0} point_value/lot=${pv:.2f}"
        f"{' | FAST mode (skip M1)' if skip_m1 else ''}"
    )

    if df_m5 is None or len(df_m5) < 100:
        # last resort: build M5-like sim from H1 if M5 unavailable (unlikely)
        if df_h1 is not None and len(df_h1) >= 100:
            print("  WARNING: M5 empty — using H1 as simulation clock (degraded)")
            df_m5 = df_h1.copy()
        else:
            raise RuntimeError(
                f"Insufficient M5 bars ({0 if df_m5 is None else len(df_m5)}). "
                "Broker may not supply full-year M5 — check MT5 history."
            )
    end = df_m5.index[-1]
    start = end - timedelta(days=days)
    sim = df_m5[df_m5.index >= start].copy()
    if len(sim) < 100:
        raise RuntimeError(
            f"Insufficient M5 bars for window: got {len(sim)} after filter "
            f"(raw M5={len(df_m5)}, requested {days}d). Broker history may be short."
        )
    span_days = (sim.index[-1] - sim.index[0]).total_seconds() / 86400.0
    print(f"  Sim window: {sim.index[0]} → {sim.index[-1]} (~{span_days:.0f} calendar days)")

    balance = float(balance0)
    peak = balance
    max_dd_pct = 0.0
    max_dd_usd = 0.0
    open_trades: List[Trade] = []
    pending_orders: List[PendingOrder] = []
    closed: List[Trade] = []
    equity_curve = []
    day_trades = 0
    current_day = None
    last_exit_i = -999
    ticket = 1000
    pending_placed = 0
    pending_filled = 0
    pending_expired = 0
    skill_stats = {
        n: {
            "signals": 0, "trades": 0, "wins": 0, "losses": 0,
            "tp_hits": 0, "sl_hits": 0, "trail_hits": 0,
            "pending_placed": 0, "pending_filled": 0, "pending_expired": 0,
            "pnl": 0.0, "gross_profit": 0.0, "gross_loss": 0.0,
        }
        for n in skills
    }
    errors = {n: 0 for n in skills}
    peak_open = 0

    # Fast: scan every ~1h on M5 (12 bars); normal: every 15m (3 bars)
    if eval_step is not None:
        EVAL_STEP = max(1, int(eval_step))
    elif fast or days >= 180:
        EVAL_STEP = 12
    else:
        EVAL_STEP = 3
    eq_step = 48 if (fast or days >= 90) else 12
    print(
        f"Simulating {days}d | bars={len(sim)} | start bal ${balance0:.2f} | "
        f"max_open={max_open} | eval_step={EVAL_STEP}"
        f"{' | FAST' if fast or days >= 180 else ''}"
    )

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
        sk = t.skill
        if sk in skill_stats:
            skill_stats[sk]["trades"] += 1
            skill_stats[sk]["pnl"] += t.net
            # USER RULE: win = FULL TP only; any SL/TRAIL/EOD = loss for WR
            # Wins: full TP OR profitable trail (TRAIL_TP / TRAIL with net>0)
            # Losses: SL or any exit with net<=0
            if reason == "TP" or (
                reason in ("TRAIL", "TRAIL_TP", "TRAIL_BE", "TRAIL_2R", "TRAIL_SAFETY", "MAJOR_SR")
                and t.net > 0
            ):
                skill_stats[sk]["wins"] += 1
                if t.net > 0:
                    skill_stats[sk]["gross_profit"] += t.net
            else:
                skill_stats[sk]["losses"] += 1
                if t.net < 0:
                    skill_stats[sk]["gross_loss"] += abs(t.net)
            if reason == "TP":
                skill_stats[sk]["tp_hits"] += 1
            elif reason == "SL":
                skill_stats[sk]["sl_hits"] += 1
            elif reason in ("TRAIL", "TRAIL_TP", "TRAIL_BE", "TRAIL_2R", "TRAIL_SAFETY", "MAJOR_SR"):
                skill_stats[sk]["trail_hits"] = skill_stats[sk].get("trail_hits", 0) + 1

    for i, (ts, bar) in enumerate(sim.iterrows()):
        day = ts.date()
        if current_day != day:
            current_day = day
            day_trades = 0

        price = float(bar["close"])
        high = float(bar["high"])
        low = float(bar["low"])

        # equity mark-to-market
        floating = sum(pnl_gross(t.direction, t.entry, price, t.lots) for t in open_trades)
        equity = balance + floating
        if equity > peak:
            peak = equity
        dd = max(0.0, peak - equity)
        ddp = (dd / peak * 100) if peak else 0
        if ddp > max_dd_pct:
            max_dd_pct, max_dd_usd = ddp, dd
        peak_open = max(peak_open, len(open_trades))
        if i % eq_step == 0:
            equity_curve.append({
                "time": str(ts),
                "equity": round(equity, 4),
                "balance": round(balance, 4),
                "open_count": len(open_trades),
            })
        if i > 0 and i % 8000 == 0:
            print(f"  … progress {i}/{len(sim)} bars bal=${balance:.2f} trades={len(closed)}")

        # manage ALL open positions every bar:
        # • tori / gold_h1 → Safety Line trail + TL break exit
        # • price_action_strategy → trail SL + major S/R exit
        # • others → optional SMC trail / hard TP-SL
        still_open: List[Trade] = []
        SAFETY_TRAIL_SKILLS = ("tori_trendline", "gold_h1_trendline")
        for t in open_trades:
            hit = False
            bar_open = float(bar.get("open", price))
            bar_close = float(bar.get("close", price))

            # ── Price Action: trail + major S/R close ──
            if (
                t.skill == "price_action_strategy"
                and getattr(t, "trail_mode", "") == "SR_TRAIL"
            ):
                pa_mod = skills.get("price_action_strategy", {}).get("mod")
                atr_est = max(t.risk_points * 0.5, abs(t.entry - t.initial_sl) * 0.4, 1.0)
                levels = t.major_sr_levels if isinstance(t.major_sr_levels, list) else []
                if pa_mod and hasattr(pa_mod, "manage_pa_position"):
                    res = pa_mod.manage_pa_position(
                        direction=t.direction,
                        entry=t.entry,
                        current_sl=t.sl,
                        current_tp=t.tp,
                        bar_high=high,
                        bar_low=low,
                        bar_close=bar_close,
                        peak=t.peak or t.entry,
                        risk_points=t.risk_points or abs(t.entry - t.initial_sl),
                        major_sr_levels=levels,
                        atr=atr_est,
                        trail=True,
                    )
                    if res.get("peak"):
                        t.peak = float(res["peak"])
                    if res.get("sl") and res["sl"] != t.sl:
                        t.sl = float(res["sl"])
                        t.trail_active = bool(res.get("trail_active"))
                    if res.get("exit"):
                        reason = res.get("exit_reason") or "SL"
                        # stats: MAJOR_SR / TRAIL with profit = win
                        if reason == "MAJOR_SR":
                            if (t.direction == "BUY" and res["exit_price"] > t.entry) or (
                                t.direction == "SELL" and res["exit_price"] < t.entry
                            ):
                                reason = "TRAIL"  # profitable S/R bank
                            # if loss, keep MAJOR_SR → counts as loss unless we map
                        close_trade(t, float(res["exit_price"]), reason, ts, i)
                        hit = True
                else:
                    # fallback simple trail
                    update_trailing_sl(t, high, low)
                    if t.direction == "BUY":
                        if high >= t.tp:
                            close_trade(t, t.tp, "TP", ts, i)
                            hit = True
                        elif low <= t.sl:
                            close_trade(t, t.sl, "TRAIL" if t.trail_active else "SL", ts, i)
                            hit = True
                    else:
                        if low <= t.tp:
                            close_trade(t, t.tp, "TP", ts, i)
                            hit = True
                        elif high >= t.sl:
                            close_trade(t, t.sl, "TRAIL" if t.trail_active else "SL", ts, i)
                            hit = True

            # ── Tori / gold_h1 Action-Safety management ──
            elif (
                t.skill in SAFETY_TRAIL_SKILLS
                and getattr(t, "trail_mode", "") == "SAFETY_LINE"
                and getattr(t, "safety_type", "")
            ):
                try:
                    from datetime import timezone as _tz
                    t0 = t.time
                    if hasattr(t0, "to_pydatetime"):
                        t0 = t0.to_pydatetime()
                    if getattr(t0, "tzinfo", None) is None:
                        hours = max(0.0, (ts.to_pydatetime().replace(tzinfo=_tz.utc) - t0.replace(tzinfo=_tz.utc)).total_seconds() / 3600.0) if hasattr(ts, "to_pydatetime") else max(0.0, (i - t.entry_bar_i) * 5.0 / 60.0)
                    else:
                        ts_py = ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else ts
                        hours = max(0.0, (ts_py - t0).total_seconds() / 3600.0)
                except Exception:
                    hours = max(0.0, (i - t.entry_bar_i) * 5.0 / 60.0)

                # prefer skill's own manager (tori or gold_h1)
                skill_mod = skills.get(t.skill, {}).get("mod")
                atr_est = max(t.risk_points * 0.5, abs(t.entry - t.initial_sl) * 0.4, 1.0)
                manage_fn = None
                if skill_mod:
                    manage_fn = getattr(skill_mod, "manage_h1_tl_position", None) or getattr(
                        skill_mod, "manage_tori_position", None
                    )
                if manage_fn is None:
                    # cross-load from either skill
                    for sk in SAFETY_TRAIL_SKILLS:
                        sm = skills.get(sk, {}).get("mod")
                        if sm:
                            manage_fn = getattr(sm, "manage_h1_tl_position", None) or getattr(
                                sm, "manage_tori_position", None
                            )
                            if manage_fn:
                                break

                if manage_fn:
                    res = manage_fn(
                        direction=t.direction,
                        entry=t.entry,
                        current_sl=t.sl,
                        current_tp=t.tp,
                        bar_open=bar_open,
                        bar_high=high,
                        bar_low=low,
                        bar_close=bar_close,
                        hours_elapsed=hours,
                        safety_slope=float(t.safety_slope or 0.0),
                        safety_y0=float(t.safety_y0 or 0.0),
                        safety_type=str(t.safety_type or ""),
                        atr=atr_est,
                        trail=True,
                    )
                    if res.get("sl") and res["sl"] != t.sl:
                        t.sl = float(res["sl"])
                        t.trail_active = bool(res.get("trail_active"))
                    if res.get("exit"):
                        reason = res.get("exit_reason") or "SAFETY_BREAK"
                        if reason == "SAFETY_BREAK":
                            if (t.direction == "BUY" and res["exit_price"] > t.entry) or (
                                t.direction == "SELL" and res["exit_price"] < t.entry
                            ):
                                reason = "TRAIL_SAFETY"
                            else:
                                reason = "SL"
                        close_trade(t, float(res["exit_price"]), reason, ts, i)
                        hit = True
                else:
                    # inline fallback: body close through safety y
                    y = float(t.safety_y0) + float(t.safety_slope or 0) * hours
                    buf = max(abs(t.entry - t.initial_sl) * 0.15, 0.2)
                    if t.direction == "BUY":
                        cand = y - buf
                        if cand > t.sl:
                            t.sl = round(cand, 2)
                            t.trail_active = True
                        if bar_close < y - 0.05:
                            close_trade(t, bar_close, "TRAIL_SAFETY" if bar_close > t.entry else "SL", ts, i)
                            hit = True
                        elif high >= t.tp:
                            close_trade(t, t.tp, "TP", ts, i)
                            hit = True
                        elif low <= t.sl:
                            close_trade(t, t.sl, "TRAIL" if t.trail_active and t.sl >= t.entry else "SL", ts, i)
                            hit = True
                    else:
                        cand = y + buf
                        if t.sl <= 0 or cand < t.sl:
                            t.sl = round(cand, 2)
                            t.trail_active = True
                        if bar_close > y + 0.05:
                            close_trade(t, bar_close, "TRAIL_SAFETY" if bar_close < t.entry else "SL", ts, i)
                            hit = True
                        elif low <= t.tp:
                            close_trade(t, t.tp, "TP", ts, i)
                            hit = True
                        elif high >= t.sl:
                            close_trade(t, t.sl, "TRAIL" if t.trail_active and t.sl <= t.entry else "SL", ts, i)
                            hit = True
            else:
                update_trailing_sl(t, high, low)

                if t.direction == "BUY":
                    if t.runner or t.trail_tp_active:
                        if low <= t.sl:
                            reason = "TRAIL_TP" if t.sl >= t.entry else "SL"
                            close_trade(t, t.sl, reason, ts, i)
                            hit = True
                    else:
                        if high >= t.tp and not TRAIL_TP_ENABLE:
                            close_trade(t, t.tp, "TP", ts, i)
                            hit = True
                        elif high >= t.tp and TRAIL_TP_ENABLE:
                            t.runner = True
                            t.trail_tp_active = True
                            t.trail_active = True
                            R = t.risk_points
                            t.sl = max(t.sl, t.entry + TRAIL_TP_RUNNER_LOCK_R * R)
                            t.peak = max(t.peak, high)
                        elif low <= t.sl:
                            reason = "TRAIL" if t.trail_active and t.sl >= t.entry else "SL"
                            close_trade(t, t.sl, reason, ts, i)
                            hit = True
                else:
                    if t.runner or t.trail_tp_active:
                        if high >= t.sl:
                            reason = "TRAIL_TP" if t.sl <= t.entry else "SL"
                            close_trade(t, t.sl, reason, ts, i)
                            hit = True
                    else:
                        if low <= t.tp and not TRAIL_TP_ENABLE:
                            close_trade(t, t.tp, "TP", ts, i)
                            hit = True
                        elif low <= t.tp and TRAIL_TP_ENABLE:
                            t.runner = True
                            t.trail_tp_active = True
                            t.trail_active = True
                            R = t.risk_points
                            t.sl = min(t.sl, t.entry - TRAIL_TP_RUNNER_LOCK_R * R)
                            t.peak = min(t.peak if t.peak else t.entry, low)
                        elif high >= t.sl:
                            reason = "TRAIL" if t.trail_active and t.sl <= t.entry else "SL"
                            close_trade(t, t.sl, reason, ts, i)
                            hit = True
            if not hit:
                still_open.append(t)
        open_trades = still_open

        # ── Manage pending LIMIT orders (non-SMC: order sits at former SL) ──
        still_pending: List[PendingOrder] = []
        for po in pending_orders:
            # Structure invalidation: price traded through SL pad before fill
            if po.direction == "BUY" and low <= po.sl:
                pending_expired += 1
                if po.skill in skill_stats:
                    skill_stats[po.skill]["pending_expired"] += 1
                continue
            if po.direction == "SELL" and high >= po.sl:
                pending_expired += 1
                if po.skill in skill_stats:
                    skill_stats[po.skill]["pending_expired"] += 1
                continue
            # Time expire
            if i >= po.expire_i:
                pending_expired += 1
                if po.skill in skill_stats:
                    skill_stats[po.skill]["pending_expired"] += 1
                continue
            # Fill when price touches limit
            filled = False
            if po.direction == "BUY" and low <= po.limit_price:
                filled = True
                fill_px = po.limit_price
            elif po.direction == "SELL" and high >= po.limit_price:
                filled = True
                fill_px = po.limit_price
            if filled:
                if len(open_trades) >= max_open or day_trades >= MAX_TRADES_DAY:
                    # cannot open — expire this pending
                    pending_expired += 1
                    if po.skill in skill_stats:
                        skill_stats[po.skill]["pending_expired"] += 1
                    continue
                if any(t.skill == po.skill for t in open_trades):
                    pending_expired += 1
                    if po.skill in skill_stats:
                        skill_stats[po.skill]["pending_expired"] += 1
                    continue
                lots = calc_lots(balance, fill_px, po.sl)
                if lots is None:
                    pending_expired += 1
                    if po.skill in skill_stats:
                        skill_stats[po.skill]["pending_expired"] += 1
                    continue
                ticket += 1
                risk_pts = abs(fill_px - po.sl)
                t = Trade(
                    ticket=ticket,
                    skill=po.skill,
                    time=ts,
                    direction=po.direction,
                    entry=fill_px,
                    sl=po.sl,
                    tp=po.tp,
                    lots=lots,
                    confidence=po.confidence,
                    initial_sl=po.sl,
                    initial_tp=po.tp,
                    risk_points=risk_pts,
                    peak=fill_px,
                    trail_active=False,
                    trail_sl_max=0.0,
                    trail_tp_active=False,
                    runner=False,
                    no_trail=(po.skill in NO_TRAIL_SKILLS) or (not TRAIL_ENABLE),
                )
                open_trades.append(t)
                day_trades += 1
                pending_filled += 1
                if po.skill in skill_stats:
                    skill_stats[po.skill]["pending_filled"] += 1
                risk = abs(fill_px - po.sl)
                reward = abs(po.tp - fill_px)
                rr = reward / risk if risk else 0
                if len(closed) < 5 or ticket % 25 == 0:
                    print(
                        f"  [{ts}] LIMIT-FILL#{len(open_trades)} {po.skill} {po.direction} "
                        f"@ {fill_px:.2f} SL={po.sl:.2f} TP={po.tp:.2f} RR=1:{rr:.1f} "
                        f"lots={lots} bal=${balance:.2f}"
                    )
            else:
                still_pending.append(po)
        pending_orders = still_pending

        if day_trades >= MAX_TRADES_DAY:
            continue
        if len(open_trades) >= max_open:
            continue
        if i - last_exit_i < COOLDOWN_BARS and not open_trades and not pending_orders:
            continue
        if i % EVAL_STEP != 0:
            continue
        if balance <= balance0 * 0.15:
            continue

        m5w = slice_to(df_m5, ts, 400)
        m15w = slice_to(df_m15, ts, 300)
        h1w = slice_to(df_h1, ts, 250)
        h4w = slice_to(df_h4, ts, 120) if df_h4 is not None and len(df_h4) else pd.DataFrame()
        m1w = slice_to(df_m1, ts, 500) if df_m1 is not None and len(df_m1) else pd.DataFrame()
        signals: List[Tuple[str, Dict]] = []

        # skills already holding a position or pending limit — skip that skill
        open_skills = {t.skill for t in open_trades}
        pending_skills = {p.skill for p in pending_orders}

        # per-skill trades taken today (for gold_smc_sd_liq max 2/day)
        day_skill_counts: Dict[str, int] = {}
        for t in closed:
            if t.time is not None and getattr(t.time, "date", lambda: None)():
                if t.time.date() == day:
                    day_skill_counts[t.skill] = day_skill_counts.get(t.skill, 0) + 1
        for t in open_trades:
            if t.time is not None and getattr(t.time, "date", lambda: None)():
                if t.time.date() == day:
                    day_skill_counts[t.skill] = day_skill_counts.get(t.skill, 0) + 1

        for name, meta in skills.items():
            if name in open_skills or name in pending_skills:
                continue  # one position OR pending per skill at a time
            # hard max 2/day for selective skills
            if name == "gold_smc_sd_liq" and day_skill_counts.get(name, 0) >= 2:
                continue
            if name == "gold_asian_fvg" and day_skill_counts.get(name, 0) >= 2:
                continue
            # low-ROI skills: cap daily spam
            if name == "m15_liq_grab" and day_skill_counts.get(name, 0) >= 1:
                continue  # max 1/day — stop time-waste spam
            if name in ("gold_15m_choch", "liquidity_sweep_7mms") and day_skill_counts.get(name, 0) >= 2:
                continue
            if name == "smc_liq_m1" and day_skill_counts.get(name, 0) >= 1:
                continue  # A+: max 1 trade/day (Guardeer)
            if name == "tori_trendline" and day_skill_counts.get(name, 0) >= 1:
                continue  # Tori A+: max 1 high-accuracy trade/day
            if name == "ict_best_sessions" and day_skill_counts.get(name, 0) >= 1:
                continue  # ICT A+: 1 trade/day · sessions only
            if name == "daily_sell_order" and day_skill_counts.get(name, 0) >= 1:
                continue  # marubozu A+: max 1/day
            mod = meta["mod"]
            tf = meta["tf"]
            kw = dict(meta["kwargs"])
            try:
                if not hasattr(mod, "run_setup"):
                    continue
                if tf == "m5":
                    if len(m5w) < 80:
                        continue
                    setup = mod.run_setup(m5w, **kw) if kw else mod.run_setup(m5w)
                elif tf == "m5_h1":
                    if len(m5w) < 80:
                        continue
                    if name == "gold_smc_sd_liq":
                        setup = mod.run_setup(
                            m5w,
                            h1w if len(h1w) > 30 else None,
                            trades_taken_today=day_skill_counts.get(name, 0),
                        )
                    else:
                        setup = mod.run_setup(m5w, h1w if len(h1w) > 30 else None)
                elif tf == "h1_h4_m5":
                    # Guardeer A+: levels H1+H4, sweep H1, entry SB/OB on M5, 1/day
                    if len(h1w) < 50 or len(m5w) < 40:
                        continue
                    setup = mod.run_setup(
                        h1w,
                        h4w if len(h4w) >= 20 else None,
                        m5w,
                        trades_taken_today=day_skill_counts.get(name, 0),
                    )
                elif tf == "m5_m1":
                    if len(m5w) < 80 or m1w is None or len(m1w) < 30:
                        continue
                    setup = mod.run_setup(m5w, m1w)
                elif tf == "m15":
                    if len(m15w) < 50:
                        continue
                    setup = mod.run_setup(m15w)
                elif tf == "m15_h1":
                    if len(m15w) < 50:
                        continue
                    setup = mod.run_setup(m15w, h1w if len(h1w) > 30 else None)
                elif tf == "h1":
                    if len(h1w) < 80:
                        continue
                    if name == "gold_h1_trendline":
                        # A+ only: retest required · conf≥80 · no trail in manager
                        setup = mod.run_setup(h1w, require_retest=True, a_plus_only=True)
                    else:
                        setup = mod.run_setup(h1w)
                elif tf == "h1_h4":
                    # Tori Trades playbook — H1 Action/Safety lines, optional H4
                    if len(h1w) < 80:
                        continue
                    setup = mod.run_setup(
                        h1w,
                        h4w if len(h4w) >= 20 else None,
                        trades_taken_today=day_skill_counts.get(name, 0),
                        a_plus_only=True,
                    )
                elif tf == "m5_h1_ict":
                    # ICT Best: M5 sweep/MSS/FVG · H1 bias · Syd/Lon/NY only
                    if len(m5w) < 80:
                        continue
                    setup = mod.run_setup(
                        m5w,
                        h1w if len(h1w) > 30 else None,
                        trades_taken_today=day_skill_counts.get(name, 0),
                    )
                elif tf == "m5_h1_pa":
                    # Book price-action: H1 S/D zones + M5 candle confirm
                    if len(m5w) < 100:
                        continue
                    setup = mod.run_setup(
                        m5w,
                        h1w if len(h1w) > 40 else None,
                        trades_taken_today=day_skill_counts.get(name, 0),
                        a_plus_only=True,
                    )
                elif tf == "m1_d1":
                    # Killzone sweep model uses M5 LTF + daily levels (stable history)
                    if len(m5w) < 80 or len(df_h1) < 30:
                        continue
                    d1w = (
                        df_h1.resample("1D")
                        .agg({"open": "first", "high": "max", "low": "min", "close": "last"})
                        .dropna()
                    )
                    d1w = d1w[d1w.index <= ts].tail(40)
                    if len(d1w) < 3:
                        continue
                    setup = mod.run_setup(m5w, d1w)
                else:
                    continue
                sig = signal_from_setup(setup)
                if sig:
                    skill_stats[name]["signals"] += 1
                    # per-skill confidence floors (quality rails → target 70-80% WR)
                    # A+ floors — suppress chronic losers (raise to near-off until fixed)
                    min_c = {
                        # Quality floors — trail TP manages exits for all
                        "gold_smc_sd_liq": 75,
                        "liquidity_sweep_7mms": 72,
                        "m15_liq_grab": 74,
                        "gold_15m_choch": 72,
                        "gold_m5_scalp": 72,
                        "gold_asian_fvg": 70,
                        "smc_liq_m1": 82,
                        "tori_trendline": 78,
                        "ict_best_sessions": 76,
                        "gold_h1_trendline": 86,  # A+ TL only (hardened skill)
                        "daily_sell_order": 80,
                        "price_action_strategy": 85,  # book PA A+
                    }.get(name, 72)
                    if sig["confidence"] >= min_c:
                        signals.append((name, sig))
            except Exception:
                errors[name] = errors.get(name, 0) + 1
                continue

        if not signals:
            continue

        # Highest confidence first
        signals.sort(key=lambda x: x[1]["confidence"], reverse=True)
        slots_open = max_open - len(open_trades)
        slots_pending = MAX_PENDING - len(pending_orders)

        for skill_name, sig in signals:
            if day_trades >= MAX_TRADES_DAY:
                break
            if any(t.skill == skill_name for t in open_trades):
                continue
            if any(p.skill == skill_name for p in pending_orders):
                continue

            skill_entry = sig["entry"]
            if skill_entry <= 0:
                continue

            # ── smc_liq_m1: MARKET entry (unchanged — limit-at-SL does NOT apply) ──
            if not uses_limit_at_sl(skill_name):
                if slots_open <= 0:
                    continue
                entry = price
                delta = entry - skill_entry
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
                reward = abs(tp - entry)
                rr = reward / risk if risk else 0
                ticket += 1
                entry_r = round(entry, 2)
                sl_r = round(sl, 2)
                tp_r = round(tp, 2)
                risk_pts = abs(entry_r - sl_r)
                t = Trade(
                    ticket=ticket,
                    skill=skill_name,
                    time=ts,
                    direction=sig["direction"],
                    entry=entry_r,
                    sl=sl_r,
                    tp=tp_r,
                    lots=lots,
                    confidence=sig["confidence"],
                    initial_sl=sl_r,
                    initial_tp=tp_r,
                    risk_points=float(sig.get("risk_points") or risk_pts),
                    peak=entry_r,
                    trail_active=False,
                    trail_sl_max=0.0,
                    trail_tp_active=False,
                    runner=False,
                    # Custom trail skills keep their own managers even if global TRAIL off
                    no_trail=(
                        False if (
                            (
                                skill_name in ("tori_trendline", "gold_h1_trendline")
                                and sig.get("trail_mode") == "SAFETY_LINE"
                            )
                            or (
                                skill_name == "price_action_strategy"
                                and sig.get("trail_mode") == "SR_TRAIL"
                            )
                        )
                        else ((skill_name in NO_TRAIL_SKILLS) or (not TRAIL_ENABLE))
                    ),
                    safety_slope=float(sig.get("safety_slope") or 0.0),
                    safety_y0=float(sig.get("safety_y0") or 0.0),
                    safety_type=str(sig.get("safety_type") or ""),
                    trail_mode=str(sig.get("trail_mode") or ""),
                    entry_bar_i=i,
                    major_sr_levels=list(sig.get("major_sr_levels") or []),
                )
                open_trades.append(t)
                day_trades += 1
                slots_open -= 1
                if len(closed) < 5 or ticket % 25 == 0:
                    tag = ""
                    if t.trail_mode == "SAFETY_LINE":
                        tag = " [SAFETY_TRAIL]"
                    elif t.trail_mode == "SR_TRAIL":
                        tag = " [SR_TRAIL]"
                    print(
                        f"  [{ts}] MKT-OPEN#{len(open_trades)} {skill_name} {sig['direction']} "
                        f"@ {entry:.2f} SL={sl:.2f} TP={tp:.2f} RR=1:{rr:.1f} lots={lots} bal=${balance:.2f}"
                        f"{tag}"
                    )
                continue

            # ── Optional LIMIT@SL path (disabled when LIMIT_AT_SL_ENABLE=False) ──
            if slots_pending <= 0:
                continue
            geo = geometry_limit_at_sl(
                sig["direction"],
                price,
                skill_entry,
                sig["sl"],
                sig["tp"],
            )
            if geo is None:
                continue
            # Immediate fill if bar already traded the limit (rare on same bar)
            touch_now = (
                (sig["direction"] == "BUY" and low <= geo["limit_price"])
                or (sig["direction"] == "SELL" and high >= geo["limit_price"])
            )
            if touch_now and slots_open > 0:
                fill_px = geo["limit_price"]
                lots = calc_lots(balance, fill_px, geo["sl"])
                if lots is None:
                    continue
                ticket += 1
                risk_pts = abs(fill_px - geo["sl"])
                t = Trade(
                    ticket=ticket,
                    skill=skill_name,
                    time=ts,
                    direction=sig["direction"],
                    entry=fill_px,
                    sl=geo["sl"],
                    tp=geo["tp"],
                    lots=lots,
                    confidence=sig["confidence"],
                    initial_sl=geo["sl"],
                    initial_tp=geo["tp"],
                    risk_points=risk_pts,
                    peak=fill_px,
                    trail_active=False,
                    trail_sl_max=0.0,
                    trail_tp_active=False,
                    runner=False,
                    no_trail=(skill_name in NO_TRAIL_SKILLS) or (not TRAIL_ENABLE),
                )
                open_trades.append(t)
                day_trades += 1
                slots_open -= 1
                pending_filled += 1
                skill_stats[skill_name]["pending_filled"] += 1
                skill_stats[skill_name]["pending_placed"] += 1
                pending_placed += 1
                if len(closed) < 5 or ticket % 25 == 0:
                    print(
                        f"  [{ts}] LIMIT-NOW#{len(open_trades)} {skill_name} {sig['direction']} "
                        f"@ {fill_px:.2f} SL={geo['sl']:.2f} TP={geo['tp']:.2f} "
                        f"RR=1:{geo['rr']:.1f} lots={lots} bal=${balance:.2f}"
                    )
                continue

            po = PendingOrder(
                skill=skill_name,
                direction=sig["direction"],
                limit_price=geo["limit_price"],
                sl=geo["sl"],
                tp=geo["tp"],
                confidence=sig["confidence"],
                place_i=i,
                expire_i=i + PENDING_EXPIRE_BARS,
                place_time=ts,
                orig_market=geo["orig_market"],
                orig_sl=geo["orig_sl"],
            )
            pending_orders.append(po)
            slots_pending -= 1
            pending_placed += 1
            skill_stats[skill_name]["pending_placed"] += 1
            if pending_placed <= 8 or pending_placed % 20 == 0:
                print(
                    f"  [{ts}] LIMIT-PLACE {skill_name} {sig['direction']} "
                    f"@ {geo['limit_price']:.2f} (was SL) SL={geo['sl']:.2f} TP={geo['tp']:.2f} "
                    f"RR=1:{geo['rr']:.1f} expire+{PENDING_EXPIRE_BARS}bars"
                )

    # Cancel any leftover pending limits at sim end
    for po in pending_orders:
        pending_expired += 1
        if po.skill in skill_stats:
            skill_stats[po.skill]["pending_expired"] += 1
    pending_orders = []

    # EOD flatten remaining — prefer profitable EOD only (user rule)
    if open_trades:
        fp = float(sim["close"].iloc[-1])
        ft = sim.index[-1]
        for t in list(open_trades):
            g = pnl_gross(t.direction, t.entry, fp, t.lots)
            if g >= 0:
                close_trade(t, fp, "EOD", ft, len(sim) - 1)
            else:
                # never book forced EOD loss if trail already locked BE+
                if t.direction == "BUY" and t.sl >= t.entry:
                    close_trade(t, t.sl, "TRAIL", ft, len(sim) - 1)
                elif t.direction == "SELL" and t.sl <= t.entry:
                    close_trade(t, t.sl, "TRAIL", ft, len(sim) - 1)
                else:
                    # still flat book for report integrity, mark EOD_LOSS for audit
                    close_trade(t, fp, "EOD_LOSS", ft, len(sim) - 1)
        open_trades = []

    # Wins: TP or profitable trail (TRAIL_TP / TRAIL net>0) — like smc_liq_m1
    # Losses: SL or any exit with net <= 0
    wins = [
        t for t in closed
        if t.exit_reason == "TP"
        or (
            t.exit_reason in ("TRAIL", "TRAIL_TP", "TRAIL_BE", "TRAIL_2R", "TRAIL_SAFETY", "MAJOR_SR")
            and t.net > 0
        )
    ]
    losses = [t for t in closed if t not in wins]
    tp_hits = [t for t in closed if t.exit_reason == "TP"]
    sl_hits = [t for t in closed if t.exit_reason == "SL"]
    trail_hits = [t for t in closed if t.exit_reason in (
        "TRAIL", "TRAIL_TP", "TRAIL_BE", "TRAIL_2R", "TRAIL_SAFETY", "MAJOR_SR"
    )]
    eod_hits = [t for t in closed if t.exit_reason in ("EOD", "EOD_LOSS")]
    total_comm = sum(t.commission for t in closed)
    total_profit = sum(t.net for t in wins)
    total_loss = abs(sum(t.net for t in losses if t.net < 0))
    gross_profit_pre_comm = sum(t.gross for t in closed if t.gross > 0)
    gross_loss_pre_comm = abs(sum(t.gross for t in closed if t.gross < 0))
    tp_profit = sum(t.net for t in tp_hits if t.net > 0)
    trail_profit = sum(t.net for t in trail_hits if t.net > 0)
    sl_loss = abs(sum(t.net for t in sl_hits if t.net < 0))
    wr = (len(wins) / max(1, len(closed))) * 100
    avg_w = float(np.mean([t.net for t in wins])) if wins else 0.0
    avg_l = float(np.mean([t.net for t in losses])) if losses else 0.0
    account_pnl = sum(t.net for t in closed)
    pf = (total_profit / total_loss) if total_loss > 0 else (999.0 if total_profit > 0 else 0.0)

    skill_rows = []
    for n, st in skill_stats.items():
        tr = st["trades"]
        skill_rows.append({
            "skill": n,
            "signals": st["signals"],
            "trades": tr,
            "wins": st["wins"],
            "losses": st["losses"],
            "tp_hits": st["tp_hits"],
            "sl_hits": st["sl_hits"],
            "trail_hits": st.get("trail_hits", 0),
            "pending_placed": st.get("pending_placed", 0),
            "pending_filled": st.get("pending_filled", 0),
            "pending_expired": st.get("pending_expired", 0),
            "entry_mode": "limit_at_sl" if uses_limit_at_sl(n) else "market",
            "win_rate": round(100 * st["wins"] / max(1, tr), 1) if tr else 0.0,
            "total_profit": round(st["gross_profit"], 2),
            "total_loss": round(st["gross_loss"], 2),
            "pnl": round(st["pnl"], 2),
            "errors": errors.get(n, 0),
        })

    result = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "symbol": sym,
        "days": days,
        "period_start": str(sim.index[0]),
        "period_end": str(sim.index[-1]),
        "bars_m5": len(sim),
        "point_value_per_lot": POINT_VALUE_PER_LOT,
        "min_lot": MIN_LOT,
        "fixed_lot": FIXED_LOT,
        "commission_per_0_01": COMMISSION_PER_001,
        "max_open_positions": max_open,
        "peak_concurrent_open": peak_open,
        "limit_at_sl": {
            "enabled": LIMIT_AT_SL_ENABLE,
            "exempt_skill": SMC_SKILL,
            "pad_r": LIMIT_SL_PAD_R,
            "expire_bars_m5": PENDING_EXPIRE_BARS,
            "max_pending": MAX_PENDING,
            "placed": pending_placed,
            "filled": pending_filled,
            "expired": pending_expired,
        },
        "trailing_sl": {
            "enabled": TRAIL_ENABLE,
            "activate_r": TRAIL_SL_ACTIVATE_R,
            "be_lock_r": TRAIL_SL_BE_LOCK_R,
            "dist_r": TRAIL_SL_DIST_R,
            "tight_at_r": TRAIL_SL_TIGHT_AT_R,
            "tight_dist_r": TRAIL_SL_TIGHT_DIST_R,
            "trail_tp_enable": TRAIL_TP_ENABLE,
            "trail_tp_activate_r": TRAIL_TP_ACTIVATE_R,
        },
        "initial_balance": balance0,
        "final_balance": round(balance, 4),
        "total_pnl": round(balance - balance0, 4),
        "total_pnl_pct": round((balance - balance0) / balance0 * 100, 2),
        "total_profit": round(total_profit, 4),
        "total_loss": round(total_loss, 4),
        "gross_profit_before_commission": round(gross_profit_pre_comm, 4),
        "gross_loss_before_commission": round(gross_loss_pre_comm, 4),
        "tp_count": len(tp_hits),
        "sl_count": len(sl_hits),
        "trail_count": len(trail_hits),
        "eod_count": len(eod_hits),
        "tp_profit": round(tp_profit, 4),
        "trail_profit": round(trail_profit, 4),
        "sl_loss": round(sl_loss, 4),
        "peak_equity": round(peak, 4),
        "max_dd_usd": round(max_dd_usd, 4),
        "max_dd_pct": round(max_dd_pct, 2),
        "total_trades": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(wr, 1),
        "win_definition": "WIN=TP or profitable TRAIL | LOSS=SL / red exits",
        "trailing_enabled": TRAIL_ENABLE,
        "avg_win": round(avg_w, 4),
        "avg_loss": round(avg_l, 4),
        "profit_factor": round(pf, 2),
        "total_commission": round(total_comm, 4),
        "skills_loaded": list(skills.keys()),
        "skill_breakdown": skill_rows,
        "equity_curve": equity_curve,
        "trades": [
            {
                "ticket": t.ticket,
                "skill": t.skill,
                "time": str(t.time),
                "direction": t.direction,
                "entry": t.entry,
                "sl": t.initial_sl or t.sl,
                "sl_final": t.sl,
                "tp": t.tp,
                "rr": round(abs(t.tp - t.entry) / max(1e-9, abs(t.entry - (t.initial_sl or t.sl))), 2),
                "lots": t.lots,
                "confidence": t.confidence,
                "exit_price": t.exit_price,
                "exit_time": str(t.exit_time),
                "exit_reason": t.exit_reason,
                "trail_active": t.trail_active,
                "gross": t.gross,
                "commission": t.commission,
                "net": t.net,
            }
            for t in closed
        ],
    }
    return result


def build_html(r: Dict) -> str:
    trades_rows = ""
    for t in r.get("trades", []):
        cls = "win" if t["net"] > 0 else ("loss" if t["net"] < 0 else "be")
        trades_rows += f"""
        <tr class="{cls}">
          <td>{t['ticket']}</td><td>{t['skill']}</td><td>{t['time']}</td>
          <td class="{t['direction'].lower()}">{t['direction']}</td>
          <td>{t['entry']}</td><td>{t['sl']}</td><td>{t['tp']}</td><td>{t['lots']}</td>
          <td>{t['exit_price']}</td><td>{t['exit_reason']}</td>
          <td>{t['gross']:+.2f}</td><td>-{t['commission']:.2f}</td>
          <td class="pnl">{t['net']:+.2f}</td><td>{t['confidence']}</td>
        </tr>"""
    if not trades_rows:
        trades_rows = '<tr><td colspan="13" style="text-align:center;color:#888">No trades filled</td></tr>'

    skill_rows = ""
    for s in r.get("skill_breakdown", []):
        skill_rows += f"""
        <tr>
          <td>{s['skill']}</td><td>{s.get('entry_mode','?')}</td>
          <td>{s['signals']}</td><td>{s['trades']}</td>
          <td>{s.get('pending_placed',0)}</td><td>{s.get('pending_filled',0)}</td>
          <td>{s['wins']}</td><td>{s['win_rate']}%</td>
          <td class="{'pos' if s['pnl']>=0 else 'neg'}">{s['pnl']:+.2f}</td>
        </tr>"""

    ec = r.get("equity_curve") or []
    labels = [e["time"][5:16] for e in ec]
    values = [e["equity"] for e in ec]
    pnl_cls = "pos" if r["total_pnl"] >= 0 else "neg"

    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"/>
<title>Multi-Skill Gold 30D Backtest</title>
<script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.1/dist/chart.umd.min.js"></script>
<style>
body{{margin:0;font-family:Segoe UI,system-ui,sans-serif;background:#0b0d10;color:#e8e8e8}}
header{{padding:24px 28px;border-bottom:1px solid #1e2630;background:linear-gradient(180deg,rgba(245,197,66,.08),transparent)}}
h1{{margin:0;font-size:1.4rem}} h1 span{{color:#f5c542}}
.muted{{color:#8b93a0;font-size:.9rem}}
main{{max-width:1200px;margin:0 auto;padding:20px}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;margin:16px 0}}
.kpi{{background:#12161c;border:1px solid #1e2630;border-radius:10px;padding:12px}}
.kpi .k{{font-size:.7rem;color:#8b93a0;text-transform:uppercase}}
.kpi .v{{font-weight:700;margin-top:4px;font-size:1.05rem}}
.pos{{color:#3dd68c}} .neg{{color:#ff6b6b}}
.panel{{background:#12161c;border:1px solid #1e2630;border-radius:12px;padding:16px;margin:16px 0}}
table{{width:100%;border-collapse:collapse;font-size:.8rem}}
th{{background:#0e1218;color:#8b93a0;text-align:left;padding:8px;position:sticky;top:0}}
td{{padding:6px 8px;border-top:1px solid #1a2028;white-space:nowrap}}
tr.win td.pnl{{color:#3dd68c;font-weight:600}} tr.loss td.pnl{{color:#ff6b6b;font-weight:600}}
.buy{{color:#3dd68c;font-weight:700}} .sell{{color:#ff6b6b;font-weight:700}}
.table-wrap{{overflow:auto;max-height:480px;border:1px solid #1e2630;border-radius:8px}}
.chart{{background:#0a0d12;border-radius:10px;padding:8px;border:1px solid #1e2630}}
</style></head><body>
<header>
  <h1>⚡ <span>8-Skill</span> Gold 30-Day Backtest</h1>
  <p class="muted">{r['period_start']} → {r['period_end']} · {r['symbol']} · Start ${r['initial_balance']:.0f} · Commission ${r['commission_per_0_01']}/0.01 lot</p>
</header>
<main>
  <div class="kpis">
    <div class="kpi"><div class="k">Final</div><div class="v">${r['final_balance']:.2f}</div></div>
    <div class="kpi"><div class="k">Net P&amp;L</div><div class="v {pnl_cls}">${r['total_pnl']:+.2f} ({r['total_pnl_pct']:+.1f}%)</div></div>
    <div class="kpi"><div class="k">Trades</div><div class="v">{r['total_trades']} (W{r['wins']}/L{r['losses']})</div></div>
    <div class="kpi"><div class="k">Win rate</div><div class="v">{r['win_rate']}%</div></div>
    <div class="kpi"><div class="k">Profit factor</div><div class="v">{r['profit_factor']}</div></div>
    <div class="kpi"><div class="k">Max DD</div><div class="v neg">{r['max_dd_pct']}% (${r['max_dd_usd']:.2f})</div></div>
    <div class="kpi"><div class="k">Commission</div><div class="v neg">-${r['total_commission']:.2f}</div></div>
    <div class="kpi"><div class="k">Avg win / loss</div><div class="v">${r['avg_win']:.2f} / ${r['avg_loss']:.2f}</div></div>
  </div>
  <div class="panel chart"><canvas id="eq" height="110"></canvas></div>
  <div class="panel">
    <h3 style="color:#f5c542;margin-top:0">Skill breakdown</h3>
    <div class="table-wrap"><table>
      <thead><tr><th>Skill</th><th>Entry</th><th>Signals</th><th>Trades</th><th>Pend</th><th>Fill</th><th>Wins</th><th>WR</th><th>Net $</th></tr></thead>
      <tbody>{skill_rows}</tbody>
    </table></div>
  </div>
  <div class="panel">
    <h3 style="color:#f5c542;margin-top:0">Trade log</h3>
    <div class="table-wrap"><table>
      <thead><tr>
        <th>#</th><th>Skill</th><th>Time</th><th>Side</th><th>Entry</th><th>SL</th><th>TP</th><th>Lots</th>
        <th>Exit</th><th>Why</th><th>Gross</th><th>Comm</th><th>Net</th><th>Conf</th>
      </tr></thead>
      <tbody>{trades_rows}</tbody>
    </table></div>
  </div>
  <p class="muted">Skills: {', '.join(r.get('skills_loaded',[]))} · Past performance ≠ future results · Micro account min-lot risk is high on gold.</p>
</main>
<script>
new Chart(document.getElementById('eq'), {{
  type:'line',
  data:{{labels:{json.dumps(labels)},datasets:[{{data:{json.dumps(values)},borderColor:'#f5c542',backgroundColor:'rgba(245,197,66,.12)',fill:true,tension:.25,pointRadius:0,borderWidth:2}}]}},
  options:{{plugins:{{legend:{{display:false}},title:{{display:true,text:'Equity Curve',color:'#e8e8e8'}}}},
    scales:{{x:{{ticks:{{color:'#888',maxTicksLimit:12}},grid:{{color:'#222'}}}},y:{{ticks:{{color:'#888'}},grid:{{color:'#222'}}}}}}
  }}
}});
</script>
</body></html>"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--balance", type=float, default=50.0)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--max-open", type=int, default=1, help="Max concurrent positions (default 1)")
    ap.add_argument("--fast", action="store_true", help="Fast mode: eval every ~1h, skip M1, long-run optimized")
    ap.add_argument("--eval-step", type=int, default=0, help="Override M5 bars between signal scans (0=auto)")
    args = ap.parse_args()

    print("=" * 64)
    print(
        f"MULTI-SKILL GOLD BACKTEST · skills · {args.days}d · ${args.balance:.0f} · "
        f"max_open={args.max_open}"
        f"{' · FAST' if args.fast or args.days >= 180 else ''}"
    )
    print("=" * 64)

    result = run_backtest(
        args.balance,
        args.days,
        max_open=args.max_open,
        fast=args.fast or args.days >= 180,
        eval_step=args.eval_step if args.eval_step > 0 else None,
    )

    out_json = os.path.join(SKILLS_ROOT, "multi_skill_30d_report.json")
    out_html = os.path.join(SKILLS_ROOT, "multi_skill_30d_report.html")
    with open(out_json, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=2, default=str)
    with open(out_html, "w", encoding="utf-8") as f:
        f.write(build_html(result))

    print("\n" + "=" * 64)
    print("FULL SUMMARY REPORT  (WIN = TP or profitable TRAIL_TP | LOSS = SL / red exits)")
    print("=" * 64)
    print(f"Period          : {result['period_start']} → {result['period_end']}")
    print(f"Symbol          : {result['symbol']}  |  M5 bars: {result['bars_m5']}")
    print(f"Max open pos    : {result['max_open_positions']}  |  Peak concurrent: {result['peak_concurrent_open']}")
    print(f"Capital         : ${result['initial_balance']:.2f} → ${result['final_balance']:.2f}")
    print(f"Net P&L         : ${result['total_pnl']:+.2f} ({result['total_pnl_pct']:+.1f}%)")
    print("-" * 64)
    print(f"TOTAL PROFIT    : ${result['total_profit']:+.2f}   (sum of all winning trades, net)")
    print(f"TOTAL LOSS      : ${result['total_loss']:.2f}   (sum of all losing trades, abs net)")
    print(f"Gross profit    : ${result['gross_profit_before_commission']:+.2f}  (before commission)")
    print(f"Gross loss      : ${result['gross_loss_before_commission']:.2f}  (before commission)")
    print(f"Commission paid : ${result['total_commission']:.2f}")
    print("-" * 64)
    print(f"TP hits         : {result['tp_count']}   |  TP profit: ${result['tp_profit']:+.2f}")
    print(f"TRAIL hits      : {result.get('trail_count', 0)}   |  TRAIL profit: ${result.get('trail_profit', 0):+.2f}")
    print(f"SL hits         : {result['sl_count']}   |  SL loss  : ${result['sl_loss']:.2f}")
    print(f"EOD closes      : {result['eod_count']}")
    print(f"Trail SL+TP     : {'ON (SMC runner)' if TRAIL_ENABLE else 'OFF'}")
    las = result.get("limit_at_sl") or {}
    print(
        f"Limit@SL entry  : {'ON' if las.get('enabled') else 'OFF'} "
        f"(exempt={las.get('exempt_skill')})  "
        f"placed={las.get('placed', 0)} filled={las.get('filled', 0)} expired={las.get('expired', 0)}"
    )
    print(f"Trades          : {result['total_trades']}  W{result['wins']}/L{result['losses']}  WR {result['win_rate']}%")
    print(f"Profit factor   : {result['profit_factor']}")
    print(f"Avg win / loss  : ${result['avg_win']:.2f} / ${result['avg_loss']:.2f}")
    print(f"Max DD          : {result['max_dd_pct']:.2f}% (${result['max_dd_usd']:.2f})")
    print("\nSkill breakdown (TP/SL + P&L | entry_mode=market for all when limit@SL OFF):")
    print(
        f"{'Skill':<22} {'Mode':<12} {'Sig':>4} {'Trd':>4} {'Pnd':>4} {'Fill':>4} "
        f"{'TP':>3} {'TRL':>3} {'SL':>3} {'W':>3} {'L':>3} {'Profit':>9} {'Loss':>8} {'Net':>9}"
    )
    print("-" * 110)
    for s in result["skill_breakdown"]:
        print(
            f"{s['skill']:<22} {s.get('entry_mode', '?'):<12} {s['signals']:>4} {s['trades']:>4} "
            f"{s.get('pending_placed', 0):>4} {s.get('pending_filled', 0):>4} "
            f"{s['tp_hits']:>3} {s.get('trail_hits', 0):>3} {s['sl_hits']:>3} "
            f"{s['wins']:>3} {s['losses']:>3} {s['total_profit']:>+9.2f} {s['total_loss']:>8.2f} {s['pnl']:>+9.2f}"
        )
    print("\nAll closed trades (entry / SL / TP / exit / reason / net):")
    print(f"{'#':>5} {'Skill':<18} {'Side':<4} {'Entry':>9} {'SL':>9} {'TP':>9} {'RR':>5} {'Exit':>9} {'Why':<4} {'Net':>9}")
    print("-" * 100)
    for t in result["trades"]:
        print(
            f"{t['ticket']:>5} {t['skill']:<18} {t['direction']:<4} "
            f"{t['entry']:>9.2f} {t['sl']:>9.2f} {t['tp']:>9.2f} {t['rr']:>5.1f} "
            f"{t['exit_price']:>9.2f} {t['exit_reason']:<4} {t['net']:>+9.2f}"
        )
    print("\n" + "=" * 64)
    print(f"HTML : {out_html}")
    print(f"JSON : {out_json}")
    print("=" * 64)


if __name__ == "__main__":
    main()
