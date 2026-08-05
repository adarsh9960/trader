"""
Tori Trades · Trendline Playbook (Scribd / TradeZella guide)
============================================================
Source: https://www.scribd.com/document/907054649/Tori-Trades-Playbook
Playlist: https://www.youtube.com/playlist?list=PL3NrHhGiBRFpd-BjOWvyoc6Xr2GQ2yKdb
Channel:  Tori Trades (@ToriTrades)

Playbook rules implemented:
  • Action Line  = entry (bounce touch OR body-close break of TL)
  • Safety Line  = risk + trail + exit (same TL on bounce; opposing TL on break)
  • ≥ 2–3 clear touches, ~1 week+ span, shallow slope, price not slicing line
  • Setups: BOUNCE · BREAK (2/3-touch) · BREAK_RETEST
  • TRAIL SL along safety line as structure advances
  • CLOSE trade on body close through safety line (no exceptions)
  • Skip if risk entry→safety too wide · conf ≥ 80 · max 1 trade/day A+

Standalone — does not modify live AURUM bot.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

SYMBOL_CANDIDATES = ("XAUUSD", "GOLD", "XAUUSDm", "XAUUSD.a")
PLAYLIST = "https://www.youtube.com/playlist?list=PL3NrHhGiBRFpd-BjOWvyoc6Xr2GQ2yKdb"
VIDEO_EDGE = "https://www.youtube.com/watch?v=W_zXskvHimM"  # My Trend Line Trading Edge

SWING_L, SWING_R = 2, 2
MIN_TOUCHES = 3                # A+ default; 2-touch breaks allowed as secondary
MIN_TOUCHES_BREAK2 = 2         # playbook: track 2-touch breaks separately
MIN_TOUCH_GAP = 6              # bars between taps (not clustered)
MIN_SPAN_BARS = 36             # ~1.5 day H1 (~1 week on H4 playbook)
PREFER_SPAN_BARS = 120         # ~1 week H1
TOUCH_TOL_ATR = 0.28
BREAK_BUFFER_ATR = 0.05
RETEST_TOL_ATR = 0.40
BOUNCE_TOL_ATR = 0.35
MIN_RR = 2.0
PREFER_RR = 3.0
MIN_CONFIDENCE = 80.0          # A+ high accuracy
MAX_TRADES_PER_DAY = 1
SL_BUF_ATR = 0.18              # room beyond safety so wicks don't stop out
MAX_RISK_ATR = 2.4
MIN_RISK_ATR = 0.30
MAX_ABS_SLOPE_ATR = 0.12       # shallow lines (playbook: cleaner angles)
MAX_BREAK_AGE = 48
MAX_BOUNCE_AGE = 3
PREFER_RETEST = True
REQUIRE_H4_ALIGN = False
# Trail: move SL with safety line; exit on body close through safety
TRAIL_ALONG_SAFETY = True
EXIT_ON_SAFETY_BREAK = True
SAFETY_BREAK_BUFFER_ATR = 0.05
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
    setup_type: str            # BOUNCE | BREAK_RETEST | BREAK | BREAK_2TOUCH
    action_line: str           # DESCENDING_RESISTANCE | ASCENDING_SUPPORT
    safety_line: str
    touches: int
    span_bars: int
    confidence: float
    reasoning: str
    # Playbook management payload (trail SL + close on safety break)
    safety_slope: float = 0.0          # price per H1 bar
    safety_y0: float = 0.0             # safety line price at entry bar
    safety_type: str = "NONE"          # ASCENDING | DESCENDING
    action_slope: float = 0.0
    action_y0: float = 0.0
    action_type: str = "NONE"
    trail_mode: str = "SAFETY_LINE"    # SAFETY_LINE | NONE
    exit_on_safety_break: bool = True
    source: str = "tori_trades_trendline_playbook"
    playlist: str = PLAYLIST
    video: str = VIDEO_EDGE
    playbook: str = "https://www.scribd.com/document/907054649/Tori-Trades-Playbook"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ── OHLC helpers ──────────────────────────────────────────────────────────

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
        df["time"] = pd.to_datetime(df["time"], errors="coerce", utc=True)
        df = df.set_index("time")
    if isinstance(df.index, pd.DatetimeIndex):
        if df.index.tz is None:
            df.index = df.index.tz_localize("UTC")
        else:
            df.index = df.index.tz_convert("UTC")
    return df


def atr_series(df: pd.DataFrame, period: int = 14) -> pd.Series:
    h, l, c = df["high"], df["low"], df["close"]
    tr = pd.concat([(h - l), (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def swing_points(df: pd.DataFrame) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
    h = df["high"].values
    l = df["low"].values
    n = len(df)
    highs, lows = [], []
    for i in range(SWING_L, n - SWING_R):
        if h[i] >= h[i - SWING_L : i + SWING_R + 1].max():
            highs.append((i, float(h[i])))
        if l[i] <= l[i - SWING_L : i + SWING_R + 1].min():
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


def structure_bias(df: pd.DataFrame) -> str:
    highs, lows = swing_points(df.tail(50))
    if len(highs) >= 2 and len(lows) >= 2:
        hh = highs[-1][1] >= highs[-2][1]
        hl = lows[-1][1] >= lows[-2][1]
        lh = highs[-1][1] <= highs[-2][1]
        ll = lows[-1][1] <= lows[-2][1]
        if hh and hl:
            return "BULLISH"
        if lh and ll:
            return "BEARISH"
    c = df["close"]
    if len(c) < 8:
        return "NEUTRAL"
    return "BULLISH" if float(c.iloc[-1]) > float(c.iloc[-8]) else "BEARISH"


# ── Trendline construction (playlist quality) ─────────────────────────────

def count_touches(
    points: List[Tuple[int, float]],
    slope: float,
    intercept: float,
    atr_val: float,
) -> List[Tuple[int, float]]:
    tol = max(atr_val * TOUCH_TOL_ATR, 0.15)
    touches: List[Tuple[int, float]] = []
    last_i = -999
    for i, p in points:
        y = slope * i + intercept
        if abs(p - y) <= tol and (i - last_i) >= MIN_TOUCH_GAP:
            touches.append((i, p))
            last_i = i
    return touches


def slope_ok(slope: float, atr_val: float) -> bool:
    """Reject ultra-steep lines (playlist: prefer cleaner shallow angles)."""
    return abs(slope) <= max(atr_val * MAX_ABS_SLOPE_ATR, 0.05)


def build_trendlines(df: pd.DataFrame, atr_val: float, min_touches: int = MIN_TOUCHES) -> List[Dict[str, Any]]:
    """
    Build TLs (fast path for multi-skill loop).
    Playbook: line should hold price — sample-based cut check (not every bar).
    """
    highs, lows = swing_points(df)
    # Cap swings — full O(n²) over hundreds of swings freezes multi-skill
    MAX_SWINGS = 36
    MAX_PAIR_AHEAD = 14
    MAX_LINES = 16
    if len(highs) > MAX_SWINGS:
        highs = highs[-MAX_SWINGS:]
    if len(lows) > MAX_SWINGS:
        lows = lows[-MAX_SWINGS:]

    lines: List[Dict[str, Any]] = []
    n = len(df)
    closes = df["close"].to_numpy(dtype=float, copy=False)
    thr = atr_val * 0.55
    atr_safe = max(atr_val, 1e-9)

    def line_clean(slope: float, intercept: float, t0: int, t1: int, is_support: bool) -> bool:
        """Fast sample: ~25 probes max between first and last touch."""
        span = t1 - t0
        if span <= 2:
            return True
        step = max(1, span // 24)
        cuts = 0
        cut_limit = max(2, span // 20)
        for i in range(t0 + step, t1, step):
            y = slope * i + intercept
            c = closes[i]
            if is_support:
                if c < y - thr:
                    cuts += 1
            else:
                if c > y + thr:
                    cuts += 1
            if cuts > cut_limit:
                return False
        return True

    def add_from(points: List[Tuple[int, float]], want_down: bool, side: str, typ: str):
        is_support = typ == "ASCENDING"
        np_ = len(points)
        for a in range(np_):
            b_end = min(np_, a + 1 + MAX_PAIR_AHEAD)
            for b in range(a + 1, b_end):
                p1, p2 = points[a], points[b]
                if p2[0] - p1[0] < MIN_TOUCH_GAP:
                    continue
                x1, y1 = p1
                x2, y2 = p2
                if x2 == x1:
                    continue
                slope = (y2 - y1) / (x2 - x1)
                if want_down and slope >= -1e-9:
                    continue
                if not want_down and slope <= 1e-9:
                    continue
                if abs(slope) > max(atr_val * MAX_ABS_SLOPE_ATR, 0.05):
                    continue
                intercept = y1 - slope * x1
                touches = count_touches(points, slope, intercept, atr_val)
                if len(touches) < min_touches:
                    continue
                t0, t1 = touches[0][0], touches[-1][0]
                span = t1 - t0
                if span < MIN_SPAN_BARS:
                    continue
                if not line_clean(slope, intercept, t0, t1, is_support):
                    continue
                y_end = slope * (n - 1) + intercept
                score = len(touches) * 12.0 + min(span, 200) / 8.0
                if span >= PREFER_SPAN_BARS:
                    score += 20
                if len(touches) >= 4:
                    score += 10
                if len(touches) == 2:
                    score -= 8
                score += max(0.0, 8.0 - abs(slope) / atr_safe * 40)
                lines.append({
                    "type": typ,
                    "side": side,
                    "slope": slope,
                    "intercept": intercept,
                    "touches": len(touches),
                    "touch_points": touches,
                    "span_bars": span,
                    "y_at_end": y_end,
                    "first_i": t0,
                    "last_touch_i": t1,
                    "score": score,
                    "label": f"{typ}_{side}",
                })
                if len(lines) >= MAX_LINES * 3:
                    return  # enough candidates; sort later

    add_from(highs, want_down=True, side="RESISTANCE", typ="DESCENDING")
    add_from(lows, want_down=False, side="SUPPORT", typ="ASCENDING")
    lines.sort(key=lambda L: L["score"], reverse=True)
    return lines[:MAX_LINES]


def safety_line_price(slope: float, y0: float, hours_elapsed: float) -> float:
    """Project safety line price. slope is price per H1 bar ≈ per hour."""
    return y0 + slope * hours_elapsed


def manage_tori_position(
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
    Playbook trade management:
      1) Trail SL along safety line (with buffer) as structure advances
      2) Exit immediately on body close through safety line
      3) Also honor hard TP / initial SL hit

    Returns: {sl, exit, exit_price, exit_reason, safety_y}
    """
    buf = max(atr * SL_BUF_ATR, 0.15)
    break_buf = max(atr * SAFETY_BREAK_BUFFER_ATR, 0.05)
    y = safety_line_price(safety_slope, safety_y0, max(0.0, hours_elapsed))
    new_sl = current_sl
    trail_active = False

    if trail and TRAIL_ALONG_SAFETY and safety_type in ("ASCENDING", "DESCENDING"):
        if direction == "BUY":
            # support safety below — trail SL up under the line
            candidate = y - buf
            if candidate > new_sl and candidate < bar_close:
                new_sl = round(candidate, 2)
                trail_active = True
        else:
            candidate = y + buf
            if (new_sl <= 0 or candidate < new_sl) and candidate > bar_close:
                new_sl = round(candidate, 2)
                trail_active = True

    # 1) Safety line body-close break → forced exit (playbook: no exceptions)
    if EXIT_ON_SAFETY_BREAK and safety_type in ("ASCENDING", "DESCENDING"):
        if direction == "BUY" and bar_close < y - break_buf:
            return {
                "sl": new_sl,
                "exit": True,
                "exit_price": round(bar_close, 2),
                "exit_reason": "SAFETY_BREAK",
                "safety_y": round(y, 2),
                "trail_active": trail_active,
            }
        if direction == "SELL" and bar_close > y + break_buf:
            return {
                "sl": new_sl,
                "exit": True,
                "exit_price": round(bar_close, 2),
                "exit_reason": "SAFETY_BREAK",
                "safety_y": round(y, 2),
                "trail_active": trail_active,
            }

    # 2) Hard TP
    if direction == "BUY" and bar_high >= current_tp > 0:
        return {
            "sl": new_sl, "exit": True, "exit_price": round(current_tp, 2),
            "exit_reason": "TP", "safety_y": round(y, 2), "trail_active": trail_active,
        }
    if direction == "SELL" and bar_low <= current_tp and current_tp > 0:
        return {
            "sl": new_sl, "exit": True, "exit_price": round(current_tp, 2),
            "exit_reason": "TP", "safety_y": round(y, 2), "trail_active": trail_active,
        }

    # 3) SL hit (including trailed)
    if direction == "BUY" and bar_low <= new_sl:
        reason = "TRAIL" if trail_active and new_sl > entry else "SL"
        # if trail was from safety, tag TRAIL_SAFETY when profitable
        if trail_active and new_sl >= entry:
            reason = "TRAIL_SAFETY"
        return {
            "sl": new_sl, "exit": True, "exit_price": round(new_sl, 2),
            "exit_reason": reason, "safety_y": round(y, 2), "trail_active": trail_active,
        }
    if direction == "SELL" and bar_high >= new_sl:
        reason = "TRAIL" if trail_active and (new_sl < entry or new_sl == current_sl) else "SL"
        if trail_active and new_sl <= entry:
            reason = "TRAIL_SAFETY"
        return {
            "sl": new_sl, "exit": True, "exit_price": round(new_sl, 2),
            "exit_reason": reason, "safety_y": round(y, 2), "trail_active": trail_active,
        }

    return {
        "sl": new_sl,
        "exit": False,
        "exit_price": 0.0,
        "exit_reason": "",
        "safety_y": round(y, 2),
        "trail_active": trail_active,
    }


