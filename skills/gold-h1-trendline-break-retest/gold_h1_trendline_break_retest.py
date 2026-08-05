"""
Gold H1 · 3-Touch Trendline Break + Retest (Tori management)
============================================================
From: https://www.youtube.com/shorts/npyrt3DsuvQ
Creator style: Tori Trades — micro gold, H1, 3-touch TL, break + retest
Management (same as Tori Playbook Scribd 907054649):
  • Action Line  = broken TL (entry on retest)
  • Safety Line  = opposing TL (or action line after break)
  • TRAIL SL along safety line as structure advances
  • CLOSE trade on body close through safety / action TL break

Entry rules (quality-hardened):
  1. >= 3 DISTINCT spaced touches, multi-day span
  2. Body-close break + displacement
  3. Fresh retest rejection — no chase
  4. H1 EMA bias + London/NY killzone
  5. conf ≥ 86 · RR ≥ 1:2 (prefer 1:2.5)

Standalone — does not modify live AURUM bot.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

SYMBOL_CANDIDATES = ("XAUUSD", "GOLD", "XAUUSDm", "XAUUSD.a")

# ── Structure ──────────────────────────────────────────────────────────────
SWING_L, SWING_R = 2, 2
MIN_TOUCHES = 3
MIN_SPAN_BARS = 48          # was 36 — force multi-day TL
PREFER_SPAN_BARS = 80       # ~3+ days
MIN_TOUCH_SPACING = 6       # was 3 — distinct touches only
TOUCH_TOL_ATR = 0.18        # tighter line membership
MIN_SLOPE_ATR_PER_BAR = 0.008  # reject near-flat “trendlines”

# ── Break / retest ─────────────────────────────────────────────────────────
BREAK_BUFFER_ATR = 0.06
MIN_BREAK_BODY_ATR = 0.30   # break candle must mean something
DISPLACE_ATR = 0.35         # must run away from line before retest counts
RETEST_TOL_ATR = 0.22
MAX_BREAK_AGE = 16          # was 48 — stale breaks are noise
MAX_RETEST_AGE = 2          # retest must be THIS bar or previous only
MAX_CHASE_ATR = 0.70        # don't buy after already ran from retest

# ── Risk ───────────────────────────────────────────────────────────────────
MIN_RR = 2.0
PREFER_RR = 2.5             # more hittable than 3.0 on gold H1 noise
SL_BUF_ATR = 0.15
MIN_RISK_ATR = 0.40
MAX_RISK_ATR = 1.40         # was 2.0 — skip wide SL setups

# ── Filters ────────────────────────────────────────────────────────────────
MIN_CONFIDENCE = 86.0       # was 80; free conf inflation removed
KILLZONE_ONLY = True
KZ_START_UTC = 7
KZ_END_UTC = 20
REQUIRE_EMA_BIAS = True
EMA_FAST = 21
EMA_SLOW = 50
A_PLUS_ONLY = True

# ── Tori-style management ──────────────────────────────────────────────────
TRAIL_ALONG_SAFETY = True
EXIT_ON_SAFETY_BREAK = True
SAFETY_BREAK_BUFFER_ATR = 0.05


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
    trendline_type: str
    touches: int
    break_price: float
    retest: bool
    confidence: float
    reasoning: str
    # Tori Action/Safety trail payload (multi-skill + live)
    setup_type: str = "BREAK_RETEST"
    action_line: str = "NONE"
    safety_line: str = "NONE"
    safety_slope: float = 0.0
    safety_y0: float = 0.0
    safety_type: str = "NONE"          # ASCENDING | DESCENDING
    action_slope: float = 0.0
    action_y0: float = 0.0
    action_type: str = "NONE"
    trail_mode: str = "SAFETY_LINE"
    exit_on_safety_break: bool = True
    source: str = "gold_h1_trendline_break_retest"
    video: str = "https://www.youtube.com/shorts/npyrt3DsuvQ"
    playbook: str = "Tori Action/Safety trail + TL break exit"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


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
    return df


def atr_series(df: pd.DataFrame, period: int = 14) -> pd.Series:
    h, l, c = df["high"], df["low"], df["close"]
    tr = pd.concat([(h - l), (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def ema_series(s: pd.Series, span: int) -> pd.Series:
    return s.ewm(span=span, adjust=False).mean()


def in_killzone(ts) -> bool:
    if not KILLZONE_ONLY:
        return True
    try:
        if getattr(ts, "tzinfo", None) is not None:
            hour = ts.tz_convert("UTC").hour if hasattr(ts, "tz_convert") else ts.hour
        else:
            hour = int(pd.Timestamp(ts).hour)
    except Exception:
        hour = datetime.now(timezone.utc).hour
    return KZ_START_UTC <= hour < KZ_END_UTC


def swing_points(df: pd.DataFrame) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
    n = len(df)
    highs, lows = [], []
    h = df["high"].values
    l = df["low"].values
    for i in range(SWING_L, n - SWING_R):
        window_h = h[i - SWING_L : i + SWING_R + 1]
        window_l = l[i - SWING_L : i + SWING_R + 1]
        if h[i] >= window_h.max():
            highs.append((i, float(h[i])))
        if l[i] <= window_l.min():
            lows.append((i, float(l[i])))
    return highs, lows


def fit_line(p1: Tuple[int, float], p2: Tuple[int, float]) -> Tuple[float, float]:
    x1, y1 = p1
    x2, y2 = p2
    if x2 == x1:
        return 0.0, y1
    slope = (y2 - y1) / (x2 - x1)
    intercept = y1 - slope * x1
    return slope, intercept


def line_y(slope: float, intercept: float, x: int) -> float:
    return slope * x + intercept


def opposing_line(
    lines: List[Dict[str, Any]],
    action: Dict[str, Any],
    direction: str,
) -> Optional[Dict[str, Any]]:
    """Tori Safety Line for break: opposing structure TL."""
    want = "ASCENDING" if direction == "BUY" else "DESCENDING"
    cands = [L for L in lines if L["type"] == want and L is not action]
    if not cands:
        return None
    return max(cands, key=lambda L: L.get("score", L.get("touches", 0) * 10 + L.get("span_bars", 0) / 10))


def safety_line_price(slope: float, y0: float, hours_elapsed: float) -> float:
    """Project safety line; slope is price per H1 bar ≈ per hour."""
    return y0 + slope * max(0.0, hours_elapsed)


def manage_h1_tl_position(
    direction: str,
    entry: float,
    current_sl: float,
    current_tp: float,
    bar_open: float,
    bar_high: float,
    bar_low: float,
    bar_close: float,
    hours_elapsed: float,
    safety_slope: float,
    safety_y0: float,
    safety_type: str,
    atr: float = 1.0,
    trail: bool = True,
) -> Dict[str, Any]:
    """
    Tori-style management for gold_h1_trendline:
      1) Trail SL along safety/action TL
      2) Exit on body close through that TL
      3) Honor hard TP / SL
    """
    buf = max(atr * SL_BUF_ATR, 0.15)
    break_buf = max(atr * SAFETY_BREAK_BUFFER_ATR, 0.05)
    y = safety_line_price(safety_slope, safety_y0, hours_elapsed)
    new_sl = current_sl
    trail_active = False

    if trail and TRAIL_ALONG_SAFETY and safety_type in ("ASCENDING", "DESCENDING"):
        if direction == "BUY":
            candidate = y - buf
            if candidate > new_sl and candidate < bar_close:
                new_sl = round(candidate, 2)
                trail_active = True
        else:
            candidate = y + buf
            if (new_sl <= 0 or candidate < new_sl) and candidate > bar_close:
                new_sl = round(candidate, 2)
                trail_active = True

    if EXIT_ON_SAFETY_BREAK and safety_type in ("ASCENDING", "DESCENDING"):
        if direction == "BUY" and bar_close < y - break_buf:
            return {
                "sl": new_sl, "exit": True, "exit_price": round(bar_close, 2),
                "exit_reason": "SAFETY_BREAK", "safety_y": round(y, 2),
                "trail_active": trail_active,
            }
        if direction == "SELL" and bar_close > y + break_buf:
            return {
                "sl": new_sl, "exit": True, "exit_price": round(bar_close, 2),
                "exit_reason": "SAFETY_BREAK", "safety_y": round(y, 2),
                "trail_active": trail_active,
            }

    if direction == "BUY" and bar_high >= current_tp > 0:
        return {
            "sl": new_sl, "exit": True, "exit_price": round(current_tp, 2),
            "exit_reason": "TP", "safety_y": round(y, 2), "trail_active": trail_active,
        }
    if direction == "SELL" and current_tp > 0 and bar_low <= current_tp:
        return {
            "sl": new_sl, "exit": True, "exit_price": round(current_tp, 2),
            "exit_reason": "TP", "safety_y": round(y, 2), "trail_active": trail_active,
        }

    if direction == "BUY" and bar_low <= new_sl:
        reason = "TRAIL_SAFETY" if trail_active and new_sl >= entry else (
            "TRAIL" if trail_active and new_sl > entry else "SL"
        )
        return {
            "sl": new_sl, "exit": True, "exit_price": round(new_sl, 2),
            "exit_reason": reason, "safety_y": round(y, 2), "trail_active": trail_active,
        }
    if direction == "SELL" and bar_high >= new_sl:
        reason = "TRAIL_SAFETY" if trail_active and new_sl <= entry else (
            "TRAIL" if trail_active else "SL"
        )
        return {
            "sl": new_sl, "exit": True, "exit_price": round(new_sl, 2),
            "exit_reason": reason, "safety_y": round(y, 2), "trail_active": trail_active,
        }

    return {
        "sl": new_sl, "exit": False, "exit_price": 0.0, "exit_reason": "",
        "safety_y": round(y, 2), "trail_active": trail_active,
    }


# Alias so multi-skill can call the same name as tori if desired
manage_tori_position = manage_h1_tl_position


def count_touches(
    points: List[Tuple[int, float]],
    slope: float,
    intercept: float,
    atr_val: float,
) -> List[Tuple[int, float]]:
    tol = max(atr_val * TOUCH_TOL_ATR, 0.15)
    touches = []
    last_i = -999
    for i, p in points:
        y = line_y(slope, intercept, i)
        if abs(p - y) <= tol:
            if i - last_i >= MIN_TOUCH_SPACING:
                touches.append((i, p))
                last_i = i
    return touches


def build_trendlines(df: pd.DataFrame, atr_val: float) -> List[Dict[str, Any]]:
    highs, lows = swing_points(df)
    lines: List[Dict[str, Any]] = []
    n = len(df)
    min_slope = atr_val * MIN_SLOPE_ATR_PER_BAR

    for a in range(len(highs)):
        for b in range(a + 1, len(highs)):
            p1, p2 = highs[a], highs[b]
            if p2[0] - p1[0] < 8:
                continue
            slope, intercept = fit_line(p1, p2)
            if slope >= -min_slope:
                continue
            touches = count_touches(highs, slope, intercept, atr_val)
            if len(touches) < MIN_TOUCHES:
                continue
            span = touches[-1][0] - touches[0][0]
            if span < MIN_SPAN_BARS:
                continue
            # last touch shouldn't be ancient relative to end of sample
            if n - 1 - touches[-1][0] > 100:
                continue
            span = touches[-1][0] - touches[0][0]
            sc = len(touches) * 10 + min(span, 168) / 10
            if span >= PREFER_SPAN_BARS:
                sc += 15
            sc += min(10.0, abs(slope) / max(atr_val, 1e-9) * 50)
            lines.append({
                "type": "DESCENDING",
                "side": "RESISTANCE",
                "slope": slope,
                "intercept": intercept,
                "touches": len(touches),
                "touch_points": touches,
                "span_bars": span,
                "y_at_end": line_y(slope, intercept, n - 1),
                "first_i": touches[0][0],
                "last_touch_i": touches[-1][0],
                "score": sc,
                "label": "DESCENDING_RESISTANCE",
            })

    for a in range(len(lows)):
        for b in range(a + 1, len(lows)):
            p1, p2 = lows[a], lows[b]
            if p2[0] - p1[0] < 8:
                continue
            slope, intercept = fit_line(p1, p2)
            if slope <= min_slope:
                continue
            touches = count_touches(lows, slope, intercept, atr_val)
            if len(touches) < MIN_TOUCHES:
                continue
            span = touches[-1][0] - touches[0][0]
            if span < MIN_SPAN_BARS:
                continue
            if n - 1 - touches[-1][0] > 100:
                continue
            sc = len(touches) * 10 + min(span, 168) / 10
            if span >= PREFER_SPAN_BARS:
                sc += 15
            sc += min(10.0, abs(slope) / max(atr_val, 1e-9) * 50)
            lines.append({
                "type": "ASCENDING",
                "side": "SUPPORT",
                "slope": slope,
                "intercept": intercept,
                "touches": len(touches),
                "touch_points": touches,
                "span_bars": span,
                "y_at_end": line_y(slope, intercept, n - 1),
                "first_i": touches[0][0],
                "last_touch_i": touches[-1][0],
                "score": sc,
                "label": "ASCENDING_SUPPORT",
            })

    lines.sort(key=lambda L: L.get("score", 0), reverse=True)
    return lines[:10]


def detect_break(
    df: pd.DataFrame,
    line: Dict[str, Any],
    atr_val: float,
) -> Optional[Dict[str, Any]]:
    """First meaningful body-close break after last touch."""
    slope, intercept = line["slope"], line["intercept"]
    start = line["last_touch_i"] + 1
    buf = atr_val * BREAK_BUFFER_ATR
    min_body = atr_val * MIN_BREAK_BODY_ATR
    closes = df["close"].values
    opens = df["open"].values

    for i in range(start, len(df)):
        y = line_y(slope, intercept, i)
        cl = float(closes[i])
        op = float(opens[i])
        body = abs(cl - op)
        if body < min_body:
            continue
        if line["type"] == "DESCENDING":
            # bullish break of resistance TL
            if cl > y + buf and cl > op and op <= y + buf * 2:
                return {
                    "direction": "BUY",
                    "bar_i": i,
                    "close": cl,
                    "line_y": y,
                    "body": body,
                    "type": "BREAK_ABOVE_DESC_TL",
                }
        else:
            if cl < y - buf and cl < op and op >= y - buf * 2:
                return {
                    "direction": "SELL",
                    "bar_i": i,
                    "close": cl,
                    "line_y": y,
                    "body": body,
                    "type": "BREAK_BELOW_ASC_TL",
                }
    return None


def had_displacement(
    df: pd.DataFrame,
    line: Dict[str, Any],
    brk: Dict[str, Any],
    atr_val: float,
) -> bool:
    """
    After break, price must push away from the TL before a retest is valid.
    Prevents 'retest' signals that are just noise on the break bar.
    """
    slope, intercept = line["slope"], line["intercept"]
    need = atr_val * DISPLACE_ATR
    direction = brk["direction"]
    end = min(len(df), brk["bar_i"] + 12)
    for i in range(brk["bar_i"] + 1, end):
        y = line_y(slope, intercept, i)
        hi = float(df["high"].iloc[i])
        lo = float(df["low"].iloc[i])
        cl = float(df["close"].iloc[i])
        if direction == "BUY":
            if lo > y + need or cl > y + need:
                return True
        else:
            if hi < y - need or cl < y - need:
                return True
    return False


def _rejection_quality(op: float, hi: float, lo: float, cl: float, direction: str, atr_val: float) -> float:
    """0–1 score for pin / rejection body."""
    rng = max(hi - lo, 1e-9)
    body = abs(cl - op)
    if direction == "BUY":
        lower_wick = min(op, cl) - lo
        upper_wick = hi - max(op, cl)
        bull = cl >= op
        score = 0.0
        if bull:
            score += 0.35
        if lower_wick >= 0.35 * rng:
            score += 0.35
        if body <= 0.55 * rng:
            score += 0.15
        if lower_wick > upper_wick:
            score += 0.15
        if cl - lo >= 0.5 * atr_val * 0.3:
            score += 0.0
        return min(1.0, score)
    # SELL
    upper_wick = hi - max(op, cl)
    lower_wick = min(op, cl) - lo
    bear = cl <= op
    score = 0.0
    if bear:
        score += 0.35
    if upper_wick >= 0.35 * rng:
        score += 0.35
    if body <= 0.55 * rng:
        score += 0.15
    if upper_wick > lower_wick:
        score += 0.15
    return min(1.0, score)


def detect_retest(
    df: pd.DataFrame,
    line: Dict[str, Any],
    brk: Dict[str, Any],
    atr_val: float,
) -> Optional[Dict[str, Any]]:
    """
    Valid retest:
      1) displacement after break happened
      2) later bar tags the line within tolerance
      3) closes back on the correct side with rejection quality
    Takes the FIRST quality retest only (failed retests invalidate).
    """
    if not had_displacement(df, line, brk, atr_val):
        return None

    slope, intercept = line["slope"], line["intercept"]
    tol = atr_val * RETEST_TOL_ATR
    direction = brk["direction"]
    # start after at least one bar of displacement opportunity
    start = brk["bar_i"] + 2

    for i in range(start, len(df)):
        y = line_y(slope, intercept, i)
        hi = float(df["high"].iloc[i])
        lo = float(df["low"].iloc[i])
        cl = float(df["close"].iloc[i])
        op = float(df["open"].iloc[i])

        if direction == "BUY":
            tags = lo <= y + tol and lo >= y - tol * 1.2
            holds = cl > y + atr_val * 0.02
            if not (tags and holds):
                # if price already closed deep back under line → break failed
                if cl < y - tol:
                    return None
                continue
            q = _rejection_quality(op, hi, lo, cl, "BUY", atr_val)
            if q < 0.45 and not (cl > op and holds):
                continue
            return {
                "bar_i": i,
                "extreme": lo,
                "close": cl,
                "line_y": y,
                "quality": q,
                "type": "RETEST_LONG",
            }
        else:
            tags = hi >= y - tol and hi <= y + tol * 1.2
            holds = cl < y - atr_val * 0.02
            if not (tags and holds):
                if cl > y + tol:
                    return None
                continue
            q = _rejection_quality(op, hi, lo, cl, "SELL", atr_val)
            if q < 0.45 and not (cl < op and holds):
                continue
            return {
                "bar_i": i,
                "extreme": hi,
                "close": cl,
                "line_y": y,
                "quality": q,
                "type": "RETEST_SHORT",
            }
    return None


def ema_bias_ok(df: pd.DataFrame, direction: str) -> Tuple[bool, str]:
    if not REQUIRE_EMA_BIAS or len(df) < EMA_SLOW + 5:
        return True, "EMA bias skipped"
    close = df["close"]
    ema_f = float(ema_series(close, EMA_FAST).iloc[-1])
    ema_s = float(ema_series(close, EMA_SLOW).iloc[-1])
    px = float(close.iloc[-1])
    if direction == "BUY":
        ok = px >= ema_f * 0.999 and ema_f >= ema_s * 0.998
        return ok, f"EMA bias BUY: px={px:.2f} e{EMA_FAST}={ema_f:.2f} e{EMA_SLOW}={ema_s:.2f} ok={ok}"
    ok = px <= ema_f * 1.001 and ema_f <= ema_s * 1.002
    return ok, f"EMA bias SELL: px={px:.2f} e{EMA_FAST}={ema_f:.2f} e{EMA_SLOW}={ema_s:.2f} ok={ok}"


def run_setup(df: pd.DataFrame, require_retest: bool = True, a_plus_only: bool = True) -> TradeSetup:
    """
    A+ gold H1 trendline: quality 3-touch break + fresh retest only.
    Hard filters reduce spam / false retests that caused 1W/6L bleed.
    """
    if a_plus_only or A_PLUS_ONLY:
        require_retest = True

    df = ensure_ohlc(df)
    # Cap history for multi-skill speed
    if len(df) > 220:
        df = df.iloc[-220:].copy()
    if len(df) < 100:
        return _hold("Not enough H1 bars for A+ 3-touch trendline model.", {}, 0.0)

    atr_val = float(atr_series(df).iloc[-1] or 1.0)
    price = float(df["close"].iloc[-1])
    n = len(df)
    last_ts = df.index[-1]

    steps: Dict[str, Any] = {
        "0_a_plus": {
            "require_retest": True,
            "min_conf": MIN_CONFIDENCE,
            "no_trailing_sl": True,
            "min_touches": MIN_TOUCHES,
            "min_span": MIN_SPAN_BARS,
            "killzone_only": KILLZONE_ONLY,
            "ema_bias": REQUIRE_EMA_BIAS,
            "max_break_age": MAX_BREAK_AGE,
            "max_retest_age": MAX_RETEST_AGE,
        },
        "1_timeframe": "H1",
        "2_trendlines": [],
        "3_selected_tl": None,
        "4_break": None,
        "5_retest": None,
        "6_risk": None,
        "7_filters": {},
    }

    if not in_killzone(last_ts):
        steps["7_filters"]["killzone"] = False
        return _hold(
            f"Outside killzone ({pd.Timestamp(last_ts).strftime('%H:%M')} UTC). "
            f"A+ H1 TL only {KZ_START_UTC:02d}–{KZ_END_UTC:02d} UTC.",
            steps, price,
        )
    steps["7_filters"]["killzone"] = True

    lines = build_trendlines(df, atr_val)
    steps["2_trendlines"] = [
        {
            "type": L["type"],
            "touches": L["touches"],
            "span_bars": L["span_bars"],
            "y_at_end": round(L["y_at_end"], 2),
            "slope": round(L["slope"], 6),
        }
        for L in lines[:5]
    ]

    if not lines:
        return _hold(
            "No valid A+ trendline (need ≥3 spaced touches, multi-day span, real slope).",
            steps, price,
        )

    best_setup = None
    for line in lines:
        brk = detect_break(df, line, atr_val)
        if not brk:
            continue
        break_age = n - 1 - brk["bar_i"]
        if break_age > MAX_BREAK_AGE:
            continue
        if break_age < 2:
            # need room for displacement + retest; don't enter on pure breakout bar
            if require_retest:
                continue

        retest = detect_retest(df, line, brk, atr_val) if require_retest else None
        if require_retest:
            if not retest:
                continue
            retest_age = n - 1 - retest["bar_i"]
            if retest_age > MAX_RETEST_AGE:
                continue
            # still near the line — no chase
            y_now = line_y(line["slope"], line["intercept"], n - 1)
            if abs(price - y_now) > atr_val * MAX_CHASE_ATR:
                continue
            # price must remain on correct side of TL
            if brk["direction"] == "BUY" and price < y_now - atr_val * 0.05:
                continue
            if brk["direction"] == "SELL" and price > y_now + atr_val * 0.05:
                continue
        else:
            if break_age > 4:
                continue
            retest = None
            y_now = line_y(line["slope"], line["intercept"], n - 1)

        bias_ok, bias_msg = ema_bias_ok(df, brk["direction"])
        if not bias_ok:
            continue

        score = line["touches"] * 12 + min(line["span_bars"], 168) / 4
        score += 30 if retest else 0
        score += 12 if line["span_bars"] >= PREFER_SPAN_BARS else 0
        score += 10 * float((retest or {}).get("quality", 0.5))
        score += max(0, 8 - break_age)  # fresher break better
        candidate = {
            "line": line,
            "break": brk,
            "retest": retest,
            "score": score,
            "bias_msg": bias_msg,
            "y_now": line_y(line["slope"], line["intercept"], n - 1),
        }
        if best_setup is None or candidate["score"] > best_setup["score"]:
            best_setup = candidate

    if not best_setup:
        top = lines[0]
        y = line_y(top["slope"], top["intercept"], n - 1)
        brk = detect_break(df, top, atr_val)
        steps["3_selected_tl"] = {
            "type": top["type"],
            "touches": top["touches"],
            "span_bars": top["span_bars"],
            "y_now": round(y, 2),
        }
        steps["4_break"] = brk
        return _hold(
            f"No A+ quality break+retest. Best TL {top['type']} "
            f"touches={top['touches']} span={top['span_bars']}. "
            f"Need displacement → fresh rejection retest · EMA bias · killzone.",
            steps, price,
        )

    line = best_setup["line"]
    brk = best_setup["break"]
    retest = best_setup["retest"]
    direction = brk["direction"]
    y_now = best_setup["y_now"]

    if (a_plus_only or A_PLUS_ONLY) and not retest:
        return _hold("A+ requires retest — breakout-only blocked.", steps, price)

    steps["3_selected_tl"] = {
        "type": line["type"],
        "side": line["side"],
        "touches": line["touches"],
        "span_bars": line["span_bars"],
        "slope": round(line["slope"], 6),
        "y_at_end": round(line["y_at_end"], 2),
        "y_now": round(y_now, 2),
    }
    steps["4_break"] = {
        "type": brk["type"],
        "direction": brk["direction"],
        "close": round(brk["close"], 2),
        "line_y": round(brk["line_y"], 2),
        "bars_ago": n - 1 - brk["bar_i"],
        "body": round(float(brk.get("body", 0)), 2),
    }
    steps["5_retest"] = {
        "type": retest["type"],
        "extreme": round(retest["extreme"], 2),
        "line_y": round(retest["line_y"], 2),
        "bars_ago": n - 1 - retest["bar_i"],
        "quality": round(float(retest.get("quality", 0)), 2),
    }
    steps["7_filters"]["ema"] = best_setup.get("bias_msg", "")

    entry = price
    buf = max(atr_val * SL_BUF_ATR, 0.08)
    extreme = float(retest["extreme"])

    # Prefer swing extreme near retest, but never wider than MAX_RISK_ATR
    if direction == "BUY":
        # SL under retest low; if entry already far, skip (chase)
        sl = extreme - buf
        risk = entry - sl
        if risk < atr_val * MIN_RISK_ATR:
            sl = entry - atr_val * MIN_RISK_ATR
            risk = entry - sl
        if risk <= 0 or risk > atr_val * MAX_RISK_ATR:
            return _hold(f"A+ risk invalid/wide ({risk:.2f} pts / ATR={atr_val:.2f}). Skip.", steps, price)
        # distance from line: if chasing beyond retest zone, skip
        if entry - y_now > atr_val * MAX_CHASE_ATR:
            return _hold(f"Chased breakout ({entry - y_now:.2f} > {atr_val * MAX_CHASE_ATR:.2f}). Skip.", steps, price)
        tp1 = entry + PREFER_RR * risk
        if (tp1 - entry) / risk < MIN_RR:
            tp1 = entry + MIN_RR * risk
        tp2 = entry + (PREFER_RR + 1.0) * risk
    else:
        sl = extreme + buf
        risk = sl - entry
        if risk < atr_val * MIN_RISK_ATR:
            sl = entry + atr_val * MIN_RISK_ATR
            risk = sl - entry
        if risk <= 0 or risk > atr_val * MAX_RISK_ATR:
            return _hold(f"A+ risk invalid/wide ({risk:.2f} pts / ATR={atr_val:.2f}). Skip.", steps, price)
        if y_now - entry > atr_val * MAX_CHASE_ATR:
            return _hold(f"Chased breakdown ({y_now - entry:.2f}). Skip.", steps, price)
        tp1 = entry - PREFER_RR * risk
        if (entry - tp1) / risk < MIN_RR:
            tp1 = entry - MIN_RR * risk
        tp2 = entry - (PREFER_RR + 1.0) * risk

    rr = abs(tp1 - entry) / max(risk, 1e-9)

    # ── Tori Action / Safety geometry ──
    # Action = broken TL. Safety = opposing TL if available, else action line
    # (after break the action TL flips role: resistance→support for BUY, etc.)
    safety = opposing_line(lines, line, direction)
    if safety is not None:
        safety_slope = float(safety["slope"])
        safety_y0 = float(line_y(safety["slope"], safety["intercept"], n - 1))
        safety_type = str(safety["type"])
        safety_label = safety.get("label", f"{safety['type']}_{safety['side']}")
    else:
        # Use broken action line as trail/exit line (body close back through = fail)
        safety_slope = float(line["slope"])
        safety_y0 = float(y_now)
        # After break: BUY above desc line → trail under that line as support
        # SELL below asc line → trail above that line as resistance
        if direction == "BUY":
            safety_type = "ASCENDING" if line["type"] == "DESCENDING" else line["type"]
            # For trail logic: BUY needs support-style (ASCENDING semantics)
            safety_type = "ASCENDING"
        else:
            safety_type = "DESCENDING"
        safety_label = line.get("label", f"{line['type']}_{line['side']}") + "_FLIPPED"

    action_y0 = float(y_now)
    action_label = line.get("label", f"{line['type']}_{line['side']}")

    # Prefer SL beyond safety if tighter risk still valid
    if safety is not None:
        if direction == "BUY":
            sy = safety_y0
            sl_cand = min(sl, sy - buf)
            if entry - sl_cand >= atr_val * MIN_RISK_ATR and entry - sl_cand <= atr_val * MAX_RISK_ATR:
                sl = sl_cand
                risk = entry - sl
                tp1 = entry + PREFER_RR * risk
                tp2 = entry + (PREFER_RR + 1.0) * risk
                rr = PREFER_RR
        else:
            sy = safety_y0
            sl_cand = max(sl, sy + buf)
            if sl_cand - entry >= atr_val * MIN_RISK_ATR and sl_cand - entry <= atr_val * MAX_RISK_ATR:
                sl = sl_cand
                risk = sl - entry
                tp1 = entry - PREFER_RR * risk
                tp2 = entry - (PREFER_RR + 1.0) * risk
                rr = PREFER_RR

    steps["6_risk"] = {
        "entry": round(entry, 2),
        "sl": round(sl, 2),
        "tp1": round(tp1, 2),
        "tp2": round(tp2, 2),
        "rr": round(rr, 2),
        "risk_points": round(risk, 2),
        "atr": round(atr_val, 2),
        "trailing_sl": "SAFETY_LINE_TRAIL",
        "exit_on_tl_break": True,
        "action_line": action_label,
        "safety_line": safety_label,
        "safety_y0": round(safety_y0, 2),
        "safety_slope": round(safety_slope, 6),
        "safety_type": safety_type,
    }

    # Strict confidence — must earn every point (no free +16 retest max-out to 95)
    conf = 40.0
    conf += min(12.0, (line["touches"] - 2) * 4.0)           # 3 touches → +4, 5 → +12
    conf += 10.0 if line["span_bars"] >= PREFER_SPAN_BARS else 4.0
    conf += 8.0 if line["span_bars"] >= MIN_SPAN_BARS + 20 else 0.0
    conf += min(12.0, float(retest.get("quality", 0.5)) * 12.0)
    conf += 8.0 if (n - 1 - retest["bar_i"]) == 0 else (5.0 if (n - 1 - retest["bar_i"]) == 1 else 0.0)
    conf += 6.0 if (n - 1 - brk["bar_i"]) <= 10 else (3.0 if (n - 1 - brk["bar_i"]) <= 16 else 0.0)
    conf += 5.0 if float(brk.get("body", 0)) >= atr_val * 0.45 else 2.0
    conf += 4.0 if abs(price - y_now) <= atr_val * 0.35 else 0.0
    conf += 3.0 if rr >= 2.4 else 0.0
    conf += 3.0 if safety is not None else 0.0
    conf = min(94.0, conf)  # hard cap under old free-95

    if conf < MIN_CONFIDENCE:
        return _hold(
            f"Setup present but conf {conf:.0f} < {MIN_CONFIDENCE:.0f} A+ floor. Skip.",
            steps, price,
        )

    reason = (
        f"A+ Gold H1 TL (Tori mgmt): Action={action_label} "
        f"({line['touches']} touches, span {line['span_bars']}) · "
        f"Safety={safety_label} · {brk['type']} + retest "
        f"(q={float(retest.get('quality', 0)):.2f}) · {direction} @ {entry:.2f} · "
        f"TRAIL along safety · EXIT on TL/safety body-close break · "
        f"RR≈{rr:.1f} · conf={conf:.0f}."
    )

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
        trendline_type=line["type"],
        touches=int(line["touches"]),
        break_price=round(float(brk["close"]), 2),
        retest=True,
        confidence=round(conf, 1),
        reasoning=reason,
        setup_type="BREAK_RETEST",
        action_line=action_label,
        safety_line=safety_label,
        safety_slope=round(safety_slope, 8),
        safety_y0=round(safety_y0, 4),
        safety_type=safety_type,
        action_slope=round(float(line["slope"]), 8),
        action_y0=round(action_y0, 4),
        action_type=str(line["type"]),
        trail_mode="SAFETY_LINE",
        exit_on_safety_break=True,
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
        trendline_type="NONE",
        touches=0,
        break_price=0.0,
        retest=False,
        confidence=30.0,
        reasoning=msg,
        trail_mode="NONE",
        exit_on_safety_break=False,
    )


def load_csv(path: str) -> pd.DataFrame:
    return ensure_ohlc(pd.read_csv(path))


def load_mt5(symbol: Optional[str] = None, bars: int = 300):
    import MetaTrader5 as mt5
    if not mt5.initialize():
        raise RuntimeError(f"MT5 init failed: {mt5.last_error()}")
    sym = symbol
    if not sym:
        for s in SYMBOL_CANDIDATES:
            if mt5.symbol_info(s):
                sym = s
                break
    if not sym:
        mt5.shutdown()
        raise RuntimeError("No gold symbol")
    mt5.symbol_select(sym, True)
    rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_H1, 0, bars)
    mt5.shutdown()
    if rates is None or len(rates) == 0:
        raise RuntimeError("No H1 data")
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s")
    df = df.set_index("time")
    return sym, df


def main():
    ap = argparse.ArgumentParser(description="Gold H1 3-touch TL break + retest (A+)")
    ap.add_argument("--csv", default="")
    ap.add_argument("--bars", type=int, default=300)
    ap.add_argument("--symbol", default="")
    ap.add_argument("--allow-breakout", action="store_true", help="Allow entry without retest")
    args = ap.parse_args()

    print("=" * 62)
    print("GOLD H1 · A+ TRENDLINE BREAK + RETEST (Tori management)")
    print("Video: https://www.youtube.com/shorts/npyrt3DsuvQ")
    print(
        f"A+ · retest+displacement · conf≥{MIN_CONFIDENCE:.0f} · "
        f"KZ {KZ_START_UTC:02d}-{KZ_END_UTC:02d} UTC · TRAIL safety · EXIT on TL break"
    )
    print("=" * 62)

    if args.csv:
        df = load_csv(args.csv)
        sym = "CSV"
        print(f"CSV {args.csv}: {len(df)} bars (expect H1)")
    else:
        try:
            sym, df = load_mt5(args.symbol or None, args.bars)
            print(f"MT5 {sym} H1={len(df)}")
        except Exception as e:
            print(f"MT5 failed: {e}")
            sys.exit(1)

    setup = run_setup(
        df,
        require_retest=not args.allow_breakout,
        a_plus_only=not args.allow_breakout,
    )
    out = setup.to_dict()
    out["analysis_time_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out["symbol"] = sym

    print(json.dumps(out, indent=2, default=str))
    print("-" * 62)
    print(f"DECISION: {setup.decision} | conf={setup.confidence} | valid={setup.valid}")
    print(setup.reasoning)

    try:
        path = __file__.replace("gold_h1_trendline_break_retest.py", "last_gold_h1_tl_scan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2, default=str)
        print(f"Saved: {path}")
    except Exception:
        pass


if __name__ == "__main__":
    main()
