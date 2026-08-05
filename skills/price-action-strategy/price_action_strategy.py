"""
Price Action Strategy (A+)
==========================
Synthesized from:
  - all-Trading-book-skills/Price-Action-Strategy-Full-Course.docx
  - all-Trading-book-skills/price-action-trading-PDF.pdf
  - all-Trading-book-skills/Price-Action-Trading-Guide.pdf
  - Al Brooks price-action trends (structure / always-in / no-chase)
  - Frank Miller Supply & Demand zones (RBR/DBD/RBD/DBR · first touch)

Rules summary:
  HTF (H1)  → bias + supply/demand zones + swing structure
  LTF (M5)  → candle confirmation at zone / breakout retest / pattern retest
  No complete A+ setup → HOLD (no trade)
  RR ≥ 1:2 · conf ≥ 87 · killzone · max 2/day
  Management:
    • Trail SL after +1.0R (lock BE+) then trail peak
    • Close at major opposite S/R (supply for longs / demand for shorts)

Usage:
  python price_action_strategy.py
  python price_action_strategy.py --bars 500
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

SYMBOL_CANDIDATES = ("XAUUSD", "GOLD", "XAUUSDm", "XAUUSD.a")

# ── Structure / zones ──────────────────────────────────────────────────────
SWING_L, SWING_R = 2, 2
ZONE_LOOKBACK_H1 = 80
ZONE_BASE_MAX_BARS = 6
ZONE_DEPART_ATR = 0.60          # clean departure (strong zone)
ZONE_WIDTH_MAX_ATR = 1.80
ZONE_WIDTH_MIN_ATR = 0.12
MAX_ZONE_TESTS = 2              # first touch preferred; max 2
FRESH_BONUS_TESTS = 0           # 0 prior tests = freshest

# ── Entry quality ──────────────────────────────────────────────────────────
RETEST_TOL_ATR = 0.35
REJECT_WICK_RATIO = 0.38
ENGULF_MIN_BODY = 0.45
MIN_CONF_CANDLE = 0.48
MAX_CHASE_ATR = 0.75
MIN_RR = 2.0
PREFER_RR = 2.0                 # hittable full TP (was 2.5 — too far → trail cut early)
SL_BUF_ATR = 0.10
MIN_RISK_ATR = 0.30
MAX_RISK_ATR = 1.00             # cap risk so losses can't dwarf small wins

# ── Filters ────────────────────────────────────────────────────────────────
MIN_CONFIDENCE = 89.0           # fewer weak setups
MAX_TRADES_PER_DAY = 2
KILLZONE_ONLY = True
KZ_START, KZ_END = 7, 20        # UTC London→NY
REQUIRE_HTF_ALIGN = True
A_PLUS_ONLY = True
# Prefer institutional first-touch + breakout/pattern (course + Miller)
PREFER_FIRST_TOUCH = True
ALLOW_WEAK_REBOUND = False      # pure REBOUND only if tests==0 and candle q high
# Only stronger models for profitability
ALLOWED_MODELS = frozenset({
    "BREAKOUT_RETEST", "PATTERN_RETEST", "RBR", "DBD", "DBR", "RBD",
})  # pure REBOUND only if conf high (filtered below)

# ── Trade management — BANK PEAK PROFIT (fix small-win / big-loss) ──
# Prior trail locked only ~0.25R while SL took full 1R → expectancy broke.
TRAIL_ENABLE = True
TRAIL_ACTIVATE_R = 0.70         # start protecting once trade shows life
# Staged locks: at each MFE stage, floor SL at entry + LOCK*R (sell: entry - LOCK*R)
# Then also trail peak with small giveback so we exit near highs.
PROFIT_LOCK_STAGES = (
    # (mfe_r_threshold, min_locked_r, peak_giveback_r)
    (0.70, 0.15, 0.40),   # scratch protection
    (1.00, 0.75, 0.30),   # bank most of first R
    (1.30, 1.05, 0.25),   # keep bulk of extension
    (1.60, 1.35, 0.22),
    (2.00, 1.70, 0.20),
    (2.50, 2.15, 0.18),
)
# If peak MFE was strong and bar closes back hard → bank at close (near high)
PEAK_GIVEBACK_EXIT_R = 0.55     # after ≥1.2R peak, exit if giveback ≥ this R on close
PEAK_GIVEBACK_MIN_MFE = 1.20
EXIT_AT_MAJOR_SR = True         # close when price tags major opposite S/R
MAJOR_SR_TOL_ATR = 0.12
MAX_MAJOR_SR_LEVELS = 3
# Prefer taking structured TP — don't place tiny SR exits before 0.9R
MAJOR_SR_MIN_PROFIT_R = 0.90

_DAY_TRADE_COUNT: Dict[str, int] = {}


@dataclass
class TradeSetup:
    decision: str
    valid: bool
    step_status: Dict[str, Any]
    entry: float
    stop_loss: float
    take_profit_1: float
    take_profit_2: float
    risk_reward: float
    direction: str
    setup_model: str            # REBOUND | BREAKOUT_RETEST | PATTERN_RETEST | RBR | DBD | RBD | DBR
    zone_type: str              # DEMAND | SUPPLY | NONE
    zone_low: float
    zone_high: float
    h1_bias: str
    candle_pattern: str
    confidence: float
    reasoning: str
    # Management payload
    trail_mode: str = "SR_TRAIL"           # SR_TRAIL | NONE
    major_sr_levels: Optional[List[float]] = None  # opposite major S/R for early exit
    risk_points: float = 0.0
    trail_activate_r: float = TRAIL_ACTIVATE_R
    exit_at_major_sr: bool = True
    source: str = "price_action_strategy"
    books: str = "FullCourse+PA_PDF+DrWealth+AlBrooks+FrankMiller_SD"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ── OHLC helpers ───────────────────────────────────────────────────────────

def ensure_ohlc(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    lower = {c.lower(): c for c in df.columns}
    ren = {}
    for n in ("open", "high", "low", "close"):
        if n not in df.columns and n in lower:
            ren[lower[n]] = n
    if ren:
        df = df.rename(columns=ren)
    for n in ("open", "high", "low", "close"):
        if n not in df.columns:
            raise ValueError(f"Missing {n}")
    if "time" in df.columns and not isinstance(df.index, pd.DatetimeIndex):
        df["time"] = pd.to_datetime(df["time"], errors="coerce")
        df = df.set_index("time")
    if "volume" not in df.columns and "tick_volume" in df.columns:
        df["volume"] = df["tick_volume"]
    return df


def atr_series(df: pd.DataFrame, period: int = 14) -> pd.Series:
    h, l, c = df["high"], df["low"], df["close"]
    tr = pd.concat([(h - l), (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def in_killzone(ts) -> bool:
    if not KILLZONE_ONLY:
        return True
    try:
        t = pd.Timestamp(ts)
        if t.tzinfo is not None:
            hour = t.tz_convert("UTC").hour
        else:
            hour = int(t.hour)
    except Exception:
        hour = datetime.now(timezone.utc).hour
    return KZ_START <= hour < KZ_END


def swing_points(df: pd.DataFrame) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
    n = len(df)
    highs, lows = [], []
    h = df["high"].values
    l = df["low"].values
    for i in range(SWING_L, n - SWING_R):
        if h[i] >= h[i - SWING_L : i + SWING_R + 1].max():
            highs.append((i, float(h[i])))
        if l[i] <= l[i - SWING_L : i + SWING_R + 1].min():
            lows.append((i, float(l[i])))
    return highs, lows


def structure_bias(df: pd.DataFrame) -> str:
    """HH/HL = UP · LH/LL = DOWN · else RANGE (course + Brooks always-in idea)."""
    highs, lows = swing_points(df)
    if len(highs) < 2 or len(lows) < 2:
        return "RANGE"
    h1, h2 = highs[-2][1], highs[-1][1]
    l1, l2 = lows[-2][1], lows[-1][1]
    if h2 > h1 and l2 > l1:
        return "UP"
    if h2 < h1 and l2 < l1:
        return "DOWN"
    # last swing break approximation
    close = float(df["close"].iloc[-1])
    if close > h1 and l2 >= l1:
        return "UP"
    if close < l1 and h2 <= h1:
        return "DOWN"
    return "RANGE"


def collect_major_sr_levels(
    zones: List[Dict[str, Any]],
    direction: str,
    entry: float,
    atr: float,
) -> List[float]:
    """
    Major opposite S/R for early exit (books: target / reverse at clear levels).
    BUY → supply highs above entry · SELL → demand lows below entry.
    """
    levels: List[float] = []
    if direction == "BUY":
        for z in zones:
            if z.get("type") != "SUPPLY":
                continue
            lv = float(z.get("low", z.get("mid", 0)))
            if lv > entry + atr * 0.15:
                levels.append(lv)
        levels = sorted(set(round(x, 2) for x in levels))
    else:
        for z in zones:
            if z.get("type") != "DEMAND":
                continue
            lv = float(z.get("high", z.get("mid", 0)))
            if lv < entry - atr * 0.15:
                levels.append(lv)
        levels = sorted(set(round(x, 2) for x in levels), reverse=True)
    return levels[:MAX_MAJOR_SR_LEVELS]


def _profit_lock_sl(direction: str, entry: float, peak: float, R: float, mfe_r: float) -> Optional[float]:
    """
    Staged profit bank: lock most of peak MFE so avg win stays large vs full SL.
    Returns proposed SL or None if not yet in profit-lock zone.
    """
    if mfe_r < TRAIL_ACTIVATE_R:
        return None
    lock_r = 0.0
    giveback = 0.40
    for thr, lk, gb in PROFIT_LOCK_STAGES:
        if mfe_r >= thr:
            lock_r = lk
            giveback = gb
    # Floor from staged lock
    if direction == "BUY":
        floor = entry + lock_r * R
        peak_sl = peak - giveback * R
        return max(floor, peak_sl)
    else:
        ceil = entry - lock_r * R
        peak_sl = peak + giveback * R
        return min(ceil, peak_sl)


def manage_pa_position(
    direction: str,
    entry: float,
    current_sl: float,
    current_tp: float,
    bar_high: float,
    bar_low: float,
    bar_close: float,
    peak: float,
    risk_points: float,
    major_sr_levels: Optional[List[float]] = None,
    atr: float = 1.0,
    trail: bool = True,
) -> Dict[str, Any]:
    """
    Price-action management — designed to bank peak profit:
      1) Hard TP first when tagged
      2) Major opposite S/R exit only after meaningful profit
      3) Staged profit-lock trail (keeps ~75–85% of MFE)
      4) Peak giveback exit on adverse close after strong run
      5) SL / trail hit

    Returns: {sl, peak, exit, exit_price, exit_reason, trail_active}
    """
    R = max(float(risk_points or 0.0), 1e-9)
    major_sr_levels = major_sr_levels or []
    tol = max(atr * MAJOR_SR_TOL_ATR, 0.08)
    new_sl = float(current_sl)
    new_peak = float(peak) if peak else float(entry)
    trail_active = False

    # Update peak / MFE
    if direction == "BUY":
        new_peak = max(new_peak, bar_high)
        mfe_r = (new_peak - entry) / R
        unreal_r = (bar_close - entry) / R
    else:
        if not new_peak or new_peak <= 0:
            new_peak = entry
        new_peak = min(new_peak, bar_low)
        mfe_r = (entry - new_peak) / R
        unreal_r = (entry - bar_close) / R

    # 0) Hard TP first — bank structured target fully
    if direction == "BUY" and current_tp > 0 and bar_high >= current_tp:
        return {
            "sl": new_sl, "peak": new_peak, "exit": True,
            "exit_price": round(current_tp, 2), "exit_reason": "TP",
            "trail_active": trail_active,
        }
    if direction == "SELL" and current_tp > 0 and bar_low <= current_tp:
        return {
            "sl": new_sl, "peak": new_peak, "exit": True,
            "exit_price": round(current_tp, 2), "exit_reason": "TP",
            "trail_active": trail_active,
        }

    # 1) Major S/R exit — only once trade has real profit (avoid $3 scratches into $15 risk)
    if EXIT_AT_MAJOR_SR and major_sr_levels and mfe_r >= MAJOR_SR_MIN_PROFIT_R:
        for lv in major_sr_levels:
            if direction == "BUY":
                if bar_high >= lv - tol:
                    exit_px = float(lv if bar_high >= lv else max(bar_close, lv - tol))
                    if exit_px >= entry + MAJOR_SR_MIN_PROFIT_R * R * 0.85:
                        return {
                            "sl": new_sl, "peak": new_peak, "exit": True,
                            "exit_price": round(exit_px, 2), "exit_reason": "MAJOR_SR",
                            "trail_active": True,
                        }
            else:
                if bar_low <= lv + tol:
                    exit_px = float(lv if bar_low <= lv else min(bar_close, lv + tol))
                    if exit_px <= entry - MAJOR_SR_MIN_PROFIT_R * R * 0.85:
                        return {
                            "sl": new_sl, "peak": new_peak, "exit": True,
                            "exit_price": round(exit_px, 2), "exit_reason": "MAJOR_SR",
                            "trail_active": True,
                        }

    # 2) Peak giveback bank — if we had a strong run and close gives it back, exit near high
    if mfe_r >= PEAK_GIVEBACK_MIN_MFE:
        giveback_r = mfe_r - unreal_r
        if giveback_r >= PEAK_GIVEBACK_EXIT_R and unreal_r > 0.35:
            return {
                "sl": new_sl, "peak": new_peak, "exit": True,
                "exit_price": round(bar_close, 2), "exit_reason": "TRAIL",
                "trail_active": True,
            }

    # 3) Staged profit-lock trail (bank highs)
    if trail and TRAIL_ENABLE:
        prop = _profit_lock_sl(direction, entry, new_peak, R, mfe_r)
        if prop is not None:
            trail_active = True
            if direction == "BUY":
                if prop > new_sl:
                    new_sl = round(prop, 2)
            else:
                if new_sl <= 0 or prop < new_sl:
                    new_sl = round(prop, 2)

    # 4) SL / trail hit
    if direction == "BUY" and bar_low <= new_sl:
        reason = "TRAIL" if trail_active and new_sl >= entry else "SL"
        return {
            "sl": new_sl, "peak": new_peak, "exit": True,
            "exit_price": round(new_sl, 2), "exit_reason": reason,
            "trail_active": trail_active,
        }
    if direction == "SELL" and bar_high >= new_sl:
        reason = "TRAIL" if trail_active and new_sl <= entry else "SL"
        return {
            "sl": new_sl, "peak": new_peak, "exit": True,
            "exit_price": round(new_sl, 2), "exit_reason": reason,
            "trail_active": trail_active,
        }

    return {
        "sl": new_sl,
        "peak": new_peak,
        "exit": False,
        "exit_price": 0.0,
        "exit_reason": "",
        "trail_active": trail_active,
    }


# ── Supply / Demand zones (Frank Miller style bases) ───────────────────────

def _impulse_ok(df: pd.DataFrame, i0: int, i1: int, direction: str, atr_v: float) -> bool:
    if i1 <= i0 or i1 >= len(df):
        return False
    c0 = float(df["close"].iloc[i0])
    c1 = float(df["close"].iloc[i1])
    move = (c1 - c0) if direction == "UP" else (c0 - c1)
    return move >= atr_v * ZONE_DEPART_ATR


def build_sd_zones(df: pd.DataFrame, atr_v: float) -> List[Dict[str, Any]]:
    """
    Detect bases with clean departure:
      DEMAND: Drop/Base/Rally (DBR) or Rally/Base/Rally (RBR)
      SUPPLY: Rally/Base/Drop (RBD) or Drop/Base/Drop (DBD)
    """
    n = len(df)
    if n < 30:
        return []
    zones: List[Dict[str, Any]] = []
    h = df["high"].values
    l = df["low"].values
    c = df["close"].values
    o = df["open"].values

    # scan compact bases ending before last few bars
    for end in range(8, n - 3):
        for width in range(2, ZONE_BASE_MAX_BARS + 1):
            start = end - width + 1
            if start < 3:
                continue
            base_hi = float(h[start : end + 1].max())
            base_lo = float(l[start : end + 1].min())
            base_w = base_hi - base_lo
            if base_w < atr_v * ZONE_WIDTH_MIN_ATR or base_w > atr_v * ZONE_WIDTH_MAX_ATR:
                continue
            # departure over next 1–4 bars
            depart_i = None
            depart_dir = None
            for k in range(end + 1, min(end + 5, n)):
                up = float(c[k]) - base_hi
                dn = base_lo - float(c[k])
                if up >= atr_v * ZONE_DEPART_ATR and float(c[k]) > float(o[k]):
                    depart_i, depart_dir = k, "UP"
                    break
                if dn >= atr_v * ZONE_DEPART_ATR and float(c[k]) < float(o[k]):
                    depart_i, depart_dir = k, "DOWN"
                    break
            if depart_i is None:
                continue
            # approach direction into base (for pattern label)
            pre = max(0, start - 4)
            pre_move = float(c[start]) - float(c[pre])
            if depart_dir == "UP":
                ztype = "DEMAND"
                pattern = "RBR" if pre_move > 0 else "DBR"
            else:
                ztype = "SUPPLY"
                pattern = "DBD" if pre_move < 0 else "RBD"
            # strength: departure body + compact base
            depart_body = abs(float(c[depart_i]) - float(o[depart_i]))
            strength = depart_body / max(atr_v, 1e-9) + (ZONE_BASE_MAX_BARS - width) * 0.15
            zones.append({
                "type": ztype,
                "pattern": pattern,
                "low": base_lo,
                "high": base_hi,
                "mid": (base_lo + base_hi) / 2,
                "base_start": start,
                "base_end": end,
                "depart_i": depart_i,
                "strength": strength,
                "tests": 0,
            })

    # de-dupe overlapping zones (keep strongest)
    zones.sort(key=lambda z: z["strength"], reverse=True)
    kept: List[Dict[str, Any]] = []
    for z in zones:
        overlap = False
        for k in kept:
            if not (z["high"] < k["low"] or z["low"] > k["high"]):
                # same type overlapping
                if z["type"] == k["type"]:
                    overlap = True
                    break
        if not overlap:
            kept.append(z)
        if len(kept) >= 12:
            break

    # count tests after formation
    for z in kept:
        tests = 0
        for i in range(z["depart_i"] + 1, n):
            if z["type"] == "DEMAND":
                if float(l[i]) <= z["high"] and float(l[i]) >= z["low"] - atr_v * 0.15:
                    if float(c[i]) > z["low"]:
                        tests += 1
            else:
                if float(h[i]) >= z["low"] and float(h[i]) <= z["high"] + atr_v * 0.15:
                    if float(c[i]) < z["high"]:
                        tests += 1
        z["tests"] = tests
    return kept


# ── Candle patterns (course + PA guide — only at zones) ────────────────────

def candle_features(row) -> Dict[str, float]:
    o, h, l, c = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
    rng = max(h - l, 1e-9)
    body = abs(c - o)
    upper = h - max(o, c)
    lower = min(o, c) - l
    return {
        "o": o, "h": h, "l": l, "c": c,
        "range": rng, "body": body,
        "upper": upper, "lower": lower,
        "body_ratio": body / rng,
        "upper_ratio": upper / rng,
        "lower_ratio": lower / rng,
        "bull": c > o,
        "bear": c < o,
    }


def detect_rejection_candle(df: pd.DataFrame, i: int, direction: str, atr_v: float) -> Optional[Dict[str, Any]]:
    """Hammer / pin / engulfing / piercing / dark-cloud-like rejection."""
    if i < 1 or i >= len(df):
        return None
    f = candle_features(df.iloc[i])
    prev = candle_features(df.iloc[i - 1])
    patterns = []
    score = 0.0

    if direction == "BUY":
        # Hammer / dragonfly / long lower shadow
        if f["lower_ratio"] >= REJECT_WICK_RATIO and f["body_ratio"] <= 0.45 and f["lower"] > f["upper"]:
            patterns.append("HAMMER_PIN")
            score += 0.55 + min(0.2, f["lower_ratio"])
        # Bullish engulfing
        if f["bull"] and prev["bear"] and f["c"] >= prev["o"] and f["o"] <= prev["c"] and f["body"] >= prev["body"] * ENGULF_MIN_BODY:
            patterns.append("BULL_ENGULF")
            score += 0.62
        # Piercing
        if prev["bear"] and f["bull"] and f["o"] < prev["c"] and f["c"] > (prev["o"] + prev["c"]) / 2:
            patterns.append("PIERCING")
            score += 0.55
        # Contraction with lower wick (PA PDF reactive rebound)
        if f["body_ratio"] <= 0.40 and f["lower_ratio"] >= 0.30 and f["c"] >= f["o"]:
            patterns.append("CONTRACTION_REJECT")
            score += 0.48
    else:
        if f["upper_ratio"] >= REJECT_WICK_RATIO and f["body_ratio"] <= 0.45 and f["upper"] > f["lower"]:
            patterns.append("SHOOTING_STAR_PIN")
            score += 0.55 + min(0.2, f["upper_ratio"])
        if f["bear"] and prev["bull"] and f["c"] <= prev["o"] and f["o"] >= prev["c"] and f["body"] >= prev["body"] * ENGULF_MIN_BODY:
            patterns.append("BEAR_ENGULF")
            score += 0.62
        if prev["bull"] and f["bear"] and f["o"] > prev["c"] and f["c"] < (prev["o"] + prev["c"]) / 2:
            patterns.append("DARK_CLOUD")
            score += 0.55
        if f["body_ratio"] <= 0.40 and f["upper_ratio"] >= 0.30 and f["c"] <= f["o"]:
            patterns.append("CONTRACTION_REJECT")
            score += 0.48

    if not patterns or score < MIN_CONF_CANDLE:
        return None
    # expansion chase filter: huge body without rejection wick → weak
    if f["body"] > atr_v * 1.1 and max(f["upper_ratio"], f["lower_ratio"]) < 0.2:
        return None
    return {
        "patterns": patterns,
        "score": min(1.0, score),
        "extreme": f["l"] if direction == "BUY" else f["h"],
        "close": f["c"],
        "label": "+".join(patterns[:2]),
    }


# ── Double top / bottom (course) ───────────────────────────────────────────

def detect_double_pattern(df: pd.DataFrame, atr_v: float) -> Optional[Dict[str, Any]]:
    highs, lows = swing_points(df)
    n = len(df)
    # Double top: two similar highs, neckline = intervening low, break + retest
    if len(highs) >= 2 and len(lows) >= 1:
        h1, h2 = highs[-2], highs[-1]
        if abs(h1[1] - h2[1]) <= atr_v * 0.35 and h2[0] - h1[0] >= 5:
            mid_lows = [p for p in lows if h1[0] < p[0] < h2[0]]
            if mid_lows:
                neck = min(mid_lows, key=lambda x: x[1])
                # need close below neck after h2
                for i in range(h2[0] + 1, n):
                    if float(df["close"].iloc[i]) < neck[1] - atr_v * 0.05:
                        # retest of neck from below
                        for j in range(i + 1, min(i + 15, n)):
                            hi = float(df["high"].iloc[j])
                            cl = float(df["close"].iloc[j])
                            if hi >= neck[1] - atr_v * RETEST_TOL_ATR and cl < neck[1]:
                                if n - 1 - j <= 2:
                                    return {
                                        "direction": "SELL",
                                        "model": "PATTERN_RETEST",
                                        "pattern": "DOUBLE_TOP",
                                        "neck": neck[1],
                                        "extreme": max(h1[1], h2[1]),
                                        "bar_i": j,
                                        "measured": abs(max(h1[1], h2[1]) - neck[1]),
                                    }
                        break
    # Double bottom
    if len(lows) >= 2 and len(highs) >= 1:
        l1, l2 = lows[-2], lows[-1]
        if abs(l1[1] - l2[1]) <= atr_v * 0.35 and l2[0] - l1[0] >= 5:
            mid_highs = [p for p in highs if l1[0] < p[0] < l2[0]]
            if mid_highs:
                neck = max(mid_highs, key=lambda x: x[1])
                for i in range(l2[0] + 1, n):
                    if float(df["close"].iloc[i]) > neck[1] + atr_v * 0.05:
                        for j in range(i + 1, min(i + 15, n)):
                            lo = float(df["low"].iloc[j])
                            cl = float(df["close"].iloc[j])
                            if lo <= neck[1] + atr_v * RETEST_TOL_ATR and cl > neck[1]:
                                if n - 1 - j <= 2:
                                    return {
                                        "direction": "BUY",
                                        "model": "PATTERN_RETEST",
                                        "pattern": "DOUBLE_BOTTOM",
                                        "neck": neck[1],
                                        "extreme": min(l1[1], l2[1]),
                                        "bar_i": j,
                                        "measured": abs(neck[1] - min(l1[1], l2[1])),
                                    }
                        break
    return None


# ── Main setup engine ──────────────────────────────────────────────────────

def run_setup(
    df_m5: pd.DataFrame,
    df_h1: Optional[pd.DataFrame] = None,
    trades_taken_today: int = 0,
    a_plus_only: bool = True,
) -> TradeSetup:
    """
    A+ price action: HTF zones/bias + LTF candle confirmation.
    Incomplete checklist → HOLD.
    """
    m5 = ensure_ohlc(df_m5)
    if len(m5) < 100:
        return _hold("Need ≥100 M5 bars for price-action structure.", {}, 0.0)

    h1 = ensure_ohlc(df_h1) if df_h1 is not None and len(df_h1) >= 40 else None
    # If only M5 provided, build pseudo-H1 from M5
    if h1 is None:
        h1 = (
            m5.resample("1h")
            .agg({"open": "first", "high": "max", "low": "min", "close": "last"})
            .dropna()
        )
        if len(h1) < 40:
            return _hold("Insufficient H1 structure from M5 resample.", {}, 0.0)

    price = float(m5["close"].iloc[-1])
    atr_m5 = float(atr_series(m5).iloc[-1] or 1.0)
    atr_h1 = float(atr_series(h1).iloc[-1] or atr_m5 * 3)
    ts = m5.index[-1]
    day_key = str(pd.Timestamp(ts).date())

    steps: Dict[str, Any] = {
        "0_rules": {
            "books": "FullCourse + PA_PDF + DrWealth + Brooks + FrankMiller",
            "min_conf": MIN_CONFIDENCE,
            "min_rr": MIN_RR,
            "max_trades_day": MAX_TRADES_PER_DAY,
            "killzone": f"{KZ_START:02d}-{KZ_END:02d} UTC",
            "no_setup_no_trade": True,
        },
        "1_session": {},
        "2_htf_bias": {},
        "3_zones": [],
        "4_setup": None,
        "5_candle": None,
        "6_risk": None,
    }

    if not in_killzone(ts):
        steps["1_session"] = {"ok": False, "time": str(ts)}
        return _hold(
            f"Outside killzone ({pd.Timestamp(ts).strftime('%H:%M')} UTC). "
            f"PA skill only {KZ_START:02d}–{KZ_END:02d} UTC.",
            steps, price,
        )
    steps["1_session"] = {"ok": True}

    taken = max(trades_taken_today, _DAY_TRADE_COUNT.get(day_key, 0))
    if taken >= MAX_TRADES_PER_DAY:
        return _hold(f"Daily trade cap reached ({MAX_TRADES_PER_DAY}). No trade.", steps, price)

    bias = structure_bias(h1)
    steps["2_htf_bias"] = {"h1_structure": bias}

    zones = build_sd_zones(h1.tail(ZONE_LOOKBACK_H1), atr_h1)
    # also merge simple swing S/R as zones
    highs, lows = swing_points(h1.tail(ZONE_LOOKBACK_H1))
    for i, p in highs[-5:]:
        zones.append({
            "type": "SUPPLY", "pattern": "SWING_HIGH",
            "low": p - atr_h1 * 0.15, "high": p + atr_h1 * 0.05,
            "mid": p, "base_start": 0, "base_end": 0, "depart_i": 0,
            "strength": 0.8, "tests": 0,
        })
    for i, p in lows[-5:]:
        zones.append({
            "type": "DEMAND", "pattern": "SWING_LOW",
            "low": p - atr_h1 * 0.05, "high": p + atr_h1 * 0.15,
            "mid": p, "base_start": 0, "base_end": 0, "depart_i": 0,
            "strength": 0.8, "tests": 0,
        })

    # filter fresh zones near price
    near: List[Dict[str, Any]] = []
    for z in zones:
        if z.get("tests", 0) > MAX_ZONE_TESTS:
            continue
        dist = min(abs(price - z["low"]), abs(price - z["high"]), abs(price - z["mid"]))
        if dist <= atr_h1 * 1.2:
            near.append(z)
    near.sort(key=lambda z: (z.get("tests", 0), -z.get("strength", 0)))
    steps["3_zones"] = [
        {
            "type": z["type"], "pattern": z["pattern"],
            "low": round(z["low"], 2), "high": round(z["high"], 2),
            "tests": z.get("tests", 0), "strength": round(z.get("strength", 0), 2),
        }
        for z in near[:6]
    ]

    candidates: List[Dict[str, Any]] = []

    # ── A) Zone rebound with rejection candle ──
    last_i = len(m5) - 1
    for look in range(0, 3):  # last 3 M5 bars for confirmation
        i = last_i - look
        if i < 2:
            continue
        bar_c = float(m5["close"].iloc[i])
        bar_l = float(m5["low"].iloc[i])
        bar_h = float(m5["high"].iloc[i])
        for z in near:
            # touch zone?
            if z["type"] == "DEMAND":
                tags = bar_l <= z["high"] + atr_m5 * RETEST_TOL_ATR and bar_l >= z["low"] - atr_m5 * 0.25
                if not tags:
                    continue
                if REQUIRE_HTF_ALIGN and bias == "DOWN" and z["pattern"] not in ("DBR", "SWING_LOW"):
                    # only allow counter-trend DBR demand
                    if z["pattern"] not in ("DBR",):
                        continue
                rej = detect_rejection_candle(m5, i, "BUY", atr_m5)
                if not rej:
                    continue
                if abs(price - rej["close"]) > atr_m5 * MAX_CHASE_ATR and look == 0:
                    # allow if still inside zone
                    if price > z["high"] + atr_m5 * 0.5:
                        continue
                candidates.append({
                    "direction": "BUY",
                    "model": z["pattern"] if z["pattern"] in ("RBR", "DBR") else "REBOUND",
                    "zone": z,
                    "candle": rej,
                    "bar_i": i,
                    "score": 50 + rej["score"] * 30 + z.get("strength", 1) * 5
                    + (15 if z.get("tests", 0) == 0 else 5)
                    + (10 if bias == "UP" else 0)
                    + (8 if look == 0 else 0),
                })
            else:  # SUPPLY
                tags = bar_h >= z["low"] - atr_m5 * RETEST_TOL_ATR and bar_h <= z["high"] + atr_m5 * 0.25
                if not tags:
                    continue
                if REQUIRE_HTF_ALIGN and bias == "UP" and z["pattern"] not in ("RBD", "SWING_HIGH"):
                    if z["pattern"] not in ("RBD",):
                        continue
                rej = detect_rejection_candle(m5, i, "SELL", atr_m5)
                if not rej:
                    continue
                if price < z["low"] - atr_m5 * 0.5:
                    continue
                candidates.append({
                    "direction": "SELL",
                    "model": z["pattern"] if z["pattern"] in ("DBD", "RBD") else "REBOUND",
                    "zone": z,
                    "candle": rej,
                    "bar_i": i,
                    "score": 50 + rej["score"] * 30 + z.get("strength", 1) * 5
                    + (15 if z.get("tests", 0) == 0 else 5)
                    + (10 if bias == "DOWN" else 0)
                    + (8 if look == 0 else 0),
                })

    # ── B) Breakout + retest of nearest zone ──
    for z in near:
        # find break on H1 then retest on M5
        if z["type"] == "SUPPLY":
            # bullish break of supply → retest from above
            broke = False
            for i in range(max(0, len(h1) - 30), len(h1)):
                if float(h1["close"].iloc[i]) > z["high"] + atr_h1 * 0.05:
                    broke = True
                    break
            if broke and bias != "DOWN":
                for look in range(0, 3):
                    i = last_i - look
                    lo = float(m5["low"].iloc[i])
                    cl = float(m5["close"].iloc[i])
                    if lo <= z["high"] + atr_m5 * RETEST_TOL_ATR and cl > z["high"]:
                        rej = detect_rejection_candle(m5, i, "BUY", atr_m5)
                        if rej:
                            candidates.append({
                                "direction": "BUY",
                                "model": "BREAKOUT_RETEST",
                                "zone": z,
                                "candle": rej,
                                "bar_i": i,
                                "score": 55 + rej["score"] * 25 + (12 if bias == "UP" else 0),
                            })
        else:
            broke = False
            for i in range(max(0, len(h1) - 30), len(h1)):
                if float(h1["close"].iloc[i]) < z["low"] - atr_h1 * 0.05:
                    broke = True
                    break
            if broke and bias != "UP":
                for look in range(0, 3):
                    i = last_i - look
                    hi = float(m5["high"].iloc[i])
                    cl = float(m5["close"].iloc[i])
                    if hi >= z["low"] - atr_m5 * RETEST_TOL_ATR and cl < z["low"]:
                        rej = detect_rejection_candle(m5, i, "SELL", atr_m5)
                        if rej:
                            candidates.append({
                                "direction": "SELL",
                                "model": "BREAKOUT_RETEST",
                                "zone": z,
                                "candle": rej,
                                "bar_i": i,
                                "score": 55 + rej["score"] * 25 + (12 if bias == "DOWN" else 0),
                            })

    # ── C) Double top/bottom on H1, confirm on M5 ──
    pat = detect_double_pattern(h1, atr_h1)
    if pat and (len(m5) - 1 - (pat["bar_i"] if pat["bar_i"] < len(m5) else 0) <= 50 or True):
        # re-validate retest on latest M5
        direction = pat["direction"]
        neck = pat["neck"]
        for look in range(0, 3):
            i = last_i - look
            rej = detect_rejection_candle(m5, i, direction, atr_m5)
            if not rej:
                continue
            if direction == "BUY":
                if float(m5["low"].iloc[i]) <= neck + atr_m5 * RETEST_TOL_ATR and float(m5["close"].iloc[i]) > neck:
                    candidates.append({
                        "direction": "BUY",
                        "model": "PATTERN_RETEST",
                        "zone": {
                            "type": "DEMAND", "pattern": pat["pattern"],
                            "low": pat["extreme"], "high": neck, "mid": neck,
                            "tests": 0, "strength": 1.5,
                        },
                        "candle": rej,
                        "bar_i": i,
                        "measured": pat["measured"],
                        "score": 60 + rej["score"] * 25,
                    })
            else:
                if float(m5["high"].iloc[i]) >= neck - atr_m5 * RETEST_TOL_ATR and float(m5["close"].iloc[i]) < neck:
                    candidates.append({
                        "direction": "SELL",
                        "model": "PATTERN_RETEST",
                        "zone": {
                            "type": "SUPPLY", "pattern": pat["pattern"],
                            "low": neck, "high": pat["extreme"], "mid": neck,
                            "tests": 0, "strength": 1.5,
                        },
                        "candle": rej,
                        "bar_i": i,
                        "measured": pat["measured"],
                        "score": 60 + rej["score"] * 25,
                    })

    if not candidates:
        return _hold(
            "No A+ price-action setup. Need zone rebound, breakout retest, or pattern retest "
            "with candle confirmation. No setup → no trade.",
            steps, price,
        )

    # Quality rail: drop weak multi-touch pure rebounds (Miller: first touch preferred)
    filtered = []
    for c in candidates:
        z = c["zone"]
        tests = int(z.get("tests", 0))
        model = c["model"]
        q = float(c["candle"]["score"])
        if PREFER_FIRST_TOUCH and tests > 1:
            continue
        # Prefer breakout / pattern / RBR-DBD models over pure zone scrapes
        if model == "REBOUND":
            if not ALLOW_WEAK_REBOUND:
                if tests > 0 or q < 0.62:
                    continue
            # pure rebound needs very high candle quality
            if q < 0.62:
                continue
        elif model not in ALLOWED_MODELS and model != "REBOUND":
            continue
        # candle quality floor for all
        if q < 0.50:
            continue
        filtered.append(c)
    if not filtered:
        return _hold(
            "Setups found but failed first-touch / quality rails. No trade.",
            steps, price,
        )
    candidates = filtered

    candidates.sort(key=lambda x: x["score"], reverse=True)
    best = candidates[0]
    direction = best["direction"]
    z = best["zone"]
    rej = best["candle"]
    model = best["model"]

    steps["4_setup"] = {
        "model": model,
        "direction": direction,
        "zone_type": z["type"],
        "zone_pattern": z.get("pattern"),
        "zone_low": round(z["low"], 2),
        "zone_high": round(z["high"], 2),
        "score": round(best["score"], 1),
    }
    steps["5_candle"] = {
        "label": rej["label"],
        "quality": round(rej["score"], 2),
        "bars_ago": last_i - best["bar_i"],
    }

    # ── Risk geometry ──
    entry = price
    buf = max(atr_m5 * SL_BUF_ATR, 0.05)
    extreme = float(rej["extreme"])
    if direction == "BUY":
        # SL under candle + zone low
        sl = min(extreme, z["low"]) - buf
        risk = entry - sl
        if risk < atr_m5 * MIN_RISK_ATR:
            sl = entry - atr_m5 * MIN_RISK_ATR
            risk = entry - sl
        if risk <= 0 or risk > atr_m5 * MAX_RISK_ATR:
            return _hold(f"Risk invalid/wide ({risk:.2f}). Skip.", steps, price)
        # TP: opposite supply or RR
        opp = [x for x in near if x["type"] == "SUPPLY" and x["low"] > entry]
        if opp:
            tp1 = min(opp[0]["low"], entry + PREFER_RR * risk)
            if (tp1 - entry) / risk < MIN_RR:
                tp1 = entry + MIN_RR * risk
        else:
            measured = best.get("measured")
            tp1 = entry + (measured if measured and measured / risk >= MIN_RR else PREFER_RR * risk)
        if (tp1 - entry) / risk < MIN_RR:
            tp1 = entry + MIN_RR * risk
        tp2 = entry + (PREFER_RR + 1.0) * risk
    else:
        sl = max(extreme, z["high"]) + buf
        risk = sl - entry
        if risk < atr_m5 * MIN_RISK_ATR:
            sl = entry + atr_m5 * MIN_RISK_ATR
            risk = sl - entry
        if risk <= 0 or risk > atr_m5 * MAX_RISK_ATR:
            return _hold(f"Risk invalid/wide ({risk:.2f}). Skip.", steps, price)
        opp = [x for x in near if x["type"] == "DEMAND" and x["high"] < entry]
        if opp:
            tp1 = max(opp[0]["high"], entry - PREFER_RR * risk)
            if (entry - tp1) / risk < MIN_RR:
                tp1 = entry - MIN_RR * risk
        else:
            measured = best.get("measured")
            tp1 = entry - (measured if measured and measured / risk >= MIN_RR else PREFER_RR * risk)
        if (entry - tp1) / risk < MIN_RR:
            tp1 = entry - MIN_RR * risk
        tp2 = entry - (PREFER_RR + 1.0) * risk

    rr = abs(tp1 - entry) / max(risk, 1e-9)
    if rr < MIN_RR:
        return _hold(f"RR {rr:.2f} < {MIN_RR}. Skip.", steps, price)

    # Major opposite S/R for management exit (and as TP anchors already used)
    major_levels = collect_major_sr_levels(near + zones, direction, entry, atr_h1)
    # Always include tp1 as a structural exit level
    if direction == "BUY":
        if tp1 not in major_levels:
            major_levels = sorted(set(major_levels + [round(tp1, 2)]))
    else:
        if tp1 not in major_levels:
            major_levels = sorted(set(major_levels + [round(tp1, 2)]), reverse=True)
    major_levels = major_levels[:MAX_MAJOR_SR_LEVELS]

    steps["6_risk"] = {
        "entry": round(entry, 2),
        "sl": round(sl, 2),
        "tp1": round(tp1, 2),
        "tp2": round(tp2, 2),
        "rr": round(rr, 2),
        "risk_pts": round(risk, 2),
        "trailing": "SR_TRAIL",
        "trail_activate_r": TRAIL_ACTIVATE_R,
        "exit_at_major_sr": EXIT_AT_MAJOR_SR,
        "major_sr_levels": major_levels,
    }

    # Confidence — earned only
    conf = 42.0
    conf += min(18.0, rej["score"] * 18.0)
    conf += 10.0 if z.get("tests", 0) == 0 else (5.0 if z.get("tests", 0) == 1 else 0.0)
    conf += 8.0 if model in ("BREAKOUT_RETEST", "PATTERN_RETEST", "RBR", "DBD", "DBR", "RBD") else 4.0
    conf += 8.0 if (direction == "BUY" and bias == "UP") or (direction == "SELL" and bias == "DOWN") else 0.0
    conf += 6.0 if last_i - best["bar_i"] == 0 else 3.0
    conf += 5.0 if rr >= 2.4 else 2.0
    conf += min(6.0, z.get("strength", 0) * 3.0)
    conf = min(94.0, conf)

    if a_plus_only and conf < MIN_CONFIDENCE:
        return _hold(
            f"Setup found ({model}) but conf {conf:.0f} < {MIN_CONFIDENCE:.0f}. No trade.",
            steps, price,
        )

    reason = (
        f"A+ Price Action: {model} {direction} @ {entry:.2f} · "
        f"{z['type']} zone [{z['low']:.2f}-{z['high']:.2f}] ({z.get('pattern')}) · "
        f"candle {rej['label']} · H1 bias {bias} · RR≈{rr:.1f} · conf={conf:.0f} · "
        f"PROFIT-LOCK trail (bank peak) · major S/R exit ≥{MAJOR_SR_MIN_PROFIT_R:.1f}R · "
        f"S/R targets {major_levels[:3]}."
    )

    _DAY_TRADE_COUNT[day_key] = taken  # caller increments on actual fill

    return TradeSetup(
        decision=direction,
        valid=True,
        step_status=steps,
        entry=round(entry, 2),
        stop_loss=round(sl, 2),
        take_profit_1=round(tp1, 2),
        take_profit_2=round(tp2, 2),
        risk_reward=round(rr, 2),
        direction=direction,
        setup_model=model,
        zone_type=z["type"],
        zone_low=round(z["low"], 2),
        zone_high=round(z["high"], 2),
        h1_bias=bias,
        candle_pattern=rej["label"],
        confidence=round(conf, 1),
        reasoning=reason,
        trail_mode="SR_TRAIL",
        major_sr_levels=major_levels,
        risk_points=round(risk, 4),
        trail_activate_r=TRAIL_ACTIVATE_R,
        exit_at_major_sr=True,
    )


def _hold(msg: str, steps: Dict, price: float) -> TradeSetup:
    return TradeSetup(
        decision="HOLD",
        valid=False,
        step_status=steps or {},
        entry=round(price, 2) if price else 0.0,
        stop_loss=0.0,
        take_profit_1=0.0,
        take_profit_2=0.0,
        risk_reward=0.0,
        direction="NONE",
        setup_model="NONE",
        zone_type="NONE",
        zone_low=0.0,
        zone_high=0.0,
        h1_bias="NONE",
        candle_pattern="NONE",
        confidence=30.0,
        reasoning=msg,
        trail_mode="NONE",
        major_sr_levels=[],
        exit_at_major_sr=False,
    )


def load_mt5(bars_m5: int = 500, bars_h1: int = 300):
    import MetaTrader5 as mt5
    if not mt5.initialize():
        raise RuntimeError(f"MT5 init failed: {mt5.last_error()}")
    sym = None
    for s in SYMBOL_CANDIDATES:
        if mt5.symbol_info(s):
            sym = s
            break
    if not sym:
        mt5.shutdown()
        raise RuntimeError("No gold symbol")
    mt5.symbol_select(sym, True)
    r5 = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M5, 0, bars_m5)
    r1 = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_H1, 0, bars_h1)
    mt5.shutdown()
    if r5 is None or len(r5) == 0:
        raise RuntimeError("No M5 data")
    m5 = pd.DataFrame(r5)
    m5["time"] = pd.to_datetime(m5["time"], unit="s", utc=True)
    m5 = m5.set_index("time")
    h1 = pd.DataFrame(r1) if r1 is not None else pd.DataFrame()
    if len(h1):
        h1["time"] = pd.to_datetime(h1["time"], unit="s", utc=True)
        h1 = h1.set_index("time")
    return sym, m5, h1


def main():
    ap = argparse.ArgumentParser(description="Price Action Strategy A+ (book synthesis)")
    ap.add_argument("--bars", type=int, default=500)
    ap.add_argument("--symbol", default="")
    args = ap.parse_args()

    print("=" * 64)
    print("PRICE ACTION STRATEGY · A+")
    print("Sources: Full Course · PA PDF · Dr Wealth · Brooks · Frank Miller S&D")
    print(f"No setup → no trade · conf≥{MIN_CONFIDENCE:.0f} · RR≥{MIN_RR} · KZ {KZ_START:02d}-{KZ_END:02d} UTC")
    print("=" * 64)

    try:
        sym, m5, h1 = load_mt5(args.bars, max(200, args.bars // 3))
        print(f"MT5 {sym} M5={len(m5)} H1={len(h1)}")
    except Exception as e:
        print(f"MT5 failed: {e}")
        sys.exit(1)

    setup = run_setup(m5, h1 if len(h1) else None, trades_taken_today=0)
    out = setup.to_dict()
    out["analysis_time_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out["symbol"] = sym

    print(json.dumps(out, indent=2, default=str))
    print("-" * 64)
    print(f"DECISION: {setup.decision} | conf={setup.confidence} | valid={setup.valid}")
    print(f"Model: {setup.setup_model} | Zone: {setup.zone_type} | Candle: {setup.candle_pattern}")
    print(setup.reasoning)

    try:
        path = __file__.replace("price_action_strategy.py", "last_price_action_scan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2, default=str)
        print(f"Saved: {path}")
    except Exception:
        pass


if __name__ == "__main__":
    main()