def opposing_line(
    lines: List[Dict[str, Any]],
    action: Dict[str, Any],
    direction: str,
) -> Optional[Dict[str, Any]]:
    """
    Safety Line for break setups = opposing structure TL.
    BUY after desc resistance break → safety = ascending support below.
    SELL after asc support break → safety = descending resistance above.
    """
    want = "ASCENDING" if direction == "BUY" else "DESCENDING"
    cands = [L for L in lines if L["type"] == want and L is not action]
    if not cands:
        return None
    # nearest quality opposing line
    return max(cands, key=lambda L: L["score"])


# ── Setup detectors ───────────────────────────────────────────────────────

def detect_bounce(
    df: pd.DataFrame,
    line: Dict[str, Any],
    atr_val: float,
) -> Optional[Dict[str, Any]]:
    """
    Bounce A+: price tags Action TL and rejects (same line = Safety).
    ASCENDING support → BUY bounce; DESCENDING resistance → SELL bounce.
    """
    n = len(df)
    slope, intercept = line["slope"], line["intercept"]
    tol = atr_val * BOUNCE_TOL_ATR
    look = min(8, n - 1)

    for i in range(n - look, n):
        y = line_y(slope, intercept, i)
        hi = float(df["high"].iloc[i])
        lo = float(df["low"].iloc[i])
        cl = float(df["close"].iloc[i])
        op = float(df["open"].iloc[i])
        rng = max(hi - lo, 1e-9)
        age = n - 1 - i

        if line["type"] == "ASCENDING":
            # support bounce: wick into line, close holds above, bullish body preferred
            if lo <= y + tol and lo >= y - tol * 1.8 and cl > y and cl >= op:
                wick = min(op, cl) - lo
                if wick / rng < 0.25 and abs(cl - y) > tol * 0.5:
                    continue
                return {
                    "direction": "BUY",
                    "setup": "BOUNCE",
                    "bar_i": i,
                    "age": age,
                    "extreme": lo,
                    "line_y": y,
                    "action": line["label"],
                    "safety": line["label"],  # same line
                }
        else:
            if hi >= y - tol and hi <= y + tol * 1.8 and cl < y and cl <= op:
                wick = hi - max(op, cl)
                if wick / rng < 0.25 and abs(cl - y) > tol * 0.5:
                    continue
                return {
                    "direction": "SELL",
                    "setup": "BOUNCE",
                    "bar_i": i,
                    "age": age,
                    "extreme": hi,
                    "line_y": y,
                    "action": line["label"],
                    "safety": line["label"],
                }
    return None


