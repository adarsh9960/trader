"""
ICT Best Strategy · Sweep → MSS → FVG (Sessions Only)
=====================================================
Source: https://www.youtube.com/shorts/sfS7oFoo9qA
Title: Best ICT strategy out there (#icttrading #marketstructure)

A+ pipeline (ALL must pass — else HOLD):
  1. Session gate — ONLY Sydney / London / New York (UTC)
  2. H1 structure bias (clear BULLISH / BEARISH)
  3. Liquidity map (BSL / SSL)
  4. Liquidity sweep (wick through + close back)
  5. Market Structure Shift / CHoCH (body close)
  6. Entry in Fair Value Gap (FVG) — OB backup only
  7. Max 1 trade/day · min RR 1:2 · conf ≥ 78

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
VIDEO = "https://www.youtube.com/shorts/sfS7oFoo9qA"

# ── Sessions (UTC) — Sydney + London + NY ONLY ───────────────────────────
# Sydney:  21:00–06:00 UTC (crosses midnight)
# London:  07:00–16:00 UTC
# New York: 12:00–21:00 UTC
SYDNEY_START, SYDNEY_END = 21, 6   # 21→24 and 0→6
LONDON = (7, 16)
NY = (12, 21)

SWING_L, SWING_R = 2, 2
EQUAL_TOL = 0.00055
MIN_RR = 2.0
PREFER_RR = 3.0
MIN_CONFIDENCE = 80.0
MAX_TRADES_PER_DAY = 1
SL_BUF_ATR = 0.12
SWEEP_MIN_ATR = 0.15
SWEEP_MAX_ATR = 2.5
MIN_SWEEP_QUALITY = 0.45
MIN_WICK_RATIO = 0.30
MIN_RISK_ATR = 0.30
MAX_RISK_ATR = 2.5
MSS_BODY_ATR = 0.22
FVG_NEAR_ATR = 0.55
MAX_SWEEP_AGE_BARS = 24        # M5 bars (~2h)
MAX_MSS_AGE_BARS = 18
PREFER_FVG = True
REQUIRE_H1_ALIGN = True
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
    session: str
    liquidity_side: str
    entry_model: str           # FVG | ORDER_BLOCK
    mss_type: str
    confidence: float
    reasoning: str
    source: str = "ict_best_mss_fvg_sessions"
    video: str = VIDEO

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


# ── helpers ───────────────────────────────────────────────────────────────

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


def equal_pools(vals: List[float], tol: float = EQUAL_TOL) -> List[float]:
    if len(vals) < 2:
        return []
    pools, used = [], set()
    arr = np.array(vals, dtype=float)
    for i, v in enumerate(arr):
        if i in used:
            continue
        cluster = [v]
        for j in range(i + 1, len(arr)):
            if abs(arr[j] - v) / max(abs(v), 1e-9) <= tol:
                cluster.append(arr[j])
                used.add(j)
        if len(cluster) >= 2:
            pools.append(float(np.mean(cluster)))
    return pools


# ── Session gate ──────────────────────────────────────────────────────────

def _to_utc(ts) -> datetime:
    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            return ts.replace(tzinfo=timezone.utc)
        return ts.astimezone(timezone.utc)
    return pd.Timestamp(ts).to_pydatetime().replace(tzinfo=timezone.utc) if getattr(pd.Timestamp(ts), "tzinfo", None) is None else pd.Timestamp(ts).tz_convert("UTC").to_pydatetime()


def session_name(ts) -> str:
    """
    Return SYDNEY | LONDON | NEW_YORK | LONDON_NY_OVERLAP | OFF_SESSION.
    Allowed for trading: first four only.
    """
    t = _to_utc(ts)
    h = t.hour
    in_syd = h >= SYDNEY_START or h < SYDNEY_END
    in_lon = LONDON[0] <= h < LONDON[1]
    in_ny = NY[0] <= h < NY[1]

    if in_lon and in_ny:
        return "LONDON_NY_OVERLAP"
    if in_lon:
        return "LONDON"
    if in_ny:
        return "NEW_YORK"
    if in_syd:
        return "SYDNEY"
    return "OFF_SESSION"


def in_allowed_session(ts) -> bool:
    return session_name(ts) != "OFF_SESSION"


# ── Liquidity + sweep ─────────────────────────────────────────────────────

def liquidity_levels(df: pd.DataFrame) -> Dict[str, Any]:
    highs, lows = swing_points(df.tail(100))
    sh = [p for _, p in highs]
    sl = [p for _, p in lows]
    eqh = equal_pools(sh)
    eql = equal_pools(sl)
    # session-style extremes from recent window
    tail = df.tail(48)
    sess_hi = float(tail["high"].max())
    sess_lo = float(tail["low"].min())
    bsl = set([sess_hi] + sh[-5:] + eqh)
    ssl = set([sess_lo] + sl[-5:] + eql)
    return {
        "BSL": sorted(bsl, reverse=True)[:8],
        "SSL": sorted(ssl)[:8],
        "sess_hi": sess_hi,
        "sess_lo": sess_lo,
    }


def find_sweep(
    df: pd.DataFrame,
    bsl: List[float],
    ssl: List[float],
    atr_val: float,
    look: int = 30,
) -> Optional[Dict[str, Any]]:
    n = len(df)
    start = max(3, n - look)
    best = None
    for i in range(start, n):
        row = df.iloc[i]
        o, h, l, c = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
        rng = h - l
        if rng <= 0:
            continue
        for lv in bsl:
            if h <= lv or c > lv:
                continue
            pen = h - lv
            if pen < atr_val * SWEEP_MIN_ATR or pen > atr_val * SWEEP_MAX_ATR:
                continue
            wick = h - max(o, c)
            if wick / rng < MIN_WICK_RATIO and pen < atr_val * 0.30:
                continue
            q = min(1.0, pen / max(atr_val, 1e-9) / 0.65)
            cand = {
                "side": "BSL", "supports": "SELL", "level": lv, "extreme": h,
                "bar_i": i, "bars_ago": n - 1 - i, "quality": q,
            }
            if best is None or cand["bars_ago"] < best["bars_ago"] or (
                cand["bars_ago"] == best["bars_ago"] and q > best["quality"]
            ):
                best = cand
        for lv in ssl:
            if l >= lv or c < lv:
                continue
            pen = lv - l
            if pen < atr_val * SWEEP_MIN_ATR or pen > atr_val * SWEEP_MAX_ATR:
                continue
            wick = min(o, c) - l
            if wick / rng < MIN_WICK_RATIO and pen < atr_val * 0.30:
                continue
            q = min(1.0, pen / max(atr_val, 1e-9) / 0.65)
            cand = {
                "side": "SSL", "supports": "BUY", "level": lv, "extreme": l,
                "bar_i": i, "bars_ago": n - 1 - i, "quality": q,
            }
            if best is None or cand["bars_ago"] < best["bars_ago"] or (
                cand["bars_ago"] == best["bars_ago"] and q > best["quality"]
            ):
                best = cand
    return best


# ── Market Structure Shift ────────────────────────────────────────────────

def detect_mss(
    df: pd.DataFrame,
    direction: str,
    atr_val: float,
    after_i: int = 0,
) -> Optional[Dict[str, Any]]:
    """
    MSS / CHoCH: body close through recent swing (ICT market structure).
    BUY: close above recent swing high after sweep
    SELL: close below recent swing low after sweep
    """
    n = len(df)
    if n < 15:
        return None
    start = max(after_i, 5)
    # scan recent closes for structure break
    lookback = min(20, n - 2)
    for i in range(max(start, n - lookback), n):
        ref_slice = df.iloc[max(0, i - 12) : i]
        if len(ref_slice) < 4:
            continue
        c = float(df["close"].iloc[i])
        o = float(df["open"].iloc[i])
        prev = float(df["close"].iloc[i - 1])
        body = abs(c - o)
        if body < atr_val * MSS_BODY_ATR * 0.5:
            continue
        if direction == "BUY":
            ref = float(ref_slice["high"].iloc[:-1].max()) if len(ref_slice) > 1 else float(ref_slice["high"].max())
            if c > ref and (prev <= ref or body >= atr_val * MSS_BODY_ATR):
                return {
                    "type": "MSS_BULLISH",
                    "level": ref,
                    "bar_i": i,
                    "bars_ago": n - 1 - i,
                    "strength": round(body / max(atr_val, 1e-9), 2),
                }
        else:
            ref = float(ref_slice["low"].iloc[:-1].min()) if len(ref_slice) > 1 else float(ref_slice["low"].min())
            if c < ref and (prev >= ref or body >= atr_val * MSS_BODY_ATR):
                return {
                    "type": "MSS_BEARISH",
                    "level": ref,
                    "bar_i": i,
                    "bars_ago": n - 1 - i,
                    "strength": round(body / max(atr_val, 1e-9), 2),
                }
    return None


# ── FVG / OB ──────────────────────────────────────────────────────────────

def detect_fvg(df: pd.DataFrame, direction: str) -> Optional[Dict[str, Any]]:
    """3-candle FVG (ICT imbalance)."""
    if len(df) < 5:
        return None
    n = len(df)
    best = None
    for i in range(n - 3, max(1, n - 20), -1):
        c1 = df.iloc[i - 1]
        c3 = df.iloc[i + 1] if i + 1 < n else None
        # standard: candles at i-2, i-1, i  OR use i-1, i, i+1
        a = df.iloc[i - 2]
        b = df.iloc[i - 1]
        c = df.iloc[i]
        if direction == "BUY":
            # bullish FVG: a.high < c.low
            if float(a["high"]) < float(c["low"]):
                z_lo, z_hi = float(a["high"]), float(c["low"])
                if z_hi - z_lo < 1e-9:
                    continue
                # not fully filled
                after = df.iloc[i + 1 :] if i + 1 < n else df.iloc[0:0]
                if len(after) and (after["low"] <= z_lo).any():
                    continue
                gap = z_hi - z_lo
                cand = {
                    "type": "BULLISH_FVG",
                    "model": "FVG",
                    "low": z_lo,
                    "high": z_hi,
                    "mid": (z_lo + z_hi) / 2,
                    "size": gap,
                    "bar_i": i,
                }
                if best is None or cand["bar_i"] > best["bar_i"]:
                    best = cand
        else:
            if float(a["low"]) > float(c["high"]):
                z_lo, z_hi = float(c["high"]), float(a["low"])
                if z_hi - z_lo < 1e-9:
                    continue
                after = df.iloc[i + 1 :] if i + 1 < n else df.iloc[0:0]
                if len(after) and (after["high"] >= z_hi).any():
                    continue
                gap = z_hi - z_lo
                cand = {
                    "type": "BEARISH_FVG",
                    "model": "FVG",
                    "low": z_lo,
                    "high": z_hi,
                    "mid": (z_lo + z_hi) / 2,
                    "size": gap,
                    "bar_i": i,
                }
                if best is None or cand["bar_i"] > best["bar_i"]:
                    best = cand
    return best


def detect_ob(df: pd.DataFrame, direction: str, atr_val: float) -> Optional[Dict[str, Any]]:
    if len(df) < 8:
        return None
    price = float(df["close"].iloc[-1])
    n = len(df)
    for i in range(n - 4, max(2, n - 22), -1):
        c = df.iloc[i]
        nxt = df.iloc[i + 1 : min(n, i + 5)]
        if len(nxt) < 2:
            continue
        if direction == "BUY" and float(c["close"]) < float(c["open"]):
            move = float(nxt["high"].max()) - float(c["low"])
            if move < atr_val * 0.85:
                continue
            z_lo, z_hi = float(c["low"]), float(c["high"])
            after = df.iloc[i + 1 :]
            if (after["close"] < z_lo).any():
                continue
            pad = atr_val * 0.45
            if z_lo - pad <= price <= z_hi + pad:
                return {
                    "type": "BULLISH_OB",
                    "model": "ORDER_BLOCK",
                    "low": z_lo,
                    "high": z_hi,
                    "mid": (z_lo + z_hi) / 2,
                }
        if direction == "SELL" and float(c["close"]) > float(c["open"]):
            move = float(c["high"]) - float(nxt["low"].min())
            if move < atr_val * 0.85:
                continue
            z_lo, z_hi = float(c["low"]), float(c["high"])
            after = df.iloc[i + 1 :]
            if (after["close"] > z_hi).any():
                continue
            pad = atr_val * 0.45
            if z_lo - pad <= price <= z_hi + pad:
                return {
                    "type": "BEARISH_OB",
                    "model": "ORDER_BLOCK",
                    "low": z_lo,
                    "high": z_hi,
                    "mid": (z_lo + z_hi) / 2,
                }
    return None


def price_in_zone(price: float, z_lo: float, z_hi: float, atr_val: float) -> bool:
    pad = atr_val * FVG_NEAR_ATR
    return (z_lo - pad) <= price <= (z_hi + pad)


def day_key_from_df(df: pd.DataFrame) -> str:
    if isinstance(df.index, pd.DatetimeIndex) and len(df):
        return str(df.index[-1].date())
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


# ── Main engine ───────────────────────────────────────────────────────────

def run_setup(
    df_m5: pd.DataFrame,
    df_h1: Optional[pd.DataFrame] = None,
    trades_taken_today: Optional[int] = None,
) -> TradeSetup:
    """
    ICT Best: Sweep → MSS → FVG. Sessions: Sydney / London / NY only.

    Parameters
    ----------
    df_m5 : M5 OHLC for sweep / MSS / FVG entry
    df_h1 : H1 bias (recommended)
    trades_taken_today : daily cap (max 1)
    """
    df = ensure_ohlc(df_m5)
    if len(df) < 60:
        return _hold("Need M5 history for ICT sweep/MSS/FVG model.", {}, 0.0)

    atr_val = float(atr_series(df).iloc[-1] or 1.0)
    price = float(df["close"].iloc[-1])
    ts = df.index[-1] if isinstance(df.index, pd.DatetimeIndex) else datetime.now(timezone.utc)
    sess = session_name(ts)

    h1_bias = "NEUTRAL"
    if df_h1 is not None and len(df_h1) > 30:
        h1_bias = structure_bias(ensure_ohlc(df_h1))

    day_key = day_key_from_df(df)
    if trades_taken_today is None:
        trades_taken_today = int(_DAY_TRADE_COUNT.get(day_key, 0))

    steps: Dict[str, Any] = {
        "0_video": VIDEO,
        "0_model": "LIQUIDITY_SWEEP → MSS/CHoCH → FVG",
        "0_sessions_allowed": {
            "SYDNEY_UTC": f"{SYDNEY_START}:00–{SYDNEY_END:02d}:00 (overnight)",
            "LONDON_UTC": f"{LONDON[0]:02d}:00–{LONDON[1]:02d}:00",
            "NY_UTC": f"{NY[0]:02d}:00–{NY[1]:02d}:00",
            "note": "OFF_SESSION = no trade",
        },
        "1_session": sess,
        "2_h1_bias": h1_bias,
        "3_liquidity": None,
        "4_sweep": None,
        "5_mss": None,
        "6_poi": None,
        "7_risk": None,
        "8_day": {"trades_taken_today": trades_taken_today, "max": MAX_TRADES_PER_DAY},
    }

    # HARD: sessions only
    if not in_allowed_session(ts):
        return _hold(
            f"OFF_SESSION ({sess}). ICT skill ONLY Sydney / London / NY "
            f"(UTC Syd {SYDNEY_START}:00–{SYDNEY_END:02d}:00, Lon {LONDON[0]:02d}–{LONDON[1]:02d}, "
            f"NY {NY[0]:02d}–{NY[1]:02d}). Wait allowed session.",
            steps, price=price, session=sess, h1_bias=h1_bias,
        )

    if trades_taken_today >= MAX_TRADES_PER_DAY:
        return _hold(
            f"Daily limit {trades_taken_today}/{MAX_TRADES_PER_DAY} — 1 A+ ICT trade/day.",
            steps, price=price, session=sess, h1_bias=h1_bias,
        )

    pools = liquidity_levels(df)
    steps["3_liquidity"] = {
        "BSL": [round(x, 2) for x in pools["BSL"][:5]],
        "SSL": [round(x, 2) for x in pools["SSL"][:5]],
    }

    # Sweep
    sweep = find_sweep(df, pools["BSL"], pools["SSL"], atr_val, look=28)
    steps["4_sweep"] = (
        {
            "side": sweep["side"],
            "supports": sweep["supports"],
            "level": round(sweep["level"], 2),
            "extreme": round(sweep["extreme"], 2),
            "bars_ago": sweep["bars_ago"],
            "quality": round(sweep["quality"], 2),
        }
        if sweep
        else None
    )

    if not sweep:
        return _hold(
            f"Session {sess} OK — waiting liquidity sweep of BSL/SSL (ICT step 1).",
            steps, price=price, session=sess, h1_bias=h1_bias,
        )

    if sweep["bars_ago"] > MAX_SWEEP_AGE_BARS:
        return _hold(
            f"Sweep stale ({sweep['bars_ago']} M5 bars). Need fresh hunt.",
            steps, price=price, session=sess, h1_bias=h1_bias,
        )

    if sweep["quality"] < MIN_SWEEP_QUALITY:
        return _hold(
            f"Sweep quality {sweep['quality']:.2f} < {MIN_SWEEP_QUALITY} — skip weak hunt.",
            steps, price=price, session=sess, h1_bias=h1_bias,
        )

    direction = sweep["supports"]

    # H1 bias align
    if REQUIRE_H1_ALIGN:
        need = "BULLISH" if direction == "BUY" else "BEARISH"
        if h1_bias != need:
            return _hold(
                f"Sweep wants {direction} but H1={h1_bias} (need {need}). A+ only with HTF align.",
                steps, price=price, session=sess, h1_bias=h1_bias,
            )

    # MSS after sweep
    mss = detect_mss(df, direction, atr_val, after_i=int(sweep["bar_i"]))
    steps["5_mss"] = (
        {
            "type": mss["type"],
            "level": round(mss["level"], 2),
            "bars_ago": mss["bars_ago"],
            "strength": mss["strength"],
        }
        if mss
        else None
    )

    if not mss:
        return _hold(
            f"{sweep['side']} sweep @ {sweep['level']:.2f} — waiting market structure shift (MSS/CHoCH).",
            steps, price=price, session=sess, h1_bias=h1_bias,
        )

    if mss["bars_ago"] > MAX_MSS_AGE_BARS:
        return _hold(
            f"MSS stale ({mss['bars_ago']} bars). Need fresh structure shift after sweep.",
            steps, price=price, session=sess, h1_bias=h1_bias,
        )

    # Segment after MSS for FVG
    bi = int(mss["bar_i"])
    seg = df.iloc[max(0, bi - 3) :]
    fvg = detect_fvg(seg, direction)
    ob = detect_ob(seg if len(seg) >= 8 else df, direction, atr_val)

    poi = None
    if fvg:
        poi = fvg
    elif not PREFER_FVG and ob:
        poi = ob
    elif ob and mss.get("strength", 0) >= 0.5:
        poi = ob  # strong MSS can use OB

    if not poi:
        return _hold(
            f"MSS {mss['type']} OK — waiting FVG (or strong OB) for ICT entry. No chase.",
            steps, price=price, session=sess, h1_bias=h1_bias,
        )

    z_lo, z_hi = float(poi["low"]), float(poi["high"])
    steps["6_poi"] = {
        "type": poi["type"],
        "model": poi.get("model", "FVG"),
        "low": round(z_lo, 2),
        "high": round(z_hi, 2),
    }

    if not price_in_zone(price, z_lo, z_hi, atr_val):
        return _hold(
            f"POI {poi['type']} [{z_lo:.2f}-{z_hi:.2f}] formed — price {price:.2f} not at zone yet. Wait pullback.",
            steps, price=price, session=sess, h1_bias=h1_bias,
        )

    # Risk
    extreme = float(sweep["extreme"])
    buf = max(atr_val * SL_BUF_ATR, 0.15)
    entry = price
    entry_model = poi.get("model", "FVG")

    if direction == "BUY":
        sl = min(extreme, z_lo) - buf
        risk = entry - sl
        if risk < atr_val * MIN_RISK_ATR:
            sl = entry - atr_val * MIN_RISK_ATR
            risk = entry - sl
        if risk <= 0 or risk > atr_val * MAX_RISK_ATR:
            return _hold(f"Risk invalid/wide ({risk:.2f}).", steps, price=price, session=sess, h1_bias=h1_bias)
        tps = [x for x in pools["BSL"] if x > entry + risk * MIN_RR]
        tp1 = min(tps) if tps else entry + PREFER_RR * risk
        if (tp1 - entry) / risk < MIN_RR:
            tp1 = entry + MIN_RR * risk
        if (tp1 - entry) / risk > 6:
            tp1 = entry + PREFER_RR * risk
        tp2 = entry + max(PREFER_RR + 0.5, MIN_RR + 1) * risk
    else:
        sl = max(extreme, z_hi) + buf
        risk = sl - entry
        if risk < atr_val * MIN_RISK_ATR:
            sl = entry + atr_val * MIN_RISK_ATR
            risk = sl - entry
        if risk <= 0 or risk > atr_val * MAX_RISK_ATR:
            return _hold(f"Risk invalid/wide ({risk:.2f}).", steps, price=price, session=sess, h1_bias=h1_bias)
        tps = [x for x in pools["SSL"] if x < entry - risk * MIN_RR]
        tp1 = max(tps) if tps else entry - PREFER_RR * risk
        if (entry - tp1) / risk < MIN_RR:
            tp1 = entry - MIN_RR * risk
        if (entry - tp1) / risk > 6:
            tp1 = entry - PREFER_RR * risk
        tp2 = entry - max(PREFER_RR + 0.5, MIN_RR + 1) * risk

    rr = abs(tp1 - entry) / max(risk, 1e-9)
    if rr < MIN_RR:
        tp1 = entry + MIN_RR * risk if direction == "BUY" else entry - MIN_RR * risk
        tp2 = entry + PREFER_RR * risk if direction == "BUY" else entry - PREFER_RR * risk
        rr = MIN_RR

    steps["7_risk"] = {
        "entry": round(entry, 2),
        "sl": round(sl, 2),
        "tp1": round(tp1, 2),
        "tp2": round(tp2, 2),
        "rr": round(rr, 2),
    }

    # Confidence
    conf = 48.0
    conf += 10  # session allowed
    conf += 8 if sess == "LONDON_NY_OVERLAP" else (5 if sess in ("LONDON", "NEW_YORK") else 3)
    conf += 12  # H1 aligned
    conf += 10 if sweep["quality"] >= 0.65 else 6
    conf += 10 if mss.get("strength", 0) >= 0.45 else 6
    conf += 10 if entry_model == "FVG" else 6
    conf += 4 if sweep["bars_ago"] <= 6 else 1
    conf = min(95.0, conf)

    if conf < MIN_CONFIDENCE:
        return _hold(
            f"ICT stack present but conf {conf:.0f} < {MIN_CONFIDENCE:.0f} A+ floor.",
            steps, price=price, session=sess, h1_bias=h1_bias,
        )

    reason = (
        f"ICT Best A+ ({sess}): {sweep['side']} sweep @ {sweep['level']:.2f} → "
        f"{mss['type']} → {entry_model} entry · {direction} @ {entry:.2f} · "
        f"SL beyond hunt · TP opposite liq RR≈{rr:.1f} · H1={h1_bias} · "
        f"conf={conf:.0f} · Sydney/London/NY only · 1/day."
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
        session=sess,
        liquidity_side=sweep["side"],
        entry_model=entry_model,
        mss_type=mss["type"],
        confidence=round(conf, 1),
        reasoning=reason,
    )


def _hold(
    msg: str,
    steps: Dict,
    price: float = 0.0,
    session: str = "OFF_SESSION",
    h1_bias: str = "NEUTRAL",
) -> TradeSetup:
    return TradeSetup(
        decision="HOLD",
        valid=False,
        step_status=steps,
        entry=round(price, 2),
        stop_loss=0.0,
        take_profit_1=0.0,
        take_profit_2=0.0,
        risk_reward=0.0,
        direction="NONE",
        session=session,
        liquidity_side="NONE",
        entry_model="NONE",
        mss_type="NONE",
        confidence=30.0,
        reasoning=msg,
    )


def load_mt5(symbol: Optional[str] = None, bars_m5: int = 600, bars_h1: int = 300):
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

    df_m5 = pull(mt5.TIMEFRAME_M5, bars_m5)
    df_h1 = pull(mt5.TIMEFRAME_H1, bars_h1)
    mt5.shutdown()
    if len(df_m5) == 0:
        raise RuntimeError("No M5 data")
    return sym, df_m5, df_h1


def main():
    ap = argparse.ArgumentParser(description="ICT Best Strategy · Sydney/London/NY only")
    ap.add_argument("--bars", type=int, default=600)
    ap.add_argument("--bars-h1", type=int, default=300)
    ap.add_argument("--symbol", default="")
    args = ap.parse_args()

    print("=" * 64)
    print("ICT BEST STRATEGY · SWEEP → MSS → FVG")
    print(f"Video: {VIDEO}")
    print("Sessions ONLY: Sydney | London | New York (UTC)")
    print("=" * 64)

    try:
        sym, df_m5, df_h1 = load_mt5(args.symbol or None, args.bars, args.bars_h1)
        print(f"MT5 {sym} M5={len(df_m5)} H1={len(df_h1)}")
    except Exception as e:
        print(f"MT5 failed: {e}")
        sys.exit(1)

    setup = run_setup(df_m5, df_h1 if len(df_h1) else None)
    out = setup.to_dict()
    out["analysis_time_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out["symbol"] = sym

    print(json.dumps(out, indent=2, default=str))
    print("-" * 64)
    print(
        f"DECISION: {setup.decision} | conf={setup.confidence} | session={setup.session} | "
        f"mss={setup.mss_type} | model={setup.entry_model} | valid={setup.valid}"
    )
    print(setup.reasoning)

    try:
        path = __file__.replace("ict_best_mss_fvg_sessions.py", "last_ict_best_scan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2, default=str)
        print(f"Saved: {path}")
    except Exception:
        pass


if __name__ == "__main__":
    main()
