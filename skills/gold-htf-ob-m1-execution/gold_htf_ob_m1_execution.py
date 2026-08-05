"""
XAUUSD · HTF Order Block (H1/H4) + M1 Execution
===============================================
- Order Blocks identified ONLY on H1 and H4
- H4 bias filters H1 OB trades
- M1 execution: liquidity sweep + displacement
- M1 does NOT require MSS or BOS (user rule)
- Split entries: 33% wick start · 33% wick mid · 34% M1 OB/FVG
- SL: 30 pips beyond HTF OB wick extreme
- TP: 1:2 (50%) · 1:3–1:4 · final HTF liquidity
- Sessions: London + NY only · max 2 trades/session

Standalone — does not modify live AURUM config/main.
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

# ── XAUUSD geometry ───────────────────────────────────────────────────────
PIP = 0.10                     # 1 pip = $0.10 on gold
SL_PIPS = 30.0                 # fixed SL beyond OB wick
SL_BUFFER = SL_PIPS * PIP      # 3.00 price units

# ── Structure / OB quality ────────────────────────────────────────────────
SWING_L, SWING_R = 2, 2
EQUAL_TOL = 0.00055
DISP_ATR_MIN = 1.15            # displacement strength vs ATR
BOS_LOOKAHEAD = 8              # bars after OB candle for displacement/BOS
OB_FRESH_MAX_BARS = 80         # max age of OB on its TF
OB_NEAR_ATR = 0.55             # price must be near OB zone
MIN_BODY_RATIO = 0.35          # OB candle must have substance
IMPULSE_BODY_ATR = 0.45        # displacement candle body floor

# ── M1 execution (NO MSS / NO BOS) ────────────────────────────────────────
REQUIRE_M1_MSS_BOS = False     # hard user rule
SWEEP_MIN_ATR = 0.12
SWEEP_MAX_ATR = 2.5
MIN_WICK_RATIO = 0.32
MIN_SWEEP_QUALITY = 0.45
M1_SWEEP_LOOK = 25
M1_DISP_ATR = 0.55
FVG_MIN_ATR = 0.08
M1_OB_LOOK = 20

# ── Risk / sessions ───────────────────────────────────────────────────────
MIN_RR = 3.0
TP1_RR = 2.0                   # partial 50%
TP2_RR = 3.0
TP2_STRETCH_RR = 4.0
PARTIAL_TP1_PCT = 50.0
SPLIT_WICK_START = 0.33
SPLIT_WICK_MID = 0.33
SPLIT_M1_CONFIRM = 0.34
MIN_CONFIDENCE = 72.0
MAX_TRADES_PER_SESSION = 2
RISK_PCT_MIN = 0.5
RISK_PCT_MAX = 1.0
KZ_LONDON = (7, 12)            # UTC
KZ_NY = (12, 20)               # UTC
REQUIRE_KILLZONE = True
ADX_LEN = 14
ADX_FLAT_MAX = 18.0            # chop filter
REQUIRE_SWEEP = True
REQUIRE_DISPLACEMENT = True
PREFER_FVG_OVERLAP = True

_SESSION_TRADE_COUNT: Dict[str, int] = {}


@dataclass
class TradeSetup:
    decision: str
    valid: bool
    step_status: Dict[str, Any]
    # Primary market reference entry (mid-pack / active leg)
    entry: float
    entry_wick_start: float
    entry_wick_mid: float
    entry_m1_confirm: float
    split_pct: Dict[str, float]
    stop_loss: float
    take_profit_1: float
    take_profit_2: float
    take_profit_final: float
    risk_reward: float
    risk_reward_tp2: float
    direction: str
    ob_type: str                 # BULLISH_OB | BEARISH_OB
    ob_timeframe: str            # H1 | H4
    ob_zone: Tuple[float, float]
    wick_start: float
    wick_mid: float
    m1_confirm_model: str        # M1_FVG | M1_OB | DISPLACEMENT | NONE
    m1_confirmation: str         # free text: sweep + displacement (no MSS/BOS)
    liquidity_swept: float
    h4_bias: str
    h1_bias: str
    session: str
    confidence: float
    reasoning: str
    fvg_overlap: bool = False
    source: str = "gold_htf_ob_m1_execution"
    rules: Dict[str, Any] = field(default_factory=lambda: {
        "ob_tf": "H1+H4 only",
        "m1_mss_bos": False,
        "sl_pips": SL_PIPS,
        "min_rr": MIN_RR,
        "max_trades_session": MAX_TRADES_PER_SESSION,
        "sessions": "London+NY",
        "risk_pct": f"{RISK_PCT_MIN}-{RISK_PCT_MAX}",
    })

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["ob_zone"] = list(self.ob_zone)
        return d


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


def adx_value(df: pd.DataFrame, period: int = ADX_LEN) -> float:
    if len(df) < period + 5:
        return 25.0
    h = df["high"].astype(float)
    l = df["low"].astype(float)
    c = df["close"].astype(float)
    up = h.diff()
    dn = -l.diff()
    plus_dm = np.where((up > dn) & (up > 0), up, 0.0)
    minus_dm = np.where((dn > up) & (dn > 0), dn, 0.0)
    tr = pd.concat([(h - l), (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(span=period, adjust=False).mean()
    plus_di = 100 * pd.Series(plus_dm, index=df.index).ewm(span=period, adjust=False).mean() / atr.replace(0, np.nan)
    minus_di = 100 * pd.Series(minus_dm, index=df.index).ewm(span=period, adjust=False).mean() / atr.replace(0, np.nan)
    dx = (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan) * 100
    adx = dx.ewm(span=period, adjust=False).mean()
    v = float(adx.iloc[-1]) if len(adx) else 25.0
    return v if np.isfinite(v) else 25.0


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
    highs, lows = swing_points(df.tail(60))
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
    if len(c) < 6:
        return "NEUTRAL"
    return "BULLISH" if float(c.iloc[-1]) > float(c.iloc[-6]) else "BEARISH"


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


def pdh_pdl(df: pd.DataFrame) -> Tuple[float, float]:
    if isinstance(df.index, pd.DatetimeIndex) and len(df) > 10:
        g = df.groupby(df.index.date)
        keys = list(g.groups.keys())
        if len(keys) >= 2:
            prev = g.get_group(keys[-2])
            return float(prev["high"].max()), float(prev["low"].min())
    tail = df.tail(40)
    return float(tail["high"].iloc[:-3].max()), float(tail["low"].iloc[:-3].min())


def session_name(ts) -> str:
    try:
        hr = int(ts.hour) if hasattr(ts, "hour") else int(pd.Timestamp(ts, tz="UTC").hour)
    except Exception:
        hr = datetime.now(timezone.utc).hour
    if KZ_LONDON[0] <= hr < KZ_LONDON[1]:
        return "LONDON"
    if KZ_NY[0] <= hr < KZ_NY[1]:
        return "NEW_YORK"
    return "ASIA_OR_OFF"


def session_key(ts) -> str:
    """Unique key for max-trades-per-session counting."""
    if not hasattr(ts, "date"):
        ts = pd.Timestamp(ts, tz="UTC")
    name = session_name(ts)
    return f"{ts.date()}_{name}"


def in_killzone(ts) -> bool:
    return session_name(ts) in ("LONDON", "NEW_YORK")


# ── FVG ───────────────────────────────────────────────────────────────────

def detect_fvgs(df: pd.DataFrame, atr_val: float, look: int = 40) -> List[Dict[str, Any]]:
    """3-candle fair value gaps (bullish: c1.high < c3.low · bearish: c1.low > c3.high)."""
    out: List[Dict[str, Any]] = []
    n = len(df)
    start = max(2, n - look)
    for i in range(start, n):
        c1, c2, c3 = df.iloc[i - 2], df.iloc[i - 1], df.iloc[i]
        # bullish FVG
        gap_lo, gap_hi = float(c1["high"]), float(c3["low"])
        if gap_hi > gap_lo and (gap_hi - gap_lo) >= atr_val * FVG_MIN_ATR:
            after = df.iloc[i + 1 :] if i + 1 < n else df.iloc[0:0]
            mitigated = bool(len(after) and (after["low"] <= gap_lo).any())
            if not mitigated:
                out.append({
                    "type": "BULLISH_FVG",
                    "low": gap_lo,
                    "high": gap_hi,
                    "mid": (gap_lo + gap_hi) / 2,
                    "bar_i": i,
                    "time": df.index[i],
                })
        # bearish FVG
        gap_lo, gap_hi = float(c3["high"]), float(c1["low"])
        if gap_hi > gap_lo and (gap_hi - gap_lo) >= atr_val * FVG_MIN_ATR:
            after = df.iloc[i + 1 :] if i + 1 < n else df.iloc[0:0]
            mitigated = bool(len(after) and (after["high"] >= gap_hi).any())
            if not mitigated:
                out.append({
                    "type": "BEARISH_FVG",
                    "low": gap_lo,
                    "high": gap_hi,
                    "mid": (gap_lo + gap_hi) / 2,
                    "bar_i": i,
                    "time": df.index[i],
                })
    return out


def fvg_overlaps_zone(fvgs: List[Dict[str, Any]], z_lo: float, z_hi: float, direction: str) -> Optional[Dict[str, Any]]:
    need = "BULLISH_FVG" if direction == "BUY" else "BEARISH_FVG"
    best = None
    for f in fvgs:
        if f["type"] != need:
            continue
        # overlap intervals
        if f["high"] < z_lo or f["low"] > z_hi:
            continue
        score = min(f["high"], z_hi) - max(f["low"], z_lo)
        if best is None or score > best["_score"]:
            best = dict(f)
            best["_score"] = score
    return best


# ── HTF Order Blocks ──────────────────────────────────────────────────────

def _wick_levels(o: float, h: float, l: float, c: float, direction: str) -> Tuple[float, float]:
    """
    Wick start / wick mid for OB rejection side.
    BUY (bullish OB from bearish candle): lower wick
    SELL (bearish OB from bullish candle): upper wick
    """
    body_hi = max(o, c)
    body_lo = min(o, c)
    if direction == "BUY":
        # lower wick: body_lo → low
        if body_lo - l < PIP * 0.5:
            # no wick — use full range
            return l, (l + h) / 2
        return body_lo, (body_lo + l) / 2
    # upper wick: body_hi → high
    if h - body_hi < PIP * 0.5:
        return h, (l + h) / 2
    return body_hi, (body_hi + h) / 2


def detect_order_blocks(
    df: pd.DataFrame,
    atr_val: float,
    timeframe: str,
    lookback: int = 60,
) -> List[Dict[str, Any]]:
    """
    Bullish OB: last bearish candle before strong bullish displacement + BOS.
    Bearish OB: last bullish candle before strong bearish displacement + BOS.
    """
    df = ensure_ohlc(df)
    n = len(df)
    if n < 20:
        return []
    atr_s = atr_series(df)
    obs: List[Dict[str, Any]] = []
    start = max(5, n - lookback)
    end = n - 3  # need room for displacement

    for i in range(start, end):
        row = df.iloc[i]
        o, h, l, c = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
        body = abs(c - o)
        rng = h - l
        if rng <= 0 or body / rng < MIN_BODY_RATIO:
            continue
        a = float(atr_s.iloc[i] or atr_val)
        if a <= 0:
            continue

        # ── Bullish OB candidate (bearish candle) ──
        if c < o:
            nxt = df.iloc[i + 1 : min(n, i + 1 + BOS_LOOKAHEAD)]
            if len(nxt) < 2:
                continue
            move = float(nxt["high"].max()) - l
            if move < a * DISP_ATR_MIN:
                continue
            # BOS: close above recent swing high prior to OB
            pre = df.iloc[max(0, i - 20) : i]
            if len(pre) < 3:
                continue
            swing_hi = float(pre["high"].max())
            bos = bool((nxt["close"] > swing_hi).any())
            # strong displacement candle present
            disp_ok = False
            for _, nc in nxt.iterrows():
                nb = abs(float(nc["close"]) - float(nc["open"]))
                if float(nc["close"]) > float(nc["open"]) and nb >= a * IMPULSE_BODY_ATR:
                    if float(nc["close"]) > swing_hi * 0.999 or move >= a * 1.4:
                        disp_ok = True
                        break
            if not (bos and disp_ok):
                continue
            # mitigation: body close through low invalidates
            after = df.iloc[i + 1 :]
            mitigated = bool((after["close"] < l).any())
            if mitigated:
                continue
            w_start, w_mid = _wick_levels(o, h, l, c, "BUY")
            strength = move / a
            obs.append({
                "type": "BULLISH_OB",
                "direction": "BUY",
                "timeframe": timeframe,
                "low": l,
                "high": h,
                "open": o,
                "close": c,
                "wick_start": w_start,
                "wick_mid": w_mid,
                "wick_extreme": l,
                "bar_i": i,
                "bars_ago": n - 1 - i,
                "time": df.index[i],
                "strength": round(strength, 2),
                "bos_level": swing_hi,
                "mitigated": False,
            })

        # ── Bearish OB candidate (bullish candle) ──
        if c > o:
            nxt = df.iloc[i + 1 : min(n, i + 1 + BOS_LOOKAHEAD)]
            if len(nxt) < 2:
                continue
            move = h - float(nxt["low"].min())
            if move < a * DISP_ATR_MIN:
                continue
            pre = df.iloc[max(0, i - 20) : i]
            if len(pre) < 3:
                continue
            swing_lo = float(pre["low"].min())
            bos = bool((nxt["close"] < swing_lo).any())
            disp_ok = False
            for _, nc in nxt.iterrows():
                nb = abs(float(nc["close"]) - float(nc["open"]))
                if float(nc["close"]) < float(nc["open"]) and nb >= a * IMPULSE_BODY_ATR:
                    if float(nc["close"]) < swing_lo * 1.001 or move >= a * 1.4:
                        disp_ok = True
                        break
            if not (bos and disp_ok):
                continue
            after = df.iloc[i + 1 :]
            mitigated = bool((after["close"] > h).any())
            if mitigated:
                continue
            w_start, w_mid = _wick_levels(o, h, l, c, "SELL")
            strength = move / a
            obs.append({
                "type": "BEARISH_OB",
                "direction": "SELL",
                "timeframe": timeframe,
                "low": l,
                "high": h,
                "open": o,
                "close": c,
                "wick_start": w_start,
                "wick_mid": w_mid,
                "wick_extreme": h,
                "bar_i": i,
                "bars_ago": n - 1 - i,
                "time": df.index[i],
                "strength": round(strength, 2),
                "bos_level": swing_lo,
                "mitigated": False,
            })

    # freshest strongest first
    obs.sort(key=lambda x: (x["bars_ago"], -x["strength"]))
    return obs


def price_at_ob(price: float, ob: Dict[str, Any], atr_val: float) -> bool:
    pad = atr_val * OB_NEAR_ATR
    return (ob["low"] - pad) <= price <= (ob["high"] + pad)


# ── Liquidity + M1 ────────────────────────────────────────────────────────

def liquidity_levels(df_h1: pd.DataFrame, df_h4: Optional[pd.DataFrame]) -> Dict[str, Any]:
    df_h1 = ensure_ohlc(df_h1)
    highs, lows = swing_points(df_h1.tail(120))
    sh = [p for _, p in highs]
    sl = [p for _, p in lows]
    pdh, pdl = pdh_pdl(df_h1)
    eqh = equal_pools(sh)
    eql = equal_pools(sl)
    bsl = sorted(set([pdh] + sh[-6:] + eqh), reverse=True)[:10]
    ssl = sorted(set([pdl] + sl[-6:] + eql))[:10]
    if df_h4 is not None and len(df_h4) > 15:
        df_h4 = ensure_ohlc(df_h4)
        h4h, h4l = swing_points(df_h4.tail(60))
        for _, p in h4h[-4:]:
            bsl = sorted(set(bsl + [p]), reverse=True)[:10]
        for _, p in h4l[-4:]:
            ssl = sorted(set(ssl + [p]))[:10]
    return {"BSL": bsl, "SSL": ssl, "pdh": pdh, "pdl": pdl, "eqh": eqh, "eql": eql}


def find_m1_liquidity_sweep(
    df_m1: pd.DataFrame,
    bsl: List[float],
    ssl: List[float],
    atr_val: float,
    direction: str,
    look: int = M1_SWEEP_LOOK,
) -> Optional[Dict[str, Any]]:
    """
    M1 sweep of equal highs/lows (or HTF pools).
    BUY needs SSL sweep; SELL needs BSL sweep.
    """
    n = len(df_m1)
    start = max(3, n - look)
    best = None
    for i in range(start, n):
        row = df_m1.iloc[i]
        o, h, l, c = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
        rng = h - l
        if rng <= 0:
            continue
        if direction == "SELL":
            for lv in bsl:
                if h <= lv or c > lv:
                    continue
                pen = h - lv
                if pen < atr_val * SWEEP_MIN_ATR or pen > atr_val * SWEEP_MAX_ATR:
                    continue
                wick = h - max(o, c)
                if wick / rng < MIN_WICK_RATIO and pen < atr_val * 0.25:
                    continue
                q = min(1.0, pen / max(atr_val, 1e-9) / 0.6)
                cand = {
                    "side": "BSL", "level": lv, "extreme": h,
                    "bar_i": i, "bars_ago": n - 1 - i, "quality": q,
                    "time": df_m1.index[i],
                }
                if best is None or cand["bars_ago"] < best["bars_ago"] or (
                    cand["bars_ago"] == best["bars_ago"] and q > best["quality"]
                ):
                    best = cand
        else:
            for lv in ssl:
                if l >= lv or c < lv:
                    continue
                pen = lv - l
                if pen < atr_val * SWEEP_MIN_ATR or pen > atr_val * SWEEP_MAX_ATR:
                    continue
                wick = min(o, c) - l
                if wick / rng < MIN_WICK_RATIO and pen < atr_val * 0.25:
                    continue
                q = min(1.0, pen / max(atr_val, 1e-9) / 0.6)
                cand = {
                    "side": "SSL", "level": lv, "extreme": l,
                    "bar_i": i, "bars_ago": n - 1 - i, "quality": q,
                    "time": df_m1.index[i],
                }
                if best is None or cand["bars_ago"] < best["bars_ago"] or (
                    cand["bars_ago"] == best["bars_ago"] and q > best["quality"]
                ):
                    best = cand
    return best


def m1_local_eq_levels(df_m1: pd.DataFrame) -> Tuple[List[float], List[float]]:
    highs, lows = swing_points(df_m1.tail(80))
    eqh = equal_pools([p for _, p in highs])
    eql = equal_pools([p for _, p in lows])
    # also recent dual-touch highs/lows
    if not eqh and len(highs) >= 2:
        if abs(highs[-1][1] - highs[-2][1]) / max(highs[-1][1], 1e-9) <= EQUAL_TOL * 2:
            eqh = [(highs[-1][1] + highs[-2][1]) / 2]
    if not eql and len(lows) >= 2:
        if abs(lows[-1][1] - lows[-2][1]) / max(lows[-1][1], 1e-9) <= EQUAL_TOL * 2:
            eql = [(lows[-1][1] + lows[-2][1]) / 2]
    return eqh, eql


def detect_m1_displacement(df_m1: pd.DataFrame, direction: str, atr_val: float) -> Optional[Dict[str, Any]]:
    """Strong displacement candle on M1 confirming OB direction — not structure break."""
    if len(df_m1) < 3:
        return None
    for j in range(1, min(8, len(df_m1))):
        row = df_m1.iloc[-j]
        o, h, l, c = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
        body = abs(c - o)
        rng = h - l
        if rng <= 0 or body < atr_val * M1_DISP_ATR:
            continue
        if direction == "BUY" and c > o and body / rng >= 0.55:
            return {
                "type": "BULLISH_DISPLACEMENT",
                "bars_ago": j - 1,
                "body": round(body, 2),
                "close": c,
                "time": df_m1.index[-j],
            }
        if direction == "SELL" and c < o and body / rng >= 0.55:
            return {
                "type": "BEARISH_DISPLACEMENT",
                "bars_ago": j - 1,
                "body": round(body, 2),
                "close": c,
                "time": df_m1.index[-j],
            }
    return None


def detect_m1_ob(df_m1: pd.DataFrame, direction: str, atr_val: float) -> Optional[Dict[str, Any]]:
    """Simple M1 micro OB for confirmation leg only (not primary POI)."""
    n = len(df_m1)
    if n < 8:
        return None
    price = float(df_m1["close"].iloc[-1])
    for i in range(n - 3, max(2, n - M1_OB_LOOK), -1):
        c = df_m1.iloc[i]
        nxt = df_m1.iloc[i + 1 : min(n, i + 4)]
        if len(nxt) < 1:
            continue
        if direction == "BUY" and float(c["close"]) < float(c["open"]):
            move = float(nxt["high"].max()) - float(c["low"])
            if move < atr_val * 0.8:
                continue
            z_lo, z_hi = float(c["low"]), float(c["high"])
            after = df_m1.iloc[i + 1 :]
            if (after["close"] < z_lo).any():
                continue
            if z_lo - atr_val * 0.3 <= price <= z_hi + atr_val * 0.3:
                return {"type": "M1_BULLISH_OB", "low": z_lo, "high": z_hi, "mid": (z_lo + z_hi) / 2}
        if direction == "SELL" and float(c["close"]) > float(c["open"]):
            move = float(c["high"]) - float(nxt["low"].min())
            if move < atr_val * 0.8:
                continue
            z_lo, z_hi = float(c["low"]), float(c["high"])
            after = df_m1.iloc[i + 1 :]
            if (after["close"] > z_hi).any():
                continue
            if z_lo - atr_val * 0.3 <= price <= z_hi + atr_val * 0.3:
                return {"type": "M1_BEARISH_OB", "low": z_lo, "high": z_hi, "mid": (z_lo + z_hi) / 2}
    return None


def pick_m1_confirm_entry(
    df_m1: pd.DataFrame,
    direction: str,
    atr_val: float,
    price: float,
    wick_mid: float,
) -> Tuple[float, str, Optional[Dict[str, Any]]]:
    """
    Confirmation leg: pullback to M1 FVG or M1 OB.
    Falls back to wick mid if neither present (still no MSS/BOS).
    """
    fvgs = detect_fvgs(df_m1, atr_val, look=30)
    need = "BULLISH_FVG" if direction == "BUY" else "BEARISH_FVG"
    for f in reversed(fvgs):
        if f["type"] != need:
            continue
        mid = float(f["mid"])
        if direction == "BUY" and abs(price - mid) <= atr_val * 1.2:
            return round(mid, 2), "M1_FVG", f
        if direction == "SELL" and abs(price - mid) <= atr_val * 1.2:
            return round(mid, 2), "M1_FVG", f

    m1ob = detect_m1_ob(df_m1, direction, atr_val)
    if m1ob:
        return round(float(m1ob["mid"]), 2), "M1_OB", m1ob

    # displacement-only confirm — use current price or wick mid, never MSS/BOS
    return round(wick_mid if wick_mid > 0 else price, 2), "DISPLACEMENT", None


# ── Main engine ───────────────────────────────────────────────────────────

def run_setup(
    df_h1: pd.DataFrame,
    df_h4: Optional[pd.DataFrame] = None,
    df_m1: Optional[pd.DataFrame] = None,
    trades_taken_session: Optional[int] = None,
    ignore_session: bool = False,
) -> TradeSetup:
    """
    HTF OB (H1/H4) + M1 execution without MSS/BOS.

    Parameters
    ----------
    df_h1, df_h4 : higher TF for OB + bias
    df_m1 : execution TF
    trades_taken_session : enforce max 2 / London or NY session
    ignore_session : research only — skip London/NY filter
    """
    df_h1 = ensure_ohlc(df_h1)
    if len(df_h1) < 40:
        return _hold("Need H1 history for Order Block map.", {})

    ts = df_h1.index[-1] if isinstance(df_h1.index, pd.DatetimeIndex) else datetime.now(timezone.utc)
    if df_m1 is not None and len(df_m1) and isinstance(df_m1.index, pd.DatetimeIndex):
        ts = df_m1.index[-1]
    sess = session_name(ts)
    sk = session_key(ts)

    steps: Dict[str, Any] = {
        "0_rules": {
            "ob_identification": "H1 + H4 only",
            "m1_mss_bos_required": REQUIRE_M1_MSS_BOS,
            "entry_split": {
                "wick_start": SPLIT_WICK_START,
                "wick_mid": SPLIT_WICK_MID,
                "m1_confirm": SPLIT_M1_CONFIRM,
            },
            "sl_pips": SL_PIPS,
            "min_rr": MIN_RR,
            "sessions": "London + New York",
            "max_trades_session": MAX_TRADES_PER_SESSION,
            "ignore_session": ignore_session,
        },
        "1_session": {"name": sess, "key": sk, "in_kz": in_killzone(ts)},
        "2_bias": None,
        "3_order_blocks": None,
        "4_selected_ob": None,
        "5_m1_sweep": None,
        "6_m1_displacement": None,
        "7_entries": None,
        "8_risk": None,
        "9_confluence": None,
    }

    if REQUIRE_KILLZONE and not ignore_session and not in_killzone(ts):
        return _hold(
            f"Outside London/NY killzone (session={sess}). Avoid Asian low-volatility.",
            steps,
            session=sess,
        )

    if trades_taken_session is None:
        trades_taken_session = int(_SESSION_TRADE_COUNT.get(sk, 0))
    steps["1_session"]["trades_taken"] = trades_taken_session

    if trades_taken_session >= MAX_TRADES_PER_SESSION:
        return _hold(
            f"Session trade cap {trades_taken_session}/{MAX_TRADES_PER_SESSION} — no overtrading.",
            steps,
            session=sess,
        )

    if df_h4 is not None and len(df_h4):
        df_h4 = ensure_ohlc(df_h4)
        h4_bias = structure_bias(df_h4)
    else:
        h4_bias = "NEUTRAL"
    h1_bias = structure_bias(df_h1)
    steps["2_bias"] = {"h4": h4_bias, "h1": h1_bias}

    atr_h1 = float(atr_series(df_h1).iloc[-1] or 1.0)
    atr_h4 = float(atr_series(df_h4).iloc[-1] or atr_h1 * 2) if df_h4 is not None and len(df_h4) else atr_h1 * 2

    # Chop filter on H1
    adx = adx_value(df_h1)
    if adx < ADX_FLAT_MAX:
        return _hold(
            f"Choppy/sideways market (H1 ADX={adx:.1f} < {ADX_FLAT_MAX}).",
            steps,
            h4_bias=h4_bias,
            h1_bias=h1_bias,
            session=sess,
        )

    # Detect OBs on H4 then H1 (H4 preferred when aligned)
    obs_h4 = detect_order_blocks(df_h4, atr_h4, "H4", lookback=40) if df_h4 is not None and len(df_h4) > 25 else []
    obs_h1 = detect_order_blocks(df_h1, atr_h1, "H1", lookback=50)
    steps["3_order_blocks"] = {
        "h4_count": len(obs_h4),
        "h1_count": len(obs_h1),
        "h4": [_ob_brief(o) for o in obs_h4[:4]],
        "h1": [_ob_brief(o) for o in obs_h1[:4]],
    }

    # M1 required for execution
    if df_m1 is None or len(df_m1) < 40:
        return _hold(
            "M1 data required for execution (sweep + displacement, no MSS/BOS).",
            steps,
            h4_bias=h4_bias,
            h1_bias=h1_bias,
            session=sess,
        )
    df_m1 = ensure_ohlc(df_m1)
    price = float(df_m1["close"].iloc[-1])
    atr_m1 = float(atr_series(df_m1).iloc[-1] or atr_h1 / 8)

    pools = liquidity_levels(df_h1, df_h4)
    m1_eqh, m1_eql = m1_local_eq_levels(df_m1)
    # merge HTF pools with M1 equal highs/lows for sweep detection
    bsl = list(pools["BSL"]) + list(m1_eqh)
    ssl = list(pools["SSL"]) + list(m1_eql)

    # Select best OB near price, respecting H4 bias for H1 OBs
    candidates: List[Dict[str, Any]] = []
    for ob in obs_h4:
        if price_at_ob(price, ob, atr_h4 * 0.35) or price_at_ob(price, ob, atr_h1):
            # H4 OB: prefer alignment with H4 bias
            if h4_bias in ("BULLISH", "BEARISH"):
                need = "BUY" if h4_bias == "BULLISH" else "SELL"
                if ob["direction"] != need:
                    continue
            candidates.append(ob)
    for ob in obs_h1:
        # H1 OB only with H4 trend
        if h4_bias in ("BULLISH", "BEARISH"):
            need = "BUY" if h4_bias == "BULLISH" else "SELL"
            if ob["direction"] != need:
                continue
        elif h4_bias == "NEUTRAL":
            continue  # strict: need H4 bias for H1 trades
        if price_at_ob(price, ob, atr_h1):
            candidates.append(ob)

    if not candidates:
        # also allow approaching OB (within 1 ATR of zone edge)
        for ob in obs_h4 + obs_h1:
            if ob in candidates:
                continue
            if ob["timeframe"] == "H1" and h4_bias not in ("BULLISH", "BEARISH"):
                continue
            if ob["timeframe"] == "H1":
                need = "BUY" if h4_bias == "BULLISH" else "SELL"
                if h4_bias in ("BULLISH", "BEARISH") and ob["direction"] != need:
                    continue
            if ob["timeframe"] == "H4" and h4_bias in ("BULLISH", "BEARISH"):
                need = "BUY" if h4_bias == "BULLISH" else "SELL"
                if ob["direction"] != need:
                    continue
            pad = atr_h1 * 0.9
            if (ob["low"] - pad) <= price <= (ob["high"] + pad):
                candidates.append(ob)

    if not candidates:
        return _hold(
            f"No valid HTF OB near price {price:.2f} aligned with H4={h4_bias}. "
            f"H4 OBs={len(obs_h4)} H1 OBs={len(obs_h1)}.",
            steps,
            h4_bias=h4_bias,
            h1_bias=h1_bias,
            session=sess,
            price=price,
        )

    # Prefer H4, then freshest strongest
    candidates.sort(key=lambda o: (0 if o["timeframe"] == "H4" else 1, o["bars_ago"], -o["strength"]))
    ob = candidates[0]
    direction = ob["direction"]
    steps["4_selected_ob"] = _ob_brief(ob)

    # HTF FVG confluence on OB TF
    if ob["timeframe"] == "H4" and df_h4 is not None:
        htf_fvgs = detect_fvgs(df_h4, atr_h4, look=40)
    else:
        htf_fvgs = detect_fvgs(df_h1, atr_h1, look=50)
    fvg_hit = fvg_overlaps_zone(htf_fvgs, ob["low"], ob["high"], direction)
    steps["9_confluence"] = {
        "fvg_overlap": bool(fvg_hit),
        "fvg": (
            {k: (round(v, 2) if isinstance(v, float) else v) for k, v in fvg_hit.items() if k != "_score"}
            if fvg_hit
            else None
        ),
    }

    # ── M1: sweep + displacement (NO MSS/BOS) ──
    sweep = find_m1_liquidity_sweep(df_m1, bsl, ssl, atr_m1, direction)
    steps["5_m1_sweep"] = (
        {
            "side": sweep["side"],
            "level": round(sweep["level"], 2),
            "extreme": round(sweep["extreme"], 2),
            "bars_ago": sweep["bars_ago"],
            "quality": round(sweep["quality"], 2),
        }
        if sweep
        else None
    )

    if REQUIRE_SWEEP and not sweep:
        return _hold(
            f"Price at {ob['type']} ({ob['timeframe']}) but no M1 liquidity sweep yet. "
            f"Waiting EQH/EQL take + close back.",
            steps,
            h4_bias=h4_bias,
            h1_bias=h1_bias,
            session=sess,
            price=price,
            ob=ob,
        )

    if sweep and sweep["bars_ago"] > 12:
        return _hold(
            f"M1 sweep stale ({sweep['bars_ago']} bars). Need fresh liquidity grab.",
            steps,
            h4_bias=h4_bias,
            h1_bias=h1_bias,
            session=sess,
            price=price,
            ob=ob,
        )

    if sweep and float(sweep.get("quality", 0)) < MIN_SWEEP_QUALITY:
        return _hold(
            f"M1 sweep quality {sweep.get('quality', 0):.2f} < {MIN_SWEEP_QUALITY}.",
            steps,
            h4_bias=h4_bias,
            h1_bias=h1_bias,
            session=sess,
            price=price,
            ob=ob,
        )

    disp = detect_m1_displacement(df_m1, direction, atr_m1)
    steps["6_m1_displacement"] = disp
    # Explicit: we do NOT check MSS/BOS on M1
    steps["6b_m1_structure"] = {
        "mss_bos_required": False,
        "mss_bos_checked": False,
        "note": "M1 entry without MSS or BOS — sweep + displacement only",
    }

    if REQUIRE_DISPLACEMENT and not disp:
        return _hold(
            f"M1 sweep ok but no strong displacement candle yet (no MSS/BOS wait). "
            f"Holding for impulse in {direction} direction.",
            steps,
            h4_bias=h4_bias,
            h1_bias=h1_bias,
            session=sess,
            price=price,
            ob=ob,
        )

    # Entry levels
    wick_start = float(ob["wick_start"])
    wick_mid = float(ob["wick_mid"])
    e_confirm, confirm_model, confirm_detail = pick_m1_confirm_entry(
        df_m1, direction, atr_m1, price, wick_mid
    )

    # Primary reference entry = wick mid (center of pack)
    entry = wick_mid

    # SL: 30 pips beyond HTF OB wick extreme
    if direction == "BUY":
        sl = float(ob["wick_extreme"]) - SL_BUFFER
        risk = entry - sl
        if risk <= 0:
            sl = min(float(ob["low"]), wick_start) - SL_BUFFER
            risk = entry - sl
        tp1 = entry + TP1_RR * risk
        tp2 = entry + TP2_RR * risk
        tp2_stretch = entry + TP2_STRETCH_RR * risk
        # Final = next HTF BSL / liquidity above
        liq_targets = [x for x in pools["BSL"] if x > entry + risk * MIN_RR]
        if liq_targets:
            final_tp = min(liq_targets)
            if final_tp < tp2:
                final_tp = tp2_stretch if final_tp < tp2_stretch else max(final_tp, tp2)
        else:
            final_tp = tp2_stretch
        # Prefer 1:3 minimum on primary RR metric
        if final_tp < entry + MIN_RR * risk:
            final_tp = entry + MIN_RR * risk
    else:
        sl = float(ob["wick_extreme"]) + SL_BUFFER
        risk = sl - entry
        if risk <= 0:
            sl = max(float(ob["high"]), wick_start) + SL_BUFFER
            risk = sl - entry
        tp1 = entry - TP1_RR * risk
        tp2 = entry - TP2_RR * risk
        tp2_stretch = entry - TP2_STRETCH_RR * risk
        liq_targets = [x for x in pools["SSL"] if x < entry - risk * MIN_RR]
        if liq_targets:
            final_tp = max(liq_targets)
            if final_tp > tp2:
                final_tp = tp2_stretch if final_tp > tp2_stretch else min(final_tp, tp2)
        else:
            final_tp = tp2_stretch
        if final_tp > entry - MIN_RR * risk:
            final_tp = entry - MIN_RR * risk

    if risk <= 0:
        return _hold("Invalid risk geometry (SL vs entry).", steps, h4_bias=h4_bias, h1_bias=h1_bias, session=sess, price=price, ob=ob)

    rr_primary = abs(tp2 - entry) / risk  # plan for 1:3
    rr_final = abs(final_tp - entry) / risk
    if rr_primary < MIN_RR - 1e-9:
        # force min 1:3 on TP2
        if direction == "BUY":
            tp2 = entry + MIN_RR * risk
        else:
            tp2 = entry - MIN_RR * risk
        rr_primary = MIN_RR

    steps["7_entries"] = {
        "wick_start": round(wick_start, 2),
        "wick_mid": round(wick_mid, 2),
        "m1_confirm": round(e_confirm, 2),
        "m1_confirm_model": confirm_model,
        "split": {
            "wick_start_pct": SPLIT_WICK_START,
            "wick_mid_pct": SPLIT_WICK_MID,
            "m1_confirm_pct": SPLIT_M1_CONFIRM,
        },
        "no_mss_bos": True,
    }
    steps["8_risk"] = {
        "sl": round(sl, 2),
        "sl_rule": f"{SL_PIPS} pips beyond OB wick extreme",
        "tp1_1to2_partial50": round(tp1, 2),
        "tp2_1to3": round(tp2, 2),
        "final_htf_liquidity": round(final_tp, 2),
        "risk_pts": round(risk, 2),
        "rr_tp2": round(rr_primary, 2),
        "rr_final": round(rr_final, 2),
        "risk_pct_suggested": f"{RISK_PCT_MIN}-{RISK_PCT_MAX}",
    }

    # Confidence
    conf = 48.0
    conf += 10 if ob["timeframe"] == "H4" else 6
    conf += min(12.0, ob["strength"] * 4)
    conf += 10 if sweep and sweep["quality"] >= 0.6 else 6
    conf += 8 if disp else 0
    conf += 8 if fvg_hit else 0
    conf += 6 if confirm_model in ("M1_FVG", "M1_OB") else 2
    conf += 4 if sess in ("LONDON", "NEW_YORK") else 0
    conf += 4 if h4_bias == ("BULLISH" if direction == "BUY" else "BEARISH") else 0
    conf = min(96.0, conf)

    if conf < MIN_CONFIDENCE:
        return _hold(
            f"Setup forming but conf {conf:.0f} < {MIN_CONFIDENCE:.0f}. "
            f"Need stronger displacement / FVG confluence.",
            steps,
            h4_bias=h4_bias,
            h1_bias=h1_bias,
            session=sess,
            price=price,
            ob=ob,
        )

    m1_txt = (
        f"M1: {sweep['side']} liquidity swept @ {sweep['level']:.2f} "
        f"(q={sweep['quality']:.2f}) + {disp['type']} — "
        f"NO MSS/BOS required; confirm via {confirm_model}"
    )
    reason = (
        f"{ob['type']} on {ob['timeframe']} (str={ob['strength']}) · H4 bias {h4_bias} · "
        f"{direction} only · {m1_txt} · "
        f"Entries: wick_start={wick_start:.2f} (33%), wick_mid={wick_mid:.2f} (33%), "
        f"m1={e_confirm:.2f} (34% {confirm_model}) · "
        f"SL={sl:.2f} (OB extreme ±{SL_PIPS} pips) · "
        f"TP1={tp1:.2f} (1:2 50%) TP2={tp2:.2f} (1:3) final={final_tp:.2f} · "
        f"FVG overlap={bool(fvg_hit)} · session={sess} · conf={conf:.0f}."
    )

    return TradeSetup(
        decision=direction,
        valid=True,
        step_status=steps,
        entry=round(entry, 2),
        entry_wick_start=round(wick_start, 2),
        entry_wick_mid=round(wick_mid, 2),
        entry_m1_confirm=round(e_confirm, 2),
        split_pct={
            "wick_start": SPLIT_WICK_START,
            "wick_mid": SPLIT_WICK_MID,
            "m1_confirm": SPLIT_M1_CONFIRM,
        },
        stop_loss=round(sl, 2),
        take_profit_1=round(tp1, 2),
        take_profit_2=round(tp2, 2),
        take_profit_final=round(final_tp, 2),
        risk_reward=round(rr_primary, 2),
        risk_reward_tp2=round(rr_final, 2),
        direction=direction,
        ob_type=ob["type"],
        ob_timeframe=ob["timeframe"],
        ob_zone=(round(float(ob["low"]), 2), round(float(ob["high"]), 2)),
        wick_start=round(wick_start, 2),
        wick_mid=round(wick_mid, 2),
        m1_confirm_model=confirm_model,
        m1_confirmation=m1_txt,
        liquidity_swept=round(float(sweep["level"]), 2) if sweep else 0.0,
        h4_bias=h4_bias,
        h1_bias=h1_bias,
        session=sess,
        confidence=round(conf, 1),
        reasoning=reason,
        fvg_overlap=bool(fvg_hit),
    )


def note_trade_taken(session_key_str: Optional[str] = None) -> int:
    if session_key_str is None:
        session_key_str = session_key(datetime.now(timezone.utc))
    _SESSION_TRADE_COUNT[session_key_str] = int(_SESSION_TRADE_COUNT.get(session_key_str, 0)) + 1
    return _SESSION_TRADE_COUNT[session_key_str]


def _ob_brief(ob: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "type": ob["type"],
        "tf": ob["timeframe"],
        "zone": [round(ob["low"], 2), round(ob["high"], 2)],
        "wick_start": round(ob["wick_start"], 2),
        "wick_mid": round(ob["wick_mid"], 2),
        "extreme": round(ob["wick_extreme"], 2),
        "strength": ob["strength"],
        "bars_ago": ob["bars_ago"],
        "direction": ob["direction"],
    }


def _hold(
    msg: str,
    steps: Dict,
    h4_bias: str = "NEUTRAL",
    h1_bias: str = "NEUTRAL",
    session: str = "UNKNOWN",
    price: float = 0.0,
    ob: Optional[Dict[str, Any]] = None,
) -> TradeSetup:
    zone = (0.0, 0.0)
    ob_type = "NONE"
    ob_tf = "NONE"
    if ob:
        zone = (round(float(ob["low"]), 2), round(float(ob["high"]), 2))
        ob_type = ob.get("type", "NONE")
        ob_tf = ob.get("timeframe", "NONE")
    return TradeSetup(
        decision="HOLD",
        valid=False,
        step_status=steps,
        entry=round(price, 2),
        entry_wick_start=0.0,
        entry_wick_mid=0.0,
        entry_m1_confirm=0.0,
        split_pct={
            "wick_start": SPLIT_WICK_START,
            "wick_mid": SPLIT_WICK_MID,
            "m1_confirm": SPLIT_M1_CONFIRM,
        },
        stop_loss=0.0,
        take_profit_1=0.0,
        take_profit_2=0.0,
        take_profit_final=0.0,
        risk_reward=0.0,
        risk_reward_tp2=0.0,
        direction="NONE",
        ob_type=ob_type,
        ob_timeframe=ob_tf,
        ob_zone=zone,
        wick_start=0.0,
        wick_mid=0.0,
        m1_confirm_model="NONE",
        m1_confirmation="NONE",
        liquidity_swept=0.0,
        h4_bias=h4_bias,
        h1_bias=h1_bias,
        session=session,
        confidence=28.0,
        reasoning=msg,
        fvg_overlap=False,
    )


# ── Data / CLI ────────────────────────────────────────────────────────────

def load_mt5(
    symbol: Optional[str] = None,
    bars_h1: int = 400,
    bars_h4: int = 200,
    bars_m1: int = 1500,
):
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
    df_m1 = pull(mt5.TIMEFRAME_M1, bars_m1)
    mt5.shutdown()
    if len(df_h1) == 0:
        raise RuntimeError("No H1 data")
    return sym, df_h1, df_h4, df_m1


def format_trade_card(setup: TradeSetup) -> str:
    """Human-readable trade output format from the skill spec."""
    if not setup.valid:
        return (
            f"DECISION: HOLD\n"
            f"Session: {setup.session} | H4={setup.h4_bias} H1={setup.h1_bias}\n"
            f"Reason: {setup.reasoning}"
        )
    lines = [
        "=" * 56,
        f"TRADE: {setup.direction}  |  conf={setup.confidence}",
        "=" * 56,
        f"HTF OB type     : {setup.ob_type}",
        f"Timeframe       : {setup.ob_timeframe}",
        f"OB zone         : {setup.ob_zone[0]} – {setup.ob_zone[1]}",
        f"H4 bias         : {setup.h4_bias}  (H1={setup.h1_bias})",
        f"Session         : {setup.session}",
        "-" * 56,
        "M1 CONFIRMATION (no MSS/BOS):",
        f"  {setup.m1_confirmation}",
        f"  Model: {setup.m1_confirm_model} | Swept: {setup.liquidity_swept}",
        f"  FVG overlap: {setup.fvg_overlap}",
        "-" * 56,
        "ENTRY LEVELS (position split):",
        f"  A Wick Start  : {setup.entry_wick_start}  ({setup.split_pct['wick_start']*100:.0f}%)",
        f"  B Wick Mid    : {setup.entry_wick_mid}  ({setup.split_pct['wick_mid']*100:.0f}%)",
        f"  C M1 Confirm  : {setup.entry_m1_confirm}  ({setup.split_pct['m1_confirm']*100:.0f}%) [{setup.m1_confirm_model}]",
        "-" * 56,
        f"Stop Loss       : {setup.stop_loss}  ({SL_PIPS} pips beyond OB wick)",
        f"TP1 (1:2, 50%)  : {setup.take_profit_1}",
        f"TP2 (1:3)       : {setup.take_profit_2}",
        f"Final (HTF liq) : {setup.take_profit_final}",
        f"Risk:Reward     : 1:{setup.risk_reward:.1f} (TP2) · final≈1:{setup.risk_reward_tp2:.1f}",
        f"Risk / trade    : {RISK_PCT_MIN}%–{RISK_PCT_MAX}% · max {MAX_TRADES_PER_SESSION}/session",
        "-" * 56,
        "REASONING:",
        setup.reasoning,
        "=" * 56,
    ]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="XAUUSD HTF OB (H1/H4) + M1 execution (no MSS/BOS)")
    ap.add_argument("--bars-h1", type=int, default=400)
    ap.add_argument("--bars-h4", type=int, default=200)
    ap.add_argument("--bars-m1", type=int, default=1500)
    ap.add_argument("--symbol", default="")
    ap.add_argument(
        "--ignore-session",
        action="store_true",
        help="Research only: scan OBs outside London/NY (live rules keep session filter)",
    )
    args = ap.parse_args()

    print("=" * 64)
    print("XAUUSD · HTF ORDER BLOCK (H1/H4) + M1 EXECUTION")
    print("M1: liquidity sweep + displacement · NO MSS/BOS")
    print("Split: 33% wick start · 33% wick mid · 34% M1 FVG/OB")
    print(f"SL: {SL_PIPS} pips beyond OB wick · min RR 1:{MIN_RR:.0f} · London/NY")
    print("=" * 64)

    try:
        sym, df_h1, df_h4, df_m1 = load_mt5(
            args.symbol or None, args.bars_h1, args.bars_h4, args.bars_m1
        )
        print(f"MT5 {sym} H1={len(df_h1)} H4={len(df_h4)} M1={len(df_m1)}")
    except Exception as e:
        print(f"MT5 failed: {e}")
        sys.exit(1)

    setup = run_setup(
        df_h1,
        df_h4 if len(df_h4) else None,
        df_m1 if len(df_m1) else None,
        ignore_session=bool(args.ignore_session),
    )
    out = setup.to_dict()
    out["analysis_time_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out["symbol"] = sym

    print(format_trade_card(setup))
    print()
    print(json.dumps(out, indent=2, default=str))

    try:
        path = __file__.replace("gold_htf_ob_m1_execution.py", "last_gold_htf_ob_m1_scan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2, default=str)
        print(f"Saved: {path}")
    except Exception:
        pass


if __name__ == "__main__":
    main()