def detect_break(
    df: pd.DataFrame,
    line: Dict[str, Any],
    atr_val: float,
) -> Optional[Dict[str, Any]]:
    """Body close through Action Line after last touch."""
    slope, intercept = line["slope"], line["intercept"]
    start = line["last_touch_i"] + 1
    buf = atr_val * BREAK_BUFFER_ATR
    closes = df["close"].values
    opens = df["open"].values
    n = len(df)

    for i in range(start, n):
        y = line_y(slope, intercept, i)
        cl = float(closes[i])
        op = float(opens[i])
        if line["type"] == "DESCENDING":
            if cl > y + buf and min(op, cl) <= y + buf * 4:
                return {
                    "direction": "BUY",
                    "bar_i": i,
                    "close": cl,
                    "line_y": y,
                    "type": "BREAK_ABOVE_DESC_TL",
                    "age": n - 1 - i,
                }
        else:
            if cl < y - buf and max(op, cl) >= y - buf * 4:
                return {
                    "direction": "SELL",
                    "bar_i": i,
                    "close": cl,
                    "line_y": y,
                    "type": "BREAK_BELOW_ASC_TL",
                    "age": n - 1 - i,
                }
    return None


def detect_retest(
    df: pd.DataFrame,
    line: Dict[str, Any],
    brk: Dict[str, Any],
    atr_val: float,
) -> Optional[Dict[str, Any]]:
    slope, intercept = line["slope"], line["intercept"]
    tol = atr_val * RETEST_TOL_ATR
    direction = brk["direction"]
    n = len(df)

    for i in range(brk["bar_i"] + 1, n):
        y = line_y(slope, intercept, i)
        hi = float(df["high"].iloc[i])
        lo = float(df["low"].iloc[i])
        cl = float(df["close"].iloc[i])
        op = float(df["open"].iloc[i])

        if direction == "BUY":
            if lo <= y + tol and lo >= y - tol * 1.6 and cl > y:
                return {
                    "bar_i": i,
                    "extreme": lo,
                    "close": cl,
                    "line_y": y,
                    "type": "RETEST_LONG",
                    "age": n - 1 - i,
                }
            if lo <= y + tol and cl > op and cl > y:
                return {
                    "bar_i": i,
                    "extreme": lo,
                    "close": cl,
                    "line_y": y,
                    "type": "RETEST_LONG_REJECT",
                    "age": n - 1 - i,
                }
        else:
            if hi >= y - tol and hi <= y + tol * 1.6 and cl < y:
                return {
                    "bar_i": i,
                    "extreme": hi,
                    "close": cl,
                    "line_y": y,
                    "type": "RETEST_SHORT",
                    "age": n - 1 - i,
                }
            if hi >= y - tol and cl < op and cl < y:
                return {
                    "bar_i": i,
                    "extreme": hi,
                    "close": cl,
                    "line_y": y,
                    "type": "RETEST_SHORT_REJECT",
                    "age": n - 1 - i,
                }
    return None


