"""
Liquidity Sweep · 7 MMS · Smart Money Trap (SMC)
================================================
Standalone trade-setup engine from:
  https://www.youtube.com/shorts/c4pwJ33eCMw
  Title: Liquidity Sweep 7 MMS Strategy | Smart Money Trap | SMC Strategy

Does NOT modify live AURUM config/main. Pure analysis + optional MT5 fetch.

7 MMS steps:
  1. HTF bias (structure)
  2. Mark external liquidity (PDH/PDL, swings, equal H/L)
  3. Liquidity sweep (smart money trap)
  4. Displacement
  5. CHoCH / MSS
  6. POI entry (OB / FVG)
  7. SL beyond sweep · TP opposite liquidity

Usage:
  python liquidity_sweep_7mms_setup.py
  python liquidity_sweep_7mms_setup.py --bars 800
  python liquidity_sweep_7mms_setup.py --csv ohlc.csv
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

# ── defaults ──────────────────────────────────────────────────────────────
SYMBOL_CANDIDATES = ("XAUUSD", "GOLD", "XAUUSDm", "XAUUSD.a")
SWING_LEFT = 3
SWING_RIGHT = 3
EQUAL_TOL_PCT = 0.0008  # ~0.08% for equal highs/lows on gold
MIN_RR = 2.5
MIN_CONFIDENCE = 78.0   # quality floor — skip weak confluence
REQUIRE_HTF_ALIGN = True  # no counter-trend
REQUIRE_REAL_POI = True   # FVG/OB only — no DISPLACEMENT_ORIGIN fallback
REQUIRE_IN_POI = True     # price must be in/at POI
MIN_SWEEP_QUALITY = 0.50
MAX_RISK_ATR = 2.2
SL_BUFFER_ATR = 0.12
DISPLACE_ATR_MULT = 0.55
LOOKBACK_LIQ = 40


@dataclass
class TradeSetup:
    decision: str  # BUY | SELL | HOLD
    valid: bool
    step_status: Dict[str, Any]
    entry: float
    stop_loss: float
    take_profit_1: float
    take_profit_2: float
    risk_reward: float
    direction: str
    liquidity_type: str
    swept_level: float
    sweep_extreme: float
    poi_type: str
    poi_zone: Tuple[float, float]
    htf_bias: str
    confidence: float
    reasoning: str
    source: str = "liquidity_sweep_7mms"
    video: str = "https://www.youtube.com/shorts/c4pwJ33eCMw"

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["poi_zone"] = list(self.poi_zone)
        return d


# ═══════════════════════════════════════════════════════════════════════════
# Indicators / structure helpers
# ═══════════════════════════════════════════════════════════════════════════

def ensure_ohlc(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    cols = {c.lower(): c for c in df.columns}
    mapping = {}
    for need in ("open", "high", "low", "close"):
        if need in df.columns:
            continue
        if need in cols:
            mapping[cols[need]] = need
    if mapping:
        df = df.rename(columns=mapping)
    for c in ("open", "high", "low", "close"):
        if c not in df.columns:
            raise ValueError(f"Missing column: {c}")
    if "time" in df.columns and not isinstance(df.index, pd.DatetimeIndex):
        df["time"] = pd.to_datetime(df["time"], errors="coerce")
        df = df.set_index("time")
    return df


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    h, l, c = df["high"], df["low"], df["close"]
    tr = pd.concat([(h - l), (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def swing_flags(df: pd.DataFrame, left: int = SWING_LEFT, right: int = SWING_RIGHT) -> pd.DataFrame:
    out = df.copy()
    h, l = out["high"], out["low"]
    win = left + right + 1
    out["swing_high"] = h == h.rolling(win, center=True).max()
    out["swing_low"] = l == l.rolling(win, center=True).min()
    # edges NaN from center window
    out["swing_high"] = out["swing_high"].fillna(False)
    out["swing_low"] = out["swing_low"].fillna(False)
    return out


def structure_bias(df: pd.DataFrame, lookback: int = 30) -> str:
    """HH/HL vs LH/LL on recent swings (close-aware)."""
    d = swing_flags(df.tail(lookback + 10))
    sh = d.loc[d["swing_high"], "high"]
    sl = d.loc[d["swing_low"], "low"]
    if len(sh) < 2 or len(sl) < 2:
        # fallback: close slope
        c = d["close"]
        if len(c) < 5:
            return "NEUTRAL"
        return "BULLISH" if c.iloc[-1] > c.iloc[-5] else "BEARISH"
    last_h, prev_h = float(sh.iloc[-1]), float(sh.iloc[-2])
    last_l, prev_l = float(sl.iloc[-1]), float(sl.iloc[-2])
    if last_h >= prev_h and last_l >= prev_l:
        return "BULLISH"
    if last_h <= prev_h and last_l <= prev_l:
        return "BEARISH"
    return "NEUTRAL"


def pdh_pdl(df: pd.DataFrame) -> Tuple[Optional[float], Optional[float]]:
    """Previous day high/low from index timestamps if available."""
    if not isinstance(df.index, pd.DatetimeIndex) or len(df) < 10:
        # fallback: prior swing range
        return float(df["high"].iloc[-50:-5].max()), float(df["low"].iloc[-50:-5].min())
    days = df.groupby(df.index.date)
    keys = list(days.groups.keys())
    if len(keys) < 2:
        return float(df["high"].max()), float(df["low"].min())
    prev = days.get_group(keys[-2])
    return float(prev["high"].max()), float(prev["low"].min())


def equal_levels(series: pd.Series, tol_pct: float = EQUAL_TOL_PCT) -> List[float]:
    """Cluster near-equal highs or lows → liquidity pools."""
    vals = series.dropna().astype(float).values
    if len(vals) < 2:
        return []
    pools = []
    used = set()
    for i, v in enumerate(vals):
        if i in used:
            continue
        cluster = [v]
        for j in range(i + 1, len(vals)):
            if abs(vals[j] - v) / max(abs(v), 1e-9) <= tol_pct:
                cluster.append(vals[j])
                used.add(j)
        if len(cluster) >= 2:
            pools.append(float(np.mean(cluster)))
    return pools[-5:]  # recent pools


def detect_fvg(df: pd.DataFrame) -> Optional[Dict[str, Any]]:
    """3-candle FVG: bullish if c3.low > c1.high; bearish if c3.high < c1.low."""
    if len(df) < 4:
        return None
    for i in range(len(df) - 3, max(-1, len(df) - 15), -1):
        c1, c3 = df.iloc[i], df.iloc[i + 2]
        if float(c3["low"]) > float(c1["high"]) + 1e-6:
            return {
                "type": "BULLISH_FVG",
                "low": float(c1["high"]),
                "high": float(c3["low"]),
                "index": i,
            }
        if float(c3["high"]) < float(c1["low"]) - 1e-6:
            return {
                "type": "BEARISH_FVG",
                "low": float(c3["high"]),
                "high": float(c1["low"]),
                "index": i,
            }
    return None


def detect_order_block(df: pd.DataFrame, direction: str) -> Optional[Dict[str, Any]]:
    """Last opposing candle before impulse (simple OB)."""
    if len(df) < 6:
        return None
    for i in range(len(df) - 4, 2, -1):
        c = df.iloc[i]
        nxt = df.iloc[i + 1 : i + 4]
        body = abs(float(c["close"]) - float(c["open"]))
        if direction == "BUY":
            if float(c["close"]) < float(c["open"]):  # bearish candle
                move = float(nxt["close"].iloc[-1]) - float(nxt["low"].iloc[0])
                if all(float(x["close"]) >= float(x["open"]) for _, x in nxt.iterrows()) and move > body * 1.2:
                    return {"type": "BULLISH_OB", "low": float(c["low"]), "high": float(c["high"])}
        else:
            if float(c["close"]) > float(c["open"]):
                move = float(nxt["high"].iloc[0]) - float(nxt["close"].iloc[-1])
                if all(float(x["close"]) <= float(x["open"]) for _, x in nxt.iterrows()) and move > body * 1.2:
                    return {"type": "BEARISH_OB", "low": float(c["low"]), "high": float(c["high"])}
    return None


def last_swing_high_low(df: pd.DataFrame) -> Tuple[float, float]:
    d = swing_flags(df.tail(LOOKBACK_LIQ + 10))
    sh = d.loc[d["swing_high"], "high"]
    sl = d.loc[d["swing_low"], "low"]
    hi = float(sh.iloc[-1]) if len(sh) else float(d["high"].max())
    lo = float(sl.iloc[-1]) if len(sl) else float(d["low"].min())
    return hi, lo


# ═══════════════════════════════════════════════════════════════════════════
# Core 7-step engine
# ═══════════════════════════════════════════════════════════════════════════

def analyze_liquidity_sweep_7mms(df: pd.DataFrame, htf_df: Optional[pd.DataFrame] = None) -> TradeSetup:
    """
    Run full 7-MMS Liquidity Sweep / Smart Money Trap checklist on LTF OHLC.
    Optional htf_df for bias (else uses same frame).
    """
    df = ensure_ohlc(df)
    if len(df) < 40:
        return _hold("Not enough candles for 7-MMS analysis.", {})

    a = float(atr(df).iloc[-1] or 1.0)
    price = float(df["close"].iloc[-1])
    bias_frame = ensure_ohlc(htf_df) if htf_df is not None and len(htf_df) > 20 else df
    bias = structure_bias(bias_frame)

    steps: Dict[str, Any] = {
        "1_htf_bias": bias,
        "2_liquidity_pools": {},
        "3_sweep": None,
        "4_displacement": None,
        "5_choch": None,
        "6_poi": None,
        "7_risk": None,
    }

    # Step 2 — liquidity pools
    pdh, pdl = pdh_pdl(df)
    swing_h, swing_l = last_swing_high_low(df)
    dsw = swing_flags(df.tail(LOOKBACK_LIQ + 20))
    eq_highs = equal_levels(dsw.loc[dsw["swing_high"], "high"])
    eq_lows = equal_levels(dsw.loc[dsw["swing_low"], "low"])
    bsl_levels = sorted(set(filter(None, [pdh, swing_h] + eq_highs)), reverse=True)
    ssl_levels = sorted(set(filter(None, [pdl, swing_l] + eq_lows)))
    steps["2_liquidity_pools"] = {
        "pdh": pdh,
        "pdl": pdl,
        "swing_high": swing_h,
        "swing_low": swing_l,
        "buy_side_liquidity_BSL": bsl_levels[:5],
        "sell_side_liquidity_SSL": ssl_levels[:5],
    }

    # Step 3 — recent liquidity sweep (look last N bars)
    window = df.tail(25)
    sweep = _find_sweep(window, bsl_levels, ssl_levels, a)
    steps["3_sweep"] = sweep
    if not sweep:
        return _hold(
            "No liquidity sweep (Smart Money Trap) yet — wait for wick beyond BSL/SSL then close back.",
            steps,
            bias=bias,
            price=price,
        )

    direction = sweep["trade_direction"]  # BUY after SSL sweep, SELL after BSL sweep

    # Prefer alignment with HTF bias (allow neutral)
    if bias == "BULLISH" and direction == "SELL":
        # counter-trend short only if strong sweep quality
        if sweep.get("quality", 0) < 0.7:
            return _hold("SSL/BSL sweep conflicts with bullish HTF bias (weak trap quality).", steps, bias=bias, price=price)
    if bias == "BEARISH" and direction == "BUY":
        if sweep.get("quality", 0) < 0.7:
            return _hold("Sweep conflicts with bearish HTF bias (weak trap quality).", steps, bias=bias, price=price)

    # Step 4 — displacement after sweep index
    disp = _displacement_after(df, sweep["bar_iloc"], direction, a)
    steps["4_displacement"] = disp
    if not disp:
        return _hold("Sweep found but no displacement candle — trap not confirmed.", steps, bias=bias, price=price)

    # Step 5 — CHoCH / MSS after sweep
    choch = _choch_after(df, sweep["bar_iloc"], direction)
    steps["5_choch"] = choch
    if not choch:
        return _hold("No CHoCH/MSS after sweep — wait for structure flip (body close).", steps, bias=bias, price=price)

    # Step 6 — POI (OB / FVG)
    seg = df.iloc[max(0, sweep["bar_iloc"] - 2) :]
    fvg = detect_fvg(seg)
    ob = detect_order_block(seg, "BUY" if direction == "BUY" else "SELL")
    poi = None
    if direction == "BUY":
        if fvg and "BULLISH" in fvg["type"]:
            poi = {"type": fvg["type"], "low": fvg["low"], "high": fvg["high"]}
        elif ob and "BULLISH" in ob["type"]:
            poi = ob
    else:
        if fvg and "BEARISH" in fvg["type"]:
            poi = {"type": fvg["type"], "low": fvg["low"], "high": fvg["high"]}
        elif ob and "BEARISH" in ob["type"]:
            poi = ob
    # Fallback POI: midpoint of displacement origin
    if not poi:
        poi = {
            "type": "DISPLACEMENT_ORIGIN",
            "low": min(disp["origin_low"], disp["origin_high"]),
            "high": max(disp["origin_low"], disp["origin_high"]),
        }
    steps["6_poi"] = poi

    # Price should be near POI or just left it (not mid-air far from POI)
    poi_mid = (poi["low"] + poi["high"]) / 2
    dist_poi = abs(price - poi_mid)
    if dist_poi > a * 2.5:
        # still valid if inside zone
        in_zone = poi["low"] <= price <= poi["high"]
        if not in_zone:
            return _hold(
                f"POI ready but price too far from zone ({poi['type']}). Wait for retest.",
                steps,
                bias=bias,
                price=price,
            )

    # Step 7 — SL / TP
    sweep_ext = float(sweep["extreme"])
    buffer = max(a * SL_BUFFER_ATR, 0.05)
    if direction == "BUY":
        entry = price
        sl = sweep_ext - buffer
        risk = entry - sl
        if risk <= 0:
            return _hold("Invalid risk distance for long.", steps, bias=bias, price=price)
        # TP1 nearest BSL above, TP2 further
        targets = [x for x in bsl_levels if x > entry + risk * MIN_RR]
        tp1 = targets[-1] if targets else entry + MIN_RR * risk
        tp2 = targets[0] if len(targets) > 1 else entry + (MIN_RR + 1) * risk
        if tp1 <= entry:
            tp1 = entry + MIN_RR * risk
            tp2 = entry + (MIN_RR + 1) * risk
    else:
        entry = price
        sl = sweep_ext + buffer
        risk = sl - entry
        if risk <= 0:
            return _hold("Invalid risk distance for short.", steps, bias=bias, price=price)
        targets = [x for x in ssl_levels if x < entry - risk * MIN_RR]
        tp1 = targets[0] if targets else entry - MIN_RR * risk
        tp2 = targets[-1] if len(targets) > 1 else entry - (MIN_RR + 1) * risk
        if tp1 >= entry:
            tp1 = entry - MIN_RR * risk
            tp2 = entry - (MIN_RR + 1) * risk

    rr = abs(tp1 - entry) / max(risk, 1e-9)
    if rr < MIN_RR:
        # stretch TP1 to min RR if structure allows
        if direction == "BUY":
            tp1 = entry + MIN_RR * risk
        else:
            tp1 = entry - MIN_RR * risk
        rr = MIN_RR

    steps["7_risk"] = {
        "entry": round(entry, 2),
        "sl": round(sl, 2),
        "tp1": round(tp1, 2),
        "tp2": round(tp2, 2),
        "rr": round(rr, 2),
        "risk_points": round(risk, 2),
    }

    conf = 55.0
    conf += 10 if sweep.get("quality", 0) >= 0.7 else 5
    conf += 10 if disp else 0
    conf += 10 if choch else 0
    conf += 5 if bias == ("BULLISH" if direction == "BUY" else "BEARISH") else 0
    conf += 5 if poi["type"] != "DISPLACEMENT_ORIGIN" else 0
    conf = min(95.0, conf)

    reason = (
        f"7-MMS Smart Money Trap: {sweep['side']} liquidity swept at {sweep['level']:.2f} "
        f"(extreme {sweep_ext:.2f}). Displacement + CHoCH confirm. "
        f"Entry {direction} at POI {poi['type']} [{poi['low']:.2f}-{poi['high']:.2f}]. "
        f"SL beyond sweep, TP opposite liquidity. HTF bias={bias}. RR≈{rr:.1f}."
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
        liquidity_type=sweep["side"],
        swept_level=round(float(sweep["level"]), 2),
        sweep_extreme=round(sweep_ext, 2),
        poi_type=poi["type"],
        poi_zone=(round(poi["low"], 2), round(poi["high"], 2)),
        htf_bias=bias,
        confidence=round(conf, 1),
        reasoning=reason,
    )


def _hold(msg: str, steps: Dict, bias: str = "NEUTRAL", price: float = 0.0) -> TradeSetup:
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
        liquidity_type="NONE",
        swept_level=0.0,
        sweep_extreme=0.0,
        poi_type="NONE",
        poi_zone=(0.0, 0.0),
        htf_bias=bias,
        confidence=30.0,
        reasoning=msg,
    )


def _find_sweep(
    window: pd.DataFrame,
    bsl: List[float],
    ssl: List[float],
    atr_val: float,
) -> Optional[Dict[str, Any]]:
    """
    Smart Money Trap:
      - BSL sweep: high > level, close < level  → potential SELL
      - SSL sweep: low < level, close > level   → potential BUY
    Prefer most recent, deepest quality sweep.
    """
    best = None
    bars = window.reset_index(drop=True)
    for i in range(len(bars)):
        row = bars.iloc[i]
        hi, lo, cl = float(row["high"]), float(row["low"]), float(row["close"])
        for level in bsl:
            if hi > level and cl < level:
                depth = (hi - level) / max(atr_val, 1e-9)
                if 0.05 < depth < 3.5:
                    q = min(1.0, depth / 0.8)
                    cand = {
                        "side": "BSL",
                        "trade_direction": "SELL",
                        "level": level,
                        "extreme": hi,
                        "bar_iloc": len(window) - len(bars) + i,  # will fix relative
                        "quality": q,
                        "close": cl,
                    }
                    # use absolute iloc from end of parent later — store relative in window
                    cand["_rel"] = i
                    if best is None or (i >= best.get("_rel", -1) and q >= best.get("quality", 0) * 0.9):
                        best = cand
        for level in ssl:
            if lo < level and cl > level:
                depth = (level - lo) / max(atr_val, 1e-9)
                if 0.05 < depth < 3.5:
                    q = min(1.0, depth / 0.8)
                    cand = {
                        "side": "SSL",
                        "trade_direction": "BUY",
                        "level": level,
                        "extreme": lo,
                        "bar_iloc": 0,
                        "quality": q,
                        "close": cl,
                        "_rel": i,
                    }
                    if best is None or (i >= best.get("_rel", -1) and q >= best.get("quality", 0) * 0.9):
                        best = cand
    if not best:
        return None
    # map relative index in window to absolute position in original df tail
    # caller passes window = df.tail(25); bar_iloc should be index in full df
    # We'll set bar_iloc as position within the window parent using last bars only:
    # recompute using end-relative
    best["bar_iloc_from_end"] = len(bars) - 1 - best["_rel"]
    return best


def _displacement_after(df: pd.DataFrame, sweep_from_end_meta: Dict, direction: str, atr_val: float) -> Optional[Dict]:
    """Strong body candle in trade direction after sweep."""
    # sweep dict has bar_iloc_from_end
    from_end = sweep_from_end_meta.get("bar_iloc_from_end", 0)
    start = max(0, len(df) - 1 - from_end)
    seg = df.iloc[start:]
    for i in range(1, len(seg)):
        c = seg.iloc[i]
        body = abs(float(c["close"]) - float(c["open"]))
        rng = float(c["high"]) - float(c["low"])
        if rng <= 0:
            continue
        body_ratio = body / rng
        if body < atr_val * DISPLACE_ATR_MULT:
            continue
        if direction == "BUY" and float(c["close"]) > float(c["open"]) and body_ratio > 0.5:
            return {
                "index": start + i,
                "origin_low": float(c["low"]),
                "origin_high": float(c["high"]),
                "body": round(body, 2),
            }
        if direction == "SELL" and float(c["close"]) < float(c["open"]) and body_ratio > 0.5:
            return {
                "index": start + i,
                "origin_low": float(c["low"]),
                "origin_high": float(c["high"]),
                "body": round(body, 2),
            }
    return None


def _choch_after(df: pd.DataFrame, sweep_meta: Dict, direction: str) -> Optional[Dict]:
    """Body-close structure flip after sweep (simplified CHoCH)."""
    from_end = sweep_meta.get("bar_iloc_from_end", 0)
    start = max(0, len(df) - 1 - from_end - 5)
    seg = swing_flags(df.iloc[start:])
    if len(seg) < 8:
        return None
    # last swing before end
    sh = seg.loc[seg["swing_high"], "high"]
    sl = seg.loc[seg["swing_low"], "low"]
    closes = seg["close"]
    if direction == "BUY":
        # break above a recent swing high after sweep
        if len(sh) < 1:
            ref = float(seg["high"].iloc[:-3].max())
        else:
            ref = float(sh.iloc[-1]) if len(sh) else float(seg["high"].max())
        # also allow break of minor high before last 2 bars
        ref = float(seg["high"].iloc[:-2].max())
        if float(closes.iloc[-1]) > ref and float(closes.iloc[-2]) <= ref:
            return {"type": "CHoCH_UP", "level": ref}
        if float(closes.iloc[-1]) > ref:
            return {"type": "MSS_UP", "level": ref}
    else:
        ref = float(seg["low"].iloc[:-2].min())
        if float(closes.iloc[-1]) < ref and float(closes.iloc[-2]) >= ref:
            return {"type": "CHoCH_DOWN", "level": ref}
        if float(closes.iloc[-1]) < ref:
            return {"type": "MSS_DOWN", "level": ref}
    return None


# Fix bar_iloc for displacement: patch analyze to pass absolute indices
def analyze_liquidity_sweep_7mms_fixed(df: pd.DataFrame, htf_df: Optional[pd.DataFrame] = None) -> TradeSetup:
    """Wrapper that patches sweep bar index to absolute before displacement/choch."""
    df = ensure_ohlc(df)
    result_probe = None
    # replicate start of analyze to get sweep with absolute index
    if len(df) < 40:
        return _hold("Not enough candles for 7-MMS analysis.", {})

    a = float(atr(df).iloc[-1] or 1.0)
    price = float(df["close"].iloc[-1])
    bias_frame = ensure_ohlc(htf_df) if htf_df is not None and len(htf_df) > 20 else df
    bias = structure_bias(bias_frame)
    steps: Dict[str, Any] = {"1_htf_bias": bias, "2_liquidity_pools": {}, "3_sweep": None,
                             "4_displacement": None, "5_choch": None, "6_poi": None, "7_risk": None}

    pdh, pdl = pdh_pdl(df)
    swing_h, swing_l = last_swing_high_low(df)
    dsw = swing_flags(df.tail(LOOKBACK_LIQ + 20))
    eq_highs = equal_levels(dsw.loc[dsw["swing_high"], "high"])
    eq_lows = equal_levels(dsw.loc[dsw["swing_low"], "low"])
    bsl_levels = sorted(set(filter(None, [pdh, swing_h] + eq_highs)), reverse=True)
    ssl_levels = sorted(set(filter(None, [pdl, swing_l] + eq_lows)))
    steps["2_liquidity_pools"] = {
        "pdh": pdh, "pdl": pdl, "swing_high": swing_h, "swing_low": swing_l,
        "buy_side_liquidity_BSL": bsl_levels[:5], "sell_side_liquidity_SSL": ssl_levels[:5],
    }

    tail_n = 30
    window = df.tail(tail_n)
    sweep = _find_sweep(window, bsl_levels, ssl_levels, a)
    if sweep:
        # absolute index of sweep bar in df
        rel = sweep["_rel"]
        abs_i = len(df) - tail_n + rel
        sweep["bar_iloc"] = abs_i
        sweep["bar_iloc_from_end"] = len(df) - 1 - abs_i
    steps["3_sweep"] = {k: v for k, v in (sweep or {}).items() if not str(k).startswith("_")}

    if not sweep:
        return _hold(
            "No liquidity sweep (Smart Money Trap) yet — wait for wick beyond BSL/SSL then close back.",
            steps, bias=bias, price=price,
        )

    if float(sweep.get("quality", 0)) < MIN_SWEEP_QUALITY:
        return _hold(
            f"Sweep quality {sweep.get('quality', 0):.2f} < {MIN_SWEEP_QUALITY} — shallow trap, skip.",
            steps, bias=bias, price=price,
        )

    # Only fresh sweeps (last ~12 bars of window)
    if int(sweep.get("bar_iloc_from_end", 99)) > 12:
        return _hold(
            f"Sweep too old ({sweep.get('bar_iloc_from_end')} bars) — only fresh traps for ROI.",
            steps, bias=bias, price=price,
        )

    direction = sweep["trade_direction"]
    # HARD: require HTF alignment (no counter-trend traps)
    if REQUIRE_HTF_ALIGN:
        if bias == "BULLISH" and direction == "SELL":
            return _hold("Counter-trend SELL vs bullish HTF — blocked.", steps, bias=bias, price=price)
        if bias == "BEARISH" and direction == "BUY":
            return _hold("Counter-trend BUY vs bearish HTF — blocked.", steps, bias=bias, price=price)
        if bias not in ("BULLISH", "BEARISH"):
            # allow NEUTRAL only with very strong sweep
            if float(sweep.get("quality", 0)) < 0.75:
                return _hold(
                    f"HTF bias {bias} unclear + weak sweep — skip. Need clear HTF or q≥0.75.",
                    steps, bias=bias, price=price,
                )

    disp = _displacement_after(df, sweep, direction, a)
    steps["4_displacement"] = disp
    if not disp:
        return _hold("Sweep found but no displacement — trap not confirmed.", steps, bias=bias, price=price)

    choch = _choch_after(df, sweep, direction)
    steps["5_choch"] = choch
    if not choch:
        return _hold("No CHoCH/MSS after sweep — wait for body-close structure flip.", steps, bias=bias, price=price)

    seg = df.iloc[max(0, sweep["bar_iloc"] - 2) :]
    fvg = detect_fvg(seg)
    ob = detect_order_block(seg, "BUY" if direction == "BUY" else "SELL")
    poi = None
    if direction == "BUY":
        if fvg and "BULLISH" in fvg["type"]:
            poi = {"type": fvg["type"], "low": fvg["low"], "high": fvg["high"]}
        elif ob and "BULLISH" in ob["type"]:
            poi = ob
    else:
        if fvg and "BEARISH" in fvg["type"]:
            poi = {"type": fvg["type"], "low": fvg["low"], "high": fvg["high"]}
        elif ob and "BEARISH" in ob["type"]:
            poi = ob

    # Prefer real FVG/OB; allow displacement origin only with strong sweep + HTF align
    if not poi:
        if float(sweep.get("quality", 0)) >= 0.7 and bias in ("BULLISH", "BEARISH"):
            poi = {
                "type": "DISPLACEMENT_ORIGIN",
                "low": min(disp["origin_low"], disp["origin_high"]),
                "high": max(disp["origin_low"], disp["origin_high"]),
            }
        else:
            return _hold(
                "No FVG/OB after sweep+disp+CHoCH — wait real POI (high-ROI rail).",
                steps, bias=bias, price=price,
            )
    if REQUIRE_REAL_POI and poi["type"] == "DISPLACEMENT_ORIGIN" and float(sweep.get("quality", 0)) < 0.7:
        return _hold("Weak DISPLACEMENT_ORIGIN POI blocked — need FVG/OB or q≥0.7.", steps, bias=bias, price=price)

    steps["6_poi"] = poi

    poi_mid = (poi["low"] + poi["high"]) / 2
    in_poi = poi["low"] <= price <= poi["high"]
    near_poi = abs(price - poi_mid) <= a * 0.70
    if REQUIRE_IN_POI and not (in_poi or near_poi):
        return _hold(
            f"POI {poi['type']} [{poi['low']:.2f}-{poi['high']:.2f}] ready — wait retest (price {price:.2f}).",
            steps, bias=bias, price=price,
        )

    sweep_ext = float(sweep["extreme"])
    buffer = max(a * SL_BUFFER_ATR, 0.05)
    entry = price
    if direction == "BUY":
        sl = sweep_ext - buffer
        risk = entry - sl
        if risk <= 0:
            return _hold("Invalid long risk.", steps, bias=bias, price=price)
        if risk > a * MAX_RISK_ATR:
            return _hold(f"Risk {risk:.2f} > {MAX_RISK_ATR}×ATR — skip oversized SL.", steps, bias=bias, price=price)
        targets = [x for x in bsl_levels if x > entry + risk * MIN_RR]
        tp1 = targets[-1] if targets else entry + MIN_RR * risk
        tp2 = targets[0] if len(targets) > 1 else entry + (MIN_RR + 1) * risk
        if tp1 <= entry:
            tp1, tp2 = entry + MIN_RR * risk, entry + (MIN_RR + 1) * risk
    else:
        sl = sweep_ext + buffer
        risk = sl - entry
        if risk <= 0:
            return _hold("Invalid short risk.", steps, bias=bias, price=price)
        if risk > a * MAX_RISK_ATR:
            return _hold(f"Risk {risk:.2f} > {MAX_RISK_ATR}×ATR — skip oversized SL.", steps, bias=bias, price=price)
        targets = [x for x in ssl_levels if x < entry - risk * MIN_RR]
        tp1 = targets[0] if targets else entry - MIN_RR * risk
        tp2 = targets[-1] if len(targets) > 1 else entry - (MIN_RR + 1) * risk
        if tp1 >= entry:
            tp1, tp2 = entry - MIN_RR * risk, entry - (MIN_RR + 1) * risk

    rr = abs(tp1 - entry) / max(risk, 1e-9)
    if rr < MIN_RR:
        tp1 = entry + MIN_RR * risk if direction == "BUY" else entry - MIN_RR * risk
        rr = MIN_RR

    steps["7_risk"] = {
        "entry": round(entry, 2), "sl": round(sl, 2),
        "tp1": round(tp1, 2), "tp2": round(tp2, 2),
        "rr": round(rr, 2), "risk_points": round(risk, 2),
        "min_rr": MIN_RR,
    }

    conf = 55.0 + (14 if sweep.get("quality", 0) >= 0.7 else 6)
    conf += 10 + 10  # disp + choch
    conf += 10 if bias == ("BULLISH" if direction == "BUY" else "BEARISH") else 0
    conf += 10 if "FVG" in poi["type"] else 5
    conf += 5 if in_poi else 2
    conf = min(95.0, conf)

    if conf < MIN_CONFIDENCE:
        return _hold(
            f"7-MMS conf {conf:.0f} < {MIN_CONFIDENCE:.0f}. Need A+ sweep+FVG+HTF.",
            steps, bias=bias, price=price,
        )

    reason = (
        f"7-MMS HIGH-ROI (conf≥{MIN_CONFIDENCE:.0f}): {sweep['side']} @ {sweep['level']:.2f} "
        f"→ disp + {choch.get('type')} → {direction} at {poi['type']} "
        f"[{poi['low']:.2f}-{poi['high']:.2f}]. HTF={bias}. TP≥1:{MIN_RR:.1f}. RR≈{rr:.1f}."
    )
    return TradeSetup(
        decision=direction, valid=True, step_status=steps,
        entry=round(entry, 2), stop_loss=round(sl, 2),
        take_profit_1=round(tp1, 2), take_profit_2=round(tp2, 2),
        risk_reward=round(rr, 2), direction=direction,
        liquidity_type=sweep["side"], swept_level=round(float(sweep["level"]), 2),
        sweep_extreme=round(sweep_ext, 2), poi_type=poi["type"],
        poi_zone=(round(poi["low"], 2), round(poi["high"], 2)),
        htf_bias=bias, confidence=round(conf, 1), reasoning=reason,
    )


# Public API name
run_setup = analyze_liquidity_sweep_7mms_fixed


# ═══════════════════════════════════════════════════════════════════════════
# Data loaders
# ═══════════════════════════════════════════════════════════════════════════

def load_from_csv(path: str) -> pd.DataFrame:
    df = pd.read_csv(path)
    return ensure_ohlc(df)


def load_from_mt5(symbol: Optional[str] = None, bars: int = 500, timeframe_m5=None, timeframe_h1=None):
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
        raise RuntimeError("No XAU/GOLD symbol found")
    mt5.symbol_select(sym, True)
    tf_m5 = timeframe_m5 or mt5.TIMEFRAME_M5
    tf_h1 = timeframe_h1 or mt5.TIMEFRAME_H1
    r5 = mt5.copy_rates_from_pos(sym, tf_m5, 0, bars)
    r1 = mt5.copy_rates_from_pos(sym, tf_h1, 0, max(200, bars // 5))
    mt5.shutdown()
    if r5 is None or len(r5) == 0:
        raise RuntimeError("No M5 rates")
    df5 = pd.DataFrame(r5)
    df5["time"] = pd.to_datetime(df5["time"], unit="s")
    df5 = df5.set_index("time")
    df1 = pd.DataFrame(r1) if r1 is not None and len(r1) else pd.DataFrame()
    if len(df1):
        df1["time"] = pd.to_datetime(df1["time"], unit="s")
        df1 = df1.set_index("time")
    return sym, df5, df1


def main():
    ap = argparse.ArgumentParser(description="7-MMS Liquidity Sweep Smart Money Trap setup")
    ap.add_argument("--csv", type=str, default="")
    ap.add_argument("--bars", type=int, default=500)
    ap.add_argument("--symbol", type=str, default="")
    args = ap.parse_args()

    print("=" * 60)
    print("7-MMS Liquidity Sweep · Smart Money Trap (SMC)")
    print("Video: https://www.youtube.com/shorts/c4pwJ33eCMw")
    print("=" * 60)

    htf = None
    if args.csv:
        df = load_from_csv(args.csv)
        sym = "CSV"
        print(f"Loaded CSV: {args.csv} ({len(df)} bars)")
    else:
        try:
            sym, df, htf = load_from_mt5(args.symbol or None, bars=args.bars)
            print(f"MT5 symbol={sym} M5={len(df)} H1={len(htf) if htf is not None else 0}")
        except Exception as e:
            print(f"MT5 unavailable ({e}). Provide --csv or open MT5.")
            sys.exit(1)

    setup = run_setup(df, htf if htf is not None and len(htf) else None)
    out = setup.to_dict()
    out["analysis_time_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out["symbol"] = sym if not args.csv else "CSV"

    print(json.dumps(out, indent=2, default=str))
    print("-" * 60)
    print(f"DECISION: {setup.decision} | conf={setup.confidence} | valid={setup.valid}")
    print(setup.reasoning)

    # save last scan
    try:
        out_path = __file__.replace("liquidity_sweep_7mms_setup.py", "last_7mms_scan.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2, default=str)
        print(f"Saved: {out_path}")
    except Exception:
        pass


if __name__ == "__main__":
    main()