def day_key_from_df(df: pd.DataFrame) -> str:
    if isinstance(df.index, pd.DatetimeIndex) and len(df):
        return str(df.index[-1].date())
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


# ── Main engine ───────────────────────────────────────────────────────────

def run_setup(
    df_h1: pd.DataFrame,
    df_h4: Optional[pd.DataFrame] = None,
    trades_taken_today: Optional[int] = None,
    a_plus_only: bool = True,
    require_retest_for_break: bool = True,
) -> TradeSetup:
    """
    Tori Trades A+ trendline playbook on H1.

    Parameters
    ----------
    df_h1 : H1 OHLC
    df_h4 : optional H4 bias filter
    trades_taken_today : daily cap
    a_plus_only : conf ≥ 80, prefer bounce / break+retest
    require_retest_for_break : if True, pure break without retest is not A+
    """
    df = ensure_ohlc(df_h1)
    # Cap history for speed (multi-skill calls this thousands of times)
    if len(df) > 220:
        df = df.iloc[-220:].copy()
    if len(df) < 80:
        return _hold("Need more H1 history for Tori 3-touch trendlines.", {})

    atr_val = float(atr_series(df).iloc[-1] or 1.0)
    price = float(df["close"].iloc[-1])
    n = len(df)
    h4_bias = "NEUTRAL"
    if df_h4 is not None and len(df_h4) > 20:
        h4_bias = structure_bias(ensure_ohlc(df_h4))

    day_key = day_key_from_df(df)
    if trades_taken_today is None:
        trades_taken_today = int(_DAY_TRADE_COUNT.get(day_key, 0))

    steps: Dict[str, Any] = {
        "0_playlist": PLAYLIST,
        "0_channel": "Tori Trades",
        "0_rules": {
            "action_line": "entry (bounce touch or body-close break)",
            "safety_line": "invalidation / risk (same on bounce; opposing on break)",
            "min_touches": MIN_TOUCHES,
            "min_touch_gap": MIN_TOUCH_GAP,
            "min_conf": MIN_CONFIDENCE if a_plus_only else 65,
            "max_trades_day": MAX_TRADES_PER_DAY,
            "a_plus_only": a_plus_only,
        },
        "1_h4_bias": h4_bias,
        "2_trendlines": [],
        "3_setup": None,
        "4_action_safety": None,
        "5_risk": None,
        "6_day": {"trades_taken_today": trades_taken_today, "max": MAX_TRADES_PER_DAY},
    }

    if trades_taken_today >= MAX_TRADES_PER_DAY:
        return _hold(
            f"Daily limit {trades_taken_today}/{MAX_TRADES_PER_DAY} — Tori A+: max 1 high-accuracy trade/day.",
            steps, price=price,
        )

    # Include 2-touch lines for break tracking (playbook); bounce still prefers 3+
    lines = build_trendlines(df, atr_val, min_touches=MIN_TOUCHES_BREAK2)
    lines_a_plus = [L for L in lines if L["touches"] >= MIN_TOUCHES]
    steps["2_trendlines"] = [
        {
            "type": L["type"],
            "side": L["side"],
            "touches": L["touches"],
            "span_bars": L["span_bars"],
            "score": round(L["score"], 1),
            "y_at_end": round(L["y_at_end"], 2),
        }
        for L in lines[:6]
    ]

    if not lines:
        return _hold(
            "No valid Action Lines (need spaced touches, multi-day span, shallow slope, clean line).",
            steps, price=price,
        )

    candidates: List[Dict[str, Any]] = []

    # ── 1) BOUNCE setups (lowest risk — action == safety) ──
    for line in (lines_a_plus or lines)[:10]:
        if line["touches"] < MIN_TOUCHES:
            continue  # bounce wants 3+ touches
        bounce = detect_bounce(df, line, atr_val)
        if not bounce or bounce["age"] > MAX_BOUNCE_AGE:
            continue
        direction = bounce["direction"]
        if REQUIRE_H4_ALIGN and h4_bias in ("BULLISH", "BEARISH"):
            need = "BULLISH" if direction == "BUY" else "BEARISH"
            if h4_bias != need:
                continue
        conf = 70.0
        conf += min(12, (line["touches"] - 2) * 4)
        conf += 8 if line["span_bars"] >= PREFER_SPAN_BARS else 3
        conf += 12  # bounce = action==safety (playbook lowest risk)
        conf += 4 if bounce["age"] <= 1 else 0
        candidates.append({
            "setup": "BOUNCE",
            "direction": direction,
            "action_line": line,
            "safety_line": line,  # same line
            "extreme": bounce["extreme"],
            "entry_hint": bounce["line_y"],
            "conf_base": conf,
            "meta": bounce,
            "priority": 0,
        })

    # ── 2) BREAK + RETEST / BREAK (2-touch & 3-touch) ──
    for line in lines[:12]:
        brk = detect_break(df, line, atr_val)
        if not brk or brk["age"] > MAX_BREAK_AGE:
            continue
        direction = brk["direction"]
        if REQUIRE_H4_ALIGN and h4_bias in ("BULLISH", "BEARISH"):
            need = "BULLISH" if direction == "BUY" else "BEARISH"
            if h4_bias != need:
                continue
        retest = detect_retest(df, line, brk, atr_val)
        safety = opposing_line(lines, line, direction)
        # Playbook: break must be near safety — skip if risk huge
        if safety is None and a_plus_only and require_retest_for_break:
            # allow retest path to use retest extreme as temporary safety
            pass

        touch_tag = "BREAK_3TOUCH" if line["touches"] >= 3 else "BREAK_2TOUCH"

        if retest and retest["age"] <= 12:
            conf = 68.0
            conf += min(12, (line["touches"] - 2) * 4)
            conf += 8 if line["span_bars"] >= PREFER_SPAN_BARS else 3
            conf += 14  # retest = tighter risk (playbook)
            conf += 5 if safety else 0
            candidates.append({
                "setup": "BREAK_RETEST",
                "direction": direction,
                "action_line": line,
                "safety_line": safety,  # opposing only; None → horizontal fallback later
                "extreme": retest["extreme"],
                "entry_hint": retest["close"],
                "conf_base": conf,
                "meta": {"break": brk, "retest": retest, "touch_class": touch_tag},
                "priority": 1,
            })
        elif not require_retest_for_break or not a_plus_only:
            conf = 58.0
            conf += min(10, (line["touches"] - 2) * 3)
            conf += 6 if line["span_bars"] >= PREFER_SPAN_BARS else 2
            conf += 4 if safety else 0
            if brk["age"] <= 2:
                conf += 6
            if line["touches"] >= 3:
                conf += 4
            candidates.append({
                "setup": touch_tag if line["touches"] == 2 else "BREAK",
                "direction": direction,
                "action_line": line,
                "safety_line": safety,
                "extreme": brk["close"],
                "entry_hint": brk["close"],
                "conf_base": conf,
                "meta": {"break": brk, "touch_class": touch_tag},
                "priority": 2 if line["touches"] >= 3 else 3,
            })

    if not candidates:
        return _hold(
            "Valid Action Lines found but no fresh BOUNCE / BREAK_RETEST. Wait for touch or retest.",
            steps, price=price,
        )

    # Prefer bounce, then break+retest, then highest conf
    candidates.sort(key=lambda c: (c["priority"], -c["conf_base"], -c["action_line"]["score"]))
    best = candidates[0]
    direction = best["direction"]
    action = best["action_line"]
    safety = best["safety_line"]
    setup_type = best["setup"]
    conf = float(best["conf_base"])

    steps["3_setup"] = {
        "type": setup_type,
        "direction": direction,
        "action_touches": action["touches"],
        "action_span": action["span_bars"],
        "meta": {
            k: (round(v, 2) if isinstance(v, float) else v)
            for k, v in best["meta"].items()
            if not isinstance(v, dict)
        } if setup_type == "BOUNCE" else {
            "break_age": best["meta"].get("break", {}).get("age"),
            "retest": best["meta"].get("retest", {}).get("type") if best["meta"].get("retest") else None,
        },
    }
    steps["4_action_safety"] = {
        "action_line": action["label"],
        "action_y_end": round(action["y_at_end"], 2),
        "safety_line": safety["label"] if safety else ("SAME_AS_ACTION" if setup_type == "BOUNCE" else "SWING_EXTREME"),
        "safety_y_end": round(safety["y_at_end"], 2) if safety else None,
    }

    # Risk from Action/Safety model
    entry = price
    buf = max(atr_val * SL_BUF_ATR, 0.2)
    extreme = float(best["extreme"])

    if direction == "BUY":
        # SL: beyond safety support or bounce extreme
        if setup_type == "BOUNCE":
            sl = extreme - buf
        elif safety is not None:
            sy = line_y(safety["slope"], safety["intercept"], n - 1)
            sl = min(extreme, sy) - buf
        else:
            sl = extreme - buf
        # ensure SL below entry
        if sl >= entry:
            sl = entry - atr_val * MIN_RISK_ATR
        risk = entry - sl
        if risk < atr_val * MIN_RISK_ATR:
            sl = entry - atr_val * MIN_RISK_ATR
            risk = entry - sl
        if risk > atr_val * MAX_RISK_ATR:
            return _hold(
                f"Risk too wide ({risk:.2f} > {atr_val * MAX_RISK_ATR:.2f} ATR) — Tori: skip high-risk.",
                steps, price=price,
            )
        # TP: structure high / RR
        swing_hi = float(df["high"].iloc[-80:].max())
        tp1 = max(swing_hi, entry + PREFER_RR * risk)
        if (tp1 - entry) / risk < MIN_RR:
            tp1 = entry + MIN_RR * risk
        if (tp1 - entry) / risk > 6:
            tp1 = entry + PREFER_RR * risk
        tp2 = entry + max(PREFER_RR + 1, MIN_RR + 1.5) * risk
    else:
        if setup_type == "BOUNCE":
            sl = extreme + buf
        elif safety is not None:
            sy = line_y(safety["slope"], safety["intercept"], n - 1)
            sl = max(extreme, sy) + buf
        else:
            sl = extreme + buf
        if sl <= entry:
            sl = entry + atr_val * MIN_RISK_ATR
        risk = sl - entry
        if risk < atr_val * MIN_RISK_ATR:
            sl = entry + atr_val * MIN_RISK_ATR
            risk = sl - entry
        if risk > atr_val * MAX_RISK_ATR:
            return _hold(
                f"Risk too wide ({risk:.2f}) — Tori: skip high-risk.",
                steps, price=price,
            )
        swing_lo = float(df["low"].iloc[-80:].min())
        tp1 = min(swing_lo, entry - PREFER_RR * risk)
        if (entry - tp1) / risk < MIN_RR:
            tp1 = entry - MIN_RR * risk
        if (entry - tp1) / risk > 6:
            tp1 = entry - PREFER_RR * risk
        tp2 = entry - max(PREFER_RR + 1, MIN_RR + 1.5) * risk

    rr = abs(tp1 - entry) / max(risk, 1e-9)
    if rr < MIN_RR:
        tp1 = entry + MIN_RR * risk if direction == "BUY" else entry - MIN_RR * risk
        tp2 = entry + PREFER_RR * risk if direction == "BUY" else entry - PREFER_RR * risk
        rr = MIN_RR

    # H4 soft bonus
    if h4_bias == ("BULLISH" if direction == "BUY" else "BEARISH"):
        conf += 4
    conf = min(96.0, conf)

    min_conf = MIN_CONFIDENCE if a_plus_only else 65.0
    # A+ only accepts BOUNCE and BREAK_RETEST by default
    if a_plus_only and setup_type == "BREAK" and require_retest_for_break:
        return _hold(
            "Break without retest — not A+. Wait for retest of Action Line (playlist high-accuracy).",
            steps, price=price,
        )

    if conf < min_conf:
        return _hold(
            f"Setup {setup_type} present but conf {conf:.0f} < {min_conf:.0f} A+ floor.",
            steps, price=price,
        )

    # Safety geometry for trailing + break exit (playbook)
    # Bounce: action == safety. Break: opposing TL. Fallback: horizontal under/over extreme.
    if setup_type == "BOUNCE":
        s_line = action
        safety_slope = float(s_line["slope"])
        safety_y0 = float(line_y(s_line["slope"], s_line["intercept"], n - 1))
        safety_type = str(s_line["type"])
    elif safety is not None:
        s_line = safety
        safety_slope = float(s_line["slope"])
        safety_y0 = float(line_y(s_line["slope"], s_line["intercept"], n - 1))
        safety_type = str(s_line["type"])
    else:
        # No opposing TL — horizontal safety beyond extreme (still trail-able as flat line)
        safety_slope = 0.0
        if direction == "BUY":
            safety_y0 = float(extreme) - buf
            safety_type = "ASCENDING"  # treat as support floor
        else:
            safety_y0 = float(extreme) + buf
            safety_type = "DESCENDING"
        s_line = None
    action_y0 = float(line_y(action["slope"], action["intercept"], n - 1))

    steps["5_risk"] = {
        "entry": round(entry, 2),
        "sl": round(sl, 2),
        "tp1": round(tp1, 2),
        "tp2": round(tp2, 2),
        "rr": round(rr, 2),
        "setup": setup_type,
        "trail_along_safety": TRAIL_ALONG_SAFETY,
        "exit_on_safety_break": EXIT_ON_SAFETY_BREAK,
        "safety_y0": round(safety_y0, 2),
        "safety_slope": round(safety_slope, 6),
        "safety_type": safety_type,
    }

    if setup_type == "BOUNCE":
        safety_label = action["label"]
    elif safety is not None:
        safety_label = safety["label"]
    else:
        safety_label = "HORIZONTAL_EXTREME"

    reason = (
        f"Tori Playbook A+ {setup_type}: Action={action['label']} "
        f"({action['touches']} touches, span={action['span_bars']}) · "
        f"Safety={safety_label} · {direction} @ {entry:.2f} · "
        f"SL beyond safety · TRAIL along safety · EXIT on safety body-close break · "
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
        setup_type=setup_type,
        action_line=action["label"],
        safety_line=safety_label,
        touches=int(action["touches"]),
        span_bars=int(action["span_bars"]),
        confidence=round(conf, 1),
        reasoning=reason,
        safety_slope=round(safety_slope, 8),
        safety_y0=round(safety_y0, 4),
        safety_type=safety_type,
        action_slope=round(float(action["slope"]), 8),
        action_y0=round(action_y0, 4),
        action_type=str(action["type"]),
        trail_mode="SAFETY_LINE",
        exit_on_safety_break=True,
    )


def _hold(msg: str, steps: Dict, price: float = 0.0) -> TradeSetup:
    return TradeSetup(
        decision="HOLD",
        valid=False,
        step_status=steps or {},
        entry=round(price, 2),
        stop_loss=0.0,
        take_profit_1=0.0,
        take_profit_2=0.0,
        risk_reward=0.0,
        direction="NONE",
        setup_type="NONE",
        action_line="NONE",
        safety_line="NONE",
        touches=0,
        span_bars=0,
        confidence=30.0,
        reasoning=msg,
        trail_mode="NONE",
        exit_on_safety_break=False,
    )


def load_mt5(symbol: Optional[str] = None, bars_h1: int = 500, bars_h4: int = 200):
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

    def pull(tf, n):
        r = mt5.copy_rates_from_pos(sym, tf, 0, n)
        if r is None or len(r) == 0:
            return pd.DataFrame()
        d = pd.DataFrame(r)
        d["time"] = pd.to_datetime(d["time"], unit="s", utc=True)
        return d.set_index("time")

    df_h1 = pull(mt5.TIMEFRAME_H1, bars_h1)
    df_h4 = pull(mt5.TIMEFRAME_H4, bars_h4)
    mt5.shutdown()
    if len(df_h1) == 0:
        raise RuntimeError("No H1 data")
    return sym, df_h1, df_h4


def main():
    ap = argparse.ArgumentParser(description="Tori Trades Trendline Playbook A+")
    ap.add_argument("--bars", type=int, default=500)
    ap.add_argument("--bars-h4", type=int, default=200)
    ap.add_argument("--symbol", default="")
    ap.add_argument("--allow-break-only", action="store_true", help="Allow pure break without retest")
    args = ap.parse_args()

    print("=" * 64)
    print("TORI TRADES · TRENDLINE PLAYBOOK A+")
    print("Scribd: https://www.scribd.com/document/907054649/Tori-Trades-Playbook")
    print(f"Playlist: {PLAYLIST}")
    print("Action + Safety | Bounce/Break/Retest | TRAIL SL along safety | EXIT on safety break")
    print("=" * 64)

    try:
        sym, df_h1, df_h4 = load_mt5(args.symbol or None, args.bars, args.bars_h4)
        print(f"MT5 {sym} H1={len(df_h1)} H4={len(df_h4)}")
    except Exception as e:
        print(f"MT5 failed: {e}")
        sys.exit(1)

    setup = run_setup(
        df_h1,
        df_h4 if len(df_h4) else None,
        a_plus_only=True,
        require_retest_for_break=not args.allow_break_only,
    )
    out = setup.to_dict()
    out["analysis_time_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out["symbol"] = sym

    print(json.dumps(out, indent=2, default=str))
    print("-" * 64)
    print(
        f"DECISION: {setup.decision} | conf={setup.confidence} | setup={setup.setup_type} | "
        f"action={setup.action_line} | safety={setup.safety_line} | valid={setup.valid}"
    )
    print(setup.reasoning)

    try:
        path = __file__.replace("tori_trades_trendline_playbook.py", "last_tori_scan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2, default=str)
        print(f"Saved: {path}")
    except Exception:
        pass


if __name__ == "__main__":
    main()
